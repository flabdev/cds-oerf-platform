"""Pluggable decision-model provider interface (J9): none, bedrock, and jev."""

from __future__ import annotations

import json
from dataclasses import dataclass

import pytest

from oerf.platform.agent.jev import DEFAULT_ENDPOINT, DEFAULT_MODEL
from oerf.platform.cadence import interpret
from oerf.platform.cadence.providers import (
    BedrockProvider,
    JevProvider,
    NoneProvider,
    ProviderRegistry,
    default_registry,
    deployment_provider,
    normalize_provider_name,
    select_proposers,
)
from oerf.platform.evidence.policy import EvidencePolicy
from oerf.platform.tenancy.decision_model import (
    DecisionModel,
    ProviderFlags,
    QuestionDecision,
)


def _knows(_tenant: str, _code: str) -> bool:
    return False


def test_default_provider_is_none_or_bedrock_never_jev_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DECISION_MODEL_PROVIDER", raising=False)
    monkeypatch.delenv("AGENTCORE_ENABLED", raising=False)
    monkeypatch.delenv("JEV_API_KEY_PARAM", raising=False)

    assert deployment_provider() == "none"
    assert NoneProvider().is_configured() is False
    assert NoneProvider().build_classifier(knows_fault_code=_knows) is None

    monkeypatch.setenv("AGENTCORE_ENABLED", "true")
    assert deployment_provider() == "bedrock"
    assert BedrockProvider().is_configured() is True
    assert JevProvider().is_configured() is False


def test_deployment_provider_override_enforces_none_bedrock_jev_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENTCORE_ENABLED", "true")
    monkeypatch.setenv("JEV_API_KEY_PARAM", "/oerf/dev/jev/api-key")

    monkeypatch.setenv("DECISION_MODEL_PROVIDER", "none")
    assert deployment_provider() == "none"
    assert BedrockProvider().is_configured() is False
    assert JevProvider().is_configured() is False

    monkeypatch.setenv("DECISION_MODEL_PROVIDER", "bedrock")
    assert deployment_provider() == "bedrock"
    assert BedrockProvider().is_configured() is True
    assert JevProvider().is_configured() is False

    monkeypatch.setenv("DECISION_MODEL_PROVIDER", "jev")
    assert deployment_provider() == "jev"
    assert JevProvider().is_configured() is True
    assert BedrockProvider().is_configured() is True

    # Unknown provider fails closed to none.
    monkeypatch.setenv("DECISION_MODEL_PROVIDER", "bogus_provider")
    assert deployment_provider() == "none"
    assert BedrockProvider().is_configured() is False
    assert JevProvider().is_configured() is False


def test_jev_provider_reads_deployment_settings_and_requires_https_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DECISION_MODEL_PROVIDER", raising=False)
    monkeypatch.delenv("JEV_MODEL", raising=False)
    monkeypatch.delenv("JEV_ENDPOINT", raising=False)
    monkeypatch.setenv("JEV_API_KEY_PARAM", "/oerf/dev/jev/api-key")

    provider = JevProvider()
    assert provider.model() == DEFAULT_MODEL
    assert provider.endpoint() == DEFAULT_ENDPOINT
    assert provider.is_configured() is True

    monkeypatch.setenv("JEV_MODEL", "jev-1.15.0")
    monkeypatch.setenv("JEV_ENDPOINT", "https://gateway.example.test/v1/systemone")
    assert provider.model() == "jev-1.15.0"
    assert provider.endpoint() == "https://gateway.example.test/v1/systemone"
    assert provider.is_configured() is True

    monkeypatch.setenv("JEV_ENDPOINT", "http://insecure.example.test/v1/systemone")
    assert provider.is_configured() is False


