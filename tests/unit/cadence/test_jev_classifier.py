"""Jev reply classifier and the Jev-then-AgentCore cascade. No network, no AWS."""

import json
from typing import Any

import pytest

from oerf.platform.agent.jev import DEFAULT_MODEL, JevError
from oerf.platform.cadence import interpret
from oerf.platform.cadence.interpret import interpret_workflow
from oerf.platform.cadence.jev_classifier import (
    CRITERIA,
    PROPOSALS,
    JevReplyClassifier,
    fault_code,
)
from oerf.platform.evidence.policy import EvidencePolicy

CATALOG = frozenset({"E17", "E05", "E22", "E09"})


def _knows(tenant_id: str, code: str) -> bool:
    return tenant_id == "t1" and code in CATALOG


class _Jev:
    """A fake Jev endpoint that answers one choice and records what it was sent."""

    def __init__(self, choice: str = "unit_running", confidence: float = 0.93, **reply: Any):
        self.reply = {
            "model": DEFAULT_MODEL,
            "answers": {"reply": {"type": "choice", "choice": choice, "confidence": confidence}},
            "usage": {"input_tokens": 120, "output_tokens": 0},
            **reply,
        }
        self.status = 200
        self.sent: list[dict[str, Any]] = []

    def __call__(self, url: str, body: bytes, headers: Any, timeout: float) -> tuple[int, bytes]:
        self.sent.append(json.loads(body))
        return self.status, json.dumps(self.reply).encode()


def _classifier(jev: _Jev, traces: list | None = None, **overrides: Any) -> JevReplyClassifier:
    arguments: dict[str, Any] = {
        "api_key": lambda: "k",
        "knows_fault_code": _knows,
        "send": jev,
        "trace": (traces.append if traces is not None else lambda _metadata: None),
    }
    arguments.update(overrides)
    return JevReplyClassifier(**arguments)


def _workflow(text: str, tenant_id: str = "t1") -> dict[str, Any]:
    return {
        "tenant_id": tenant_id,
        "incident_id": "INC-1",
        "policy_id": "critical_field",
        "reply": {"text": text},
    }


def test_every_option_maps_onto_the_adr_042_vocabulary() -> None:
    assert set(CRITERIA) == set(PROPOSALS)
    assert {category for category, _intent in PROPOSALS.values()} == interpret.CATEGORIES
    assert {intent for _category, intent in PROPOSALS.values()} <= interpret.INTENTS


def test_only_the_reply_text_and_the_question_are_sent() -> None:
    jev = _Jev()

    _classifier(jev)("t1", "INC-1", "compressor is on, cooling fine", "critical_field")

    [body] = jev.sent
    assert body["model"] == DEFAULT_MODEL
    assert body["state"]["reply"] == "compressor is on, cooling fine"
    assert "t1" not in json.dumps(body) and "INC-1" not in json.dumps(body)
    assert body["questions"]["reply"]["criteria"] == CRITERIA


@pytest.mark.parametrize(
    ("choice", "intent", "valid"),
    [
        ("unit_running", "unit_running", True),
        ("unit_stopped", "unit_stopped", True),
        ("unknown", "unknown", True),
        ("call_me", "call_me", True),
        ("decline", "clarify", False),
        ("help", "clarify", False),
        ("concern", "clarify", False),
        ("unrelated", "clarify", False),
    ],
)
def test_interpret_validates_each_jev_choice(choice: str, intent: str, valid: bool) -> None:
    response = interpret_workflow(
        _workflow("free text"),
        enabled=True,
        classify=_classifier(_Jev(choice)),
        confidence_floor=0.8,
        knows_fault_code=_knows,
    )["response"]

    assert response["intent"] == intent
    assert response["valid"] is valid
    assert response["category"] == PROPOSALS[choice][0]


