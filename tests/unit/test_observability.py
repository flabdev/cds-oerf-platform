"""Alarm topic, thresholds, and the operations dashboard. No AWS calls."""

import json
import re
from collections import Counter

import aws_cdk as cdk
import pytest
from aws_cdk import Stack
from aws_cdk.assertions import Template

from infra.naming import Stage
from infra.stacks.api_stack import OerfApiStack
from infra.stacks.compute_stack import OerfComputeStack
from infra.stacks.data_stack import OerfDataStack
from infra.stacks.observability import (
    OerfObservabilityStack,
    error_alarm_id,
    jev_enabled,
    keeps_transition_export,
    lambda_functions,
)

ACCOUNT = "123456789012"
REGION = "us-east-1"
_NAMED_FUNCTIONS = {
    "oerf-channel-router",
    "oerf-evidence-analyzer",
    "oerf-report-generator",
    "oerf-ws-handler",
    "oerf-ws-authorizer",
    "oerf-stream-broadcaster",
    "oerf-inbound",
    "oerf-ingest",
    "oerf-pre-token",
    "oerf-tenant-attribute",
    "oerf-step-context",
    "oerf-step-diagnose",
    "oerf-step-assess",
    "oerf-step-act",
    "oerf-step-verify",
    "oerf-step-qa",
    "oerf-step-close",
    "oerf-step-record-failure",
    "oerf-step-escalate",
    "oerf-step-cancel",
    "oerf-step-open",
    "oerf-step-approval",
    "oerf-step-secure-facility",
    "oerf-step-record-containment",
    "oerf-step-begin-disposition",
    "oerf-step-handle-reopen",
    "oerf-step-generate-report",
    "oerf-step-no-response",
    "oerf-engage-cadence",
    "oerf-engage-interpret",
}


def _build(context: dict | None = None, *, dashboard: bool = False):
    app = cdk.App(context=context)
    env = cdk.Environment(account=ACCOUNT, region=REGION)
    data = OerfDataStack(app, "OerfDataStack", stage=Stage("main"), env=env)
    compute = OerfComputeStack(
        app, "OerfComputeStack", data_stack=data, stage=Stage("main"), env=env
    )
    scopes = [data, compute]
    if dashboard:
        api = OerfApiStack(
            app,
            "OerfApiStack",
            data_stack=data,
            inbound_queue=compute.inbound_queue,
            websocket_url=compute.ws_stage.url,
            stage=Stage("main"),
            env=env,
        )
        scopes.append(api)
    functions = lambda_functions(*scopes)
    queues = [compute.inbound_dlq, compute.ingest_dlq, compute.stream_dlq]
    machines = [data.cold_chain_state_machine, data.engage_party_state_machine]
    stack = OerfObservabilityStack(
        app,
        "OerfObservabilityStack",
        functions=functions,
        dead_letter_queues=queues,
        state_machines=machines,
        channel_router_log_group=compute.channel_router_fn.log_group,
        stage=Stage("main"),
        env=env,
    )
    names = {
        resource["Properties"]["FunctionName"]
        for scope in scopes
        for resource in Template.from_stack(scope).find_resources("AWS::Lambda::Function").values()
        if isinstance(resource["Properties"].get("FunctionName"), str)
    }
    return Template.from_stack(stack), functions, queues, machines, names


@pytest.fixture(scope="module")
def built():
    return _build()


