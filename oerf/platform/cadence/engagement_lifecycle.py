"""Deterministic lifecycle handlers for the reusable engagement state machine."""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime
from typing import Any

from oerf.platform.cadence.workflow import callback_pause
from oerf.platform.channels.engagement import EngagementStore
from oerf.platform.observability.logging import log
from oerf.platform.tenancy.config_resolver import as_cold_chain, get_config

logger = logging.getLogger(__name__)


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Handle callback pauses, ladder resets, final questions, and exhaustion."""

    step = event.get("step_name")
    workflow = event.get("workflow")
    if not isinstance(workflow, dict):
        raise ValueError("engagement lifecycle needs a workflow")
    if step == "EngagementHandleCallback":
        return handle_callback(workflow)
    if step == "EngagementResetLadder":
        return reset_ladder(workflow)
    if step == "EngagementFinalQuestion":
        return final_question(event, workflow)
    if step == "EngagementApplyExhaustAction":
        return apply_exhaust_action(workflow, engagements=_engagements_from_env())
    raise ValueError(f"engagement lifecycle does not serve {step!r}")


def handle_callback(workflow: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    """Pause for the configured callback interval without extending exhaustion."""

    config = _config(workflow)
    role = _required_text(workflow.get("role"), "role")
    deadline = _deadline(workflow)
    pause = callback_pause(
        role=role,
        callback_roles=config.callback_roles,
        callback_wait=config.callback.wait,
        now=now or datetime.now(UTC),
        deadline=deadline,
    )
    updated = dict(workflow)
    updated["callback"] = pause
    updated["callback_requested_by"] = role
    updated["role"] = pause["callback_role"]
    updated["paused_until"] = pause["paused_until"]
    updated["deadline"] = pause["deadline"]
    return updated


def reset_ladder(workflow: dict[str, Any]) -> dict[str, Any]:
    """Clear a stale reply and start another deterministic clarification ladder.

    The driver's text is dropped. A minimal ``clarify`` response stays, because
    the next send reopens an answered engagement only when that intent is still
    present. Keyword answers and accepted model answers never reach this step.
    """

    updated = dict(workflow)
    updated["history"] = []
    for name in ("reply", "response", "rung_timeout", "final_question_timeout"):
        updated.pop(name, None)
    updated["response"] = {
        "intent": "clarify",
        "valid": False,
        "fields": {},
        "evidence_refs": [],
    }
    return updated


def final_question(event: dict[str, Any], workflow: dict[str, Any]) -> dict[str, Any]:
    """Prepare the final question for the channel router's task-token send path."""

    cadence = workflow.get("cadence")
    if not isinstance(cadence, dict):
        raise ValueError("final question needs cadence")
    question = cadence.get("final_question")
    if not isinstance(question, str) or not question.strip():
        raise ValueError("final question must be non-empty")
    deadline = _deadline(workflow)
    updated = dict(workflow)
    updated["cadence"] = {
        **cadence,
        "message": question.strip(),
        "inline_text": True,
        "channel": cadence.get("channel") or "whatsapp",
        "next_rung": _next_rung(workflow),
        "deadline": deadline.isoformat(),
    }
    timeout = cadence.get("final_question_timeout_seconds")
    updated["cadence"]["final_question_timeout_seconds"] = (
        min(max(timeout, 1), 86400)
        if isinstance(timeout, int) and not isinstance(timeout, bool)
        else 86400
    )
    return updated


def apply_exhaust_action(
    workflow: dict[str, Any],
    *,
    engagements: EngagementStore | None = None,
) -> dict[str, Any]:
    """Return the configured exhaustion action as data; never mutate incident state.

    Best-effort ``EXPIRED`` on the waiting ENG/ADDR rows so a later unquoted
    reply does not stack on this number. A store failure still returns the
    exhaustion payload so the child can end ``exhausted``.
    """

    action = workflow.get("exhaust_action")
    if not isinstance(action, dict) or not action:
        raise ValueError("exhaustion needs a configured exhaust_action")
    updated = dict(workflow)
    updated["exhaustion"] = {"status": "exhausted", "action": dict(action)}
    _expire_waiting_engagement(updated, engagements)
    return updated


def _expire_waiting_engagement(
    workflow: dict[str, Any],
    engagements: EngagementStore | None,
) -> None:
    """Drop address waits after recall has already run. Never raises."""

    if engagements is None:
        return
    tenant_id = workflow.get("tenant_id")
    incident_id = workflow.get("incident_id")
    engagement_id = workflow.get("engagement_id")
    if not (
        isinstance(tenant_id, str)
        and tenant_id.strip()
        and isinstance(incident_id, str)
        and incident_id.strip()
        and isinstance(engagement_id, str)
        and engagement_id.strip()
    ):
        return
    try:
        engagements.expire(tenant_id.strip(), incident_id.strip(), engagement_id.strip())
    except Exception:
        log(
            logger,
            logging.WARNING,
            "engagement expire failed",
            tenant_id=tenant_id.strip(),
            incident_id=incident_id.strip(),
            engagement_id=engagement_id.strip(),
            outcome="expire_failed",
            count=1,
        )


def _engagements_from_env() -> EngagementStore | None:
    """Incident/routing store when this Lambda is deployed with table names."""

    incident = os.environ.get("INCIDENT_TABLE_NAME", "").strip()
    routing = os.environ.get("ROUTING_TABLE_NAME", "").strip()
    if not incident or not routing:
        return None
    try:
        import boto3

        from oerf.platform.channels.engagement import DynamoEngagementStore

        return DynamoEngagementStore(boto3.client("dynamodb"), incident, routing)
    except Exception:
        log(
            logger,
            logging.WARNING,
            "engagement store unavailable",
            outcome="expire_store_unavailable",
            count=1,
        )
        return None


def _config(workflow: dict[str, Any]) -> Any:
    tenant_id = _required_text(workflow.get("tenant_id"), "tenant_id")
    domain = workflow.get("domain")
    if not isinstance(domain, str) or not domain.strip():
        domain = "cold_chain_excursion"
    return as_cold_chain(get_config(tenant_id, domain))


def _deadline(workflow: dict[str, Any]) -> datetime:
    cadence = workflow.get("cadence")
    value = workflow.get("deadline")
    if not isinstance(value, str) and isinstance(cadence, dict):
        value = cadence.get("deadline")
    value = _required_text(value, "deadline")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("engagement deadline needs a timezone")
    return parsed.astimezone(UTC)


def _next_rung(workflow: dict[str, Any]) -> int:
    history = workflow.get("history") or []
    if not isinstance(history, list):
        raise ValueError("engagement history must be a list")
    rungs = [item.get("rung") for item in history if isinstance(item, dict)]
    valid = [rung for rung in rungs if isinstance(rung, int) and not isinstance(rung, bool)]
    return max(valid, default=0) + 1


def _required_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"engagement lifecycle needs {name}")
    return value.strip()
