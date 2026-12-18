"""Building fire alert step handlers (K20).

These are the fire pack's own step behaviours. They reuse the platform's ports
(incident store, step results, resources, reports, clock) but own their state
graph and decisions, so cold chain is untouched. Step names are ``Fire*`` and
registered in the same ``HANDLERS`` map as the cold-chain steps.

The flow mirrors the seven stages:

``FireOpen`` -> ``FireContext`` -> ``FireBroadcast`` (roll call) -> ``FireAssess``
(nearest assembly point / fire station) -> ``FireCoordinate`` -> ``FireAct`` ->
``FireVerify`` -> ``FireRecordAccounted`` -> ``FireBeginDisposition`` ->
``FireGenerateReport`` -> ``FireClose``, with ``FireNoResponse``,
``FireRecordFailure``, ``FireEscalate`` and ``FireCancel`` as the exits.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from oerf.platform.agent.carriers import (
    WorkflowStep,
    apply,
    decision,
    field,
    mapping,
    text,
)
from oerf.platform.agent.context import (
    MissingStepInput,
    StepDependencies,
    StepError,
    incident_for,
)
from oerf.platform.agent.envelope import StepEnvelope
from oerf.platform.agent.handlers import _replay, handles
from oerf.platform.channels.broadcast import RollCall
from oerf.platform.rules.geo import GeoPoint, rank_by_distance

FIRE_DOMAIN = "building_fire_alert"
#: The roll-call broadcast id is stable per incident so a retry replays it.
BROADCAST_ID = "roll-call"
#: The security roll-call broadcast id (K29); distinct from the resident one.
SECURITY_BROADCAST_ID = "security-roll-call"


def _fire_config(envelope: StepEnvelope, dependencies: StepDependencies) -> Any:
    """The pinned fire config for this incident, or a live resolve for local runs."""

    incident = incident_for(envelope, dependencies)
    snapshot = incident.config_snapshot
    if snapshot:
        return snapshot
    from oerf.platform.tenancy.config_resolver import get_config

    return get_config(incident.tenant_id, FIRE_DOMAIN, repository=dependencies.config)


def _section(config: Any, key: str, default: Any = None) -> Any:
    if isinstance(config, Mapping):
        return config.get(key, default)
    return getattr(config, key, default)


def _ranked_resources(
    envelope: StepEnvelope, dependencies: StepDependencies, config: Any
) -> list[dict[str, Any]]:
    """Nearest assembly point / fire station from the trigger location."""

    if dependencies.resources is None:
        return []
    rows = dependencies.resources.list_resources(envelope.tenant_id)
    workflow = envelope.workflow
    trigger = mapping(workflow, "trigger") or mapping(envelope.context, "trigger") or {}
    location = mapping(trigger, "location") or {}
    lat = _finite(field(trigger, "latitude"))
    lon = _finite(field(trigger, "longitude"))
    if lat is None:
        lat = _finite(field(location, "latitude"))
    if lon is None:
        lon = _finite(field(location, "longitude"))
    assessment = _section(config, "assessment", {}) or {}
    radius = _finite(_section(assessment, "search_radius_km", None))
    limit = _section(assessment, "max_candidates", None)
    if lat is None or lon is None:
        return [dict(row) for row in rows]
    ranked = rank_by_distance(
        GeoPoint(lat=lat, lon=lon),
        [dict(row) for row in rows],
        radius_km=radius,
        limit=int(limit) if isinstance(limit, int) and limit > 0 else None,
    )
    return [dict(item.resource) for item in ranked]


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _now(dependencies: StepDependencies) -> str:
    return dependencies.now().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@handles("FireOpen")
def fire_open(envelope: StepEnvelope, dependencies: StepDependencies) -> StepEnvelope:
    """Confirm the fire incident is OPEN and pin its configuration."""

    replay = _replay(envelope, dependencies)
    if replay is not None:
        return replay
    workflow = dict(envelope.workflow)
    # N3: FireOpen may receive legacy/manual starts that predate ingest pins.
    # Seed the key before any later ASL router task selects it with .$.
    workflow.setdefault("published_versions", {})
    incident = incident_for(envelope, dependencies)
    if incident.state != "OPEN":
        raise StepError(
            f"incident {incident.incident_id} is {incident.state}; FireOpen needs OPEN"
        )
    config = _fire_config(envelope, dependencies)
    workflow["opened_at"] = incident.opened_at
    workflow["domain"] = FIRE_DOMAIN
    workflow["config_version"] = _section(config, "version", incident.config_version)
    workflow["config_snapshot"] = dict(config) if isinstance(config, Mapping) else None
    outcome = decision(
        "fire.open.record_incident",
        config=_pinned(config, incident),
        inputs={"shipment_id": envelope.shipment_id, "reason": incident.reason},
        status="open",
    )
    return apply(
        WorkflowStep(
            step=envelope.step,
            workflow=workflow,
            decision=outcome,
            result={"status": "open"},
            incident_state="OPEN",
            current_stage="OPEN",
        ),
        envelope,
        dependencies,
    )


def _pinned(config: Any, incident: Any) -> Any:
    """A ``PinnedConfig``-like object for decision provenance, without re-reading."""

    from oerf.platform.agent.context import PinnedConfig
    from oerf.platform.tenancy.config_resolver import ResolvedConfig

    if isinstance(config, ResolvedConfig):
        return PinnedConfig(resolved=config, version=incident.config_version)
    # Fire config is a plain mapping; provenance only needs the version/source.
    return _FireProvenance(version=incident.config_version)


class _FireProvenance:
    """Minimal ``provenance()`` provider for the fire decisions."""

    def __init__(self, *, version: int | None) -> None:
        self._version = version

    def provenance(self) -> dict[str, Any]:
        return {"config_version": self._version, "config_source": "pinned_snapshot"}


@handles("FireContext")
def fire_context(envelope: StepEnvelope, dependencies: StepDependencies) -> StepEnvelope:
    """Assemble the fire context: building, trigger, resources, question."""

    replay = _replay(envelope, dependencies)
    if replay is not None:
        return replay
    workflow = dict(envelope.workflow)
    trigger = mapping(workflow, "trigger") or mapping(envelope.context, "trigger") or {}
    incident = incident_for(envelope, dependencies)
    config = _fire_config(envelope, dependencies)
    building = mapping(workflow, "shipment") or mapping(envelope.context, "shipment") or {}
    safety = _safety_numbers(config, building, envelope.tenant_id) or {}
    # M2: with no entry for the building's country there is no number to name.
    # The message must not carry another country's number, so a no-number phrase
    # ("your local emergency number") is used instead. The pack may override it
    # through ``safety.no_numbers``.
    no_numbers = _no_numbers_phrase(config)
    context = {
        "building": building,
        "building_name": _building_name(building, envelope.shipment_id),
        "trigger": trigger,
        "assessment": _section(config, "assessment", {}),
        "questions": _section(config, "questions", {}),
        "resources": _ranked_resources(envelope, dependencies, config),
        "domain": FIRE_DOMAIN,
        # Always present so the ASL fact path resolves. A missing number is the
        # no-number phrase, never an empty slot and never another country's code.
        "safety": {
            "emergency": safety.get("emergency") or no_numbers,
            "fire": safety.get("fire") or no_numbers,
            "country": safety.get("country", ""),
            "has_numbers": bool(safety.get("emergency") or safety.get("fire")),
        },
    }
    workflow["context"] = context
    outcome = decision(
        "fire.gather_context",
        config=_pinned(config, incident),
        inputs={"reason": incident.reason},
    )
    return apply(
        WorkflowStep(
            step=envelope.step,
            workflow=workflow,
            context=context,
            decision=outcome,
            incident_state="ALERTING",
            current_stage="ALERTING",
        ),
        envelope,
        dependencies,
    )


@handles("FireBroadcast")
def fire_broadcast(envelope: StepEnvelope, dependencies: StepDependencies) -> StepEnvelope:
    """Open the roll call: broadcast the alert to every listed recipient.

    The broadcast itself is sent by the channel router through the shared
    ``EngagementBroadcast`` path. This step records the recipient list and the
    deadline on the workflow so the roll-call state is durable and reviewable.
    """

    replay = _replay(envelope, dependencies)
    if replay is not None:
        return replay
    workflow = dict(envelope.workflow)
    incident = incident_for(envelope, dependencies)
    config = _fire_config(envelope, dependencies)
    recipients = _roll_call_recipients(envelope, dependencies, config)
    if not recipients:
        raise MissingStepInput("FireBroadcast needs at least one roll-call recipient")
    deadline = _deadline(workflow, config)
    deadline_at = _deadline_at(dependencies, config)
    roll_call = RollCall(
        tenant_id=envelope.tenant_id,
        incident_id=envelope.incident_id,
        broadcast_id=BROADCAST_ID,
        recipients=tuple(item["recipient_id"] for item in recipients),
        deadline=deadline_at,
        escalation_list=("security", "fire_brigade"),
    )
    if dependencies.roll_calls is not None:
        try:
            dependencies.roll_calls.create(roll_call)
        except ValueError as exc:
            # A retry reads the already-created aggregate; it never opens a
            # second broadcast id for the incident.
            if "already exists" not in str(exc):
                raise
    context = mapping(workflow, "context") or {}
    safety_context = mapping(context, "safety") or {}
    has_numbers = safety_context.get("has_numbers") is True
    security_recipients = _contacts_for_roles(
        envelope, dependencies, _security_roles(config)
    )
    security_reply = _security_reply_block(config)
    notify_role = str(security_reply.get("notify_role") or "facility_manager")
    if dependencies.roll_calls is not None and security_recipients:
        security_roll_call = RollCall(
            tenant_id=envelope.tenant_id,
            incident_id=envelope.incident_id,
            broadcast_id=SECURITY_BROADCAST_ID,
            recipients=tuple(item["recipient_id"] for item in security_recipients),
            deadline=deadline_at,
            escalation_list=(notify_role,),
        )
        try:
            dependencies.roll_calls.create(security_roll_call)
        except ValueError as exc:
            if "already exists" not in str(exc):
                raise
    workflow["roll_call"] = {
        "broadcast_id": BROADCAST_ID,
        "recipients": [dict(item) for item in recipients],
        "reply": _roll_call_reply_block(config),
        "security_recipients": [dict(item) for item in security_recipients],
        "security_broadcast_id": SECURITY_BROADCAST_ID,
        "security_message": _security_rollcall_message(config),
        "security_reply": security_reply,
        "deadline": deadline_at.isoformat(),
        "message": "resident_alert" if has_numbers else "resident_alert_no_numbers",
        "reminder_message": (
            "resident_reminder" if has_numbers else "resident_reminder_no_numbers"
        ),
        "reminder_due_at": _reminder_due_at(config, from_at=dependencies.now()),
        "responses": {},
        "status": "WAITING",
        "configured_wait": deadline,
    }
    outcome = decision(
        "fire.broadcast",
        config=_pinned(config, incident),
        inputs={"recipient_count": len(recipients)},
        status="broadcast",
    )
    return apply(
        WorkflowStep(
            step=envelope.step,
            workflow=workflow,
            decision=outcome,
            result={"broadcast_id": BROADCAST_ID, "recipient_count": len(recipients)},
            incident_state="ROLL_CALL",
            current_stage="ALERTING",
        ),
        envelope,
        dependencies,
    )


def _building_name(building: Mapping[str, Any], fallback: str) -> str:
    """The building's display name from its entity row, else its id (B2)."""

    for key in ("building_name", "building", "name"):
        value = building.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return str(fallback)


