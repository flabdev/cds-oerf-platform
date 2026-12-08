"""The building fire alert pack's state helpers (K20, B3).

The fire pack's state graph and per-step positions now live in its
``workflow.json`` ``runtime`` block, so the core holds no fire state names.
This module keeps the pack-local transition guard the handlers call.
"""

from __future__ import annotations

from typing import Any


def ensure_fire_transition(from_state: str, to_state: str) -> None:
    """Raise when the fire graph has no such edge."""

    from oerf.platform.incidents.repository import IllegalTransition
    from oerf.platform.workflow import domain_transitions

    graph = domain_transitions().get("building_fire_alert", {})
    allowed = graph.get(from_state)
    if allowed is None or to_state not in allowed:
        raise IllegalTransition(f"{from_state} -> {to_state} is not allowed for the fire domain")


def fire_config_value(config: Any, key: str, default: Any = None) -> Any:
    """Read a fire config field, tolerating a dict or a model."""

    if isinstance(config, dict):
        return config.get(key, default)
    return getattr(config, key, default)