def test_alarms_cover_every_dlq_machine_and_lambda(built) -> None:
    template, functions, queues, machines, names = built
    assert _NAMED_FUNCTIONS <= names
    monitored = _monitored(functions)
    expected = len(queues) + (2 * len(machines)) + len(monitored) + 3
    alarms = template.find_resources("AWS::CloudWatch::Alarm")
    assert len(alarms) == expected
    metrics = [
        alarm["Properties"]["MetricName"]
        for alarm in alarms.values()
        if "MetricName" in alarm["Properties"]
    ]
    assert metrics.count("ApproximateNumberOfMessagesVisible") == len(queues)
    assert metrics.count("ExecutionsFailed") == len(machines)
    assert metrics.count("ExecutionsTimedOut") == len(machines)
    assert metrics.count("Errors") == len(monitored)
    _assert_unique_function_alarms_keep_their_ids(alarms, monitored)
    assert not any("ActionHandler" in logical_id for logical_id in alarms)
    for prefix in (
        "ChannelRouterFunctionErrors",
        "EvidenceAnalyzerFunctionErrors",
        "ReportGeneratorFunctionErrors",
        "InboundFunctionErrors",
        "IngestFunctionErrors",
        "ColdChainWorkflowStubErrors",
        "ContextFunctionErrors",
        "DiagnoseFunctionErrors",
        "AssessFunctionErrors",
        "ActFunctionErrors",
        "VerifyFunctionErrors",
        "QaFunctionErrors",
        "CloseFunctionErrors",
        "RecordFailureFunctionErrors",
        "EscalateFunctionErrors",
        "CancelFunctionErrors",
        "OpenFunctionErrors",
        "ApprovalFunctionErrors",
        "SecureFacilityFunctionErrors",
        "RecordContainmentFunctionErrors",
        "BeginDispositionFunctionErrors",
        "HandleReopenFunctionErrors",
        "GenerateReportFunctionErrors",
        "NoResponseFunctionErrors",
        "CadenceFunctionErrors",
        "InterpretFunctionErrors",
    ):
        assert any(logical_id.startswith(prefix) for logical_id in alarms), prefix

    topics = template.find_resources("AWS::SNS::Topic")
    topic = next(iter(topics))
    assert next(iter(topics.values()))["Properties"]["TopicName"] == "oerf-alarms"
    for alarm in alarms.values():
        props = alarm["Properties"]
        metric_name = props.get("MetricName")
        if metric_name == "Duration":
            assert props["Threshold"] == 3000
            assert props["ExtendedStatistic"] == "p95"
        else:
            assert props["Threshold"] == 0
        assert props["ComparisonOperator"] == "GreaterThanThreshold"
        assert props["TreatMissingData"] == "notBreaching"
        assert props["EvaluationPeriods"] == 1
        assert _period(props) == 300
        assert props["AlarmActions"] == [{"Ref": topic}]

    template.resource_count_is("AWS::SNS::Subscription", 0)
    body = json.dumps(template.find_resources("AWS::CloudWatch::Dashboard"))
    for name in (
        "ApproximateNumberOfMessagesVisible",
        "ExecutionsFailed",
        "ExecutionsTimedOut",
        "Errors",
        "DeliveryFailures",
        "UnresolvableDomain",
        "Duration",
    ):
        assert name in body


def test_email_subscription_comes_only_from_context() -> None:
    template, _functions, _queues, _machines, _names = _build(
        context={"alarms:email": "ops@example.com"}
    )
    template.resource_count_is("AWS::SNS::Subscription", 1)
    template.has_resource_properties(
        "AWS::SNS::Subscription",
        {"Protocol": "email", "Endpoint": "ops@example.com"},
    )


def test_waba_providers_each_get_one_errors_alarm() -> None:
    """Each Provider framework-onEvent function gets its own errors alarm.

    With a WABA id and device seeding off, the synth has two: the
    tenant-attribute provider and the WABA provider.
    """

    template, functions, _queues, _machines, _names = _build(
        context={"whatsapp:wabaId": "waba-0000000000000000"}
    )
    errors = _error_alarms(functions)
    assert "WabaEventDestination" not in json.dumps(template.to_json())
    assert len(errors) == len(_monitored(functions))
    assert len({_function_dimension(alarm["Properties"]) for alarm in errors.values()}) == len(
        _monitored(functions)
    )
    framework = [fn for fn in functions if fn.node.id == "framework-onEvent"]
    assert len(framework) == 2
    prefixes = {
        re.sub(r"[^A-Za-z0-9]", "", error_alarm_id(fn, functions)) for fn in framework
    }
    assert len(prefixes) == 2
    for prefix in prefixes:
        assert any(logical_id.split("/", 1)[-1].startswith(prefix) for logical_id in errors)


def test_device_seed_gate_adds_one_provider_alarm() -> None:
    """Seed off keeps the tenant-attribute provider. Seed on adds device seed."""

    off_errors, off_framework, off_names, off_functions = _framework_alarms()
    assert "oerf-device-seed" not in off_names
    assert len(off_framework) == 1
    assert len(off_errors) == len(_monitored(off_functions))

    on_errors, on_framework, on_names, on_functions = _framework_alarms(
        {"demo:seedDevices": "true"}
    )
    assert "oerf-device-seed" in on_names
    assert len(on_framework) == len(off_framework) + 1
    assert len(on_errors) == len(_monitored(on_functions))
    _assert_each_framework_alarm(on_errors, on_framework, on_functions)