def test_the_tenant_floor_applies_to_jev_confidence() -> None:
    def run(confidence: float) -> dict[str, Any]:
        return interpret_workflow(
            _workflow("I think it is running"),
            enabled=True,
            classify=_classifier(_Jev("unit_running", confidence)),
            confidence_floor=0.8,
            knows_fault_code=_knows,
        )["response"]

    assert run(0.79)["intent"] == "clarify"
    accepted = run(0.8)
    assert accepted["intent"] == "unit_running" and accepted["confidence"] == 0.8


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param({"status": 429}, id="rate-limited"),
        pytest.param({"status": 529}, id="overloaded"),
        pytest.param({"model": "jev-1.15.0"}, id="other-version"),
        pytest.param({"choice": "unit_on_fire"}, id="option-not-offered"),
    ],
)
def test_any_jev_failure_clarifies_and_is_traced(failure: dict[str, Any]) -> None:
    jev = _Jev(failure.get("choice", "unit_running"))
    jev.status = failure.get("status", 200)
    if "model" in failure:
        jev.reply["model"] = failure["model"]
    traces: list[dict[str, object]] = []

    response = interpret_workflow(
        _workflow("the unit is running"),
        enabled=True,
        classify=_classifier(jev, traces),
        confidence_floor=0.8,
        knows_fault_code=_knows,
    )["response"]

    assert response == {"intent": "clarify", "valid": False, "fields": {}, "evidence_refs": []}
    [trace] = traces
    assert trace["outcome"] != "OK"


def test_a_successful_call_is_traced_without_the_reply() -> None:
    traces: list[dict[str, object]] = []

    _classifier(_Jev(), traces)("t1", "INC-1", "running, call 98450 00000", "critical_field")

    [trace] = traces
    assert trace == {
        "model_id": DEFAULT_MODEL,
        "latency_ms": trace["latency_ms"],
        "input_tokens": 120,
        "output_tokens": 0,
        "guardrail_action": "NONE",
        "outcome": "OK",
    }
    assert "98450" not in json.dumps(trace)


def test_a_broken_tracer_does_not_fail_the_classification() -> None:
    def broken(_metadata: object) -> None:
        raise OSError("xray down")

    proposal = _classifier(_Jev(), trace=broken)("t1", "INC-1", "running", "critical_field")

    assert proposal["intent"] == "unit_running"


def _emf_lines(captured: str) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in captured.splitlines()
        if line.startswith("{") and '"_aws"' in line
    ]


