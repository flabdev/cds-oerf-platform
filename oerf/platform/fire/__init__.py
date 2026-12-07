"""Building fire alert domain behaviour (K20).

The fire pack is a second domain on the same core. Its state graph, step
handlers, and config adapter live here; the shared building blocks (incident
store, engagement, broadcast/roll-call, resource ranking, report) are the
platform's. Cold chain is untouched.
"""

from oerf.platform.fire.config import FIRE_DOMAIN, FireConfig, as_fire
from oerf.platform.fire.states import (
    FIRE_DOWNSTREAM,
    FIRE_STAGE_BY_STEP,
    FIRE_STEP_POSITIONS,
    FIRE_TRANSITIONS,
    ensure_fire_transition,
)

__all__ = [
    "FIRE_DOMAIN",
    "FIRE_DOWNSTREAM",
    "FIRE_STAGE_BY_STEP",
    "FIRE_STEP_POSITIONS",
    "FIRE_TRANSITIONS",
    "FireConfig",
    "as_fire",
    "ensure_fire_transition",
]
