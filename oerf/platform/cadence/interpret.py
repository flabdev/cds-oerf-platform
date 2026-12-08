"""Map a resumed reply onto ``$.response``. Rules decide; the model proposes."""

from __future__ import annotations

import json
import math
import os
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from typing import Any, Protocol

from botocore.config import Config

from oerf.platform.evidence.policy import EvidencePolicy

Reply = tuple[str, bool, dict[str, str]]
MAX_REPLY_TEXT = 4_000
#: The numeric floor OERF-211 chose, matching the tenant evidence default
#: ``evidence.min_confidence``. A proposal below it is unusable and maps to
#: ``clarify``. ``None`` still fails closed, so a caller can refuse outright.
CLASSIFIER_CONFIDENCE_FLOOR: float | None = 0.8
#: Worst case for the AgentCore hop is ``2 * (1 + 10) = 22`` seconds, under the
#: 30-second Interpret Lambda. Values outside these bounds fall back to the
#: default so an environment override cannot outlive that budget.
_AGENTCORE_CONNECT_TIMEOUT = 1
_AGENTCORE_READ_TIMEOUT = 10
_AGENTCORE_MAX_ATTEMPTS = 2
#: Jev answers in well under a second. With Jev first, AgentCore gets one
#: attempt: tenant read (3 s) + key read (3 s) + Jev (3 s, at most 5 s) +
#: AgentCore (1 + 10 s) is 20 seconds, at most 22, under the 30-second Lambda.
_JEV_TIMEOUT = 3
_agentcore_attempt_cap: ContextVar[int | None] = ContextVar("agentcore_attempt_cap", default=None)
_classifier_domain: ContextVar[str] = ContextVar(
    "classifier_domain", default="cold_chain_excursion"
)
_policy_domain: ContextVar[str | None] = ContextVar("policy_domain", default=None)
CATEGORIES = frozenset({"answer", "decline", "help", "concern", "call-me", "unrelated"})
INTENTS = frozenset({"unit_running", "unit_stopped", "unknown", "decline", "call_me", "clarify"})
_PROPOSAL_KEYS = frozenset({"category", "intent", "fields", "confidence"})
_FIELD_KEYS = frozenset({"fault_code", "setpoint_temp_c"})


class Classifier(Protocol):
    """Injectable boundary for bounded free-text classification."""

    def __call__(
        self, tenant_id: str, incident_id: str, reply_text: str, policy_id: str | None
    ) -> object: ...


#: Driver diagnose (``critical_field``). A facility word is not a diagnosis.
_CRITICAL_FIELD: dict[str, Reply] = {
    "running": ("unit_running", True, {"unit": "running"}),
    "stopped": ("unit_stopped", True, {"unit": "stopped"}),
    "not sure": ("unknown", False, {}),
    "call me": ("call_me", False, {}),
}

#: Facility accept/decline (``partner_request``). A unit-status word is not an answer.
_PARTNER_REQUEST: dict[str, Reply] = {
    "accept": ("accept", True, {}),
    "accepted": ("accept", True, {}),
    "decline": ("decline", True, {}),
    "declined": ("decline", True, {}),
    "call me": ("call_me", False, {}),
}

_REPLIES_BY_POLICY: dict[str, dict[str, Reply]] = {
    "critical_field": _CRITICAL_FIELD,
    "partner_request": _PARTNER_REQUEST,
}

#: Every other policy keeps the combined map these two used to share.
_REPLIES: dict[str, Reply] = {**_CRITICAL_FIELD, **_PARTNER_REQUEST}

#: A named proposer. Interpret stamps the name on the response as ``source``.
Proposer = tuple[str, Classifier]

