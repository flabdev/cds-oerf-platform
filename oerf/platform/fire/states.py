"""The building fire alert state graph and step positions (K20).

The fire domain runs the same seven stages as cold chain but its own states:
``OPEN -> ALERTING -> ROLL_CALL -> ASSESSING -> DISPATCHING -> RESPONDING ->
VERIFYING -> ACCOUNTED -> AWAITING_DISPOSITION -> CLOSED``. ``ESCALATED`` and
``CANCELLED`` are off-track terminals. The fire state names are disjoint from
the cold-chain graph, so the incident store can hold both in one union without
changing a single cold-chain edge. The step names are ``Fire*``-prefixed so the
shared handler and position maps can hold both domains additively.

This module is a leaf: it imports nothing from ``oerf.platform.agent`` so the
agent context can merge these maps without an import cycle.
"""

from __future__ import annotations

from typing import Any

#: Fire-domain state edges. Names do not overlap the cold-chain graph.
FIRE_TRANSITIONS: dict[str, frozenset[str]] = {
    "OPEN": frozenset({"ALERTING", "CANCELLED"}),
    "ALERTING": frozenset({"ROLL_CALL", "CANCELLED"}),
    "ROLL_CALL": frozenset({"ASSESSING", "ESCALATED", "CANCELLED"}),
    "ASSESSING": frozenset({"DISPATCHING", "ESCALATED", "CANCELLED"}),
    "DISPATCHING": frozenset({"RESPONDING", "ESCALATED", "CANCELLED"}),
    "RESPONDING": frozenset({"VERIFYING", "ESCALATED", "CANCELLED"}),
    "VERIFYING": frozenset({"ACCOUNTED", "ESCALATED", "CANCELLED"}),
    "ACCOUNTED": frozenset({"AWAITING_DISPOSITION", "CANCELLED"}),
    "AWAITING_DISPOSITION": frozenset({"AWAITING_DISPOSITION", "CLOSED", "CANCELLED"}),
    "CLOSED": frozenset(),
    "CANCELLED": frozenset(),
    "ESCALATED": frozenset({"CANCELLED"}),
}

#: The ``current_stage`` a fire step reports (the seven shared stages).
FIRE_STAGE_BY_STEP: dict[str, str] = {
    "FireOpen": "OPEN",
    "FireContext": "ALERTING",
    "FireBroadcast": "ALERTING",
    "FireAssess": "ASSESSING",
    "FireCoordinate": "DISPATCHING",
    "FireAct": "RESPONDING",
    "FireVerify": "VERIFYING",
    "FireRecordAccounted": "ACCOUNTED",
    "FireBeginDisposition": "AWAITING_DISPOSITION",
    "FireGenerateReport": "AWAITING_DISPOSITION",
    "FireClose": "CLOSED",
    "FireNoResponse": "ESCALATED",
    "FireRecordFailure": "ESCALATED",
    "FireEscalate": "ESCALATED",
    "FireCancel": "CANCELLED",
}

#: Where each fire step may start and the state it owns once it ran. The value
#: is ``(accepts, target)``; ``target`` is ``None`` for a gate. The agent
#: context turns each tuple into a ``StepPosition``.
FIRE_STEP_POSITIONS: dict[str, tuple[frozenset[str], str | None]] = {
    "FireOpen": (frozenset({"OPEN"}), "OPEN"),
    "FireContext": (frozenset({"OPEN", "ALERTING"}), "ALERTING"),
    "FireBroadcast": (frozenset({"ALERTING"}), "ROLL_CALL"),
    "FireAssess": (frozenset({"ROLL_CALL", "ASSESSING"}), "ASSESSING"),
    "FireCoordinate": (frozenset({"ASSESSING", "DISPATCHING"}), "DISPATCHING"),
    "FireAct": (frozenset({"DISPATCHING", "RESPONDING"}), "RESPONDING"),
    "FireVerify": (frozenset({"RESPONDING", "VERIFYING"}), "VERIFYING"),
    "FireRecordAccounted": (frozenset({"VERIFYING", "ACCOUNTED"}), "ACCOUNTED"),
    "FireBeginDisposition": (
        frozenset({"ACCOUNTED", "AWAITING_DISPOSITION"}),
        "AWAITING_DISPOSITION",
    ),
    "FireGenerateReport": (
        frozenset({"ACCOUNTED", "AWAITING_DISPOSITION"}),
        "AWAITING_DISPOSITION",
    ),
    "FireClose": (frozenset({"AWAITING_DISPOSITION"}), "CLOSED"),
    "FireNoResponse": (frozenset({"ROLL_CALL", "VERIFYING", "AWAITING_DISPOSITION"}), None),
    "FireRecordFailure": (
        frozenset(
            {
                "OPEN",
                "ALERTING",
                "ROLL_CALL",
                "ASSESSING",
                "DISPATCHING",
                "RESPONDING",
                "VERIFYING",
                "ACCOUNTED",
                "AWAITING_DISPOSITION",
            }
        ),
        None,
    ),
    "FireEscalate": (
        frozenset(
            {
                "OPEN",
                "ALERTING",
                "ROLL_CALL",
                "ASSESSING",
                "DISPATCHING",
                "RESPONDING",
                "VERIFYING",
                "ESCALATED",
            }
        ),
        "ESCALATED",
    ),
    "FireCancel": (
        frozenset(
            {
                "OPEN",
                "ALERTING",
                "ROLL_CALL",
                "ASSESSING",
                "DISPATCHING",
                "RESPONDING",
                "VERIFYING",
                "ACCOUNTED",
                "AWAITING_DISPOSITION",
                "ESCALATED",
            }
        ),
        "CANCELLED",
    ),
}

#: States that mean a fire step already ran, so re-running it is a replay.
FIRE_DOWNSTREAM: dict[str, frozenset[str]] = {
    "FireContext": frozenset({"ALERTING"}),
    "FireBroadcast": frozenset({"ROLL_CALL"}),
    "FireAssess": frozenset({"ASSESSING", "DISPATCHING"}),
    "FireCoordinate": frozenset({"DISPATCHING", "RESPONDING"}),
    "FireAct": frozenset({"RESPONDING", "VERIFYING"}),
    "FireVerify": frozenset({"VERIFYING", "ACCOUNTED"}),
    "FireRecordAccounted": frozenset({"ACCOUNTED", "AWAITING_DISPOSITION"}),
    "FireBeginDisposition": frozenset({"AWAITING_DISPOSITION", "CLOSED"}),
    "FireGenerateReport": frozenset({"AWAITING_DISPOSITION", "CLOSED"}),
    "FireClose": frozenset({"CLOSED"}),
}


def fire_step_positions() -> dict[str, tuple[frozenset[str], str | None]]:
    """The fire positions, for the agent context to merge into its own map."""

    return dict(FIRE_STEP_POSITIONS)


def fire_workflow_keys() -> tuple[str, ...]:
    """Placeholder for symmetry; fire reuses the platform workflow keys."""

    return ()


def ensure_fire_transition(from_state: str, to_state: str) -> None:
    """Raise when the fire graph has no such edge."""

    from oerf.platform.incidents.repository import IllegalTransition

    allowed = FIRE_TRANSITIONS.get(from_state)
    if allowed is None or to_state not in allowed:
        raise IllegalTransition(f"{from_state} -> {to_state} is not allowed for the fire domain")


def fire_config_value(config: Any, key: str, default: Any = None) -> Any:
    """Read a fire config field, tolerating a dict or a model."""

    if isinstance(config, dict):
        return config.get(key, default)
    return getattr(config, key, default)