def test_a_jev_error_emits_the_error_metric_without_the_reply(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An Interpret-path Jev failure writes one sanitized EMF line.

    The line carries the outcome token and the error count. It must not carry
    the reply text, the prompt, the key, or the phone number.
    """

    monkeypatch.setenv("METRIC_NAMESPACE", "OERF/Channels")
    reply = "unit is down, call 98450 00000, key sk-secret"
    jev = _Jev()
    jev.status = 429

    with pytest.raises(JevError):
        _classifier(jev)("t1", "INC-1", reply, "critical_field")

    [document] = _emf_lines(capsys.readouterr().out)
    metrics = document["_aws"]["CloudWatchMetrics"]
    assert metrics == [
        {
            "Namespace": "OERF/Channels",
            "Dimensions": [["outcome"], []],
            "Metrics": [
                {"Name": "JevError", "Unit": "Count"},
                {"Name": "JevLatencyMs", "Unit": "Milliseconds"},
            ],
        }
    ]
    assert document["outcome"] == "HTTP_429"
    assert document["JevError"] == 1
    assert isinstance(document["JevLatencyMs"], int) and document["JevLatencyMs"] >= 0
    rendered = json.dumps(document)
    assert reply not in rendered
    assert "98450" not in rendered and "sk-secret" not in rendered


def test_a_successful_call_emits_a_zero_error_count_and_a_latency(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("METRIC_NAMESPACE", "OERF/Dev/Channels")

    _classifier(_Jev())("t1", "INC-1", "compressor is on, cooling fine", "critical_field")

    [document] = _emf_lines(capsys.readouterr().out)
    metrics = document["_aws"]["CloudWatchMetrics"][0]
    assert metrics["Namespace"] == "OERF/Dev/Channels"
    assert metrics["Dimensions"] == [["outcome"], []]
    assert {metric["Name"] for metric in metrics["Metrics"]} == {"JevError", "JevLatencyMs"}
    assert document["outcome"] == "OK"
    assert document["JevError"] == 0
    assert isinstance(document["JevLatencyMs"], int) and document["JevLatencyMs"] >= 0


def test_a_broken_metric_writer_does_not_fail_the_classification() -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise OSError("stdout closed")

    proposal = _classifier(_Jev(), emit_metric=broken)("t1", "INC-1", "running", "critical_field")

    assert proposal["intent"] == "unit_running"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("E17", "E17"),
        ("compressor fault e-17", "E17"),
        ("E 17", "E17"),
        ("E1 7", "E17"),
        ("error e.22 flashing", "E22"),
        ("shows e 0 9", "E09"),
        ("code dikha raha hai E 05", "E05"),
        ("E17 and setpoint shows 5", "E17"),
        ("E99 on the panel", None),
        ("E17 then E22", None),
        ("I 25 km from the depot", None),
        ("reefer is running hot, no code on the display", None),
    ],
)
def test_fault_codes_are_kept_only_when_the_catalog_lists_exactly_one(
    text: str, expected: str | None
) -> None:
    assert fault_code(text, "t1", _knows) == expected


def test_fault_codes_need_a_readable_catalog() -> None:
    def unreadable(_tenant: str, _code: str) -> bool:
        raise OSError("table unavailable")

    assert fault_code("E17", "t1", None) is None
    assert fault_code("E17", "t1", unreadable) is None
    assert fault_code("E17", "t2", _knows) is None


def test_a_known_fault_code_reaches_the_validated_response() -> None:
    response = interpret_workflow(
        _workflow("compressor fault e-17"),
        enabled=True,
        classify=_classifier(_Jev("unknown")),
        confidence_floor=0.8,
        knows_fault_code=_knows,
    )["response"]

    assert response["valid"] is True
    assert response["intent"] == "unknown"
    assert response["fields"] == {"fault_code": "E17"}


# --- Interpret handler: backend selection -----------------------------------------


def _event(text: str = "the compressor seems to be cooling") -> dict[str, Any]:
    return {"workflow": _workflow(text)}


def _tenant_policy(tenant_id: str) -> EvidencePolicy:
    return EvidencePolicy(
        tenant_id=tenant_id,
        min_confidence=0.8,
        known_fault_codes=CATALOG,
        source="tenant_config",
    )


@pytest.fixture
def jev_backend(monkeypatch: pytest.MonkeyPatch) -> _Jev:
    from oerf.platform.tenancy.decision_model import (
        DecisionModel,
        ProviderFlags,
        QuestionDecision,
    )

    jev = _Jev("unit_running", 0.91)
    monkeypatch.delenv("AGENTCORE_ENABLED", raising=False)
    monkeypatch.setenv("JEV_API_KEY_PARAM", "/oerf/main/jev/api-key")
    monkeypatch.setattr(interpret, "_tenant_policy", _tenant_policy)
    monkeypatch.setattr(interpret, "_jev_api_key", lambda: "k")
    consented = DecisionModel(
        min_confidence=0.8,
        data_egress_consent=True,
        questions={
            "critical_field": QuestionDecision(
                providers=ProviderFlags(jev=True, agentcore=True),
                proposer_order=["jev", "agentcore"],
            )
        },
    )
    monkeypatch.setattr(interpret, "_published_model", lambda _t, _d: consented)

    def refuse_agentcore(*_args: object) -> object:
        raise AssertionError("AgentCore is off, so it must not be called")

    monkeypatch.setattr(interpret, "_runtime_classifier", refuse_agentcore)

    original = interpret._jev_classifier

    def with_fake_sender(knows):
        classifier = original(knows)
        classifier._send = jev
        classifier._trace = lambda _metadata: None
        return classifier

    monkeypatch.setattr(interpret, "_jev_classifier", with_fake_sender)
    return jev


def test_the_handler_classifies_with_jev_when_selected(jev_backend: _Jev) -> None:
    response = interpret.handler(_event("compressor e-17, still cooling"), None)["response"]

    assert response["intent"] == "unit_running"
    assert response["valid"] is True
    assert response["confidence"] == 0.91
    assert response["fields"] == {"fault_code": "E17"}
    assert len(jev_backend.sent) == 1


def test_the_handler_keeps_buttons_and_other_policies_off_jev(jev_backend: _Jev) -> None:
    assert interpret.handler(_event("Running"), None)["response"]["intent"] == "unit_running"
    facility = _event("we can take it at dock 3")
    facility["workflow"]["policy_id"] = "partner_request"
    assert interpret.handler(facility, None)["response"]["intent"] == "clarify"

    assert jev_backend.sent == []


def test_jev_is_off_without_a_key_parameter(
    jev_backend: _Jev, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("JEV_API_KEY_PARAM")

    assert interpret.handler(_event(), None)["response"]["intent"] == "clarify"
    assert jev_backend.sent == []


def test_tenant_without_decision_model_never_calls_jev(
    jev_backend: _Jev, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B5: no published decision_model means Jev stays off even when JEV is enabled."""

    monkeypatch.setattr(interpret, "_published_model", lambda _t, _d: None)
    event = _event("the compressor is cooling")
    event["workflow"]["tenant_id"] = "t2"

    # With AgentCore off, reply clarifies without calling Jev.
    refused = interpret.handler(event, None)["response"]
    assert refused["intent"] == "clarify"
    assert "source" not in refused
    assert jev_backend.sent == []

    # With AgentCore on, Bedrock runs while Jev still stays off.
    agentcore = _AgentCore()
    monkeypatch.setenv("AGENTCORE_ENABLED", "true")
    monkeypatch.setattr(interpret, "_runtime_classifier", agentcore)
    fallback = interpret.handler(event, None)["response"]
    assert fallback["intent"] == "unit_stopped"
    assert fallback["valid"] is True
    assert fallback["source"] == "llm"
    assert jev_backend.sent == []
    assert agentcore.attempts == [2]


def test_free_text_clarifies_with_neither_proposer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JEV_API_KEY_PARAM", raising=False)
    monkeypatch.delenv("AGENTCORE_ENABLED", raising=False)

    def refuse(*_args: object) -> object:
        raise AssertionError("no classifier and no tenant read without a proposer")

    monkeypatch.setattr(interpret, "_runtime_classifier", refuse)
    monkeypatch.setattr(interpret, "_tenant_policy", refuse)

    response = interpret.handler(_event(), None)["response"]

    assert response["intent"] == "clarify" and "source" not in response


class _AgentCore:
    """Stands in for ``_runtime_classifier`` and records the attempt budget it ran with."""

    def __init__(self, proposal: dict[str, Any] | None = None, error: Exception | None = None):
        self.proposal = proposal or {
            "category": "answer",
            "intent": "unit_stopped",
            "fields": {},
            "confidence": 0.9,
        }
        self.error = error
        self.attempts: list[int] = []

    def __call__(self, *_args: object) -> object:
        self.attempts.append(interpret._agentcore_attempts())
        if self.error is not None:
            raise self.error
        return dict(self.proposal)


@pytest.fixture
def cascade(jev_backend: _Jev, monkeypatch: pytest.MonkeyPatch) -> tuple[_Jev, _AgentCore]:
    agentcore = _AgentCore()
    monkeypatch.setenv("AGENTCORE_ENABLED", "true")
    monkeypatch.setenv("AGENTCORE_MAX_ATTEMPTS", "2")
    monkeypatch.setattr(interpret, "_runtime_classifier", agentcore)
    return jev_backend, agentcore


def _answer(jev: _Jev, choice: str, confidence: float) -> None:
    jev.reply["answers"]["reply"] = {"type": "choice", "choice": choice, "confidence": confidence}


def test_a_confident_jev_answer_never_calls_agentcore(cascade) -> None:
    jev, agentcore = cascade

    response = interpret.handler(_event("compressor e-17, still cooling"), None)["response"]

    assert (response["intent"], response["valid"], response["source"]) == (
        "unit_running",
        True,
        "jev",
    )
    assert len(jev.sent) == 1 and agentcore.attempts == []


def test_a_confident_jev_decline_clarifies_without_agentcore(cascade) -> None:
    jev, agentcore = cascade
    _answer(jev, "decline", 0.95)

    response = interpret.handler(_event("I will not do that"), None)["response"]

    assert (response["intent"], response["category"], response["source"]) == (
        "clarify",
        "decline",
        "jev",
    )
    assert agentcore.attempts == []


def test_an_unsure_jev_answer_hands_over_to_agentcore_once(cascade) -> None:
    jev, agentcore = cascade
    _answer(jev, "unit_running", 0.55)

    response = interpret.handler(_event(), None)["response"]

    assert (response["intent"], response["valid"], response["source"]) == (
        "unit_stopped",
        True,
        "llm",
    )
    assert agentcore.attempts == [1]
    assert interpret._agentcore_attempts() == 2  # the cap ends with the call


def test_a_failing_jev_hands_over_to_agentcore(cascade) -> None:
    jev, agentcore = cascade
    jev.status = 529

    response = interpret.handler(_event(), None)["response"]

    assert (response["valid"], response["source"]) == (True, "llm")
    assert len(jev.sent) == 1 and agentcore.attempts == [1]


def test_both_proposers_failing_clarifies(cascade) -> None:
    jev, agentcore = cascade
    jev.status = 529
    agentcore.error = TimeoutError("read timeout")

    response = interpret.handler(_event(), None)["response"]

    assert response == {"intent": "clarify", "valid": False, "fields": {}, "evidence_refs": []}


def test_an_unsure_jev_and_a_failing_agentcore_keep_the_jev_clarification(cascade) -> None:
    jev, agentcore = cascade
    _answer(jev, "unit_running", 0.55)
    agentcore.error = TimeoutError("read timeout")

    response = interpret.handler(_event(), None)["response"]

    assert (response["intent"], response["confidence"], response["source"]) == (
        "clarify",
        0.55,
        "jev",
    )


def test_with_jev_off_agentcore_runs_as_before(
    cascade, monkeypatch: pytest.MonkeyPatch
) -> None:
    jev, agentcore = cascade
    monkeypatch.delenv("JEV_API_KEY_PARAM")

    response = interpret.handler(_event(), None)["response"]

    assert (response["valid"], response["source"]) == (True, "llm")
    assert jev.sent == [] and agentcore.attempts == [2]


@pytest.mark.parametrize(
    ("response", "floor", "unsure"),
    [
        ({"valid": True, "confidence": 0.5}, 0.8, False),
        ({"valid": False, "confidence": 0.95}, 0.8, False),
        ({"valid": False, "confidence": 0.79}, 0.8, True),
        ({"valid": False}, 0.8, True),
        ({"valid": False, "confidence": 0.5}, None, False),
    ],
)
def test_only_a_rejected_low_or_missing_confidence_is_unsure(
    response: dict[str, Any], floor: float | None, unsure: bool
) -> None:
    assert interpret.is_unsure(response, floor) is unsure


class _Ssm:
    def __init__(self, value: str | None) -> None:
        self.value = value
        self.calls: list[dict[str, Any]] = []

    def get_parameter(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {"Parameter": {"Value": self.value}} if self.value is not None else {}


def test_the_key_is_read_decrypted_once_per_process(monkeypatch: pytest.MonkeyPatch) -> None:
    import boto3

    ssm = _Ssm(" secret ")
    monkeypatch.setenv("JEV_API_KEY_PARAM", "/oerf/main/jev/api-key")
    monkeypatch.setattr(interpret, "_jev_key_cache", {})
    monkeypatch.setattr(boto3, "client", lambda *_args, **_kwargs: ssm)

    assert interpret._jev_api_key() == "secret"
    assert interpret._jev_api_key() == "secret"
    assert ssm.calls == [{"Name": "/oerf/main/jev/api-key", "WithDecryption": True}]


def test_an_empty_key_is_not_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    import boto3

    ssm = _Ssm("")
    monkeypatch.setenv("JEV_API_KEY_PARAM", "/oerf/main/jev/api-key")
    monkeypatch.setattr(interpret, "_jev_key_cache", {})
    monkeypatch.setattr(boto3, "client", lambda *_args, **_kwargs: ssm)

    with pytest.raises(RuntimeError, match="empty"):
        interpret._jev_api_key()
    ssm.value = "now-set"
    assert interpret._jev_api_key() == "now-set"