def _incident_country(building: Mapping[str, Any], tenant_id: str) -> str:
    """The country the incident is in: the building's, else the tenant profile's.

    The building entity's ``country`` wins; a tenant ``PROFILE`` row is the
    fallback. Neither reads the resident's phone country code, because the
    emergency number depends on where the incident is, not the SIM's origin.
    """

    for key in ("country", "country_code"):
        value = building.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().upper()
    try:
        from oerf.platform.tenancy.published import published_store_from_env, resolve_profile

        store = published_store_from_env()
        if store is not None:
            profile = resolve_profile(tenant_id, store)
            if isinstance(profile.country, str) and profile.country.strip():
                return profile.country.strip().upper()
    except Exception:
        return ""
    return ""


def _safety_numbers(
    config: Any, building: Mapping[str, Any], tenant_id: str
) -> dict[str, str] | None:
    """Resolve the incident's emergency and fire numbers (K20 life-safety).

    The pack's ``safety.emergency_numbers`` maps a country to its numbers. The
    country comes from the building entity, then the tenant profile. M2: there
    is no ``default`` entry, so a country the pack does not cover carries no
    number. The numbers land on the workflow context so a message can name
    ``{emergency_number}`` and ``{fire_number}``; an empty value is replaced by
    a no-number phrase at send time.
    """

    safety = _section(config, "safety", None)
    if not isinstance(safety, Mapping):
        return None
    numbers = safety.get("emergency_numbers")
    if not isinstance(numbers, Mapping):
        return None
    country = _incident_country(building, tenant_id)
    # When country lookup fails, never assume India or another pack entry.
    # Missing country returns safe wording at message rendering time.
    if not country:
        return None
    chosen = numbers.get(country)
    if not isinstance(chosen, Mapping):
        return None
    resolved: dict[str, str] = {}
    for name in ("emergency", "fire"):
        value = chosen.get(name)
        if isinstance(value, str) and value.strip():
            resolved[name] = value.strip()
    if not resolved:
        return None
    if country:
        resolved["country"] = country
    return resolved


