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
from datetime import UTC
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
from oerf.platform.rules.geo import GeoPoint, rank_by_distance

FIRE_DOMAIN = "building_fire_alert"
#: The roll-call broadcast id is stable per incident so a retry replays it.
BROADCAST_ID = "roll-call"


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
    lat = _finite(field(trigger, "latitude"))
    lon = _finite(field(trigger, "longitude"))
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
    context = {
        "building": building,
        "trigger": trigger,
        "assessment": _section(config, "assessment", {}),
        "questions": _section(config, "questions", {}),
        "resources": _ranked_resources(envelope, dependencies, config),
        "domain": FIRE_DOMAIN,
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
    workflow["roll_call"] = {
        "broadcast_id": BROADCAST_ID,
        "recipients": [dict(item) for item in recipients],
        "deadline": deadline,
        "message": "resident_alert",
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


def _roll_call_recipients(
    envelope: StepEnvelope, dependencies: StepDependencies, config: Any = None
) -> list[dict[str, str]]:
    """The contacts the roll call asks "are you safe?".

    Defaults to the ``resident`` role; a pack may name other roles through
    ``closure.roll_call_roles``. Notification roles (security, facility
    manager, fire brigade) are not asked to answer the roll call.
    """

    roles = _roll_call_roles(config)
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
        recipients.append({"recipient_id": str(contact_id), "role": role})
    return recipients


def _roll_call_roles(config: Any) -> set[str] | None:
    """The roles the roll call asks to answer, or ``None`` for every contact."""

    if config is None:
        return {"resident"}
    closure = _section(config, "closure", {}) or {}
    roles = closure.get("roll_call_roles") if isinstance(closure, Mapping) else None
    if isinstance(roles, list) and roles:
        return {str(role) for role in roles}
    return {"resident"}


def _deadline(workflow: Mapping[str, Any], config: Any) -> str:
    callback = _section(config, "callback", {}) or {}
    wait = callback.get("wait") if isinstance(callback, Mapping) else None
    return wait if isinstance(wait, str) and wait.strip() else "PT5M"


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
    responses = roll_call.get("responses") if isinstance(roll_call, Mapping) else None
    recipients = roll_call.get("recipients") if isinstance(roll_call, Mapping) else None
    accounted = _accounted_for(responses, recipients)
    workflow["verification"] = {
        "accounted_for": accounted,
        "checked_at": _now(dependencies),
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


def _accounted_for(responses: Any, recipients: Any) -> bool:
    if not isinstance(recipients, list) or not recipients:
        return False
    responded = responses if isinstance(responses, Mapping) else {}
    return all(
        str(item.get("recipient_id")) in responded
        for item in recipients
        if isinstance(item, Mapping)
    )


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
    """Record the expired roll call without moving the incident."""

    replay = _replay(envelope, dependencies)
    if replay is not None:
        return replay
    workflow = dict(envelope.workflow)
    workflow["no_response"] = {"at": _now(dependencies), "broadcast_id": BROADCAST_ID}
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


@handles("FireRecordFailure")
def fire_record_failure(envelope: StepEnvelope, dependencies: StepDependencies) -> StepEnvelope:
    """Record a failed fire step without moving the incident."""

    replay = _replay(envelope, dependencies)
    if replay is not None:
        return replay
    workflow = dict(envelope.workflow)
    workflow["failure"] = {
        "step": envelope.last_completed_step or envelope.step,
        "route": "escalate",
        "at": _now(dependencies),
    }
    return apply(
        WorkflowStep(
            step=envelope.step,
            workflow=workflow,
            result={"status": "failure_recorded"},
            hold=True,
        ),
        envelope,
        dependencies,
        remember=False,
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
