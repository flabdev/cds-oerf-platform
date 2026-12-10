"""Structural validation of the cold_chain_excursion_v1 ASL definition.

These tests read the state machine definition directly so a broken transition
target or an accidentally un-stubbed task fails fast, without needing AWS.
The Step Functions CLI check is marked ``aws`` and is skipped when the CLI
is not configured.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from domains.cold_chain_excursion.steps.workflow_stub import handler
from infra.step_functions import (
    ASL_ENGAGE_PLACEHOLDERS,
    ASL_STEP_PLACEHOLDERS,
    CHANNEL_ROUTER_NAME,
    ENGAGE_FUNCTION_NAMES,
    STEP_FUNCTION_NAMES,
    WIRED_STATES,
    function_arn,
)
from oerf.platform.incidents.repository import TRANSITIONS

ASL_PATH = (
    Path(__file__).resolve().parents[2]
    / "domains"
    / "cold_chain_excursion"
    / "statemachine.asl.json"
)
STUB_PLACEHOLDER = "__STUB_ARN__"
REAL_PLACEHOLDERS = {
    "OPEN": "__STEP_OPEN_ARN__",
    "GatherContext": "__STEP_CONTEXT_ARN__",
    "Diagnose": "__STEP_DIAGNOSE_ARN__",
    "Assess": "__STEP_ASSESS_ARN__",
    "Approval": "__STEP_APPROVAL_ARN__",
    "SecureFacility": "__STEP_SECURE_FACILITY_ARN__",
    "SecureFacilityFallback": "__STEP_SECURE_FACILITY_ARN__",
    "FacilityDecision": "__STEP_SECURE_FACILITY_ARN__",
    "Act": "__STEP_ACT_ARN__",
    "VerifyLoop": "__STEP_VERIFY_ARN__",
    "RecordContainment": "__STEP_RECORD_CONTAINMENT_ARN__",
    "BeginDisposition": "__STEP_BEGIN_DISPOSITION_ARN__",
    "HandleReopen": "__STEP_HANDLE_REOPEN_ARN__",
    "GenerateReport": "__STEP_GENERATE_REPORT_ARN__",
    "QA": "__STEP_QA_ARN__",
    "Close": "__STEP_CLOSE_ARN__",
    "NoResponse": "__STEP_NO_RESPONSE_ARN__",
    "RecordFailure": "__STEP_RECORD_FAILURE_ARN__",
    "Escalate": "__STEP_ESCALATE_ARN__",
    "Cancel": "__STEP_CANCEL_ARN__",
}
#: A cold-chain task that still points at the shared stub. C0 wired the last
#: eight, so the set is empty and the stub is only read by the offline
#: simulator, not by the deployed definition.
STUB_COLD_CHAIN_TASKS = frozenset()
STUB_ENGAGEMENT_TASKS = frozenset()
NOTICE_TASKS = frozenset(
    {"NotifyContinue", "NotifyDivert", "NotifyReopenDriver", "NotifyReopenQA", "NotifySupervisor"}
)
#: Cold-chain states that start a nested state machine instead of a Lambda.
NESTED_TASKS = frozenset({"EngageDriverDiagnosis", "EngageFacilityAccept"})


def load_definition() -> dict:
    return json.loads(ASL_PATH.read_text(encoding="utf-8"))


def transition_targets(state: dict) -> list[str]:
    targets = []
    if "Next" in state:
        targets.append(state["Next"])
    if "Default" in state:
        targets.append(state["Default"])
    targets.extend(choice["Next"] for choice in state.get("Choices", []))
    targets.extend(catcher["Next"] for catcher in state.get("Catch", []))
    return targets


def task_states() -> dict:
    """Return task states from the parent graph and all nested branches."""

    tasks: dict[str, dict] = {}

    def visit(machine: dict) -> None:
        for name, state in machine.get("States", {}).items():
            if state["Type"] == "Task":
                tasks[name] = state
            for _, nested in _nested_state_machines(name, state):
                visit(nested)

    visit(load_definition())
    return tasks


def test_real_and_stub_tasks_are_listed() -> None:
    """Real cold-chain tasks name their functions; stub tasks are explicit."""

    cold = task_states()
    engagement = {
        name: state
        for name, state in json.loads(
            (ASL_PATH.parent / "engage_party.asl.json").read_text(encoding="utf-8")
        )["States"].items()
        if state["Type"] == "Task"
    }
    real = {name for name, state in cold.items() if name in REAL_PLACEHOLDERS}
    stub = {
        name
        for name, state in cold.items()
        if state.get("Resource", "").startswith("arn:aws:states:::lambda:")
        and state["Parameters"]["FunctionName"] == STUB_PLACEHOLDER
    }
    engagement_stub = {
        name
        for name, state in engagement.items()
        if state.get("Parameters", {}).get("FunctionName") == "__ENGAGEMENT_STUB_ARN__"
    }
    engagement_real = {
        name
        for name, state in engagement.items()
        if state.get("Parameters", {}).get("FunctionName") in ASL_ENGAGE_PLACEHOLDERS
    }

    assert real == frozenset(set(REAL_PLACEHOLDERS) | {"SecureFacilityFallback"})
    assert stub == STUB_COLD_CHAIN_TASKS
    assert engagement_stub == STUB_ENGAGEMENT_TASKS
    assert {
        "HandleCallback",
        "ResetLadder",
        "PrepareFinalQuestion",
        "ApplyExhaustAction",
    } <= engagement_real
    assert "EngageDriverDiagnosis" not in real
    assert "EngageDriverDiagnosis" not in stub
    assert cold["EngageDriverDiagnosis"]["Resource"].endswith("startExecution.sync:2")


def test_wired_tasks_resolve_to_their_function_arns() -> None:
    text = ASL_PATH.read_text(encoding="utf-8")
    for placeholder, phase in ASL_STEP_PLACEHOLDERS.items():
        text = text.replace(
            placeholder,
            function_arn("us-east-1", "000000000000", STEP_FUNCTION_NAMES[phase]),
        )
    text = text.replace("__STUB_ARN__", "arn:aws:lambda:us-east-1:000000000000:function:stub")
    states = json.loads(text)["States"]

    def find_state(name: str) -> dict:
        if name in states:
            return states[name]
        branches = states.get("StartQAAndMonitor", {}).get("Branches", [])
        for machine in branches:
            if name in machine.get("States", {}):
                return machine["States"][name]
        raise AssertionError(f"state not found: {name}")

    for state, phase in WIRED_STATES.items():
        expected = function_arn("us-east-1", "000000000000", STEP_FUNCTION_NAMES[phase])
        assert find_state(state)["Parameters"]["FunctionName"] == expected, state
    for name in STUB_COLD_CHAIN_TASKS:
        assert states[name]["Parameters"]["FunctionName"].endswith(":function:stub"), name


def test_every_transition_points_to_a_declared_state() -> None:
    definition = load_definition()
    states = definition["States"]

    assert definition["StartAt"] in states
    for name, state in states.items():
        for target in transition_targets(state):
            assert target in states, f"{name} -> {target}"


def test_task_states_invoke_the_stub_lambda_with_retries_and_catches() -> None:
    tasks = task_states()

    assert tasks
    for name, state in tasks.items():
        if name in NESTED_TASKS:
            assert state["Resource"] == "arn:aws:states:::states:startExecution.sync:2"
            assert state["Parameters"]["StateMachineArn"] == "__ENGAGE_PARTY_ARN__"
            continue
        if name in NOTICE_TASKS:
            assert state["Resource"] == "arn:aws:states:::lambda:invoke"
            assert state["Parameters"]["FunctionName"] == "__CHANNEL_ROUTER_ARN__"
            assert state["Parameters"]["Payload"]["step_name"] == "EngagementSendOneWay"
            assert state["ResultPath"] is None
            assert state["Catch"][0]["ResultPath"] is None
            assert "OutputPath" not in state
            assert "task_token" not in json.dumps(state["Parameters"])
            if name == "NotifySupervisor":
                assert state["End"] is True
                assert state["Catch"][0]["Next"] == "WorkflowComplete"
                assert state["Parameters"]["Payload"]["message.$"] == (
                    "$.workflow.escalation.notify.message"
                )
                continue
            expected_next = {
                "NotifyContinue": "CancelAfterNotifyContinue?",
                "NotifyDivert": "CancelAfterNotifyDivert?",
                "NotifyReopenDriver": "NotifyReopenQA",
                "NotifyReopenQA": "VerifyLoop",
            }[name]
            assert state["Catch"][0]["Next"] == expected_next
            continue
        if name in {"SecureFacilityFallback", "FacilityDecision"}:
            assert state["Parameters"]["FunctionName"] == REAL_PLACEHOLDERS["SecureFacility"]
            assert state["Parameters"]["Payload"]["step_name"] == name
            assert state["Retry"][0]["MaxAttempts"] == 3
            assert state["Catch"][-1]["Next"] == "RecordFailure"
            continue
        if name == "QAReviewWait":
            assert state["Resource"] == "arn:aws:states:::lambda:invoke.waitForTaskToken"
            assert state["Parameters"]["Payload"]["task_token.$"] == "$$.Task.Token"
            assert state["Parameters"]["Payload"]["step_name"] == "QA"
            assert state["ResultPath"] == "$.qa_review"
            assert "OutputPath" not in state
            assert state["TimeoutSeconds"] == 604800
            continue
        if name in {"QA", "MonitorVerify"}:
            expected_placeholder = REAL_PLACEHOLDERS["QA" if name == "QA" else "VerifyLoop"]
            assert state["Parameters"]["FunctionName"] == expected_placeholder
            assert state["Resource"] == "arn:aws:states:::lambda:invoke"
            assert state["Retry"][0]["MaxAttempts"] == 3
            if name == "QA":
                assert state["TimeoutSeconds"] == 60
                assert state["Catch"][-1]["Next"] == "QAReviewFailed"
            else:
                assert "Catch" not in state
                assert state["Next"] == "MonitorVerdict"
            continue

        expected_resource = (
            "arn:aws:states:::lambda:invoke.waitForTaskToken"
            if name == "Approval"
            else "arn:aws:states:::lambda:invoke"
        )
        assert state["Resource"] == expected_resource, name
        assert state["Parameters"]["FunctionName"] == REAL_PLACEHOLDERS.get(name), name
        assert state["OutputPath"] == "$.Payload", name
        assert state["Retry"][0]["MaxAttempts"] == 3, name
        assert state["TimeoutSeconds"] == (1800 if name == "Approval" else 60), name
        if name in {"Escalate", "Cancel", "Close"}:
            if name == "Close":
                assert state["Catch"][0]["Next"] == "TerminalFailure"
            else:
                assert "Catch" not in state, name
        elif name == "Approval":
            assert state["Catch"][0]["Next"] == "NoResponse"
            assert state["Catch"][-1]["Next"] == "RecordFailure"
        else:
            expected = "FailureRoute" if name == "RecordFailure" else "RecordFailure"
            assert state["Catch"][-1]["Next"] == expected, name


def test_nested_engagement_is_a_token_waiting_state_machine_and_runs_before_assess() -> None:
    definition = json.loads((ASL_PATH.parent / "engage_party.asl.json").read_text(encoding="utf-8"))
    states = definition["States"]
    parent_states = load_definition()["States"]
    parent = parent_states["EngageDriverDiagnosis"]
    assert parent_states["CancelAfterDiagnose?"]["Default"] == "EngageDriverDiagnosis"
    assert parent_states["Assess"]["Next"] == "CancelAfterAssess?"
    assert parent_states["CancelAfterEngageDriverDiagnosis?"]["Default"] == "Assess"
    assert parent["Next"] == "CancelAfterEngageDriverDiagnosis?"
    assert parent_states["CancelAfterAssess?"]["Default"] == "NeedApproval?"
    entered = parent["Parameters"]["Input"]
    assert entered["facts.$"] == "$.context"
    assert "$.decision" not in json.dumps(entered)
    assert "$.workflow.assessment" not in json.dumps(entered)

    assert definition["StartAt"] == "ComputeNextRung"
    assert parent["Resource"] == "arn:aws:states:::states:startExecution.sync:2"
    assert parent["Parameters"]["Input"]["domain.$"] == "$.workflow.domain"
    assert parent["Parameters"]["Input"]["role"] == "driver"
    assert parent["Parameters"]["Input"]["ask"] == "diagnose"
    assert parent["Parameters"]["Input"]["engagement_id.$"] == "$.workflow.diagnosis.engagement_id"
    assert parent["Parameters"]["Input"]["policy_id.$"] == "$.workflow.diagnosis.policy_id"
    assert parent["ResultPath"] == "$.workflow.diagnosis.engagement_result"
    assert states["ComputeNextRung"]["Parameters"]["FunctionName"] == "__ENGAGE_CADENCE_ARN__"
    assert states["AdvanceRung"]["Parameters"]["FunctionName"] == "__ENGAGE_CADENCE_ARN__"
    assert states["Interpret"]["Parameters"]["FunctionName"] == "__ENGAGE_INTERPRET_ARN__"
    assert states["SendViaRouter"]["Parameters"]["FunctionName"] == "__CHANNEL_ROUTER_ARN__"
    assert "HeartbeatSeconds" not in states["SendViaRouter"]
    assert "HeartbeatTimeout" not in json.dumps(states["SendViaRouter"])
    assert states["SendViaRouter"]["Resource"].endswith(".waitForTaskToken")
    assert states["SendViaRouter"]["Parameters"]["Payload"]["task_token.$"] == "$$.Task.Token"
    assert states["SendViaRouter"]["TimeoutSecondsPath"] == "$.cadence.timeout_seconds"
    assert states["SendViaRouter"]["ResultPath"] == "$.reply"
    assert states["Interpret"]["Next"] == "InterpretResult"
    assert (
        states["PrepareFinalQuestion"]["Parameters"]["Payload"]["step_name"]
        == "EngagementFinalQuestion"
    )
    assert (
        states["SendFinalQuestion"]["TimeoutSecondsPath"]
        == "$.cadence.final_question_timeout_seconds"
    )
    assert (
        states["SendFinalQuestion"]["Parameters"]["Payload"]["step_name"]
        == "EngagementSendViaRouter"
    )
    assert states["SendFinalQuestion"]["Parameters"]["FunctionName"] == "__CHANNEL_ROUTER_ARN__"
    assert states["SendViaRouter"]["Resource"].endswith(".waitForTaskToken")
    assert states["InterpretResult"]["Choices"][0]["Next"] == "HandleCallback"
    assert states["SendViaRouter"]["Catch"][0]["Next"] == "AdvanceRung"
    assert states["AwaitReply?"]["Default"] == "RecallAnswer"
    assert states["RecallAnswer"]["Resource"] == "arn:aws:states:::lambda:invoke"
    assert states["RecallAnswer"]["Parameters"]["Payload"]["step_name"] == "EngagementSendViaRouter"
    assert "task_token" not in states["RecallAnswer"]["Parameters"]["Payload"]
    assert states["RecallAnswer"]["ResultSelector"]["status.$"] == "$.Payload.status"
    assert states["RecallAnswer"]["ResultSelector"]["reply.$"] == "$.Payload.reply"
    assert states["RecallAnswer"]["Next"] == "AlreadyAnswered?"
    assert states["RecallBeforeExhaust"]["Parameters"]["Payload"]["step_name"] == (
        "EngagementSendViaRouter"
    )
    assert "task_token" not in states["RecallBeforeExhaust"]["Parameters"]["Payload"]
    assert states["RecallBeforeExhaust"]["Next"] == "ExhaustAnswered?"
    assert states["ExhaustAnswered?"]["Default"] == "HasFinalQuestion"
    assert states["UseStoredReply"]["InputPath"] == "$.recall.reply"
    assert states["UseStoredReply"]["ResultPath"] == "$.reply"
    assert states["UseStoredReply"]["Next"] == "Interpret"
    assert states["CallbackPause"]["Next"] == "ComputeNextRung"
    assert states["Answered"]["Parameters"]["status"] == "answered"
    assert states["Exhausted"]["Parameters"]["status"] == "exhausted"
    assert states["SendOneWay"]["Resource"] == "arn:aws:states:::lambda:invoke"
    assert states["SendOneWay"]["Parameters"]["FunctionName"] == "__CHANNEL_ROUTER_ARN__"
    assert states["SendOneWay"]["ResultPath"] == "$.one_way"
    assert states["SendOneWay"]["Catch"][0]["Next"] == "AdvanceRung"
    one_way = states["SendOneWay"]["Parameters"]["Payload"]
    assert one_way["role.$"] == "$.cadence.send_role"
    assert one_way["engagement_started_at.$"] == "$.engagement_started_at"
    assert "task_token" not in one_way
    assert states["InterpretResult"]["Choices"][2]["Next"] == "AcknowledgeType?"
    assert states["AcknowledgeType?"]["Default"] == "AcknowledgeReply"
    assert states["AcknowledgeType?"]["Choices"] == [
        {
            "And": [
                {"Variable": "$.role", "IsPresent": True},
                {"Variable": "$.role", "StringEquals": "facility"},
            ],
            "Next": "AcknowledgeFacilityReply",
        }
    ]
    assert evaluate_choice(states["AcknowledgeType?"], {"role": "facility"}) == (
        "AcknowledgeFacilityReply"
    )
    assert evaluate_choice(states["AcknowledgeType?"], {"role": "driver"}) == (
        "AcknowledgeReply"
    )
    facility_ack = states["AcknowledgeFacilityReply"]["Parameters"]["Payload"]
    assert facility_ack["message"] == "facility_ack"
    assert facility_ack["facts"] == {
        "answer.$": "$.response.intent",
        "contact_id.$": "$.contact_id",
    }
    assert "$.facts.shipment" not in json.dumps(facility_ack)
    assert facility_ack["dedupe_key.$"] == (
        "States.Format('{}:{}:{}:facility_ack', $.incident_id, $.engagement_id, $.contact_id)"
    )
    assert states["AcknowledgeFacilityReply"]["Next"] == "Answered"
    assert states["AcknowledgeReply"]["Parameters"]["Payload"]["message"] == "driver_ack"
    assert (
        states["AcknowledgeReply"]["Parameters"]["Payload"]["facts"]["shipment.$"]
        == "$.facts.shipment"
    )
    assert states["AcknowledgeReply"]["Catch"][0]["Next"] == "Answered"
    assert states["HandleCallback"]["Next"] == "CallbackPause"


def test_every_nested_engagement_transition_points_to_a_declared_state() -> None:
    definition = json.loads((ASL_PATH.parent / "engage_party.asl.json").read_text(encoding="utf-8"))
    states = definition["States"]

    for name, state in states.items():
        for target in transition_targets(state):
            assert target in states, f"{name} -> {target}"


def _nested_state_machines(state_name: str, state: dict) -> list[tuple[str, dict]]:
    """Parallel branches and Map processors are their own state machines."""

    nested: list[tuple[str, dict]] = []
    branches = state.get("Branches")
    if isinstance(branches, list):
        for index, branch in enumerate(branches):
            if isinstance(branch, dict):
                nested.append((f"{state_name}/Branches[{index}]", branch))
    for field in ("ItemProcessor", "Iterator"):
        processor = state.get(field)
        if isinstance(processor, dict):
            nested.append((f"{state_name}/{field}", processor))
    return nested


def reachability_problems(machine: dict, label: str) -> list[str]:
    """Missing targets and states Step Functions cannot reach from StartAt.

    Each Parallel branch and each Map ``ItemProcessor`` (or legacy ``Iterator``)
    is a separate graph. A state is reachable only by ``Next``, ``Default``,
    ``Choices[].Next``, or ``Catch[].Next`` from ``StartAt`` of that graph.
    """

    problems: list[str] = []
    states = machine.get("States")
    if not isinstance(states, dict):
        return [f"{label}: missing States object"]

    for name, state in states.items():
        if not isinstance(state, dict):
            problems.append(f"{label}: {name} is not a state object")
            continue
        for target in transition_targets(state):
            if target not in states:
                problems.append(f"{label}: {name} -> {target} (state does not exist)")
        for nested_label, nested in _nested_state_machines(name, state):
            problems.extend(reachability_problems(nested, f"{label} > {nested_label}"))

    start = machine.get("StartAt")
    reachable: set[str] = set()
    if not isinstance(start, str) or start not in states:
        problems.append(f"{label}: StartAt {start!r} is not a state")
    else:
        pending = [start]
        while pending:
            name = pending.pop()
            if name in reachable:
                continue
            reachable.add(name)
            state = states[name]
            if not isinstance(state, dict):
                continue
            for target in transition_targets(state):
                if target in states and target not in reachable:
                    pending.append(target)

    for name in states:
        if name not in reachable:
            problems.append(f"{label}: {name} is not reachable")
    return problems


_PLACEHOLDER_REGION = "us-east-1"
_PLACEHOLDER_ACCOUNT = "000000000000"
_PLACEHOLDER_TOKEN = re.compile(r"__[A-Z0-9_]+__")


def _placeholder_lambda_arn(name: str) -> str:
    return function_arn(_PLACEHOLDER_REGION, _PLACEHOLDER_ACCOUNT, name)


def _definition_with_placeholder_arns(text: str, *, engagement: bool) -> str:
    if engagement:
        for placeholder, phase in ASL_ENGAGE_PLACEHOLDERS.items():
            text = text.replace(placeholder, _placeholder_lambda_arn(ENGAGE_FUNCTION_NAMES[phase]))
        text = text.replace("__CHANNEL_ROUTER_ARN__", _placeholder_lambda_arn(CHANNEL_ROUTER_NAME))
        return text
    for placeholder, phase in ASL_STEP_PLACEHOLDERS.items():
        text = text.replace(placeholder, _placeholder_lambda_arn(STEP_FUNCTION_NAMES[phase]))
    text = text.replace("__STUB_ARN__", _placeholder_lambda_arn("oerf-workflow-stub"))
    text = text.replace("__CHANNEL_ROUTER_ARN__", _placeholder_lambda_arn(CHANNEL_ROUTER_NAME))
    text = text.replace(
        "__ENGAGE_PARTY_ARN__",
        (
            f"arn:aws:states:{_PLACEHOLDER_REGION}:{_PLACEHOLDER_ACCOUNT}:"
            "stateMachine:oerf-engage-party"
        ),
    )
    return text


_AWS_SKIP_TOKENS = (
    "unable to locate credentials",
    "could not find credentials",
    "the config profile",
    "expiredtoken",
    "token has expired",
    "error when retrieving token",
    "invalid choice",
)


def _aws_env() -> dict[str, str]:
    env = os.environ.copy()
    env["AWS_EC2_METADATA_DISABLED"] = "true"
    env.setdefault("AWS_REGION", _PLACEHOLDER_REGION)
    env.setdefault("AWS_DEFAULT_REGION", _PLACEHOLDER_REGION)
    return env


def _aws_output(completed: subprocess.CompletedProcess[str]) -> str:
    return (completed.stderr or completed.stdout).strip()


def _skip_aws_cli(detail: str) -> None:
    """Skip when this machine's AWS CLI or credentials cannot run the check."""

    lowered = detail.lower()
    if any(token in lowered for token in _AWS_SKIP_TOKENS):
        pytest.skip(f"AWS CLI cannot run this check: {detail}")