#: Used when the building's country has no entry in the pack's numbers (M2).
#: Wording without a number, so a non-Indian building never reads "101".
DEFAULT_NO_NUMBERS_PHRASE = "your local emergency number"


def _no_numbers_phrase(config: Any) -> str:
    """The phrase a life-safety message uses when the country has no number.

    The pack may override it through ``safety.no_numbers``. The default is
    wording with no country-specific number in it.
    """

    safety = _section(config, "safety", None)
    if isinstance(safety, Mapping):
        phrase = safety.get("no_numbers")
        if isinstance(phrase, str) and phrase.strip():
            return phrase.strip()
    return DEFAULT_NO_NUMBERS_PHRASE


def _roll_call_recipients(
    envelope: StepEnvelope, dependencies: StepDependencies, config: Any = None
) -> list[dict[str, str]]:
    """The contacts the roll call asks "are you safe?".

    Defaults to the ``resident`` role; a pack may name other roles through
    ``closure.roll_call_roles``. Notification roles (security, facility
    manager, fire brigade) are not asked to answer the roll call.
    """

    return _contacts_for_roles(envelope, dependencies, _roll_call_roles(config))


def _contacts_for_roles(
    envelope: StepEnvelope, dependencies: StepDependencies, roles: set[str] | None
) -> list[dict[str, str]]:
    """Contacts whose party role is in ``roles`` (every contact when ``None``)."""

    contacts = getattr(dependencies, "contacts", None)
    rows: list[dict[str, Any]] = []
    if contacts is not None:
        loader = getattr(contacts, "list_contacts", None)
        if callable(loader):
            rows = [dict(row) for row in loader(envelope.tenant_id)]
    if not rows:
        # Fall back to any recipients the envelope already carries (tests, replay).
        carried = field(envelope.context, "recipients") or field(envelope.workflow, "recipients")
        if isinstance(carried, list):
            return [
                {
                    "recipient_id": str(item.get("recipient_id") or item.get("id")),
                    "role": str(item.get("role", "resident")),
                    "contact_id": str(item.get("contact_id") or item.get("id") or ""),
                    "label": str(
                        item.get("label") or item.get("recipient_id") or item.get("id") or ""
                    ),
                }
                for item in carried
                if isinstance(item, Mapping)
            ]
        return []
    recipients: list[dict[str, str]] = []
    for row in rows:
        contact_id = row.get("contact_id") or row.get("id")
        if not contact_id:
            continue
        role = str(row.get("party_role") or row.get("role") or "resident")
        if roles is not None and role not in roles:
            continue
        recipients.append(
            {
                "recipient_id": str(contact_id),
                "role": role,
                "contact_id": str(contact_id),
                "label": str(row.get("label") or contact_id),
            }
        )
    return recipients


