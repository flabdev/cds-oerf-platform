"""``fire_no_response`` fire step entry point.

Frozen path: ``domains.building_fire_alert.steps.fire_no_response.handler`` (K20).
"""

from __future__ import annotations

from typing import Any

from oerf.platform.agent.runtime import run_step

PHASE = "fire_no_response"


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Return the replacement envelope for the fire ``no_response`` step."""
    return run_step(PHASE, event, context)