Consult = Callable[[str, str], dict[str, Any] | None]


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Replace the execution with the same document plus a validated response."""

    workflow = event.get("workflow")
    if not isinstance(workflow, dict):
        raise ValueError("interpret needs a workflow")
    tenant_id = workflow.get("tenant_id")
    reply = workflow.get("reply")
    text = reply.get("text") if isinstance(reply, dict) else None
    policy_id = workflow.get("policy_id")
    policy_id = policy_id if isinstance(policy_id, str) else None
    domain = workflow.get("domain")
    domain = (
        domain.strip()
        if isinstance(domain, str) and domain.strip()
        else "cold_chain_excursion"
    )
    model = (
        _published_model(tenant_id, domain) if isinstance(tenant_id, str) else None
    )
    registry = _provider_registry()
    jev_on, agentcore_on, _order, free_text = _proposers(model, policy_id, registry=registry)
    enabled = jev_on or agentcore_on
    question = _question(tenant_id if isinstance(tenant_id, str) else None, policy_id, workflow)
    keywords = question.keywords
    # Buttons and known words never call the model, so they never read the catalog.
    # Free-text classification is scoped to supported policies (critical_field).
    needs_proposer = (
        enabled
        and free_text
        and map_reply(text if isinstance(text, str) else None, policy_id, keywords) is None
    )
    needs_policy = needs_proposer and isinstance(tenant_id, str)
    if needs_policy:
        policy_domain_token = _policy_domain.set(domain)
        try:
            policy = _tenant_policy(tenant_id)
        finally:
            _policy_domain.reset(policy_domain_token)
    else:
        policy = None

    def knows_fault_code(checked: str, code: str) -> bool:
        return _policy_knows(policy, checked, code)

    # Order comes from the tenant model and pluggable provider registry. Each
    # proposal still goes through ``validate_proposal``. AgentCore gets one
    # attempt when Jev may also run.
    if needs_proposer:
        from oerf.platform.cadence.providers import select_proposers

        proposers, free_text = select_proposers(
            model,
            policy_id,
            knows_fault_code=knows_fault_code,
            registry=registry,
        )
    else:
        proposers = []
    floor = _floor_from_policy(policy)
    if model is not None:
        floor = model.min_confidence
    from oerf.platform.cadence.jev_classifier import (
        fault_code_pattern,
        question_prompt_override,
    )

    pattern_token = fault_code_pattern.set(_compile_pattern(question.fault_code_pattern))
    prompt_token = question_prompt_override.set(question.prompt or None)
    try:
        return interpret_workflow(
            workflow,
            enabled=enabled,
            proposers=proposers,
            confidence_floor=floor,
            knows_fault_code=knows_fault_code,
            keywords=keywords,
            free_text=free_text,
        )
    finally:
        fault_code_pattern.reset(pattern_token)
        question_prompt_override.reset(prompt_token)


def _published_model(tenant_id: str, domain: str):
    from oerf.platform.tenancy.decision_model import published_decision_model

    return published_decision_model(tenant_id, domain)


def _provider_registry():
    from oerf.platform.cadence.providers import default_registry

    return default_registry()


def _proposers(
    model: Any,
    policy_id: str | None,
    *,
    registry: Any = None,
) -> tuple[bool, bool, list[str], bool]:
    """Deployment providers, narrowed by a published decision model when one exists."""

    from oerf.platform.tenancy.decision_model import FREE_TEXT_POLICIES

    active = registry or _provider_registry()
    jev_on = active.get("jev").is_configured()
    agentcore_on = active.get("bedrock").is_configured()
    supported = policy_id in FREE_TEXT_POLICIES
    if model is None:
        # ADR-044 §8 / B5: no published decision_model means Jev stays off;
        # AgentCore (inside AWS) may follow the deployment flag.
        return False, agentcore_on, ["agentcore"], supported
    if not supported:
        return False, False, [], False
    return (
        jev_on and model.allow("jev", policy_id),
        agentcore_on and model.allow("agentcore", policy_id),
        model.order(policy_id),
        model.allow("jev", policy_id) or model.allow("agentcore", policy_id),
    )


def _pinned_question_version(workflow: Mapping[str, Any], policy_id: str | None) -> int | None:
    """The incident's pinned QUESTION version for ``policy_id``, or ``None`` when unpinned."""

    if not policy_id:
        return None
    pins = workflow.get("published_versions")
    if not isinstance(pins, Mapping):
        return None
    questions = pins.get("questions")
    if not isinstance(questions, Mapping):
        return None
    version = questions.get(policy_id)
    if isinstance(version, bool) or not isinstance(version, int) or version < 0:
        return None
    return version


