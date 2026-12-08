"""Per-tenant proposer settings on ``CONFIG#``.

The deployment can hold a Jev key and an AgentCore flag. A published
``decision_model`` decides which of those a tenant and a question may use.
The key itself stays in SSM.
"""

from __future__ import annotations

import os
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

#: Policies whose free-text proposals have a closed vocabulary and validator.
FREE_TEXT_POLICIES = frozenset({"critical_field"})


class ProviderFlags(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    jev: bool = False
    agentcore: bool = False


class QuestionDecision(BaseModel):
    """Which proposers one question may call, and in which order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    providers: ProviderFlags = Field(default_factory=ProviderFlags)
    proposer_order: list[str] = Field(default_factory=lambda: ["jev", "agentcore"])

    @field_validator("proposer_order")
    @classmethod
    def known_proposers(cls, value: list[str]) -> list[str]:
        allowed = {"jev", "agentcore"}
        if any(item not in allowed for item in value):
            raise ValueError("proposer_order must list jev and agentcore")
        return list(dict.fromkeys(value))


class DecisionModel(BaseModel):
    """Tenant settings for free-text proposers.

    When absent, Jev stays off (egress consent is opt-in per tenant) while
    Bedrock AgentCore may follow the deployment flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    min_confidence: float
    data_egress_consent: bool = False
    questions: dict[str, QuestionDecision] = Field(default_factory=dict)

    @field_validator("min_confidence")
    @classmethod
    def confidence_in_range(cls, value: float) -> float:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValueError("min_confidence must be a number from 0 to 1")
        if not 0 <= float(value) <= 1:
            raise ValueError("min_confidence must be a number from 0 to 1")
        return float(value)

    @field_validator("questions")
    @classmethod
    def supported_questions(
        cls, value: dict[str, QuestionDecision]
    ) -> dict[str, QuestionDecision]:
        unsupported = [policy for policy in value if policy not in FREE_TEXT_POLICIES]
        if unsupported:
            raise ValueError(
                f"free-text classification is not supported for policy {unsupported[0]!r}"
            )
        return value

    def allow(self, provider: str, policy_id: str | None) -> bool:
        """Whether this question may call ``provider``. Jev also needs egress consent."""

        if policy_id not in FREE_TEXT_POLICIES:
            return False
        question = self.questions.get(policy_id)
        if question is None:
            return False
        enabled = bool(getattr(question.providers, provider, False))
        if provider == "jev":
            return enabled and self.data_egress_consent
        return enabled

    def order(self, policy_id: str | None) -> list[str]:
        question = self.questions.get(policy_id or "")
        if question is None:
            return ["jev", "agentcore"]
        return list(question.proposer_order)

    @classmethod
    def closed(cls) -> DecisionModel:
        """No proposer. Used when a published model cannot be read."""

        return cls(min_confidence=0.8, data_egress_consent=False, questions={})


def published_decision_model(tenant_id: str, domain: str) -> DecisionModel | None:
    """The tenant's published model, or ``None`` when it has not set one.

    ``None`` keeps Jev off (no recorded egress consent) while allowing
    AgentCore to follow the deployment flag. A table that cannot be read closes
    every proposer.
    """

    table = os.environ.get("TENANT_TABLE_NAME", "").strip()
    try:
        document = _override(tenant_id, domain, table)
    except Exception:
        return DecisionModel.closed() if table else None
    raw = document.get("decision_model") if isinstance(document, dict) else None
    if not isinstance(raw, dict):
        return None
    try:
        return DecisionModel.model_validate(raw)
    except ValidationError:
        return DecisionModel.closed()


def _override(tenant_id: str, domain: str, table: str) -> dict[str, Any]:
    if table:
        import boto3

        from oerf.platform.tenancy.dynamo_config import DynamoConfigRepository

        repository = DynamoConfigRepository(boto3.client("dynamodb"), table)
    else:
        from oerf.platform.tenancy.config_resolver import FileConfigRepository

        repository = FileConfigRepository()
    document = repository.read_tenant_config(tenant_id, domain)
    return document if isinstance(document, dict) else {}
