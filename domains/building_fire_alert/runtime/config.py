"""Fire-domain configuration: the pack's section, typed for the fire handlers.

The platform resolves configuration generically (``get_config`` returns a
``ResolvedDocument`` with a ``platform`` part and a pack ``section``). Cold
chain adapts that into ``ResolvedConfig`` via ``as_cold_chain``. This module is
the fire pack's adapter: it validates the fire section and exposes the few
fields the fire steps read. It does not touch the cold-chain model.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from oerf.platform.tenancy.config_resolver import (
    ConfigInvalid,
    GenericTriggerConfig,
    ResolvedDocument,
)

FIRE_DOMAIN = "building_fire_alert"


class FireQuestionAnswer(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    intent: str
    label: str


class FireQuestion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    prompt: str
    answers: list[FireQuestionAnswer]


class FireAssessment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    search_radius_km: float
    max_candidates: int


class FireClosure(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    accounted_for_role: str
    dispositions: list[str]
    roll_call_roles: list[str] = Field(default_factory=lambda: ["resident"])


class FireEmergencyNumbers(BaseModel):
    """One country's emergency and fire numbers (K20 life-safety)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    emergency: str
    fire: str


class FireSafety(BaseModel):
    """The pack's per-country emergency numbers, resolved at FireContext."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    emergency_numbers: dict[str, FireEmergencyNumbers]

    def for_country(self, country: str | None) -> FireEmergencyNumbers | None:
        """The numbers for ``country``, else the ``default`` entry, else None."""

        code = (country or "").strip().upper()
        if code and code in self.emergency_numbers:
            return self.emergency_numbers[code]
        return self.emergency_numbers.get("default")


class FireConfig(BaseModel):
    """The fire pack's effective domain section for one tenant."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str
    domain: str
    version: int
    status: str
    trigger: dict[str, Any]
    generic_triggers: list[GenericTriggerConfig] = Field(default_factory=list)
    assessment: FireAssessment
    safety: FireSafety | None = None
    questions: dict[str, FireQuestion] = Field(default_factory=dict)
    closure: FireClosure
    cadence: dict[str, str]
    callback_roles: dict[str, str]
    callback: dict[str, Any]
    communication_profile: dict[str, Any]
    calendar: str
    channels: dict[str, Any]
    evidence: dict[str, Any]
    messaging: dict[str, Any]

    def question(self, question_id: str) -> FireQuestion | None:
        return self.questions.get(question_id)

    def cadence_policy(self, role: str, ask: str) -> str | None:
        return self.cadence.get(f"{role}.{ask}") or self.cadence.get("default")


def as_fire(document: ResolvedDocument) -> FireConfig:
    """Adapt a resolved fire pack into the typed fire model."""

    if document.domain != FIRE_DOMAIN:
        raise ConfigInvalid(f"domain {document.domain!r} has no fire adapter")
    try:
        return FireConfig.model_validate(
            {
                **document.platform.model_dump(exclude={"decision_model"}),
                **document.section,
                "tenant_id": document.tenant_id,
            }
        )
    except ValidationError as exc:
        raise ConfigInvalid(str(exc)) from exc