def _question(
    tenant_id: str | None,
    policy_id: str | None,
    workflow: Mapping[str, Any],
):
    from oerf.platform.tenancy.published import published_store_from_env
    from oerf.platform.tenancy.questions import resolve_question

    try:
        store = published_store_from_env()
    except Exception:
        store = None
    return resolve_question(
        tenant_id,
        policy_id,
        store,
        version=_pinned_question_version(workflow, policy_id),
    )


def _compile_pattern(pattern: str | None):
    import re

    if pattern is None:
        return None
    try:
        return re.compile(pattern)
    except re.error:
        return None


def _jev_enabled() -> bool:
    return _provider_registry().get("jev").is_configured()


def _agentcore_enabled() -> bool:
    return _provider_registry().get("bedrock").is_configured()


def _agentcore_after_jev(
    tenant_id: str, incident_id: str, reply_text: str, policy_id: str | None,
    *, domain: str = "cold_chain_excursion",
) -> object:
    """AgentCore with one attempt, so the cascade stays inside the Lambda budget."""

    token = _agentcore_attempt_cap.set(1)
    try:
        return _runtime_classifier(tenant_id, incident_id, reply_text, policy_id)
    finally:
        _agentcore_attempt_cap.reset(token)


def _jev_classifier(knows_fault_code: Callable[[str, str], bool]) -> Classifier:
    """The Jev classifier for this invocation, with the tenant catalog check."""

    from oerf.platform.agent.jev import DEFAULT_ENDPOINT, DEFAULT_MODEL
    from oerf.platform.cadence.jev_classifier import JevReplyClassifier

    return JevReplyClassifier(
        api_key=_jev_api_key,
        knows_fault_code=knows_fault_code,
        model=os.environ.get("JEV_MODEL", "").strip() or DEFAULT_MODEL,
        endpoint=os.environ.get("JEV_ENDPOINT", "").strip() or DEFAULT_ENDPOINT,
        timeout=float(_bounded_int("JEV_TIMEOUT_SECONDS", _JEV_TIMEOUT, low=1, high=5)),
    )


_jev_key_cache: dict[str, str] = {}


def _jev_api_key() -> str:
    """The Jev key from the SecureString ``JEV_API_KEY_PARAM`` names, cached per process.

    A failed or empty read raises and is not cached, so Interpret clarifies and
    the next invocation reads SSM again.
    """

    name = os.environ.get("JEV_API_KEY_PARAM", "").strip()
    if not name:
        raise RuntimeError("JEV_API_KEY_PARAM is not set")
    cached = _jev_key_cache.get(name)
    if cached:
        return cached
    import boto3

    response = boto3.client("ssm", config=ssm_client_config()).get_parameter(
        Name=name, WithDecryption=True
    )
    value = (response.get("Parameter") or {}).get("Value")
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError("the Jev API key parameter is empty")
    _jev_key_cache[name] = value.strip()
    return _jev_key_cache[name]


def ssm_client_config() -> Config:
    """One short read for the Jev key, inside the Interpret budget."""

    return Config(
        connect_timeout=1,
        read_timeout=2,
        retries={"max_attempts": 1, "mode": "standard"},
    )


