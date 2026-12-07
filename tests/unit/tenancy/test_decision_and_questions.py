"""Tenant decision_model settings and QUESTION row overrides."""

import json
import re

import pytest

from oerf.platform.agent.jev import DEFAULT_MODEL
from oerf.platform.cadence import interpret
from oerf.platform.cadence.jev_classifier import fault_code, fault_code_pattern
from oerf.platform.evidence.policy import EvidencePolicy
from oerf.platform.tenancy.config_resolver import (
    PLATFORM_SCHEMA,
    PlatformConfig,
    split_config,
    validate_config_sections,
)
from oerf.platform.tenancy.decision_model import (
    DecisionModel,
    ProviderFlags,
    QuestionDecision,
    published_decision_model,
)
from oerf.platform.tenancy.published import DynamoRows, MemoryRows, version_pins, write_versioned
from oerf.platform.tenancy.questions import (
    fault_code_pattern as published_pattern,
    keyword_map,
)
from tests.unit.support.fake_dynamo import FakeDynamoClient
from tests.unit.tenancy.test_config_sections import _domain_schema


def _critical(jev: bool, *, consent: bool = True, order: list[str] | None = None) -> DecisionModel:
    return DecisionModel(
        min_confidence=0.8,
        data_egress_consent=consent,
        questions={
            "critical_field": QuestionDecision(
                providers=ProviderFlags(jev=jev, agentcore=False),
                proposer_order=order or ["jev"],
            )
        },
    )


def test_jev_needs_the_question_flag_and_egress_consent() -> None:
    allowed = _critical(True)
    withheld = _critical(True, consent=False)
    other_question = _critical(True)

    assert allowed.allow("jev", "critical_field") is True
    assert withheld.allow("jev", "critical_field") is False
    assert other_question.allow("jev", "partner_request") is False
    assert allowed.allow("agentcore", "critical_field") is False