def test_waba_and_seed_providers_each_get_one_errors_alarm() -> None:
    """WABA plus device seeding is three providers: tenant-attribute, seed, and WABA."""

    errors, framework, names, functions = _framework_alarms(
        {
            "whatsapp:wabaId": "waba-0000000000000000",
            "demo:seedDevices": "true",
        }
    )
    assert "oerf-device-seed" in names
    assert len(framework) == 3
    assert len(errors) == len(_monitored(functions))
    _assert_each_framework_alarm(errors, framework, functions)


def test_dashboard_lambdas_get_error_alarms() -> None:
    _default, default_functions, _queues, _machines, _names = _build()
    template, functions, _queues, _machines, _names = _build(dashboard=True)
    assert len(functions) == len(default_functions) + 2
    errors = [
        alarm["Properties"]["MetricName"]
        for alarm in _error_alarms(functions).values()
    ]
    assert errors.count("Errors") == len(_monitored(functions))
    rendered = json.dumps(template.to_json())
    assert "DashboardQueryFunction" not in rendered
    assert "DashboardActionFunction" not in rendered


def _monitored(functions: list) -> list:
    """Functions that still receive an errors alarm."""

    return [fn for fn in functions if not keeps_transition_export(fn)]


def _framework_alarms(context: dict | None = None):
    _template, functions, _queues, _machines, names = _build(context=context)
    errors = _error_alarms(functions)
    framework = [fn for fn in functions if fn.node.id == "framework-onEvent"]
    return errors, framework, names, functions


def _error_alarms(functions: list) -> dict[str, dict]:
    """Errors alarms for these functions, including ones owned by their stack."""

    root = functions[0].node.root
    stacks = []
    seen: set[int] = set()
    observability = root.node.try_find_child("OerfObservabilityStack")
    assert observability is not None
    stacks.append(observability)
    seen.add(id(observability))
    for fn in functions:
        stack = Stack.of(fn)
        if id(stack) in seen:
            continue
        seen.add(id(stack))
        stacks.append(stack)
    found: dict[str, dict] = {}
    for stack in stacks:
        if not isinstance(stack, Stack):
            continue
        for logical_id, alarm in Template.from_stack(stack).find_resources(
            "AWS::CloudWatch::Alarm"
        ).items():
            if alarm["Properties"].get("MetricName") == "Errors":
                found[f"{stack.node.id}/{logical_id}"] = alarm
    return found


def _assert_each_framework_alarm(errors: dict, framework: list, functions: list) -> None:
    prefixes = {re.sub(r"[^A-Za-z0-9]", "", error_alarm_id(fn, functions)) for fn in framework}
    assert len(prefixes) == len(framework)
    for prefix in prefixes:
        assert any(logical_id.split("/", 1)[-1].startswith(prefix) for logical_id in errors)


def _assert_unique_function_alarms_keep_their_ids(alarms: dict, functions: list) -> None:
    """A function whose node id is unique keeps the ``{id}Errors`` alarm."""

    counts = Counter(fn.node.id for fn in functions)
    for fn in functions:
        if counts[fn.node.id] != 1:
            continue
        prefix = re.sub(r"[^A-Za-z0-9]", "", error_alarm_id(fn, functions))
        assert any(logical_id.startswith(prefix) for logical_id in alarms), fn.node.path


def _function_dimension(props: dict) -> str:
    names = [
        dimension["Value"]
        for dimension in props.get("Dimensions", [])
        if dimension.get("Name") == "FunctionName"
    ]
    assert len(names) == 1
    return json.dumps(names[0], sort_keys=True)


def _period(props: dict) -> int:
    if "Period" in props:
        return props["Period"]
    returned = [item for item in props["Metrics"] if item.get("ReturnData", True)]
    return returned[0]["Period"]


