"""``fire_act`` fire step entry point.

Frozen path: ``domains.building_fire_alert.steps.fire_act.handler`` (K20).
"""

from __future__ import annotations

from typing import Any

from oerf.platform.agent.runtime import run_step

PHASE = "fire_act"


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Return the replacement envelope for the fire ``act`` step."""
    return run_step(PHASE, event, context)