def _roll_call_reply_block(config: Any) -> dict[str, Any]:
    """The pack's roles and message names for the reply path (S2).

    Read from ``closure`` on the pack config; the broadcast carries it to the
    router, which stores it on the correlation row so inbound does not hard-code
    a domain's roles or message names.
    """

    closure = _section(config, "closure", {}) or {}
    block: dict[str, str] = {}
    for name in (
        "answer_role",
        "notify_role",
        "ack_message",
        "help_ack_message",
        "help_message",
        "safe_words",
    ):
        value = closure.get(name) if isinstance(closure, Mapping) else None
        if name == "safe_words" and isinstance(value, list):
            words = [item.strip() for item in value if isinstance(item, str) and item.strip()]
            if words:
                block[name] = words
        elif isinstance(value, str) and value.strip():
            block[name] = value.strip()
    return block


def _roll_call_roles(config: Any) -> set[str] | None:
    """The roles the roll call asks to answer, or ``None`` for every contact."""

    if config is None:
        return {"resident"}
    closure = _section(config, "closure", {}) or {}
    roles = closure.get("roll_call_roles") if isinstance(closure, Mapping) else None
    if isinstance(roles, list) and roles:
        return {str(role) for role in roles}
    return {"resident"}


def _security_roles(config: Any) -> set[str] | None:
    """The roles the security roll call asks to answer (K29)."""

    closure = _section(config, "closure", {}) or {}
    role = closure.get("security_role") if isinstance(closure, Mapping) else None
    if isinstance(role, str) and role.strip():
        return {role.strip()}
    return {"security"}


def _security_rollcall_message(config: Any) -> str:
    closure = _section(config, "closure", {}) or {}
    value = closure.get("security_rollcall_message") if isinstance(closure, Mapping) else None
    return value.strip() if isinstance(value, str) and value.strip() else "security_rollcall"


def _security_reply_block(config: Any) -> dict[str, Any]:
    """The pack's reply fields for the security roll call (K29).

    No ``safe_words``: the security vocabulary ("Area clear" / "Need help") is
    fixed in ``security_intent`` and must not leak into the resident reply path
    (P2).
    """

    closure = _section(config, "closure", {}) or {}

    def value(name: str, default: str) -> str:
        raw = closure.get(name) if isinstance(closure, Mapping) else None
        return raw.strip() if isinstance(raw, str) and raw.strip() else default

    return {
        "kind": "security",
        "answer_role": value("security_role", "security"),
        "notify_role": value("security_help_role", "facility_manager"),
        "ack_message": value("security_ack_message", "security_ack"),
        "help_message": value("security_help_message", "security_help"),
    }


def _deadline(workflow: Mapping[str, Any], config: Any) -> str:
    callback = _section(config, "callback", {}) or {}
    wait = callback.get("wait") if isinstance(callback, Mapping) else None
    return wait if isinstance(wait, str) and wait.strip() else "PT5M"


def _deadline_at(dependencies: StepDependencies, config: Any) -> datetime:
    """The absolute timezone-aware roll-call deadline from the pack's wait."""

    from oerf.platform.cadence.policy import parse_duration

    seconds = parse_duration(_deadline({}, config)).total_seconds()
    return dependencies.now().astimezone(UTC) + timedelta(seconds=seconds)


#: Used when the pack's cadence has no explicit resident reminder rung.
DEFAULT_REMINDER_AFTER = "PT60S"


def _reminder_after(config: Any) -> str:
    """The resident reminder delay from the pack's ``roll_call`` cadence.

    The first ``send``/``escalate`` rung whose message is a ``resident_reminder``
    wins; a pack without one uses ``PT60S``. This keeps the reminder timing in
    the pack's cadence file rather than duplicated in the state machine.
    """

    from oerf.platform.cadence.policy import load_policies

    try:
        policies = load_policies(FIRE_DOMAIN)
    except Exception:  # noqa: BLE001 - a missing cadence keeps the default
        return DEFAULT_REMINDER_AFTER
    policy = policies.get("roll_call")
    if policy is None:
        return DEFAULT_REMINDER_AFTER
    for rung in policy.rungs:
        if str(rung.message).startswith("resident_reminder"):
            return rung.after
    return DEFAULT_REMINDER_AFTER


