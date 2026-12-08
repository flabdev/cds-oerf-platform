"""``fire_broadcast`` fire step entry point.

Frozen path: ``domains.building_fire_alert.steps.fire_broadcast.handler`` (K20).
"""

from __future__ import annotations

from typing import Any

from oerf.platform.agent.runtime import run_step

PHASE = "fire_broadcast"


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Return the replacement envelope for the fire ``broadcast`` step."""
    return run_step(PHASE, event, context)
