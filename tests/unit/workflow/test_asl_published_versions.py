"""M4: every state-machine channel-router task carries the incident version pins.

One-way sends started by a pack's state machine (cold-chain ``NotifyContinue``,
``NotifyDivert``, ``NotifySupervisor``, ``NotifyReopen*``, and the fire notices)
must pass the incident's ``published_versions`` so the router resolves the
messages and channels the incident pinned at open, not the current ACTIVE rows.

This test walks every registered pack's ASL and asserts each channel-router
payload that names a ``step_name`` the router understands carries
``published_versions.$``. A new one-way or broadcast task that forgets the pin
fails here, before it can silently read the ACTIVE message catalog.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from oerf.platform.workflow import registered_workflow_domains
from oerf.platform.workflow.registry import load_workflow

#: The router ``step_name`` values that dispatch a message (and therefore must
#: honour the incident's pinned versions).
ROUTER_STEP_NAMES = frozenset(
    {"EngagementSendOneWay", "EngagementBroadcast", "EngagementSendViaRouter"}
)
#: The pins live on the execution's ``workflow`` object.
PINS_PATH = "$.workflow.published_versions"


def _router_tasks(label: str, document: dict) -> list[tuple[str, dict]]:
    """Every channel-router task in a state machine, including nested graphs."""

    found: list[tuple[str, dict]] = []
    for name, state in document.get("States", {}).items():
        if not isinstance(state, dict):
            continue
        params = state.get("Parameters")
        payload = params.get("Payload") if isinstance(params, dict) else None
        if isinstance(payload, dict) and payload.get("step_name") in ROUTER_STEP_NAMES:
            found.append((f"{label}/{name}", payload))
        branches = state.get("Branches")
        if isinstance(branches, list):
            for index, branch in enumerate(branches):
                if isinstance(branch, dict):
                    found.extend(_router_tasks(f"{label}/{name}/Branches[{index}]", branch))
        for field in ("ItemProcessor", "Iterator"):
            nested = state.get(field)
            if isinstance(nested, dict):
                found.extend(_router_tasks(f"{label}/{name}/{field}", nested))
    return found


def _pack_asl_paths() -> list[tuple[str, Path]]:
    return [
        (domain, load_workflow(domain).asl_path())
        for domain in registered_workflow_domains()
    ]


_PACKS = _pack_asl_paths()


def test_every_pack_ships_at_least_one_router_task() -> None:
    """Guard: a discovered pack with no router task would make the check vacuous."""

    total = 0
    for _domain, path in _PACKS:
        machine = json.loads(path.read_text(encoding="utf-8"))
        total += len(_router_tasks("root", machine))
    assert total > 0


@pytest.mark.parametrize(("domain", "path"), _PACKS, ids=[domain for domain, _ in _PACKS])
def test_each_router_task_passes_published_versions(domain: str, path: Path) -> None:
    machine = json.loads(path.read_text(encoding="utf-8"))
    problems = [
        label
        for label, payload in _router_tasks("root", machine)
        if payload.get("published_versions.$") != PINS_PATH
    ]
    assert not problems, (
        f"{domain}: router task(s) without published_versions.$ ({PINS_PATH}): "
        + ", ".join(problems)
    )