def test_channel_delivery_filter_counts_failure_outcomes(built) -> None:
    """Router failure outcomes are error and not_sent. sent and simulated are not."""

    template, _functions, _queues, _machines, _names = built
    filters = list(template.find_resources("AWS::Logs::MetricFilter").values())
    assert len(filters) == 2
    pattern = '{ ($.outcome = "error") || ($.outcome = "not_sent") }'
    transformations = []
    for resource in filters:
        props = resource["Properties"]
        assert props["FilterPattern"] == pattern
        assert "ChannelRouterFunctionLogGroup" in json.dumps(props["LogGroupName"])
        transformations.append(props["MetricTransformations"][0])
    for transformation in transformations:
        assert transformation["MetricNamespace"] == "OERF/Channels"
        assert transformation["MetricName"] == "DeliveryFailures"
        assert transformation["MetricValue"] == "1"
    plain = [item for item in transformations if "Dimensions" not in item]
    by_channel = [item for item in transformations if "Dimensions" in item]
    assert len(plain) == 1
    assert len(by_channel) == 1
    assert by_channel[0]["Dimensions"] == [{"Key": "channel", "Value": "$.channel"}]

    alarms = [
        alarm["Properties"]
        for alarm in template.find_resources("AWS::CloudWatch::Alarm").values()
        if alarm["Properties"].get("MetricName") == "DeliveryFailures"
    ]
    assert len(alarms) == 1
    alarm = alarms[0]
    assert alarm["Namespace"] == "OERF/Channels"
    assert alarm["Statistic"] == "Sum"
    assert alarm["Threshold"] == 0
    assert alarm["ComparisonOperator"] == "GreaterThanThreshold"
    assert alarm["TreatMissingData"] == "notBreaching"
    assert alarm["Period"] == 300
    assert "Dimensions" not in alarm
    topic = next(iter(template.find_resources("AWS::SNS::Topic")))
    assert alarm["AlarmActions"] == [{"Ref": topic}]
    body = json.dumps(template.find_resources("AWS::CloudWatch::Dashboard"))
    assert "OERF/Channels,channel" in body

    unresolvable = [
        alarm["Properties"]
        for alarm in template.find_resources("AWS::CloudWatch::Alarm").values()
        if alarm["Properties"].get("MetricName") == "UnresolvableDomain"
    ]
    assert len(unresolvable) == 1
    assert unresolvable[0]["Namespace"] == "OERF/Channels"
    assert unresolvable[0]["Statistic"] == "Sum"
    assert unresolvable[0]["Threshold"] == 0
    assert unresolvable[0]["ComparisonOperator"] == "GreaterThanThreshold"
    assert unresolvable[0]["Period"] == 300
    assert "Dimensions" not in unresolvable[0]
    assert unresolvable[0]["AlarmActions"] == [{"Ref": topic}]


def _jev_alarms(template: Template) -> list[dict]:
    return [
        alarm["Properties"]
        for alarm in template.find_resources("AWS::CloudWatch::Alarm").values()
        if alarm["Properties"].get("MetricName") == "JevError"
    ]


def test_the_jev_alarm_is_absent_when_jev_is_off(built) -> None:
    """No Jev EMF line is written with Jev off, so the alarm would only be silent."""

    template, _functions, _queues, _machines, _names = built
    assert _jev_alarms(template) == []
    body = json.dumps(template.find_resources("AWS::CloudWatch::Dashboard"))
    assert "JevError" not in body


def test_the_jev_alarm_is_created_only_with_the_flag_on() -> None:
    template, _functions, _queues, _machines, _names = _build(context={"jev:enabled": "true"})

    alarms = _jev_alarms(template)
    assert len(alarms) == 1
    alarm = alarms[0]
    assert alarm["Namespace"] == "OERF/Channels"
    assert alarm["Statistic"] == "Sum"
    assert alarm["Threshold"] == 0
    assert alarm["ComparisonOperator"] == "GreaterThanThreshold"
    assert alarm["TreatMissingData"] == "notBreaching"
    assert alarm["Period"] == 300
    # The alarm watches the no-dimension copy, so any outcome counts.
    assert "Dimensions" not in alarm
    topic = next(iter(template.find_resources("AWS::SNS::Topic")))
    assert alarm["AlarmActions"] == [{"Ref": topic}]

    body = json.dumps(template.find_resources("AWS::CloudWatch::Dashboard"))
    assert "JevError" in body


def test_jev_enabled_reads_the_context_like_compute() -> None:
    for value, expected in (
        (None, False),
        (False, False),
        ("false", False),
        ("0", False),
        ("no", False),
        (True, True),
        ("true", True),
        ("yes", True),
    ):
        context = {} if value is None else {"jev:enabled": value}
        assert jev_enabled(cdk.App(context=context)) is expected, value
