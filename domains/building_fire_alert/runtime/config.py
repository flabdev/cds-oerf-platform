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
    # S2: the roles and logical message names inbound uses for the reply path.
    # Defaults keep the fire behaviour when a pack omits them.
    answer_role: str = "resident"
    notify_role: str = "security"
    ack_message: str = "resident_ack"
    help_ack_message: str = "resident_help_ack"
    help_message: str = "security_help"
    safe_words: list[str] = Field(default_factory=list)
    security_role: str = "security"
    security_rollcall_message: str = "security_rollcall"
    security_ack_message: str = "security_ack"
    security_help_message: str = "security_help"
    security_help_role: str = "facility_manager"

    def reply_block(self) -> dict[str, Any]:
        """The reply fields stored on a roll-call correlation (S2)."""

        return {
            "answer_role": self.answer_role,
            "notify_role": self.notify_role,
            "ack_message": self.ack_message,
            "help_ack_message": self.help_ack_message,
            "help_message": self.help_message,
            # Empty by default (P2). A pack may still declare safe words; they
            # only ever apply to the resident answer role.
            "safe_words": list(self.safe_words),
        }

    def security_block(self) -> dict[str, Any]:
        """The reply fields for a security roll-call correlation (K29).

        ``answer_role`` is the guard; ``notify_role`` names who receives a
        security "Need help" (the escalation role), distinct from the resident
        help path. It carries no ``safe_words``; the security vocabulary is
        fixed in ``security_intent`` (P2).
        """

        return {
            "kind": "security",
            "answer_role": self.security_role,
            "notify_role": self.security_help_role,
            "ack_message": self.security_ack_message,
            "help_message": self.security_help_message,
        }


class FireEmergencyNumbers(BaseModel):
    """One country's emergency and fire numbers (K20 life-safety)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    emergency: str
    fire: str


class FireSafety(BaseModel):
    """The pack's per-country emergency numbers, resolved at FireContext.

    There is deliberately no ``default`` entry (M2): a missing country must not
    silently fall back to India's numbers. A life-safety notice for a country
    the pack does not cover carries no number and says "call your local
    emergency number" instead.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    emergency_numbers: dict[str, FireEmergencyNumbers]

    def for_country(self, country: str | None) -> FireEmergencyNumbers | None:
        """The numbers for this country, or ``None`` when the pack has none."""

        code = (country or "").strip().upper()
        if not code:
            return None
        return self.emergency_numbers.get(code)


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


def validate_publish(
    config: FireConfig,
    *,
    tenant_id: str,
    countries: frozenset[str],
    country_lookup_complete: bool = True,
) -> list[str]:
    """M2: refuse publication when a known building country has no number.

    If the country lookup fails, publish is allowed because runtime emits safe
    generic wording ("your local emergency number") and never guesses a number.
    """

    if not country_lookup_complete:
        # Runtime uses the safe no-number wording when country data is absent.
        return []
    safety = config.safety
    if safety is None:
        return ["fire configuration has no safety.emergency_numbers"]
    missing = sorted(
        country
        for country in countries
        if safety.for_country(country) is None
    )
    if not missing:
        return []
    return [
        "no emergency number for building country "
        f"{country}: add it to safety.emergency_numbers before publishing"
        for country in missing
    ]
