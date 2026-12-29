"""The building fire alert pack loads, validates, and its ASL is reachable (K20)."""

from __future__ import annotations

import json
from pathlib import Path

from oerf.platform.workflow import load_resources, load_workflow

REPO_ROOT = Path(__file__).resolve().parents[3]
FIRE = REPO_ROOT / "domains" / "building_fire_alert"


def test_fire_pack_workflow_manifest_loads() -> None:
    workflow = load_workflow("building_fire_alert")

    assert workflow.domain == "building_fire_alert"
    assert workflow.state_machine_slug == "building-fire"
    assert workflow.asl_file == "statemachine.asl.json"
    assert [stage.id for stage in workflow.stages] == [
        "detect",
        "understand",
        "assess",
        "coordinate",
        "act",
        "verify",
        "close",
    ]
    assert workflow.stage_for("ROLL_CALL") == "understand"
    assert workflow.stage_for("CLOSED") == "close"
    assert workflow.status("ESCALATED").tone == "red"


def test_fire_pack_declares_distance_ranked_resources() -> None:
    resources = load_resources("building_fire_alert")

    assert resources.ranking == "distance"
    assert resources.ids() == ("assembly_point", "fire_station")


def test_fire_pack_step_handlers_are_its_own() -> None:
    workflow = load_workflow("building_fire_alert")
    handlers = workflow.step_handlers()

    assert handlers["open"] == "domains.building_fire_alert.steps.fire_open.handler"
    assert handlers["broadcast"] == "domains.building_fire_alert.steps.fire_broadcast.handler"
    assert all(path.startswith("domains.building_fire_alert") for path in handlers.values())


def test_every_fire_asl_task_has_a_handler_and_a_placeholder() -> None:
    workflow = load_workflow("building_fire_alert")
    definition = json.loads(workflow.asl_path().read_text(encoding="utf-8"))
    text = workflow.asl_path().read_text(encoding="utf-8")

    tasks = [
        state
        for state in definition["States"].values()
        if state.get("Type") == "Task" and isinstance(state.get("Resource"), str)
    ]
    placeholders = workflow.asl_step_placeholders()
    for task in tasks:
        resource = task["Resource"]
        if resource.startswith("__STEP_"):
            assert resource in placeholders, resource

    # Every placeholder the manifest declares appears in the ASL.
    for placeholder in placeholders:
        assert placeholder in text, placeholder


def test_fire_asl_uses_its_own_manifest_placeholders() -> None:
    workflow = load_workflow("building_fire_alert")
    text = workflow.asl_path().read_text(encoding="utf-8")

    # The fire machine declares its own step functions. Placeholder names are
    # per-pack; infra substitutes each machine from its own manifest, so shared
    # names are safe.
    assert "__STEP_OPEN_ARN__" in text
    assert workflow.asl_step_placeholders()["__STEP_OPEN_ARN__"] == "open"


def test_fire_roll_call_broadcast_passes_its_pack_domain() -> None:
    """The router needs the pack domain to load building_fire_alert/messages.json."""

    workflow = load_workflow("building_fire_alert")
    definition = json.loads(workflow.asl_path().read_text(encoding="utf-8"))
    payload = definition["States"]["SendRollCall"]["Parameters"]["Payload"]

    assert payload["step_name"] == "EngagementBroadcast"
    assert payload["domain"] == "building_fire_alert"
    assert payload["message.$"] == "$.workflow.roll_call.message"
    assert payload["reply.$"] == "$.workflow.roll_call.reply"


def test_fire_sends_the_security_roll_call() -> None:
    """K29: the ASL sends the security roll call to the notify role."""

    workflow = load_workflow("building_fire_alert")
    states = json.loads(workflow.asl_path().read_text(encoding="utf-8"))["States"]

    assert states["SendRollCall"]["Next"] == "SecurityRollCallDue?"
    assert states["SecurityRollCallDue?"]["Choices"][0]["Next"] == "SendSecurityRollCall"
    assert states["SecurityRollCallDue?"]["Default"] == "CancelAfterBroadcast?"
    payload = states["SendSecurityRollCall"]["Parameters"]["Payload"]
    assert payload["step_name"] == "EngagementBroadcast"
    assert payload["broadcast_id"] == "security-roll-call"
    assert payload["message.$"] == "$.workflow.roll_call.security_message"
    assert payload["recipients.$"] == "$.workflow.roll_call.security_recipients"
    assert payload["reply.$"] == "$.workflow.roll_call.security_reply"
    assert states["SendSecurityRollCall"]["Next"] == "SecurityRollCallResult?"
    assert states["SecurityRollCallResult?"]["Default"] == "CancelAfterBroadcast?"