def _reminder_due_at(config: Any, *, from_at: datetime) -> str:
    """The absolute time the first resident reminder is due."""

    from oerf.platform.cadence.policy import parse_duration

    try:
        seconds = parse_duration(_reminder_after(config)).total_seconds()
    except Exception:  # noqa: BLE001 - a malformed duration keeps the default
        seconds = parse_duration(DEFAULT_REMINDER_AFTER).total_seconds()
    return (from_at.astimezone(UTC) + timedelta(seconds=seconds)).isoformat()


def _reminder_recipients(
    envelope: StepEnvelope,
    dependencies: StepDependencies,
    roll_call: Mapping[str, Any],
    *,
    accounted: bool,
    now: datetime,
) -> list[str]:
    """Pending residents owed one reminder, or an empty list.

    Fails closed: a missing store, an accounted roll call, a missing or unparsed
    due time, or a store error all return no recipients so the loop keeps
    waiting rather than sending a duplicate.
    """

    if accounted or dependencies.roll_calls is None:
        return []
    due = roll_call.get("reminder_due_at")
    if not isinstance(due, str):
        return []
    try:
        due_at = datetime.fromisoformat(due.replace("Z", "+00:00"))
    except ValueError:
        return []
    matcher = getattr(dependencies.roll_calls, "due_reminders", None)
    if not callable(matcher):
        return []
    try:
        pending = matcher(
            envelope.tenant_id,
            envelope.incident_id,
            str(roll_call.get("broadcast_id") or BROADCAST_ID),
            now=now,
            due_at=due_at,
        )
    except Exception:  # noqa: BLE001 - a store error must not block the loop
        return []
    return [str(item) for item in pending]


@handles("FireAssess")
def fire_assess(envelope: StepEnvelope, dependencies: StepDependencies) -> StepEnvelope:
    """Choose the nearest assembly point and fire station for the building."""

    replay = _replay(envelope, dependencies)
    if replay is not None:
        return replay
    workflow = dict(envelope.workflow)
    incident = incident_for(envelope, dependencies)
    config = _fire_config(envelope, dependencies)
    context = mapping(workflow, "context") or {}
    resources = _ranked_resources(envelope, dependencies, config)
    assembly = next((row for row in resources if row.get("type") == "assembly_point"), None)
    station = next((row for row in resources if row.get("type") == "fire_station"), None)
    assessment = {
        "recommended_assembly_point": (assembly or {}).get("resource_id"),
        "recommended_fire_station": (station or {}).get("resource_id"),
        "candidate_count": len(resources),
        "resources": resources,
    }
    workflow["assessment"] = assessment
    outcome = decision(
        "fire.assess",
        config=_pinned(config, incident),
        inputs={"reason": incident.reason},
        recommended_assembly_point=assessment["recommended_assembly_point"],
        recommended_fire_station=assessment["recommended_fire_station"],
    )
    return apply(
        WorkflowStep(
            step=envelope.step,
            workflow=workflow,
            context=context,
            decision=outcome,
            result={"recommended_assembly_point": assessment["recommended_assembly_point"]},
            incident_state="ASSESSING",
            current_stage="ASSESSING",
        ),
        envelope,
        dependencies,
    )


@handles("FireCoordinate")
def fire_coordinate(envelope: StepEnvelope, dependencies: StepDependencies) -> StepEnvelope:
    """Record the coordination: alert security and the fire brigade contact."""

    replay = _replay(envelope, dependencies)
    if replay is not None:
        return replay
    workflow = dict(envelope.workflow)
    incident = incident_for(envelope, dependencies)
    config = _fire_config(envelope, dependencies)
    assessment = mapping(workflow, "assessment") or {}
    workflow["coordination"] = {
        "assembly_point": assessment.get("recommended_assembly_point"),
        "fire_station": assessment.get("recommended_fire_station"),
        "notify": ["security", "fire_brigade"],
        "at": _now(dependencies),
    }
    outcome = decision(
        "fire.coordinate",
        config=_pinned(config, incident),
        inputs={"assembly_point": assessment.get("recommended_assembly_point")},
    )
    return apply(
        WorkflowStep(
            step=envelope.step,
            workflow=workflow,
            decision=outcome,
            incident_state="DISPATCHING",
            current_stage="DISPATCHING",
        ),
        envelope,
        dependencies,
    )


@handles("FireAct")
def fire_act(envelope: StepEnvelope, dependencies: StepDependencies) -> StepEnvelope:
    """Evacuation notice sent; move to RESPONDING."""

    replay = _replay(envelope, dependencies)
    if replay is not None:
        return replay
    workflow = dict(envelope.workflow)
    incident = incident_for(envelope, dependencies)
    config = _fire_config(envelope, dependencies)
    workflow["action"] = {"kind": "evacuate", "status": "notified", "at": _now(dependencies)}
    outcome = decision("fire.act", config=_pinned(config, incident), status="evacuate")
    return apply(
        WorkflowStep(
            step=envelope.step,
            workflow=workflow,
            decision=outcome,
            result={"status": "evacuate"},
            incident_state="RESPONDING",
            current_stage="RESPONDING",
        ),
        envelope,
        dependencies,
    )