def interpret_workflow(
    workflow: dict[str, Any],
    *,
    enabled: bool,
    classify: Classifier | None = None,
    proposers: Sequence[Proposer] = (),
    confidence_floor: float | None = CLASSIFIER_CONFIDENCE_FLOOR,
    knows_fault_code: Callable[[str, str], bool] | None = None,
    keywords: Mapping[str, Reply] | None = None,
    free_text: bool | None = None,
) -> dict[str, Any]:
    """Map known words deterministically; validate any free-text proposal.

    ``proposers`` are tried in order (see ``_classify_reply``). ``classify`` is
    shorthand for a single ``llm`` proposer.
    """

    reply = workflow.get("reply")
    text = reply.get("text") if isinstance(reply, dict) else None
    policy_id = workflow.get("policy_id")
    policy_id = policy_id if isinstance(policy_id, str) else None
    mapped = map_reply(text if isinstance(text, str) else None, policy_id, keywords)
    if mapped is not None:
        intent, valid, fields = mapped
        response: dict[str, Any] = {
            "intent": intent,
            "valid": valid,
            "fields": fields,
            "evidence_refs": [],
        }
    else:
        if classify is not None:
            proposers = [*proposers, ("llm", classify)]
        response = _classify_reply(
            workflow,
            text,
            policy_id,
            enabled=enabled,
            proposers=proposers,
            confidence_floor=confidence_floor,
            knows_fault_code=knows_fault_code,
            free_text=free_text,
        )
    updated = dict(workflow)
    updated["response"] = response
    return updated


def map_reply(
    text: str | None,
    policy_id: str | None = None,
    keywords: Mapping[str, Reply] | None = None,
) -> Reply | None:
    """A known button or keyword for this policy, or ``None`` when it is not."""

    if text is None:
        return None
    folded = " ".join(text.strip().casefold().replace("_", " ").split())
    if not folded:
        return None
    if keywords is not None:
        return keywords.get(folded)
    named = policy_id.strip() if isinstance(policy_id, str) else ""
    return _REPLIES_BY_POLICY.get(named, _REPLIES).get(folded)


def _classify_reply(
    workflow: dict[str, Any],
    text: object,
    policy_id: str | None,
    *,
    enabled: bool,
    proposers: Sequence[Proposer],
    confidence_floor: float | None,
    knows_fault_code: Callable[[str, str], bool] | None,
    free_text: bool | None = None,
) -> dict[str, Any]:
    """Try each proposer in order until one is not unsure; the rules decide.

    A proposer that raises, or whose confidence is missing or below the floor,
    hands over to the next one. A confident proposal stops the cascade even
    when it clarifies (a confident ``decline`` is not re-asked). The response
    carries the deciding proposer as ``source``. When every proposer fails,
    the reply clarifies.
    """

    # Free-text classification is scoped to supported policies (critical_field).
    from oerf.platform.tenancy.decision_model import FREE_TEXT_POLICIES

    allowed = policy_id in FREE_TEXT_POLICIES and (free_text is None or free_text)
    if not allowed:
        return _clarification()
    tenant_id, incident_id = workflow.get("tenant_id"), workflow.get("incident_id")
    if (
        not isinstance(text, str)
        or not text.strip()
        or len(text) > MAX_REPLY_TEXT
        or not enabled
        or not proposers
        or not isinstance(tenant_id, str)
        or not tenant_id.strip()
        or not isinstance(incident_id, str)
        or not incident_id.strip()
    ):
        return _clarification()
    decided: dict[str, Any] | None = None
    for source, classify in proposers:
        domain = workflow.get("domain")
        effective_domain = (
            domain.strip() if isinstance(domain, str) and domain.strip() else "cold_chain_excursion"
        )
        token = _classifier_domain.set(effective_domain)
        policy_domain_token = _policy_domain.set(effective_domain)
        try:
            proposal = classify(tenant_id, incident_id, text, policy_id)
        except Exception:  # noqa: BLE001 - failures never fail the engagement
            continue
        finally:
            _classifier_domain.reset(token)
            _policy_domain.reset(policy_domain_token)
        decided = validate_proposal(
            proposal,
            tenant_id=tenant_id,
            confidence_floor=confidence_floor,
            knows_fault_code=knows_fault_code,
        )
        decided["source"] = source
        if not is_unsure(decided, confidence_floor):
            return decided
    return decided if decided is not None else _clarification()


def is_unsure(response: Mapping[str, Any], confidence_floor: float | None) -> bool:
    """Whether a validated response should hand over to the next proposer.

    Only a rejected proposal whose confidence is missing or below a usable
    floor is unsure. Without a usable floor every proposal is rejected anyway,
    so asking another model would only spend time.
    """

    if response.get("valid") is True:
        return False
    if not _finite_number(confidence_floor) or not 0 <= confidence_floor <= 1:
        return False
    confidence = response.get("confidence")
    return not _finite_number(confidence) or confidence < confidence_floor


