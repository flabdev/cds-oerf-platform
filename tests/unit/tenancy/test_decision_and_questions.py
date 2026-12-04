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