@handles("FireVerify")
def fire_verify(envelope: StepEnvelope, dependencies: StepDependencies) -> StepEnvelope:
    """Check the roll call: everyone accounted for, and the alarm cleared."""

    replay = _replay(envelope, dependencies)
    if replay is not None:
        return replay
    workflow = dict(envelope.workflow)
    roll_call = mapping(workflow, "roll_call") or {}
    durable_help = False
    if dependencies.roll_calls is not None:
        durable = dependencies.roll_calls.get(
            envelope.tenant_id,
            envelope.incident_id,
            str(roll_call.get("broadcast_id") or BROADCAST_ID),
        )
        if durable is not None:
            roll_call["responses"] = dict(durable.responses)
            roll_call["history"] = list(durable.history)
            roll_call["accounted_for"] = durable.accounted_for
            durable_help = durable.needs_help
            workflow["roll_call"] = roll_call
    responses = roll_call.get("responses") if isinstance(roll_call, Mapping) else None
    history = roll_call.get("history") if isinstance(roll_call, Mapping) else None
    recipients = roll_call.get("recipients") if isinstance(roll_call, Mapping) else None
    accounted = _accounted_for(responses, recipients)
    deadline = roll_call.get("deadline")
    timed_out = False
    if isinstance(deadline, str):
        try:
            deadline_at = datetime.fromisoformat(deadline.replace("Z", "+00:00"))
            timed_out = not accounted and dependencies.now() >= deadline_at
        except ValueError:
            timed_out = not accounted
    help_count = _help_count(responses, history)
    reminder_recipients = _reminder_recipients(
        envelope, dependencies, roll_call, accounted=accounted, now=dependencies.now()
    )
    all_recipients = roll_call.get("recipients") if isinstance(roll_call, Mapping) else None
    targets: list[dict[str, Any]] = []
    if reminder_recipients and isinstance(all_recipients, list):
        wanted = set(reminder_recipients)
        targets = [
            dict(item)
            for item in all_recipients
            if isinstance(item, Mapping) and str(item.get("recipient_id")) in wanted
        ]
    workflow["verification"] = {
        "accounted_for": accounted,
        "timed_out": timed_out,
        "needs_help": durable_help or help_count > 0,
        "help_count": help_count,
        "checked_at": _now(dependencies),
        "reminders_due": bool(targets),
        "reminder_targets": targets,
        "reminder_message": str(roll_call.get("reminder_message") or "resident_reminder"),
    }
    return apply(
        WorkflowStep(
            step=envelope.step,
            workflow=workflow,
            result={"accounted_for": accounted},
            incident_state="VERIFYING",
            current_stage="VERIFYING",
        ),
        envelope,
        dependencies,
        remember=False,
    )


def _help_count(responses: Any, history: Any) -> int:
    """Distinct recipients who requested help, across current replies and history.

    The latest HELP appears in both ``responses`` and ``history`` when the
    durable roll call is loaded. Count recipients, not stored events (N2).
    """

    recipients: set[str] = set()
    if isinstance(responses, Mapping):
        for recipient_id, reply in responses.items():
            if isinstance(reply, Mapping) and reply.get("intent") == "need_help":
                recipients.add(str(recipient_id))
    if isinstance(history, list):
        for index, reply in enumerate(history):
            if not isinstance(reply, Mapping) or reply.get("intent") != "need_help":
                continue
            recipient_id = reply.get("recipient_id")
            if isinstance(recipient_id, str) and recipient_id.strip():
                recipients.add(recipient_id.strip())
            else:
                recipients.add(f"legacy:{index}")
    return len(recipients)


def _accounted_for(responses: Any, recipients: Any) -> bool:
    """Every recipient has replied with a recorded safety intent (B1).

    A ``need_help`` reply is a reply: the resident is accounted for, and the
    separate ``needs_help`` flag routes the incident to escalation.
    """

    if not isinstance(recipients, list) or not recipients:
        return False
    response_map = responses if isinstance(responses, Mapping) else {}
    for item in recipients:
        if not isinstance(item, Mapping):
            continue
        reply = response_map.get(str(item.get("recipient_id")))
        if not isinstance(reply, Mapping) or reply.get("intent") not in {"im_safe", "need_help"}:
            return False
    return True


@handles("FireRecordAccounted")
def fire_record_accounted(envelope: StepEnvelope, dependencies: StepDependencies) -> StepEnvelope:
    """Move VERIFYING -> ACCOUNTED once everyone is accounted for."""

    replay = _replay(envelope, dependencies)
    if replay is not None:
        return replay
    workflow = dict(envelope.workflow)
    incident = incident_for(envelope, dependencies)
    config = _fire_config(envelope, dependencies)
    verification = mapping(workflow, "verification") or {}
    if verification.get("accounted_for") is not True:
        raise StepError("FireRecordAccounted needs everyone accounted for")
    outcome = decision("fire.record_accounted", config=_pinned(config, incident))
    return apply(
        WorkflowStep(
            step=envelope.step,
            workflow=workflow,
            decision=outcome,
            result={"status": "accounted"},
            incident_state="ACCOUNTED",
            current_stage="ACCOUNTED",
        ),
        envelope,
        dependencies,
    )