def validate_proposal(
    proposal: object,
    *,
    tenant_id: str,
    confidence_floor: float | None,
    knows_fault_code: Callable[[str, str], bool] | None = None,
) -> dict[str, Any]:
    """Validate untrusted output. The model never supplies the final ``valid`` flag."""

    category = proposal.get("category") if isinstance(proposal, Mapping) else None
    safe_category = category if isinstance(category, str) and category in CATEGORIES else None
    raw_confidence = proposal.get("confidence") if isinstance(proposal, Mapping) else None
    confidence = (
        raw_confidence if _finite_number(raw_confidence) and 0 <= raw_confidence <= 1 else None
    )
    fallback = _clarification(safe_category, confidence)
    if not isinstance(proposal, Mapping) or set(proposal) != _PROPOSAL_KEYS:
        return fallback
    intent, fields = proposal.get("intent"), proposal.get("fields")
    if (
        safe_category is None
        or not isinstance(intent, str)
        or intent not in INTENTS
        or confidence is None
        or not _finite_number(confidence_floor)
        or not 0 <= confidence_floor <= 1
        or confidence < confidence_floor
        or not isinstance(fields, Mapping)
        or not set(fields).issubset(_FIELD_KEYS)
        or not _valid_fields(fields, tenant_id, knows_fault_code)
    ):
        return fallback
    # ``critical_field`` accepts a unit answer or a callback. A decline proposal
    # is not a diagnosis, so it clarifies instead of taking the answer path.
    expected = {
        "answer": {"unit_running", "unit_stopped", "unknown"},
        "call-me": {"call_me"},
    }
    if intent not in expected.get(safe_category, set()):
        return fallback
    return {
        "category": safe_category,
        "intent": intent,
        "valid": True,
        "fields": dict(fields),
        "confidence": confidence,
        "evidence_refs": [],
    }


def _valid_fields(
    fields: Mapping[str, Any],
    tenant_id: str,
    knows_fault_code: Callable[[str, str], bool] | None,
) -> bool:
    fault_code = fields.get("fault_code")
    if fault_code is not None:
        if not isinstance(fault_code, str) or not fault_code.strip() or knows_fault_code is None:
            return False
        try:
            if not knows_fault_code(tenant_id, fault_code):
                return False
        except Exception:  # noqa: BLE001 - unreadable tenant policy fails closed
            return False
    value = fields.get("setpoint_temp_c")
    return value is None or _finite_number(value)


def _finite_number(value: object) -> bool:
    """Accept finite JSON numbers, including very large Python integers safely."""

    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, ValueError):
        return False


def _clarification(category: str | None = None, confidence: float | None = None) -> dict[str, Any]:
    response: dict[str, Any] = {
        "intent": "clarify",
        "valid": False,
        "fields": {},
        "evidence_refs": [],
    }
    if category is not None:
        response["category"] = category
    if confidence is not None:
        response["confidence"] = confidence
    return response


def _floor_from_policy(policy: EvidencePolicy | None) -> float | None:
    """The tenant ``evidence.min_confidence``, or ``None`` when it cannot be read.

    ``None`` fails closed in ``validate_proposal``. A fallback policy is not a
    tenant choice, so it does not widen acceptance down to the packaged 0.8.
    """

    if policy is None or policy.source != "tenant_config":
        return None
    value = policy.min_confidence
    if not _finite_number(value) or not 0 <= float(value) <= 1:
        return None
    return float(value)


def _policy_knows(policy: EvidencePolicy | None, tenant_id: str, code: str) -> bool:
    """True only when this invocation's tenant catalog contains ``code``.

    A missing policy, a different tenant, or a reader error is unverified.
    """

    if policy is None or policy.tenant_id != tenant_id:
        return False
    try:
        return bool(policy.knows_fault_code(code))
    except Exception:  # noqa: BLE001 - an unreadable catalog fails closed
        return False