def _run_aws(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["aws", *args, "--region", _PLACEHOLDER_REGION, "--output", "json"],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def _state_machine_role(env: dict[str, str]) -> str:
    """A role TestState can assume. CLI 2.15 requires one even for a Choice."""

    listed = _run_aws(["stepfunctions", "list-state-machines"], env)
    detail = _aws_output(listed)
    if listed.returncode != 0:
        _skip_aws_cli(detail)
        raise AssertionError(detail)
    machines = json.loads(listed.stdout).get("stateMachines") or []
    chosen = next(
        (item for item in machines if item.get("name") == "oerf-cold-chain"),
        None,
    )
    if chosen is None and machines:
        chosen = machines[0]
    if not isinstance(chosen, dict) or "stateMachineArn" not in chosen:
        pytest.skip("no state machine is deployed to supply a TestState role")
    described = _run_aws(
        [
            "stepfunctions",
            "describe-state-machine",
            "--state-machine-arn",
            chosen["stateMachineArn"],
        ],
        env,
    )
    detail = _aws_output(described)
    if described.returncode != 0:
        _skip_aws_cli(detail)
        raise AssertionError(detail)
    role = json.loads(described.stdout).get("roleArn")
    if not isinstance(role, str) or not role.strip():
        pytest.skip("the state machine has no execution role for TestState")
    return role


def _validate_with_step_functions(definition: str, label: str) -> dict:
    if shutil.which("aws") is None:
        pytest.skip("AWS CLI is not on PATH; install aws to validate the state machines")
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as handle:
        handle.write(definition)
        definition_path = handle.name
    completed = _run_aws(
        [
            "stepfunctions",
            "validate-state-machine-definition",
            "--definition",
            f"file://{definition_path}",
            "--type",
            "STANDARD",
        ],
        _aws_env(),
    )
    Path(definition_path).unlink(missing_ok=True)
    if completed.returncode != 0:
        detail = _aws_output(completed)
        _skip_aws_cli(detail)
        raise AssertionError(f"{label}: AWS CLI failed:\n{detail}")
    body = json.loads(completed.stdout)
    # CLI 2.36 reports ``result`` OK/FAIL. The API field is ``validationStatus``.
    status = body.get("validationStatus", body.get("result"))
    diagnostics = body.get("diagnostics") or []
    errors = [item for item in diagnostics if item.get("severity") == "ERROR"]
    assert status in {"VALID", "OK"} and not errors, f"{label} was {status}:\n" + json.dumps(
        body, indent=2
    )
    return body


@pytest.mark.aws
def test_step_functions_accepts_both_definitions() -> None:
    """Live syntax check. CI excludes this marker; it needs a configured AWS CLI."""

    files = (
        (ASL_PATH, False),
        (ASL_PATH.parent / "engage_party.asl.json", True),
    )
    for path, engagement in files:
        text = _definition_with_placeholder_arns(
            path.read_text(encoding="utf-8"), engagement=engagement
        )
        leftover = _PLACEHOLDER_TOKEN.findall(text)
        assert not leftover, f"{path.name} still has placeholders: {leftover}"
        _validate_with_step_functions(text, path.name)


def _invoke_test_state(state: dict, payload: str) -> dict:
    """Run one Choice through the Step Functions TestState API."""

    if shutil.which("aws") is None:
        pytest.skip("AWS CLI is not on PATH; install aws to test the choice state")
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as handle:
        json.dump(state, handle)
        definition_path = handle.name
    env = _aws_env()
    args = [
        "stepfunctions",
        "test-state",
        "--definition",
        f"file://{definition_path}",
        "--input",
        payload,
    ]
    completed = _run_aws(args, env)
    detail = _aws_output(completed)
    if completed.returncode != 0 and "--role-arn" in detail and "required" in detail:
        completed = _run_aws([*args, "--role-arn", _state_machine_role(env)], env)
        detail = _aws_output(completed)
    Path(definition_path).unlink(missing_ok=True)
    if completed.returncode != 0:
        _skip_aws_cli(detail)
        raise AssertionError(detail)
    return json.loads(completed.stdout)


@pytest.mark.aws
def test_cancel_after_open_without_the_field_takes_the_default() -> None:
    """TestState follows Default when cancel_requested is absent. It must not error."""

    body = _invoke_test_state(load_definition()["States"]["CancelAfterOPEN?"], "{}")
    assert body.get("status") == "SUCCEEDED", body
    assert body.get("nextState") == "CancelRequested?"
    assert body.get("error") in (None, "")


@pytest.mark.aws
def test_interpret_result_without_a_response_takes_clarify() -> None:
    """A reply with no response object takes Clarify. It must not error."""

    definition = json.loads((ASL_PATH.parent / "engage_party.asl.json").read_text(encoding="utf-8"))
    body = _invoke_test_state(
        definition["States"]["InterpretResult"],
        json.dumps({"reply": {"text": "Running"}}),
    )
    assert body.get("status") == "SUCCEEDED", body
    assert body.get("nextState") == "Clarify"
    assert body.get("error") in (None, "")


def test_human_approval_uses_bounded_task_token_and_timeout_route() -> None:
    states = load_definition()["States"]
    approval = states["Approval"]

    assert approval["Resource"] == "arn:aws:states:::lambda:invoke.waitForTaskToken"
    assert approval["Parameters"]["Payload"]["task_token.$"] == "$$.Task.Token"
    assert approval["TimeoutSeconds"] == 1800
    assert any(catch["Next"] == "NoResponse" for catch in approval["Catch"])
    assert states["NoResponse"]["Next"] == "RecordFailure"


def test_cancel_and_failure_routes_cover_canonical_terminal_transitions() -> None:
    states = load_definition()["States"]

    assert states["CancelRequested?"]["Default"] == "GatherContext"
    assert states["CancelAfterOPEN?"]["Default"] == "CancelRequested?"
    assert states["CancelAfterOPEN?"]["Choices"][0]["Next"] == "Cancel"
    assert states["Cancel"]["End"] is True
    assert states["Cancel"]["Parameters"]["Payload"]["step_name"] == "Cancel"
    failure_route = states["FailureRoute"]
    escalation_sources = {
        _string_equals(choice)
        for choice in failure_route["Choices"]
        if choice["Next"] == "Escalate"
    }
    assert escalation_sources == {
        "ASSESSING",
        "AWAITING_APPROVAL",
        "SECURING_FACILITY",
        "IN_TRANSIT",
        "VERIFYING",
    }
    assert all(
        "CANCELLED" in targets
        for state, targets in TRANSITIONS.items()
        if state not in {"CLOSED", "CANCELLED"}
    )
    assert failure_route["Default"] == "Escalate"


def test_failure_route_default_escalates_diagnosing_engagement_failures() -> None:
    states = load_definition()["States"]
    assert (
        evaluate_choice(states["FailureRoute"], {"incident_state": "DIAGNOSING"})
        == "Escalate"
    )


def test_cancellation_is_checked_after_work_steps_and_infeasible_assessment_escalates() -> None:
    states = load_definition()["States"]
    work_steps = (
        "OPEN",
        "GatherContext",
        "Diagnose",
        "Assess",
        "EngageDriverDiagnosis",
        "Approval",
        "SecureFacility",
        "Act",
        "NotifyContinue",
        "NotifyDivert",
        "VerifyLoop",
        "HandleReopen",
        "RecordContainment",
        "BeginDisposition",
        "GenerateReport",
    )

    for step in work_steps:
        gate = states[step]["Next"]
        assert gate.startswith("CancelAfter"), step
        assert states[gate]["Choices"] == [
            _when_present("$.cancel_requested", "BooleanEquals", True, "Cancel")
        ]
    assert states["CancelAfterDiagnose?"]["Default"] == "EngageDriverDiagnosis"
    assert states["CancelAfterEngageDriverDiagnosis?"]["Default"] == "Assess"
    assert states["CancelAfterAssess?"]["Default"] == "NeedApproval?"
    assert states["NeedApproval?"]["Choices"][0] == _when_present(
        "$.decision.has_feasible_options", "BooleanEquals", False, "Escalate"
    )


def test_human_approval_and_cancellation_decisions_are_explicit() -> None:
    states = load_definition()["States"]

    assert any(
        _string_equals(choice) == "cancelled" and choice["Next"] == "Cancel"
        for choice in states["ApprovalDecision"]["Choices"]
    )
    qa_branch = states["StartQAAndMonitor"]["Branches"][0]["States"]
    assert qa_branch["QA"]["Catch"][-1]["Next"] == "QAReviewFailed"
    assert qa_branch["CancelAfterQA?"]["Default"] == "QADecision"
    assert qa_branch["QADecision"]["Default"] == "QAReviewFailed"


def test_primary_flow_prefix_is_intact() -> None:
    definition = load_definition()
    states = definition["States"]

    visited = []
    current = definition["StartAt"]
    while True:
        visited.append(current)
        state = states[current]
        if state["Type"] == "Choice":
            current = state["Default"]
        elif "Next" in state:
            current = state["Next"]
        else:
            break

    assert visited[:6] == [
        "OPEN",
        "CancelAfterOPEN?",
        "CancelRequested?",
        "GatherContext",
        "CancelAfterGatherContext?",
        "Diagnose",
    ]
    assert states["NeedApproval?"]["Type"] == "Choice"


def test_contained_branch_reaches_success() -> None:
    states = load_definition()["States"]

    chain = []
    current = "ContainmentDecision"
    while True:
        chain.append(current)
        state = states[current]
        if current.startswith("CancelAfter"):
            current = state["Default"]
        elif state["Type"] == "Choice":
            if current == "QAParallelDecision":
                current = state["Choices"][1]["Next"]
            else:
                current = state["Choices"][0]["Next"]
        elif "Next" in state:
            current = state["Next"]
        else:
            break

    assert states["ContainmentDecision"]["Choices"][0] == _when_present(
        "$.containment.status", "StringEquals", "contained", "RecordContainment"
    )
    assert states["RecordContainment"]["Next"] == "CancelAfterRecordContainment?"
    assert states["CancelAfterRecordContainment?"]["Default"] == "BeginDisposition"
    assert states["BeginDisposition"]["Next"] == "CancelAfterBeginDisposition?"
    assert states["CancelAfterGenerateReport?"]["Default"] == "StartQAAndMonitor"
    qa_states = states["StartQAAndMonitor"]["Branches"][0]["States"]
    assert qa_states["QAReviewWait"]["Next"] == "QA"
    assert qa_states["QA"]["Next"] == "CancelAfterQA?"
    assert qa_states["QAReviewWait"]["Catch"][-1]["Next"] == "QAReviewFailed"
    assert states["StartQAAndMonitor"]["Catch"][0]["Next"] == "HandleReopen"
    assert states["StartQAAndMonitor"]["Catch"][1]["Next"] == "Escalate"
    assert states["CancelAfterBeginDisposition?"]["Default"] == "GenerateReport"
    assert chain == [
        "ContainmentDecision",
        "RecordContainment",
        "CancelAfterRecordContainment?",
        "BeginDisposition",
        "CancelAfterBeginDisposition?",
        "GenerateReport",
        "CancelAfterGenerateReport?",
        "StartQAAndMonitor",
        "QAParallelDecision",
        "UseApprovedQAResult",
        "Close",
        "WorkflowComplete",
    ]
    assert states["WorkflowComplete"]["Type"] == "Succeed"


def test_failure_path_records_then_escalates_and_terminates() -> None:
    states = load_definition()["States"]

    assert states["RecordFailure"]["Next"] == "FailureRoute"
    assert states["Escalate"]["Next"] == "NotifyEscalation?"
    assert states["NotifyEscalation?"]["Default"] == "WorkflowComplete"
    assert states["NotifySupervisor"]["Parameters"]["Payload"]["step_name"] == (
        "EngagementSendOneWay"
    )
    assert states["FailureRoute"]["Default"] == "Escalate"
    assert states["HandleReopen"]["Next"] == "CancelAfterHandleReopen?"
    assert states["StartQAAndMonitor"]["Next"] == "QAParallelDecision"
    assert states["QAParallelDecision"]["Choices"][1]["Next"] == "UseApprovedQAResult"
    assert states["QAParallelDecision"]["Choices"][2]["Next"] == "UseQAResult"
    assert states["UseQAResult"]["Next"] == "HandleReopen"
    assert states["NotifyReopenDriver"]["Next"] == "NotifyReopenQA"
    assert states["NotifyReopenQA"]["Next"] == "VerifyLoop"


def test_qa_result_paths_preserve_nested_workflow_without_root_report() -> None:
    states = load_definition()["States"]
    expected_workflow_path = "$.qa_parallel.qa.workflow"

    for state_name in ("UseApprovedQAResult", "UseQAResult"):
        parameters = states[state_name]["Parameters"]
        assert parameters["workflow.$"] == expected_workflow_path
        assert "report.$" not in parameters


def test_terminal_states_have_no_next_transition() -> None:
    for name, state in load_definition()["States"].items():
        if state["Type"] in {"Succeed", "Fail"} or state.get("End"):
            assert "Next" not in state, name


def test_definition_guards_against_orphaned_executions() -> None:
    # The CDK L2 `timeout` prop is not rendered for a from_string definition,
    # so the execution timeout lives in the ASL top level instead.
    definition = load_definition()
    assert definition["TimeoutSeconds"] == 8 * 24 * 60 * 60
    qa_timeout = definition["States"]["StartQAAndMonitor"]["Branches"][0]["States"][
        "QAReviewWait"
    ]["TimeoutSeconds"]
    assert qa_timeout == 7 * 24 * 60 * 60

    # Walk Next, Default, Choices[].Next, and Catch[].Next from StartAt.
    # Nested Parallel branches and Map ItemProcessor/Iterator are separate
    # graphs. A transition to a missing state is reported, not skipped.
    # engage_party.asl.json is the same kind of definition.
    problems = reachability_problems(definition, ASL_PATH.name)
    engagement = json.loads((ASL_PATH.parent / "engage_party.asl.json").read_text(encoding="utf-8"))
    problems.extend(reachability_problems(engagement, "engage_party.asl.json"))
    assert not problems, "ASL reachability:\n" + "\n".join(problems)


# ---------------------------------------------------------------------------
# Offline simulation: walk the ASL graph using the real stub handler so a
# mismatch between the definition's Choice variables and the stub's output
# shape fails here instead of at runtime.
# ---------------------------------------------------------------------------

INITIAL_EVENT = {
    "tenant_id": "T1",
    "incident_id": "INC-001",
    "shipment_id": "PH-2841",
    "domain": "cold_chain_excursion",
    "trigger": {"device_id": "REEFER-001", "temperature_c": 8.1},
    "cancel_requested": False,
}


class StatesRuntime(Exception):
    """A Choice comparison read a path the input does not contain.

    Step Functions raises this. ``IsPresent`` is the comparison that does not.
    """


def _json_path_parts(path: str) -> list[str]:
    """Split the small JSONPath subset used by the ASL (including array indexes)."""

    return [part for part in re.sub(r"\[(\d+)\]", r".\1", path.lstrip("$.")).split(".") if part]


def _path_present(data: dict, path: str) -> bool:
    node: object = data
    for part in _json_path_parts(path):
        if isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
            continue
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
    return True


def _assign(data: dict, path: str, value: object) -> None:
    """Store a task result at a ``ResultPath`` without replacing the state."""

    parts = [part for part in path.lstrip("$").split(".") if part]
    node = data
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[parts[-1]] = value


def _apply_pass(state: dict, data: dict) -> dict:
    """Apply a non-terminal Pass. ``InputPath`` selects, ``ResultPath`` merges."""

    selected: object = data
    if "InputPath" in state:
        selected = _path_value(data, state["InputPath"])
    path = state.get("ResultPath", "$")
    if path == "$":
        if not isinstance(selected, dict):
            raise AssertionError("Pass InputPath must yield an object when ResultPath is $")
        return selected
    updated = dict(data)
    _assign(updated, path, selected)
    return updated


def _path_value(data: dict, path: str) -> object:
    node: object = data
    for part in _json_path_parts(path):
        if isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
            continue
        if not isinstance(node, dict) or part not in node:
            raise StatesRuntime(
                f"Invalid path '{path}': The choice state's condition path "
                "references an invalid value."
            )
        node = node[part]
    return node


def _apply_result_selector(result: list, selector: dict) -> dict:
    """Apply the ASL ResultSelector's static and JSONPath entries."""

    selected = {}
    for key, value in selector.items():
        if key.endswith(".$"):
            selected[key[:-2]] = _path_value(result, value)
        else:
            selected[key] = value
    return selected


def _comparison_holds(rule: dict, data: dict) -> bool:
    """Evaluate one Choice rule. ``And`` stops at the first false condition."""

    if "And" in rule:
        return all(_comparison_holds(item, data) for item in rule["And"])
    if "Or" in rule:
        return any(_comparison_holds(item, data) for item in rule["Or"])
    if "Not" in rule:
        return not _comparison_holds(rule["Not"], data)
    variable = rule["Variable"]
    if "IsPresent" in rule:
        return _path_present(data, variable) is rule["IsPresent"]
    if not _path_present(data, variable):
        raise StatesRuntime(
            f"Invalid path '{variable}': The choice state's condition path "
            "references an invalid value."
        )
    actual = _path_value(data, variable)
    if "BooleanEquals" in rule:
        return actual == rule["BooleanEquals"]
    if "StringEquals" in rule:
        return actual == rule["StringEquals"]
    if "IsNull" in rule:
        return actual is None if rule["IsNull"] else actual is not None
    raise AssertionError(f"unsupported choice comparison: {sorted(rule)}")


def evaluate_choice(state: dict, data: dict) -> str:
    for choice in state["Choices"]:
        if _comparison_holds(choice, data):
            return choice["Next"]
    return state["Default"]


def _string_equals(choice: dict) -> str | None:
    if "StringEquals" in choice:
        return choice["StringEquals"]
    for item in choice.get("And", []):
        if "StringEquals" in item:
            return item["StringEquals"]
    return None


def _when_present(variable: str, comparison: str, expected: object, nxt: str) -> dict:
    return {
        "And": [
            {"Variable": variable, "IsPresent": True},
            {"Variable": variable, comparison: expected},
        ],
        "Next": nxt,
    }


def simulate(event: dict, handler_fn=handler, max_steps: int = 48) -> tuple:
    definition = load_definition()
    states = definition["States"]
    current = definition["StartAt"]
    data = event

    for _ in range(max_steps):
        state = states[current]
        if state["Type"] == "Succeed":
            return "WorkflowComplete", data
        if state["Type"] == "Parallel":
            # Deterministic offline contract for the two ADR-031 branches: the
            # QA callback resolves and the monitor observes its completion.
            qa_result = dict(data)
            self_qa = state["Branches"][0]["States"]
            if self_qa["QAReviewWait"]["Type"] != "Task":
                raise AssertionError("QA branch must begin with the callback wait")
            qa_result = handler_fn({"step_name": "QA", "workflow": qa_result}, None)

            monitor_result = dict(data)
            monitor_result["workflow"] = dict(monitor_result.get("workflow", {}))
            monitor_result["workflow"]["qa_monitor_mode"] = True
            monitor_result = handler_fn(
                {"step_name": "Verify", "workflow": monitor_result}, None
            )
            if monitor_result.get("containment", {}).get("status") == "reopened":
                current = state["Catch"][0]["Next"]
                continue
            monitor_result.setdefault("workflow", {})["qa_monitor_done"] = True
            data["qa_parallel"] = _apply_result_selector(
                [qa_result, monitor_result], state["ResultSelector"]
            )
            current = state["Next"]
        elif state["Type"] == "Pass":
            if "InputPath" in state:
                selected = _path_value(data, state["InputPath"])
                data = dict(selected) if isinstance(selected, dict) else selected
            elif "ResultPath" in state:
                _assign(data, state["ResultPath"], state.get("Result"))
            current = state["Next"]
        elif state["Type"] == "Task":
            if state["Resource"] == "arn:aws:states:::states:startExecution.sync:2":
                if current == "EngageFacilityAccept":
                    queue = data.get("_facility_replies")
                    if isinstance(queue, list) and queue:
                        child = queue.pop(0)
                    else:
                        child = {"status": "answered", "intent": "accept"}
                    _assign(data, state["ResultPath"], child)
                    current = state["Next"]
                    continue
                data["diagnosis"] = {"engagement_id": "ENG-1", "policy_id": "critical_field"}
                data["engagement_result"] = {"status": "answered", "intent": "unit_status"}
                current = state["Next"]
                continue
            if state["Resource"].endswith(".waitForTaskToken"):
                # Offline contract: the real inbound callback resumes the task;
                # the deterministic stub supplies the same valid reply.
                data["task_token"] = "offline-task-token"
            payload_step = state["Parameters"]["Payload"]["step_name"]
            payload = {
                "step_name": payload_step,
                "workflow": data,
            }
            if payload_step == "EngagementSendOneWay":
                try:
                    handler_fn(payload, None)
                except Exception as error:
                    error_name = (
                        "States.Timeout" if isinstance(error, TimeoutError) else "States.ALL"
                    )
                    catcher = next(
                        (
                            item
                            for item in state.get("Catch", [])
                            if "States.ALL" in item["ErrorEquals"]
                            or error_name in item["ErrorEquals"]
                        ),
                        None,
                    )
                    if catcher is None:
                        raise
                    current = catcher["Next"]
                    continue
                if state.get("End"):
                    return current, data
                current = state["Next"]
                continue
            previous_incident_state = data.get("incident_state")
            try:
                result = handler_fn(payload, None)
            except Exception as error:
                error_name = "States.Timeout" if isinstance(error, TimeoutError) else "States.ALL"
                catcher = next(
                    (
                        item
                        for item in state.get("Catch", [])
                        if "States.ALL" in item["ErrorEquals"] or error_name in item["ErrorEquals"]
                    ),
                    None,
                )
                if catcher is None:
                    raise
                if "ResultPath" not in catcher:
                    data = {"Error": error_name}
                elif catcher["ResultPath"] is not None:
                    data = dict(data)
                    _assign(data, catcher["ResultPath"], {"Error": error_name})
                current = catcher["Next"]
                continue
            if "ResultPath" not in state:
                data = result
            elif state["ResultPath"] is not None:
                _assign(data, state["ResultPath"], result)
            next_incident_state = data.get("incident_state")
            if (
                previous_incident_state is not None
                and next_incident_state != previous_incident_state
            ):
                assert next_incident_state in TRANSITIONS[previous_incident_state], (
                    f"illegal simulated incident transition: "
                    f"{previous_incident_state} -> {next_incident_state}"
                )
            if state.get("End"):
                return current, data
            current = state["Next"]
        elif state["Type"] == "Choice":
            current = evaluate_choice(state, data)
        elif state["Type"] == "Wait":
            current = state["Next"]
        elif state["Type"] == "Fail":
            return current, data
        else:  # pragma: no cover - guards against new unsupported state types
            raise AssertionError(f"unsupported state type {state['Type']}")

    raise AssertionError("simulation did not terminate")


def test_missing_cancel_flag_still_reaches_closed() -> None:
    event = dict(INITIAL_EVENT)
    del event["cancel_requested"]

    outcome, final = simulate(event)

    assert outcome == "WorkflowComplete"
    assert final["incident_state"] == "CLOSED"


def test_notice_task_failure_preserves_the_envelope_and_workflow_closes() -> None:
    """Best-effort notice failures must not poison the strict next-step envelope."""

    def fail_notice(event: dict, context: object) -> dict:
        if event["step_name"] == "EngagementSendOneWay":
            raise RuntimeError("simulated router failure")
        return handler(event, context)

    outcome, final = simulate(dict(INITIAL_EVENT), handler_fn=fail_notice)

    assert outcome == "WorkflowComplete"
    assert final["incident_state"] == "CLOSED"
    assert "driver_notice" not in final
    assert "driver_notice_error" not in final


def test_unguarded_choice_on_a_missing_path_raises() -> None:
    state = {
        "Type": "Choice",
        "Choices": [{"Variable": "$.cancel_requested", "BooleanEquals": True, "Next": "Cancel"}],
        "Default": "GatherContext",
    }

    with pytest.raises(StatesRuntime, match=r"Invalid path '\$\.cancel_requested'"):
        evaluate_choice(state, {})


def test_present_guard_on_a_missing_path_takes_the_default() -> None:
    state = load_definition()["States"]["CancelAfterOPEN?"]

    assert evaluate_choice(state, {}) == "CancelRequested?"


def test_engagement_missing_paths_take_the_safe_branch() -> None:
    definition = json.loads((ASL_PATH.parent / "engage_party.asl.json").read_text(encoding="utf-8"))
    states = definition["States"]

    # No exhausted flag, and a rung is still planned: keep waiting, do not exhaust.
    assert evaluate_choice(states["CheckStop"], {"cadence": {"next_rung": 1}}) == "WaitUntilDue"
    assert evaluate_choice(
        states["CheckStop"], {"cadence": {"exhausted": True}}
    ) == "RecallBeforeExhaust"
    assert evaluate_choice(
        states["ExhaustAnswered?"], {"recall": {"status": "pending", "reply": None}}
    ) == "HasFinalQuestion"
    assert evaluate_choice(
        states["ExhaustAnswered?"],
        {"recall": {"status": "already_answered", "reply": {"text": "Running"}}},
    ) == "UseStoredReply"
    # No awaits_reply flag: look for a stored reply before opening another wait.
    assert evaluate_choice(states["AwaitReply?"], {"cadence": {}}) == "RecallAnswer"
    assert evaluate_choice(
        states["AlreadyAnswered?"], {"recall": {"status": "already_answered"}}
    ) == "UseStoredReply"
    assert evaluate_choice(
        states["AlreadyAnswered?"], {"recall": {"status": "pending"}}
    ) == "SendViaRouter"
    assert evaluate_choice(
        states["AlreadyAnswered?"],
        {"recall": {"status": "pending"}, "cadence": {"awaits_reply": False}},
    ) == "SendOneWay"
    assert evaluate_choice(
        states["AlreadyAnswered?"],
        {
            "recall": {"status": "already_answered", "reply": {"text": "Running"}},
            "cadence": {"awaits_reply": False},
        },
    ) == "UseStoredReply"
    # A reply that never produced response: clarify, do not treat it as valid.
    assert evaluate_choice(states["InterpretResult"], {"reply": {"text": "Running"}}) == "Clarify"


def test_ph2841_engagement_happy_path_reaches_answered() -> None:
    """The strict walker follows a Running reply to Answered. A missing path raises."""

    from oerf.platform.cadence.engage import handler as cadence_handler
    from oerf.platform.cadence.interpret import handler as interpret_handler

    definition = json.loads((ASL_PATH.parent / "engage_party.asl.json").read_text(encoding="utf-8"))
    states = definition["States"]
    current = definition["StartAt"]
    data: dict = {
        "tenant_id": "t1",
        "incident_id": "INC-000001",
        "shipment_id": "PH-2841",
        "engagement_id": "ENG-INC-000001-driver-diagnose",
        "role": "driver",
        "ask": "diagnose",
        "policy_id": "critical_field",
        "facts": {"shipment_id": "PH-2841"},
    }
    visited: list[str] = []
    for _ in range(20):
        visited.append(current)
        state = states[current]
        if state["Type"] == "Pass":
            if state.get("End") or "Next" not in state:
                break
            data = _apply_pass(state, data)
            current = state["Next"]
            continue
        if state["Type"] == "Choice":
            current = evaluate_choice(state, data)
            continue
        if state["Type"] == "Wait":
            current = state["Next"]
            continue
        if state["Type"] != "Task":
            raise AssertionError(state["Type"])
        if state["Resource"].endswith(".waitForTaskToken"):
            data = dict(data)
            data["reply"] = {"text": "Running"}
            current = state["Next"]
            continue
        step_name = state["Parameters"]["Payload"]["step_name"]
        payload = {"step_name": step_name, "workflow": data}
        if step_name in {"EngagementComputeNextRung", "EngagementAdvanceRung"}:
            data = cadence_handler(payload, None)
        elif step_name == "EngagementInterpret":
            data = interpret_handler(payload, None)
        elif step_name == "EngagementSendOneWay":
            _assign(data, state.get("ResultPath") or "$.one_way", {"status": "simulated"})
            current = state["Next"]
            continue
        elif step_name == "EngagementSendViaRouter":
            _assign(
                data,
                state.get("ResultPath") or "$.recall",
                {"status": "pending", "reply": None},
            )
            current = state["Next"]
            continue
        else:
            raise AssertionError(step_name)
        current = state["Next"]
    else:
        raise AssertionError("engagement simulation did not terminate")

    assert visited == [
        "ComputeNextRung",
        "CheckStop",
        "WaitUntilDue",
        "AwaitReply?",
        "RecallAnswer",
        "AlreadyAnswered?",
        "SendViaRouter",
        "Interpret",
        "InterpretResult",
        "AcknowledgeType?",
        "AcknowledgeReply",
        "Answered",
    ]
    assert data["response"]["intent"] == "unit_running"
    assert data["response"]["valid"] is True
    assert data["shipment_id"] == "PH-2841"


def _walk_engagement(
    definition: dict,
    data: dict,
    reply_text: str,
    limit: int = 30,
    stop_at=frozenset(),
    interpret_fn=None,
):
    """Walk the engagement graph with deterministic replies and the real handlers.

    Returns ``(visited, data)``. The walk stops when it reaches a ``Pass`` end
    state, or right after it runs a state named in ``stop_at`` - the loop-back
    edges (``ResetLadder``, ``HandleCallback``) otherwise never terminate.
    """

    from oerf.platform.cadence.engage import handler as cadence_handler
    from oerf.platform.cadence.engagement_lifecycle import handler as lifecycle_handler
    from oerf.platform.cadence.interpret import handler as interpret_handler

    states = definition["States"]
    current = definition["StartAt"]
    visited: list[str] = []
    for _ in range(limit):
        visited.append(current)
        state = states[current]
        if state["Type"] == "Choice":
            current = evaluate_choice(state, data)
        elif state["Type"] == "Wait":
            current = state["Next"]
        elif state["Type"] == "Pass":
            if state.get("End") or "Next" not in state:
                return visited, data
            data = _apply_pass(state, data)
            current = state["Next"]
        elif state["Type"] == "Task":
            if state["Resource"].endswith(".waitForTaskToken"):
                data = dict(data)
                data["reply"] = {"text": reply_text}
                current = state["Next"]
            else:
                step_name = state["Parameters"]["Payload"]["step_name"]
                payload = {"step_name": step_name, "workflow": data}
                if step_name in {"EngagementComputeNextRung", "EngagementAdvanceRung"}:
                    data = cadence_handler(payload, None)
                elif step_name == "EngagementInterpret":
                    data = (interpret_fn or interpret_handler)(payload, None)
                elif step_name in {
                    "EngagementHandleCallback",
                    "EngagementResetLadder",
                    "EngagementFinalQuestion",
                    "EngagementApplyExhaustAction",
                }:
                    data = lifecycle_handler(payload, None)
                elif step_name == "EngagementSendOneWay":
                    _assign(data, state.get("ResultPath") or "$.one_way", {"status": "simulated"})
                elif step_name == "EngagementSendViaRouter":
                    _assign(
                        data,
                        state.get("ResultPath") or "$.recall",
                        {"status": "pending", "reply": None},
                    )
                else:
                    raise AssertionError(step_name)
                current = state["Next"]
        else:
            raise AssertionError(state["Type"])
        if visited[-1] in stop_at:
            return visited, data
    raise AssertionError("engagement simulation did not terminate")


def test_engagement_call_me_pauses_for_the_configured_callback_role() -> None:
    """C9 (ADR-024/030): CALL ME pauses for the mapped role without extending exhaustion."""

    definition = json.loads((ASL_PATH.parent / "engage_party.asl.json").read_text(encoding="utf-8"))
    states = definition["States"]
    data = {
        "tenant_id": "t1",
        "incident_id": "INC-000001",
        "shipment_id": "PH-2841",
        "engagement_id": "ENG-INC-000001-driver-diagnose",
        "role": "driver",
        "ask": "diagnose",
        "policy_id": "critical_field",
        "facts": {"shipment_id": "PH-2841"},
    }

    visited, final = _walk_engagement(
        definition, dict(data), "call me", stop_at=frozenset({"HandleCallback"})
    )

    assert "HandleCallback" in visited
    assert states["HandleCallback"]["Next"] == "CallbackPause"
    # The callback role is the tenant's mapping, and it becomes the engaged role.
    assert final["role"] == "fleet_supervisor"
    assert final["callback_requested_by"] == "driver"
    assert final["deadline"] == final["callback"]["deadline"]


def test_engagement_free_text_takes_clarify_and_resets_the_ladder() -> None:
    """C9: an unrecognised reply clarifies; the ladder resets and re-plans."""

    definition = json.loads((ASL_PATH.parent / "engage_party.asl.json").read_text(encoding="utf-8"))
    states = definition["States"]
    data = {
        "tenant_id": "t1",
        "incident_id": "INC-000001",
        "shipment_id": "PH-2841",
        "engagement_id": "ENG-INC-000001-driver-diagnose",
        "role": "driver",
        "ask": "diagnose",
        "policy_id": "critical_field",
        "facts": {"shipment_id": "PH-2841"},
    }

    visited, final = _walk_engagement(
        definition, dict(data), "just some words", stop_at=frozenset({"ResetLadder"})
    )

    assert "ResetLadder" in visited
    # The reply text is cleared. The clarify signal stays so the next send can reopen.
    assert states["ResetLadder"]["Next"] == "ComputeNextRung"
    assert "reply" not in final
    assert final["response"]["intent"] == "clarify"
    assert final["response"]["valid"] is False
    assert "just some words" not in str(final)


def test_cancelled_input_terminates_without_running_business_steps() -> None:
    event = dict(INITIAL_EVENT, cancel_requested=True)

    outcome, final = simulate(event)

    assert outcome == "Cancel"
    assert final["incident_state"] == "CANCELLED"
    assert final["cancelled"] is True
    assert final["last_completed_step"] == "Cancel"


def test_failed_close_terminates_at_terminal_failure_instead_of_cancelling_closed_incident() -> (
    None
):
    def failed_close_handler(event: dict, _context: object) -> dict:
        result = handler(event, None)
        if event["step_name"] == "Close":
            raise RuntimeError("close persistence failed")
        return result

    outcome, final = simulate(dict(INITIAL_EVENT), failed_close_handler)

    assert outcome == "TerminalFailure"
    assert final["incident_state"] == "AWAITING_DISPOSITION"


def test_approval_timeout_is_recorded_then_escalated_from_legal_state() -> None:
    visited: list[str] = []

    def timeout_handler(event: dict, _context: object) -> dict:
        step_name = event["step_name"]
        visited.append(step_name)
        result = handler(event, None)
        if step_name == "Assess":
            result["decision"]["needs_approval"] = True
            result["incident_state"] = "AWAITING_APPROVAL"
        elif step_name == "Approval":
            raise TimeoutError("simulated task-token timeout")
        return result

    # The offline graph simulator models Timeout through the declared catch.
    outcome, final = simulate(dict(INITIAL_EVENT), timeout_handler)

    assert "NoResponse" in visited
    assert "RecordFailure" in visited
    assert outcome == "WorkflowComplete"
    assert final["incident_state"] == "ESCALATED"


def test_failed_or_stale_approval_callback_is_caught_and_escalated() -> None:
    visited: list[str] = []

    def failed_callback_handler(event: dict, _context: object) -> dict:
        step_name = event["step_name"]
        visited.append(step_name)
        result = handler(event, None)
        if step_name == "Assess":
            result["decision"]["needs_approval"] = True
            result["incident_state"] = "AWAITING_APPROVAL"
        elif step_name == "Approval":
            raise RuntimeError("callback token is no longer valid")
        return result

    outcome, final = simulate(dict(INITIAL_EVENT), failed_callback_handler)

    assert "RecordFailure" in visited
    assert outcome == "WorkflowComplete"
    assert final["incident_state"] == "ESCALATED"


def test_stub_contract_drives_the_happy_path_to_closed() -> None:
    outcome, final = simulate(dict(INITIAL_EVENT))

    assert outcome == "WorkflowComplete"
    assert final["incident_state"] == "CLOSED"
    assert final["current_stage"] == "CLOSED"
    # Identity fields must survive every stub round trip.
    assert final["tenant_id"] == "T1"
    assert final["incident_id"] == "INC-001"
    assert final["shipment_id"] == "PH-2841"
    assert final["last_completed_step"] == "Close"


def test_rejected_approval_escalates_and_keeps_identity() -> None:
    visited: list[str] = []

    def rejecting_handler(event: dict, _context: object) -> dict:
        visited.append(event["step_name"])
        result = handler(event, None)
        if event["step_name"] == "Assess":
            result["decision"]["needs_approval"] = True
        if event["step_name"] == "Approval":
            result["approval"]["status"] = "rejected"
        return result

    outcome, final = simulate(dict(INITIAL_EVENT), rejecting_handler)

    assert "Approval" in visited
    assert outcome == "WorkflowComplete"
    assert final["escalated"] is True
    assert final["tenant_id"] == "T1"
    assert final["incident_id"] == "INC-001"


def test_facility_decline_loops_once_to_the_next_facility() -> None:
    """C6: a decline with a ranked fallback goes through a distinct task identity."""
    states = load_definition()["States"]
    assert states["CancelAfterSecureFacility?"]["Default"] == "FacilityContact?"
    assert states["FacilityContact?"]["Choices"] == [
        {
            "Variable": "$.workflow.facility_request",
            "IsPresent": True,
            "Next": "EngageFacilityAccept",
        }
    ]
    assert states["FacilityContact?"]["Default"] == "FacilityAccepted?"
    assert evaluate_choice(states["FacilityContact?"], {}) == "FacilityAccepted?"
    assert evaluate_choice(
        states["FacilityContact?"], {"workflow": {"facility_request": {}}}
    ) == "EngageFacilityAccept"
    engage_facility = states["EngageFacilityAccept"]
    assert engage_facility["Parameters"]["Input"] == {
        "tenant_id.$": "$.tenant_id",
        "incident_id.$": "$.incident_id",
        "domain.$": "$.workflow.domain",
        "engagement_id.$": "$.workflow.facility_request.engagement_id",
        "role.$": "$.workflow.facility_request.role",
        "ask.$": "$.workflow.facility_request.ask",
        "policy_id.$": "$.workflow.facility_request.policy_id",
        "contact_id.$": "$.workflow.facility_request.contact_id",
        "published_versions.$": "$.workflow.published_versions",
        "facts.$": "$.workflow.facility_request.facts",
    }
    assert engage_facility["ResultPath"] == "$.workflow.facility_engagement"
    assert states["EngageFacilityAccept"]["Next"] == "CancelAfterEngageFacility?"
    assert states["CancelAfterEngageFacility?"]["Default"] == "FacilityDecision"
    assert states["FacilityDecision"]["Next"] == "FacilityAccepted?"
    assert states["FacilityAccepted?"]["Choices"][1] == {
        "And": [
            {"Variable": "$.facility.accepted", "IsPresent": True},
            {"Variable": "$.facility.accepted", "BooleanEquals": False},
            {"Variable": "$.facility.next_option_id", "IsNull": False},
        ],
        "Next": "SecureFacilityFallback",
    }
    assert states["SecureFacilityFallback"]["Parameters"]["Payload"]["step_name"] == (
        "SecureFacilityFallback"
    )
    assert states["SecureFacilityFallback"]["Next"] == "CancelAfterSecureFacilityFallback?"
    assert states["CancelAfterSecureFacilityFallback?"]["Default"] == "FacilityContact?"
    assert "FacilityFallbackAccepted?" not in states
    assert evaluate_choice(
        states["FacilityContact?"],
        {"workflow": {"facility_request": {"engagement_id": "ENG-1-facility-FAC-B-accept"}}},
    ) == "EngageFacilityAccept"
    assert evaluate_choice(
        states["FacilityAccepted?"],
        {"facility": {"accepted": False, "next_option_id": "FAC-B"}},
    ) == "SecureFacilityFallback"
    assert evaluate_choice(
        states["FacilityAccepted?"],
        {"facility": {"accepted": False, "next_option_id": None}},
    ) == "Escalate"
    assert evaluate_choice(
        states["FacilityAccepted?"], {"facility": {"accepted": True}}
    ) == "Act"


def _facility_request(facility_id: str, contact_id: str) -> dict:
    return {
        "engagement_id": f"ENG-INC-001-facility-{facility_id}-accept",
        "role": "facility",
        "ask": "accept",
        "policy_id": "partner_request",
        "contact_id": contact_id,
        "facility_id": facility_id,
        "facts": {"shipment_id": "PH-2841"},
    }


def _facility_graph_handler(visits: list[str], replies: list[dict]):
    def declining_handler(event: dict, _context: object) -> dict:
        step = event["step_name"]
        visits.append(step)
        if step == "SecureFacility":
            result = handler(event, None)
            result["facility"] = {"facility_id": "FAC-A", "next_option_id": "FAC-B"}
            nested = result.get("workflow")
            if not isinstance(nested, dict):
                nested = {}
            nested["facility_request"] = _facility_request("FAC-A", "contact-fac-a")
            result["workflow"] = nested
            result["_facility_replies"] = replies
            return result
        if step == "SecureFacilityFallback":
            result = dict(event["workflow"])
            result["facility_fallback"] = True
            result["facility"] = {"facility_id": "FAC-B", "next_option_id": "FAC-C"}
            nested = dict(result.get("workflow") or {})
            nested["facility_request"] = _facility_request("FAC-B", "contact-fac-b")
            result["workflow"] = nested
            return result
        if step == "FacilityDecision":
            result = handler(event, None)
            child = (result.get("workflow") or {}).get("facility_engagement") or {}
            intent = child.get("intent")
            accepted = child.get("status") == "answered" and intent == "accept"
            facility = dict(result.get("facility") or {})
            facility["accepted"] = accepted
            facility["facility_id"] = (
                (result.get("workflow") or {}).get("facility_request") or {}
            ).get("facility_id", facility.get("facility_id"))
            if result.get("facility_fallback") is True or intent != "decline":
                facility["next_option_id"] = None
            result["facility"] = facility
            return result
        return handler(event, _context)

    return declining_handler


def test_facility_decline_graph_walk_uses_fallback_then_continues_to_act() -> None:
    visits: list[str] = []
    outcome, final = simulate(
            dict(INITIAL_EVENT),
            _facility_graph_handler(
                visits,
                [
                    {"status": "answered", "intent": "decline"},
                    {"status": "answered", "intent": "accept"},
                ],
            ),
            max_steps=64,
        )

    assert outcome == "WorkflowComplete"
    assert visits.count("SecureFacility") == 1
    assert visits.count("SecureFacilityFallback") == 1
    assert visits.count("FacilityDecision") == 2
    assert "Act" in visits
    assert final["facility"]["facility_id"] == "FAC-B"
    assert final["facility"]["accepted"] is True
    assert final["action"]["status"] == "completed"


def test_facility_fallback_decline_or_timeout_escalates_once() -> None:
    for second in (
        {"status": "answered", "intent": "decline"},
        {"status": "exhausted"},
    ):
        visits: list[str] = []
        outcome, final = simulate(
            dict(INITIAL_EVENT),
            _facility_graph_handler(
                visits,
                [{"status": "answered", "intent": "decline"}, second],
            ),
            max_steps=64,
        )

        assert outcome == "WorkflowComplete", second
        assert visits.count("SecureFacilityFallback") == 1
        assert visits.count("FacilityDecision") == 2
        assert "Act" not in visits
        assert final["facility"]["accepted"] is False
        assert final["facility"]["next_option_id"] is None
        assert final["escalated"] is True


def test_reopened_containment_loops_through_reopen_then_closes() -> None:
    seen: list[str] = []

    def flapping_handler(event: dict, _context: object) -> dict:
        result = handler(event, None)
        if event["step_name"] == "Verify":
            if not seen:
                result["containment"]["status"] = "reopened"
            seen.append(result["containment"]["status"])
        return result

    outcome, final = simulate(dict(INITIAL_EVENT), flapping_handler)

    assert seen == ["reopened", "contained", "contained"]
    assert outcome == "WorkflowComplete"
    assert final["incident_state"] == "CLOSED"
