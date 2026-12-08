"""Pluggable decision-model providers for free-text reply classification (J9).

Interpret stays rule-owned: a provider only proposes a bounded ADR-042
classification, and ``validate_proposal`` decides whether it is accepted.

Built-in providers:

* ``none`` — no free-text model calls; buttons and keywords only.
* ``bedrock`` — AWS Bedrock AgentCore runtime (Nova Lite, stays inside AWS).
  Tenant ``decision_model`` rows refer to this provider as ``agentcore``.
* ``jev`` — TypeSafe Jev external decision model (off by default; requires
  ``JEV_API_KEY_PARAM`` and, when ``decision_model`` is published, tenant
  ``data_egress_consent``).

The default deployment provider is ``none`` when neither flag is set, or
``bedrock`` when ``AGENTCORE_ENABLED=true`` and Jev is not configured.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from oerf.platform.agent.jev import DEFAULT_ENDPOINT, DEFAULT_MODEL
from oerf.platform.tenancy.decision_model import FREE_TEXT_POLICIES

ProviderName = Literal["none", "bedrock", "jev"]
PROVIDERS: frozenset[str] = frozenset({"none", "bedrock", "jev"})
_ALIASES: dict[str, str] = {"agentcore": "bedrock"}

KnowsFaultCode = Callable[[str, str], bool]
ClassifierFn = Callable[[str, str, str, str | None], object]
Proposer = tuple[str, ClassifierFn]
ClassifierFactory = Callable[[KnowsFaultCode, bool], ClassifierFn | None]


class DecisionProvider(Protocol):
    """Contract for a pluggable free-text classification provider."""

    name: str
    source: str

    def is_configured(self) -> bool:
        """Whether this deployment has the settings required to call the provider."""

    def build_classifier(
        self,
        *,
        knows_fault_code: KnowsFaultCode,
        after_jev: bool = False,
    ) -> ClassifierFn | None:
        """Return a ``Classifier`` callable, or ``None`` when unavailable."""


def normalize_provider_name(name: str | None) -> str | None:
    """Normalize a provider or alias name, or return ``None`` when unrecognized."""

    if not isinstance(name, str):
        return None
    folded = name.strip().casefold()
    if not folded:
        return None
    canonical = _ALIASES.get(folded, folded)
    return canonical if canonical in PROVIDERS else None


def configured_provider_override() -> str | None:
    """Explicit ``DECISION_MODEL_PROVIDER`` deployment setting, or ``None`` when unset.

    An unrecognized non-empty value fails closed to ``"none"`` so a typo cannot
    silently route replies to an unintended provider.
    """

    raw = os.environ.get("DECISION_MODEL_PROVIDER", "").strip()
    if not raw:
        return None
    normalized = normalize_provider_name(raw)
    return normalized if normalized is not None else "none"


def provider_allowed_by_deployment(name: str) -> bool:
    """Whether ``DECISION_MODEL_PROVIDER`` permits ``name`` in this deployment."""

    canonical = normalize_provider_name(name)
    if canonical is None or canonical == "none":
        return False
    override = configured_provider_override()
    if override is None:
        return True
    if override == "none":
        return False
    if override == "bedrock":
        return canonical == "bedrock"
    # ``override == "jev"`` keeps Jev primary and permits Bedrock fallback when enabled.
    return canonical in {"jev", "bedrock"}


@dataclass(frozen=True)
class NoneProvider:
    """Disabled provider: never calls any model (buttons and keywords only)."""

    name: str = "none"
    source: str = ""

    def is_configured(self) -> bool:
        return False

    def build_classifier(
        self,
        *,
        knows_fault_code: KnowsFaultCode,
        after_jev: bool = False,
    ) -> ClassifierFn | None:
        del knows_fault_code, after_jev
        return None


@dataclass(frozen=True)
class BedrockProvider:
    """AWS Bedrock AgentCore classifier provider (stays inside AWS)."""

    name: str = "bedrock"
    source: str = "llm"
    factory: ClassifierFactory | None = None

    def is_configured(self) -> bool:
        if not provider_allowed_by_deployment(self.name):
            return False
        return os.environ.get("AGENTCORE_ENABLED", "false").strip().lower() == "true"

    def build_classifier(
        self,
        *,
        knows_fault_code: KnowsFaultCode,
        after_jev: bool = False,
    ) -> ClassifierFn | None:
        if not self.is_configured():
            return None
        if self.factory is not None:
            return self.factory(knows_fault_code, after_jev)
        from oerf.platform.cadence import interpret

        return interpret._agentcore_after_jev if after_jev else interpret._runtime_classifier


@dataclass(frozen=True)
class JevProvider:
    """TypeSafe Jev external decision-model provider (off by default).

    The API key is always referenced by SSM parameter name (``JEV_API_KEY_PARAM``),
    never stored in code or tenant configuration. Endpoint and model stay
    deployment settings.
    """

    name: str = "jev"
    source: str = "jev"
    factory: ClassifierFactory | None = None

    @staticmethod
    def model() -> str:
        return os.environ.get("JEV_MODEL", "").strip() or DEFAULT_MODEL

    @staticmethod
    def endpoint() -> str:
        return os.environ.get("JEV_ENDPOINT", "").strip() or DEFAULT_ENDPOINT

    @staticmethod
    def api_key_param() -> str:
        return os.environ.get("JEV_API_KEY_PARAM", "").strip()

    def is_configured(self) -> bool:
        if not provider_allowed_by_deployment(self.name):
            return False
        if not self.api_key_param():
            return False
        return self.endpoint().startswith("https://")

    def build_classifier(
        self,
        *,
        knows_fault_code: KnowsFaultCode,
        after_jev: bool = False,
    ) -> ClassifierFn | None:
        del after_jev
        if not self.is_configured():
            return None
        if self.factory is not None:
            return self.factory(knows_fault_code, False)
        from oerf.platform.cadence import interpret

        return interpret._jev_classifier(knows_fault_code)


class ProviderRegistry:
    """Registry of pluggable decision-model providers."""

    def __init__(self, providers: Sequence[DecisionProvider] = ()) -> None:
        self._providers: dict[str, DecisionProvider] = {}
        self._aliases: dict[str, str] = dict(_ALIASES)
        for provider in providers:
            self.register(provider)

    def register(self, provider: DecisionProvider, *, aliases: Sequence[str] = ()) -> None:
        key = provider.name.strip().casefold()
        if not key:
            raise ValueError("provider name must be non-empty")
        self._providers[key] = provider
        for alias in aliases:
            folded = alias.strip().casefold()
            if folded:
                self._aliases[folded] = key

    def get(self, name: str) -> DecisionProvider:
        folded = name.strip().casefold() if isinstance(name, str) else ""
        canonical = self._aliases.get(folded, folded)
        if canonical not in self._providers:
            raise KeyError(f"unknown decision provider {name!r}")
        return self._providers[canonical]

    def names(self) -> tuple[str, ...]:
        return tuple(self._providers)


def default_registry() -> ProviderRegistry:
    """Default registry with the built-in ``none``, ``bedrock``, and ``jev`` providers."""

    return ProviderRegistry((NoneProvider(), BedrockProvider(), JevProvider()))


def deployment_provider(registry: ProviderRegistry | None = None) -> str:
    """The effective primary deployment provider (``none``, ``bedrock``, or ``jev``)."""

    override = configured_provider_override()
    if override is not None:
        return override
    active = registry or default_registry()
    if active.get("jev").is_configured():
        return "jev"
    if active.get("bedrock").is_configured():
        return "bedrock"
    return "none"


def select_proposers(
    model: Any,
    policy_id: str | None,
    *,
    knows_fault_code: KnowsFaultCode,
    registry: ProviderRegistry | None = None,
) -> tuple[list[Proposer], bool]:
    """Resolve ordered proposers from deployment providers and tenant ``decision_model``."""

    active = registry or default_registry()
    supported = policy_id in FREE_TEXT_POLICIES
    if not supported:
        return [], False

    jev_provider = active.get("jev")
    bedrock_provider = active.get("bedrock")

    if model is None:
        # ADR-044 §8 / B5: Jev sends reply text outside AWS and is strictly opt-in
        # per tenant with recorded consent. Without a published decision_model,
        # Jev stays off while Bedrock AgentCore may follow the deployment flag.
        order = ["agentcore"]
        jev_allowed = False
        bedrock_allowed = bedrock_provider.is_configured()
        free_text = True
    else:
        order = list(model.order(policy_id))
        jev_allowed = jev_provider.is_configured() and bool(model.allow("jev", policy_id))
        bedrock_allowed = bedrock_provider.is_configured() and bool(
            model.allow("agentcore", policy_id)
        )
        free_text = bool(model.allow("jev", policy_id) or model.allow("agentcore", policy_id))

    proposers: list[Proposer] = []
    for name in order:
        if name == "jev" and jev_allowed:
            classifier = jev_provider.build_classifier(
                knows_fault_code=knows_fault_code, after_jev=False
            )
            if classifier is not None:
                proposers.append((jev_provider.source, classifier))
        elif name in {"agentcore", "bedrock"} and bedrock_allowed:
            classifier = bedrock_provider.build_classifier(
                knows_fault_code=knows_fault_code, after_jev=jev_allowed
            )
            if classifier is not None:
                proposers.append((bedrock_provider.source, classifier))
    return proposers, free_text