def test_fire_reminder_branch_targets_pending_residents() -> None:
    """K30: ContainmentDecision falls through to RemindersDue? -> RemindResidents."""

    workflow = load_workflow("building_fire_alert")
    states = json.loads(workflow.asl_path().read_text(encoding="utf-8"))["States"]

    decision = states["ContainmentDecision"]
    assert decision["Default"] == "RemindersDue?"
    assert states["RemindersDue?"]["Choices"][0]["Variable"] == (
        "$.workflow.verification.reminders_due"
    )
    assert states["RemindersDue?"]["Choices"][0]["Next"] == "RemindResidents"
    assert states["RemindersDue?"]["Default"] == "WaitBeforeVerify"

    payload = states["RemindResidents"]["Parameters"]["Payload"]
    assert payload["step_name"] == "EngagementBroadcast"
    assert states["RemindResidents"]["ResultSelector"]["status.$"] == "$.Payload.status"
    assert payload["message.$"] == "$.workflow.verification.reminder_message"
    assert payload["recipients.$"] == "$.workflow.verification.reminder_targets"
    assert payload["reply.$"] == "$.workflow.roll_call.reply"
    # Real step/lambda failure is noted and the roll call continues, like a
    # partial send reported by the router.
    assert states["RemindResidents"]["Catch"][0]["Next"] == "NoteReminderSendIssue"
    assert states["ResidentReminderResult?"]["Choices"][0]["Next"] == "NoteReminderSendIssue"
    assert states["ResidentReminderResult?"]["Default"] == "WaitBeforeVerify"


def test_fire_records_failed_security_and_reminder_sends_without_ending_roll_call() -> None:
    workflow = load_workflow("building_fire_alert")
    states = json.loads(workflow.asl_path().read_text(encoding="utf-8"))["States"]
    for task, chooser, note, default in (
        (
            "SendSecurityRollCall",
            "SecurityRollCallResult?",
            "NoteSecuritySendIssue",
            "CancelAfterBroadcast?",
        ),
        ("RemindResidents", "ResidentReminderResult?", "NoteReminderSendIssue", "WaitBeforeVerify"),
    ):
        assert states[task]["ResultSelector"]["status.$"] == "$.Payload.status"
        assert states[task]["ResultSelector"]["failed_count.$"] == "$.Payload.failed_count"
        assert states[task]["ResultSelector"]["results.$"] == "$.Payload.results"
        assert states[task]["Catch"][0]["Next"] == note
        assert states[chooser]["Choices"][0]["Next"] == note
        assert states[chooser]["Default"] == default
        assert states[note]["Next"] == default
        assert states[note]["Catch"][0]["Next"] == default
    assert states["RecordFailure"]["Next"] == "FailureRoute"

    # A partial reminder send continues the roll call: it reaches FireVerify
    # through WaitBeforeVerify, not RecordFailure.
    assert states["VerifyLoop"]["Parameters"]["step_name"] == "FireVerify"
    verify_parameters = states["VerifyLoop"]["Parameters"]
    expected_note_parameters = {
        key: value
        for key, value in verify_parameters.items()
        if key != "step_name"
    }
    for note_state in ("NoteSecuritySendIssue", "NoteReminderSendIssue"):
        parameters = states[note_state]["Parameters"]
        assert parameters["step_name"] == "FireNoteSendIssue"
        assert {key: value for key, value in parameters.items() if key != "step_name"} == (
            expected_note_parameters
        )


def test_fire_notifies_security_and_all_clear() -> None:
    """No-reply and accounted paths message the humans (K20 follow-up)."""

    workflow = load_workflow("building_fire_alert")
    states = json.loads(workflow.asl_path().read_text(encoding="utf-8"))["States"]

    # No reply -> notify security, then escalate.
    no_response = states["NoResponse"]
    assert no_response["Next"] == "NotifySecurityNoResponse"
    notify = states["NotifySecurityNoResponse"]["Parameters"]["Payload"]
    assert notify["role"] == "security"
    assert notify["message"] == "security_escalation"
    assert notify["facts"]["pending.$"] == "$.workflow.no_response.pending"
    assert states["NotifySecurityNoResponse"]["Next"] == "Escalate"

    # Accounted -> all-clear to residents and to security, before close.
    assert states["RecordAccounted"]["Next"] == "NotifyAllClear"
    all_clear = states["NotifyAllClear"]["Parameters"]["Payload"]
    assert all_clear["step_name"] == "EngagementBroadcast"
    assert all_clear["message"] == "all_clear"
    assert states["NotifyAllClear"]["Next"] == "NotifyAllClearSecurity"
    security = states["NotifyAllClearSecurity"]["Parameters"]["Payload"]
    assert security["message"] == "all_clear_security"
    assert states["NotifyAllClearSecurity"]["Next"] == "CancelAfterRecordAccounted?"


def test_fire_asl_every_transition_target_exists() -> None:
    definition = json.loads((FIRE / "statemachine.asl.json").read_text(encoding="utf-8"))
    states = definition["States"]
    for name, state in states.items():
        for key in ("Next", "Default"):
            target = state.get(key)
            if target is not None:
                assert target in states, f"{name}.{key} -> {target} is missing"
        for choice in state.get("Choices", []):
            assert choice["Next"] in states, f"{name} choice -> {choice['Next']} missing"
        for catch in state.get("Catch", []):
            assert catch["Next"] in states, f"{name} catch -> {catch['Next']} missing"
