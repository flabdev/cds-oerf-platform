"""``fire_note_send_issue`` fire step entry point.

Frozen path: ``domains.building_fire_alert.steps.fire_note_send_issue.handler``.
"""

from __future__ import annotations

from typing import Any

from oerf.platform.agent.runtime import run_step

PHASE = "fire_note_send_issue"


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Return the replacement envelope for the fire ``note_send_issue`` step."""
    return run_step(PHASE, event, context)
