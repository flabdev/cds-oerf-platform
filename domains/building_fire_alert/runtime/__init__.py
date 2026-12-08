"""Building fire alert domain behaviour (K20, B3).

The fire pack is a second domain on the same core. Its state graph, step
handlers, and config adapter live here; the shared building blocks (incident
store, engagement, broadcast/roll-call, resource ranking, report) are the
platform's. Cold chain is untouched.

The pack's state graph and per-step positions are declared in its
``workflow.json`` ``runtime`` block (B3), so the core holds no fire state or
step name and imports nothing from this package.
"""

from domains.building_fire_alert.runtime.config import FIRE_DOMAIN, FireConfig, as_fire
from domains.building_fire_alert.runtime.states import ensure_fire_transition

__all__ = [
    "FIRE_DOMAIN",
    "FireConfig",
    "as_fire",
    "ensure_fire_transition",
]