@handles("FireBeginDisposition")
def fire_begin_disposition(envelope: StepEnvelope, dependencies: StepDependencies) -> StepEnvelope:
    """Move ACCOUNTED -> AWAITING_DISPOSITION before the report."""

    replay = _replay(envelope, dependencies)
    if replay is not None:
        return replay
    workflow = dict(envelope.workflow)
    incident = incident_for(envelope, dependencies)
    config = _fire_config(envelope, dependencies)
    outcome = decision("fire.begin_disposition", config=_pinned(config, incident))
    return apply(
        WorkflowStep(
            step=envelope.step,
            workflow=workflow,
            decision=outcome,
            incident_state="AWAITING_DISPOSITION",
            current_stage="AWAITING_DISPOSITION",
        ),
        envelope,
        dependencies,
    )


@handles("FireGenerateReport")
def fire_generate_report(envelope: StepEnvelope, dependencies: StepDependencies) -> StepEnvelope:
    """Publish the incident report through the shared report publisher."""

    replay = _replay(envelope, dependencies)
    if replay is not None:
        return replay
    if dependencies.reports is None:
        raise StepError("FireGenerateReport has no report publisher configured")
    published = dependencies.reports.publish(
        tenant_id=envelope.tenant_id, incident_id=envelope.incident_id
    )
    workflow = dict(envelope.workflow)
    workflow["report"] = {
        key: published[key]
        for key in ("report_key", "s3_uri", "report_version", "sha256", "generated_at", "sections")
        if key in published
    }
    return apply(
        WorkflowStep(
            step=envelope.step,
            workflow=workflow,
            result={"status": "generated", "report_key": published.get("report_key")},
            current_stage="AWAITING_DISPOSITION",
        ),
        envelope,
        dependencies,
    )


@handles("FireClose")
def fire_close(envelope: StepEnvelope, dependencies: StepDependencies) -> StepEnvelope:
    """Close the incident and release the lock."""

    replay = _replay(envelope, dependencies)
    if replay is not None:
        return replay
    workflow = dict(envelope.workflow)
    incident = incident_for(envelope, dependencies)
    config = _fire_config(envelope, dependencies)
    workflow["disposition"] = _disposition(envelope, dependencies, config)
    outcome = decision(
        "fire.close",
        config=_pinned(config, incident),
        disposition=workflow["disposition"],
    )
    return apply(
        WorkflowStep(
            step=envelope.step,
            workflow=workflow,
            decision=outcome,
            result={"status": "closed", "disposition": workflow["disposition"]},
            incident_state="CLOSED",
            current_stage="CLOSED",
        ),
        envelope,
        dependencies,
    )


def _disposition(envelope: StepEnvelope, dependencies: StepDependencies, config: Any) -> str:
    closure = _section(config, "closure", {}) or {}
    allowed = closure.get("dispositions") if isinstance(closure, Mapping) else None
    chosen = text(envelope.workflow, "disposition") or "safe"
    if isinstance(allowed, list) and chosen not in allowed:
        return str(allowed[0])
    return chosen


@handles("FireNoResponse")
def fire_no_response(envelope: StepEnvelope, dependencies: StepDependencies) -> StepEnvelope:
    """Record the expired roll call and the residents still unaccounted for."""

    replay = _replay(envelope, dependencies)
    if replay is not None:
        return replay
    workflow = dict(envelope.workflow)
    pending = _pending_resident_labels(envelope, dependencies, workflow)
    workflow["no_response"] = {
        "at": _now(dependencies),
        "broadcast_id": BROADCAST_ID,
        "pending": pending,
    }
    return apply(
        WorkflowStep(
            step=envelope.step,
            workflow=workflow,
            result={"status": "no_response"},
            current_stage="ESCALATED",
            hold=True,
        ),
        envelope,
        dependencies,
    )


def _pending_resident_labels(
    envelope: StepEnvelope, dependencies: StepDependencies, workflow: Mapping[str, Any]
) -> str:
    """Resident contacts that have not answered the roll call, as a display string."""

    roll_call = mapping(workflow, "roll_call") or {}
    recipients = roll_call.get("recipients") if isinstance(roll_call, Mapping) else None
    responses = roll_call.get("responses") if isinstance(roll_call, Mapping) else None
    answered = set(responses.keys()) if isinstance(responses, Mapping) else set()
    labels: dict[str, str] = {}
    contacts = getattr(dependencies, "contacts", None)
    loader = getattr(contacts, "list_contacts", None)
    if callable(loader):
        for row in loader(envelope.tenant_id):
            contact_id = str(row.get("contact_id") or "")
            if contact_id:
                labels[contact_id] = str(row.get("label") or contact_id)
    pending: list[str] = []
    if isinstance(recipients, list):
        for item in recipients:
            contact_id = str((item or {}).get("recipient_id") or "")
            if contact_id and contact_id not in answered:
                pending.append(labels.get(contact_id, contact_id))
    return _bounded_pending_label(pending)