def _tenant_policy(tenant_id: str, domain: str | None = None) -> EvidencePolicy | None:
    """Read one tenant's evidence policy, or ``None`` when that read cannot be trusted."""

    table = os.environ.get("TENANT_TABLE_NAME", "").strip()
    if not table or not tenant_id.strip():
        return None
    try:
        import boto3

        from oerf.platform.evidence.policy import dynamo_readers, resolve_policy

        tenant_reader, config_reader = dynamo_readers(
            boto3.client("dynamodb", config=tenant_client_config()), table
        )
        return resolve_policy(
            tenant_id, tenant=tenant_reader, config=config_reader,
            domain=domain or _policy_domain.get() or "cold_chain_excursion",
        )
    except Exception:  # noqa: BLE001 - an unreadable tenant config fails closed
        return None


def tenant_client_config() -> Config:
    """One short read. Added to the AgentCore budget, the worst case stays under 30 seconds."""

    return Config(
        connect_timeout=1,
        read_timeout=2,
        retries={"max_attempts": 1, "mode": "standard"},
    )


def agentcore_client_config() -> Config:
    """Bound ``InvokeAgentRuntime`` so a hang returns before the Lambda is killed."""

    return Config(
        connect_timeout=_bounded_int(
            "AGENTCORE_CONNECT_TIMEOUT", _AGENTCORE_CONNECT_TIMEOUT, low=1, high=2
        ),
        read_timeout=_bounded_int(
            "AGENTCORE_READ_TIMEOUT", _AGENTCORE_READ_TIMEOUT, low=1, high=10
        ),
        retries={"max_attempts": _agentcore_attempts(), "mode": "standard"},
    )


def _agentcore_attempts() -> int:
    attempts = _bounded_int("AGENTCORE_MAX_ATTEMPTS", _AGENTCORE_MAX_ATTEMPTS, low=1, high=2)
    cap = _agentcore_attempt_cap.get()
    return attempts if cap is None else min(attempts, cap)


def _bounded_int(name: str, default: int, *, low: int, high: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    if value < low or value > high:
        return default
    return value


def _runtime_classifier(
    tenant_id: str, incident_id: str, reply_text: str, policy_id: str | None,
    *, domain: str | None = None,
) -> object:
    """Invoke the classifier with only the bounded reply and routing context."""

    del policy_id  # policy remains caller-side context; only reply_text is classifier input
    arn = os.environ.get("AGENT_RUNTIME_ARN", "").strip()
    if not arn:
        raise RuntimeError("classifier runtime is not configured")
    import boto3

    from oerf.platform.cadence.jev_classifier import question_prompt_override

    inputs: dict[str, Any] = {"reply_text": reply_text}
    prompt = question_prompt_override.get()
    if isinstance(prompt, str) and prompt.strip():
        inputs["question_prompt"] = prompt.strip()
    payload = {
        "tenant_id": tenant_id,
        "incident_id": incident_id,
        "domain": domain if domain is not None else _classifier_domain.get(),
        "task": "interpret",
        "inputs": inputs,
        "trace_id": incident_id,
    }
    prefix = os.environ.get("AGENT_SESSION_PREFIX", "oerf-interpret").strip() or "oerf-interpret"
    session = f"{prefix}-{incident_id}".ljust(33, "0")
    response = boto3.client(
        "bedrock-agentcore", config=agentcore_client_config()
    ).invoke_agent_runtime(
        agentRuntimeArn=arn,
        runtimeSessionId=session[:100],
        payload=json.dumps(payload).encode("utf-8"),
        contentType="application/json",
    )
    raw = response.get("response")
    if hasattr(raw, "read"):
        raw = raw.read()
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("classifier returned no result")
    result = json.loads(raw)
    if not isinstance(result, dict) or result.get("fallback"):
        # The documented fallback (missing, malformed, blocked, or unusable).
        raise ValueError("classifier returned no usable proposal")
    proposal = result.get("proposal")
    if not isinstance(proposal, dict):
        raise ValueError("classifier returned no proposal")
    return proposal