def test_one_tenant_can_use_jev_while_another_does_not(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[dict] = []

    class _Jev:
        def __call__(self, url: str, body: bytes, headers: object, timeout: float):
            sent.append(json.loads(body))
            reply = {
                "model": DEFAULT_MODEL,
                "answers": {
                    "reply": {"type": "choice", "choice": "unit_running", "confidence": 0.91}
                },
                "usage": {"input_tokens": 1, "output_tokens": 0},
            }
            return 200, json.dumps(reply).encode()

    monkeypatch.setenv("JEV_API_KEY_PARAM", "/oerf/main/jev/api-key")
    monkeypatch.delenv("AGENTCORE_ENABLED", raising=False)
    monkeypatch.setattr(
        interpret,
        "_tenant_policy",
        lambda tenant_id: EvidencePolicy(
            tenant_id=tenant_id, min_confidence=0.8, source="tenant_config"
        ),
    )
    monkeypatch.setattr(interpret, "_jev_api_key", lambda: "k")
    original = interpret._jev_classifier

    def wrapped(knows):
        classifier = original(knows)
        classifier._send = _Jev()
        classifier._trace = lambda _metadata: None
        return classifier

    monkeypatch.setattr(interpret, "_jev_classifier", wrapped)
    monkeypatch.setattr(
        interpret,
        "_published_model",
        lambda tenant_id, _domain: _critical(tenant_id == "t1"),
    )

    def event(tenant_id: str) -> dict:
        return {
            "workflow": {
                "tenant_id": tenant_id,
                "incident_id": "INC-1",
                "policy_id": "critical_field",
                "reply": {"text": "the compressor is cooling"},
            }
        }

    accepted = interpret.handler(event("t1"), None)["response"]
    refused = interpret.handler(event("t2"), None)["response"]

    assert accepted["source"] == "jev"
    assert accepted["intent"] == "unit_running"
    assert refused["intent"] == "clarify"
    assert "source" not in refused
    assert len(sent) == 1


def test_a_published_question_overrides_one_keyword_and_keeps_the_pack() -> None:
    store = MemoryRows(
        questions={
            (
                "t1",
                "partner_request",
            ): {
                "version": 2,
                "keywords": {"take it": {"intent": "accept", "valid": True, "fields": {}}},
                "facility_answers": {
                    "cannot": {"intent": "decline", "valid": True, "fields": {}}
                },
                "prompt": "Can you take the shipment?",
                "fault_code_pattern": r"(?<![A-Za-z0-9])(Q)(\d)(\d)(?![A-Za-z0-9])",
            }
        }
    )

    mapped = keyword_map("t1", "partner_request", store)
    packaged = keyword_map("t1", "critical_field", store)

    assert mapped["take it"] == ("accept", True, {})
    assert mapped["cannot"] == ("decline", True, {})
    assert mapped["decline"] == ("decline", True, {})
    assert packaged["running"] == ("unit_running", True, {"unit": "running"})
    assert (
        published_pattern("t1", "partner_request", store)
        == r"(?<![A-Za-z0-9])(Q)(\d)(\d)(?![A-Za-z0-9])"
    )
    assert published_pattern("t2", "partner_request", store) is None


def test_question_row_rejects_unsupported_intents_validity_and_fields() -> None:
    store = MemoryRows(
        questions={
            (
                "t1",
                "critical_field",
            ): {
                "version": 1,
                "keywords": {
                    "cooling": {
                        "intent": "unit_running",
                        "valid": True,
                        "fields": {"unit": "running"},
                    },
                    "bogus": {"intent": "bogus_route", "valid": True, "fields": {}},
                    "nope": {"intent": "decline", "valid": True, "fields": {}},
                    "maybe": {"intent": "unknown", "valid": True, "fields": {}},
                    "ring": {"intent": "call_me", "valid": True, "fields": {}},
                    "wrong field": {
                        "intent": "unit_running",
                        "valid": True,
                        "fields": {"unit": "stopped"},
                    },
                    "extra field": {
                        "intent": "unit_running",
                        "valid": True,
                        "fields": {"unit": "running", "role": "admin"},
                    },
                    "missing field": {"intent": "unit_running", "valid": True, "fields": {}},
                    "running": {"intent": "bogus_route", "valid": True, "fields": {}},
                },
                "facility_answers": {
                    "take it": {"intent": "accept", "valid": True, "fields": {}},
                },
            },
            (
                "t1",
                "partner_request",
            ): {
                "version": 1,
                "keywords": {
                    "bogus": {"intent": "bogus_route", "valid": True, "fields": {}},
                    "cooling": {
                        "intent": "unit_running",
                        "valid": True,
                        "fields": {"unit": "running"},
                    },
                    "bad valid": {"intent": "accept", "valid": False, "fields": {}},
                    "bad field": {
                        "intent": "accept",
                        "valid": True,
                        "fields": {"dock": "3"},
                    },
                },
            },
        }
    )

    driver = keyword_map("t1", "critical_field", store)
    facility = keyword_map("t1", "partner_request", store)

    assert driver["cooling"] == ("unit_running", True, {"unit": "running"})
    assert driver["running"] == ("unit_running", True, {"unit": "running"})
    for rejected in (
        "bogus",
        "nope",
        "maybe",
        "ring",
        "wrong field",
        "extra field",
        "missing field",
        "take it",
    ):
        assert rejected not in driver
    for rejected in ("bogus", "cooling", "bad valid", "bad field"):
        assert rejected not in facility

    response = interpret.interpret_workflow(
        {"tenant_id": "t1", "policy_id": "critical_field", "reply": {"text": "bogus"}},
        enabled=False,
        keywords=driver,
    )["response"]
    assert response["intent"] == "clarify"
    assert response["valid"] is False


def test_a_published_fault_code_pattern_replaces_the_packaged_one() -> None:
    pattern = re.compile(r"(?<![A-Za-z0-9])(Q)(\d)(\d)(?![A-Za-z0-9])")
    token = fault_code_pattern.set(pattern)
    try:
        assert fault_code("code Q17", "t1", lambda _tenant, code: code == "Q17") == "Q17"
        assert fault_code("code E17", "t1", lambda _tenant, code: True) is None
    finally:
        fault_code_pattern.reset(token)


def test_question_version_is_pinned_from_the_active_row() -> None:
    client = FakeDynamoClient()
    write_versioned(
        client,
        "tenant",
        "t1",
        "QUESTION#partner_request",
        {"keywords": {"take it": {"intent": "accept", "valid": True, "fields": {}}}},
        version=3,
    )
    store = DynamoRows(client, "tenant")

    pins = version_pins("t1", config_version=1, store=store)

    assert pins.questions["partner_request"] == 3
    assert pins.questions["critical_field"] == 0
    assert store.questions("t1", "partner_request")["version"] == 3


def test_decision_model_is_platform_configuration() -> None:
    platform = {
        "domain": "sample_alarm",
        "version": 1,
        "status": "published",
        "calendar": "cal_24x7",
        "evidence": {"min_confidence": 0.5},
        "communication_profile": {"tone": "urgent", "locale": "en", "branding": "Sample Alarm"},
        "decision_model": {"min_confidence": 0.9, "data_egress_consent": False},
    }
    platform_part, section = split_config({**platform, "alarm_code": "A1"})

    validate_config_sections(
        platform_part,
        section,
        platform_schema=PLATFORM_SCHEMA,
        domain_schema=_domain_schema(),
        pack_id="sample_alarm",
    )

    assert "decision_model" not in section
    assert PlatformConfig.model_validate(platform_part).decision_model.min_confidence == 0.9


def test_an_unreadable_model_closes_proposers_only_when_a_table_is_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unreadable(*_args: object) -> dict:
        raise RuntimeError("table down")

    monkeypatch.setattr(
        "oerf.platform.tenancy.decision_model._override",
        unreadable,
    )
    monkeypatch.setenv("TENANT_TABLE_NAME", "tenant")
    closed = published_decision_model("t1", "cold_chain_excursion")
    monkeypatch.delenv("TENANT_TABLE_NAME")
    missing = published_decision_model("t1", "cold_chain_excursion")

    assert closed is not None
    assert closed.allow("jev", "critical_field") is False
    assert missing is None


def test_decision_model_rejects_unsupported_free_text_policies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic import ValidationError

    from oerf.platform.tenancy.config_resolver import ConfigInvalid

    with pytest.raises(ValidationError, match="partner_request"):
        DecisionModel(
            min_confidence=0.8,
            data_egress_consent=True,
            questions={
                "partner_request": QuestionDecision(
                    providers=ProviderFlags(jev=True, agentcore=True),
                    proposer_order=["jev", "agentcore"],
                )
            },
        )

    platform = {
        "domain": "sample_alarm",
        "version": 1,
        "status": "published",
        "calendar": "cal_24x7",
        "evidence": {"min_confidence": 0.5},
        "communication_profile": {"tone": "urgent", "locale": "en", "branding": "Sample Alarm"},
        "decision_model": {
            "min_confidence": 0.8,
            "data_egress_consent": True,
            "questions": {"partner_request": {"providers": {"jev": True}}},
        },
    }
    platform_part, section = split_config({**platform, "alarm_code": "A1"})
    with pytest.raises(ConfigInvalid):
        validate_config_sections(
            platform_part,
            section,
            platform_schema=PLATFORM_SCHEMA,
            domain_schema=_domain_schema(),
            pack_id="sample_alarm",
        )

    called = False

    def _boom(*_args: object) -> object:
        nonlocal called
        called = True
        raise AssertionError("unsupported policy must not invoke proposers")

    monkeypatch.setenv("JEV_API_KEY_PARAM", "/oerf/main/jev/api-key")
    monkeypatch.setenv("AGENTCORE_ENABLED", "true")
    monkeypatch.setattr(interpret, "_published_model", lambda _t, _d: _critical(True))
    monkeypatch.setattr(interpret, "_jev_classifier", lambda _k: _boom)
    monkeypatch.setattr(interpret, "_runtime_classifier", _boom)

    response = interpret.handler(
        {
            "workflow": {
                "tenant_id": "t1",
                "incident_id": "INC-2",
                "policy_id": "partner_request",
                "reply": {"text": "sorry, we have no room tonight"},
            }
        },
        None,
    )["response"]

    assert response == {"intent": "clarify", "valid": False, "fields": {}, "evidence_refs": []}
    assert called is False


def test_interpret_resolves_keywords_pattern_and_prompt_from_pinned_question_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeDynamoClient()
    write_versioned(
        client,
        "tenant",
        "t1",
        "QUESTION#critical_field",
        {
            "keywords": {
                "v1_word": {
                    "intent": "unit_running",
                    "valid": True,
                    "fields": {"unit": "running"},
                }
            },
            "prompt": "Pinned v1 prompt for driver.",
            "fault_code_pattern": r"(?<![A-Za-z0-9])(Q)(\d)(\d)(?![A-Za-z0-9])",
        },
        version=1,
    )
    write_versioned(
        client,
        "tenant",
        "t1",
        "QUESTION#critical_field",
        {
            "keywords": {
                "v2_word": {
                    "intent": "unit_running",
                    "valid": True,
                    "fields": {"unit": "running"},
                }
            },
            "prompt": "Newer v2 prompt for driver.",
            "fault_code_pattern": r"(?<![A-Za-z0-9])(Z)(\d)(\d)(?![A-Za-z0-9])",
        },
        version=2,
    )
    store = DynamoRows(client, "tenant")
    monkeypatch.setattr(
        "oerf.platform.tenancy.published.published_store_from_env",
        lambda: store,
    )
    monkeypatch.setenv("JEV_API_KEY_PARAM", "/oerf/main/jev/api-key")
    monkeypatch.delenv("AGENTCORE_ENABLED", raising=False)
    monkeypatch.setattr(
        interpret,
        "_tenant_policy",
        lambda tenant_id: EvidencePolicy(
            tenant_id=tenant_id,
            min_confidence=0.8,
            known_fault_codes=frozenset({"Q17", "Z17"}),
            source="tenant_config",
        ),
    )
    monkeypatch.setattr(interpret, "_jev_api_key", lambda: "k")
    monkeypatch.setattr(
        interpret,
        "_published_model",
        lambda _tenant_id, _domain: _critical(True),
    )

    sent: list[dict] = []

    class _Jev:
        def __call__(self, url: str, body: bytes, headers: object, timeout: float):
            sent.append(json.loads(body))
            reply = {
                "model": DEFAULT_MODEL,
                "answers": {
                    "reply": {"type": "choice", "choice": "unit_running", "confidence": 0.91}
                },
                "usage": {"input_tokens": 1, "output_tokens": 0},
            }
            return 200, json.dumps(reply).encode()

    original = interpret._jev_classifier

    def wrapped(knows):
        classifier = original(knows)
        classifier._send = _Jev()
        classifier._trace = lambda _metadata: None
        return classifier

    monkeypatch.setattr(interpret, "_jev_classifier", wrapped)

    # Keyword lookup respects the v1 pin even though v2 is active.
    v1_kw = interpret.handler(
        {
            "workflow": {
                "tenant_id": "t1",
                "incident_id": "INC-1",
                "policy_id": "critical_field",
                "published_versions": {"questions": {"critical_field": 1}},
                "reply": {"text": "v1_word"},
            }
        },
        None,
    )["response"]
    assert v1_kw["intent"] == "unit_running"
    assert v1_kw["valid"] is True
    assert sent == []

    # A keyword introduced in active v2 is not treated as a keyword on a v1-pinned incident.
    v2_on_v1 = interpret.handler(
        {
            "workflow": {
                "tenant_id": "t1",
                "incident_id": "INC-1",
                "policy_id": "critical_field",
                "published_versions": {"questions": {"critical_field": 1}},
                "reply": {"text": "v2_word"},
            }
        },
        None,
    )["response"]
    assert v2_on_v1["source"] == "jev"
    assert sent[-1]["state"]["asked"] == "Pinned v1 prompt for driver."

    # Pin 0 keeps packaged defaults even after v1 and v2 are published.
    v0_kw = interpret.handler(
        {
            "workflow": {
                "tenant_id": "t1",
                "incident_id": "INC-0",
                "policy_id": "critical_field",
                "published_versions": {"questions": {"critical_field": 0}},
                "reply": {"text": "v1_word"},
            }
        },
        None,
    )["response"]
    assert v0_kw["source"] == "jev"
    assert sent[-1]["state"]["asked"] != "Pinned v1 prompt for driver."

    # Free-text classification on the v1 pin sends v1's prompt and uses v1's fault-code pattern.
    v1_free = interpret.handler(
        {
            "workflow": {
                "tenant_id": "t1",
                "incident_id": "INC-1",
                "policy_id": "critical_field",
                "published_versions": {"questions": {"critical_field": 1}},
                "reply": {"text": "unit cooling, code Q17 and Z17"},
            }
        },
        None,
    )["response"]
    assert v1_free["valid"] is True
    assert v1_free["fields"] == {"fault_code": "Q17"}
    assert sent[-1]["state"]["asked"] == "Pinned v1 prompt for driver."


def test_agentcore_classifier_includes_published_question_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from oerf.platform.agent.agentcore import app, classifier
    from oerf.platform.cadence.jev_classifier import question_prompt_override

    seen: list[str] = []

    class _Agent:
        def __call__(self, prompt: str, **_kwargs: object):
            seen.append(prompt)
            return type(
                "_Result",
                (),
                {
                    "structured_output": {
                        "category": "answer",
                        "intent": "unit_running",
                        "fields": {},
                        "confidence": 0.9,
                    },
                    "stop_reason": "end_turn",
                },
            )()

    proposal = classifier.classify_reply(
        "still cooling",
        policy=EvidencePolicy(tenant_id="t1", min_confidence=0.8),
        agent=_Agent(),
        question_prompt="Custom prompt for reefer status",
    )

    assert proposal is not None
    assert "Custom prompt for reefer status" in seen[0]
    assert "<<<REPLY>>>" in seen[0]

    # App entrypoint forwards inputs.question_prompt to classifier.classify_reply.
    forwarded: list[str | None] = []
    monkeypatch.setattr(
        app,
        "_interpret_policy",
        lambda _t, _d: EvidencePolicy(tenant_id="t1", min_confidence=0.8),
    )
    monkeypatch.setattr(classifier, "build_agent", lambda: _Agent())

    def _capture(reply_text: object, *, policy=None, agent=None, question_prompt=None):
        forwarded.append(question_prompt)
        return {"category": "answer", "intent": "unit_running", "fields": {}, "confidence": 0.9}

    monkeypatch.setattr(classifier, "classify_reply", _capture)
    result = app.handle(
        {
            "tenant_id": "t1",
            "incident_id": "INC-1",
            "domain": "cold_chain_excursion",
            "task": "interpret",
            "inputs": {
                "reply_text": "still cooling",
                "question_prompt": "Custom prompt for reefer status",
            },
            "trace_id": "INC-1",
        }
    )
    assert result["fallback"] is False
    assert forwarded == ["Custom prompt for reefer status"]

    # _runtime_classifier includes inputs.question_prompt only when set.
    payloads: list[dict] = []

    class _RuntimeClient:
        def invoke_agent_runtime(self, **kwargs: object) -> dict:
            payloads.append(json.loads(kwargs["payload"]))
            body = {
                "status": "proposal",
                "fallback": False,
                "proposal": {
                    "category": "answer",
                    "intent": "unit_running",
                    "fields": {},
                    "confidence": 0.9,
                },
            }
            return {"response": json.dumps(body).encode()}

    monkeypatch.setenv("AGENT_RUNTIME_ARN", "arn:aws:bedrock-agentcore:us-east-1:1:runtime/test")
    monkeypatch.setattr("boto3.client", lambda *_a, **_kw: _RuntimeClient())
    token = question_prompt_override.set("Custom prompt for reefer status")
    try:
        interpret._runtime_classifier("t1", "INC-1", "still cooling", "critical_field")
    finally:
        question_prompt_override.reset(token)
    interpret._runtime_classifier("t1", "INC-1", "still cooling", "critical_field")

    assert payloads[0]["inputs"]["question_prompt"] == "Custom prompt for reefer status"
    assert "question_prompt" not in payloads[1]["inputs"]