def _bounded_pending_label(names: list[str], *, max_chars: int = 200) -> str:
    """Keep the WhatsApp template parameter below Meta's length limits (S-d)."""

    clean = [str(name).strip() for name in names if str(name).strip()]
    if not clean:
        return "residents"
    shown: list[str] = []
    for index, name in enumerate(clean):
        remaining = len(clean) - index - 1
        suffix = f" and {remaining} more" if remaining else ""
        candidate = ", ".join([*shown, name]) + suffix
        if len(candidate) > max_chars:
            omitted = len(clean) - len(shown)
            candidate = (
                ", ".join(shown) + f" and {omitted} more"
                if shown
                else f"{len(clean)} residents"
            )
            return candidate[:max_chars]
        shown.append(name)
    return ", ".join(shown)[:max_chars]


@handles("FireRecordFailure")
def fire_record_failure(envelope: StepEnvelope, dependencies: StepDependencies) -> StepEnvelope:
    """Record a failed fire step and any failed safety-message send."""

    replay = _replay(envelope, dependencies)
    if replay is not None:
        return replay
    workflow = dict(envelope.workflow)
    workflow["failure"] = {
        "step": envelope.last_completed_step or envelope.step,
        "route": "escalate",
        "at": _now(dependencies),
    }
    send_failure = _failed_fire_send(workflow)
    note_recorded = True
    if send_failure is not None:
        note_recorded = _note_fire_incident(
            dependencies,
            envelope.tenant_id,
            envelope.incident_id,
            send_failure,
        )
        workflow["failure"]["timeline_note_recorded"] = note_recorded
    return apply(
        WorkflowStep(
            step=envelope.step,
            workflow=workflow,
            result={"status": "failure_recorded", "timeline_note_recorded": note_recorded},
            hold=True,
        ),
        envelope,
        dependencies,
        remember=False,
    )


def _failed_fire_send(workflow: Mapping[str, Any]) -> str | None:
    roll_call = mapping(workflow, "roll_call") or {}
    for source_field, label in (
        ("reminder", "resident reminder"),
        ("security_send", "security roll call"),
    ):
        result = mapping(roll_call, source_field) or {}
        failed_count = result.get("failed_count", 0)
        try:
            has_failed_recipient = int(failed_count or 0) > 0
        except (TypeError, ValueError):
            has_failed_recipient = True
        failed = (
            isinstance(result.get("Error"), str)
            or isinstance(result.get("Cause"), str)
            or result.get("status") in {"failed", "partial"}
            or has_failed_recipient
        )
        if failed:
            return f"fire alert: {label} send failed"
    return None


def _note_fire_incident(
    dependencies: StepDependencies, tenant_id: str, incident_id: str, reason: str
) -> bool:
    recorder = getattr(dependencies.incidents, "record_note", None)
    if not callable(recorder):
        return False
    try:
        return bool(recorder(tenant_id, incident_id, reason))
    except Exception:  # noqa: BLE001 - the escalation path must continue
        return False


@handles("FireNoteSendIssue")
def fire_note_send_issue(envelope: StepEnvelope, dependencies: StepDependencies) -> StepEnvelope:
    """Record a partial/failed safety send on the timeline and continue the flow.

    Unlike FireRecordFailure, this does not escalate: a single unreachable
    resident/guard should not end the roll call.
    """

    replay = _replay(envelope, dependencies)
    if replay is not None:
        return replay
    workflow = dict(envelope.workflow)
    send_failure = _failed_fire_send(workflow)
    note_recorded = True
    if send_failure is not None:
        note_recorded = _note_fire_incident(
            dependencies, envelope.tenant_id, envelope.incident_id, send_failure
        )
    workflow["send_issue_note"] = {
        "recorded": note_recorded,
        "reason": send_failure,
        "at": _now(dependencies),
    }
    return apply(
        WorkflowStep(
            step=envelope.step,
            workflow=workflow,
            result={"status": "noted", "timeline_note_recorded": note_recorded},
            context=envelope.context,
            incident_state=envelope.incident_state,
            current_stage=envelope.current_stage or envelope.incident_state,
            hold=True,
        ),
        envelope,
        dependencies,
    )


@handles("FireEscalate")
def fire_escalate(envelope: StepEnvelope, dependencies: StepDependencies) -> StepEnvelope:
    """Escalate the fire incident to the fire brigade contact."""

    replay = _replay(envelope, dependencies)
    if replay is not None:
        return replay
    workflow = dict(envelope.workflow)
    incident = incident_for(envelope, dependencies)
    config = _fire_config(envelope, dependencies)
    workflow["escalation"] = {"notify": "fire_brigade", "at": _now(dependencies)}
    outcome = decision("fire.escalate", config=_pinned(config, incident))
    return apply(
        WorkflowStep(
            step=envelope.step,
            workflow=workflow,
            decision=outcome,
            result={"status": "escalated"},
            incident_state="ESCALATED",
            current_stage="ESCALATED",
        ),
        envelope,
        dependencies,
    )


@handles("FireCancel")
def fire_cancel(envelope: StepEnvelope, dependencies: StepDependencies) -> StepEnvelope:
    """Cancel the fire incident and release the lock."""

    replay = _replay(envelope, dependencies)
    if replay is not None:
        return replay
    workflow = dict(envelope.workflow)
    workflow["cancelled"] = True
    return apply(
        WorkflowStep(
            step=envelope.step,
            workflow=workflow,
            result={"status": "cancelled"},
            incident_state="CANCELLED",
            current_stage="CANCELLED",
        ),
        envelope,
        dependencies,
    )