def test_registry_supports_aliases_and_custom_pluggable_provider() -> None:
    registry = default_registry()
    assert set(registry.names()) == {"none", "bedrock", "jev"}
    assert registry.get("agentcore") == registry.get("bedrock")
    assert normalize_provider_name("agentcore") == "bedrock"
    assert normalize_provider_name("unknown") is None

    @dataclass(frozen=True)
    class _StubProvider:
        name: str = "bedrock"
        source: str = "llm"

        def is_configured(self) -> bool:
            return True

        def build_classifier(self, *, knows_fault_code, after_jev: bool = False):
            del knows_fault_code, after_jev
            return lambda *_args: {
                "category": "answer",
                "intent": "unit_running",
                "fields": {},
                "confidence": 0.95,
            }

    custom = ProviderRegistry((NoneProvider(), _StubProvider(), JevProvider()))
    proposers, free_text = select_proposers(
        None,
        "critical_field",
        knows_fault_code=_knows,
        registry=custom,
    )
    assert free_text is True
    assert [source for source, _fn in proposers] == ["llm"]

    with pytest.raises(KeyError):
        custom.get("does_not_exist")


def test_interpret_handler_respects_decision_model_provider_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jev_calls: list[dict] = []
    bedrock_calls: list[str] = []

    class _Jev:
        def __call__(self, url: str, body: bytes, headers: object, timeout: float):
            jev_calls.append(json.loads(body))
            reply = {
                "model": DEFAULT_MODEL,
                "answers": {
                    "reply": {"type": "choice", "choice": "unit_running", "confidence": 0.91}
                },
                "usage": {"input_tokens": 1, "output_tokens": 0},
            }
            return 200, json.dumps(reply).encode()

    def _fake_bedrock(_t: str, _i: str, text: str, _p: str | None) -> dict:
        bedrock_calls.append(text)
        return {
            "category": "answer",
            "intent": "unit_running",
            "fields": {},
            "confidence": 0.92,
        }

    model = DecisionModel(
        min_confidence=0.8,
        data_egress_consent=True,
        questions={
            "critical_field": QuestionDecision(
                providers=ProviderFlags(jev=True, agentcore=True),
                proposer_order=["jev", "agentcore"],
            )
        },
    )

    monkeypatch.setenv("JEV_API_KEY_PARAM", "/oerf/dev/jev/api-key")
    monkeypatch.setenv("AGENTCORE_ENABLED", "true")
    monkeypatch.setattr(interpret, "_published_model", lambda _t, _d: model)
    monkeypatch.setattr(
        interpret,
        "_tenant_policy",
        lambda tenant_id: EvidencePolicy(
            tenant_id=tenant_id, min_confidence=0.8, source="tenant_config"
        ),
    )
    monkeypatch.setattr(interpret, "_jev_api_key", lambda: "k")
    monkeypatch.setattr(interpret, "_runtime_classifier", _fake_bedrock)

    original = interpret._jev_classifier

    def wrapped(knows):
        classifier = original(knows)
        classifier._send = _Jev()
        classifier._trace = lambda _metadata: None
        return classifier

    monkeypatch.setattr(interpret, "_jev_classifier", wrapped)

    event = {
        "workflow": {
            "tenant_id": "t1",
            "incident_id": "INC-1",
            "policy_id": "critical_field",
            "reply": {"text": "the compressor is cooling"},
        }
    }

    # Provider=none disables all free-text calls.
    monkeypatch.setenv("DECISION_MODEL_PROVIDER", "none")
    none_resp = interpret.handler(event, None)["response"]
    assert none_resp["intent"] == "clarify"
    assert jev_calls == []
    assert bedrock_calls == []

    # Provider=bedrock blocks Jev and routes to Bedrock AgentCore.
    monkeypatch.setenv("DECISION_MODEL_PROVIDER", "bedrock")
    bedrock_resp = interpret.handler(event, None)["response"]
    assert bedrock_resp["source"] == "llm"
    assert bedrock_resp["intent"] == "unit_running"
    assert jev_calls == []
    assert len(bedrock_calls) == 1

    # Provider=jev routes to Jev first.
    monkeypatch.setenv("DECISION_MODEL_PROVIDER", "jev")
    jev_resp = interpret.handler(event, None)["response"]
    assert jev_resp["source"] == "jev"
    assert jev_resp["intent"] == "unit_running"
    assert len(jev_calls) == 1

    # B5: with no published decision_model, Jev never runs even when provider=jev.
    monkeypatch.setattr(interpret, "_published_model", lambda _t, _d: None)
    unconsented = interpret.handler(event, None)["response"]
    assert unconsented["source"] == "llm"
    assert len(jev_calls) == 1
    assert len(bedrock_calls) == 2
