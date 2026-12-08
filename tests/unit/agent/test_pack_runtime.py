"""The core's step and state maps come from the packs, not the core (B3).

The building fire alert pack used to live in ``oerf/platform/fire`` and its
step names and state graph were hard-coded in ``envelope.py``, ``context.py``
and ``incidents/repository.py``. B3 moves that runtime metadata into each
pack's ``workflow.json`` ``runtime`` block, so the core names no domain's step
and a new pack adds its steps without editing the core.
"""

from __future__ import annotations

import json
from pathlib import Path

from oerf.platform.agent import context
from oerf.platform.agent.envelope import STEPS
from oerf.platform.incidents.repository import transitions_for
from oerf.platform.workflow import (
    config_adapter_for,
    domain_transitions,
    merged_step_runtime,
    pack_handler_modules,
    pack_runtimes,
    registered_workflow_domains,
)


def test_the_core_holds_no_fire_literal_in_the_step_maps() -> None:
    """The step set and positions carry the fire steps from the manifest."""

    assert "FireOpen" in STEPS
    assert "FireVerify" in STEPS
    # And the merged runtime is the single source of the positions.
    runtime = merged_step_runtime()
    assert runtime["FireVerify"].target == "VERIFYING"
    assert context.STEP_POSITIONS["FireVerify"].target == "VERIFYING"
    assert context.STAGE_BY_STEP["FireBroadcast"] == "ALERTING"


def test_each_pack_declares_its_graph_and_adapter() -> None:
    runtimes = pack_runtimes()
    assert "building_fire_alert" in runtimes
    assert "cold_chain_excursion" in runtimes
    assert config_adapter_for("building_fire_alert") == (
        "domains.building_fire_alert.runtime.config:as_fire"
    )
    assert config_adapter_for("cold_chain_excursion") == (
        "oerf.platform.tenancy.config_resolver:as_cold_chain"
    )
    assert config_adapter_for("missing_domain") is None


def test_domain_transitions_come_from_the_pack_manifests() -> None:
    graphs = domain_transitions()
    assert graphs["building_fire_alert"]["OPEN"] == frozenset({"ALERTING", "CANCELLED"})
    assert graphs["cold_chain_excursion"]["OPEN"] == frozenset(
        {"DIAGNOSING", "CANCELLED"}
    )
    # transitions_for keeps the cold-chain graph as the unknown-domain default.
    assert transitions_for("building_fire_alert")["OPEN"] == frozenset(
        {"ALERTING", "CANCELLED"}
    )
    assert transitions_for(None)["OPEN"] == frozenset({"DIAGNOSING", "CANCELLED"})


def test_pack_handler_modules_come_from_the_manifests() -> None:
    modules = pack_handler_modules()
    assert "domains.building_fire_alert.runtime.handlers" in modules
    assert "oerf.platform.agent.handlers" in modules


def test_a_synthetic_pack_contributes_its_runtime_with_no_core_edit(tmp_path: Path) -> None:
    """A new pack's step and graph appear purely from its manifest."""

    from oerf.platform.workflow.registry import WorkflowRegistry

    pack = tmp_path / "third_domain"
    pack.mkdir()
    (pack / "pack.json").write_text(
        json.dumps({"id": "third_domain", "version": 1, "domain_schema": "domain_schema.json"}),
        encoding="utf-8",
    )
    (pack / "domain_schema.json").write_text(json.dumps({"type": "object"}), encoding="utf-8")
    (pack / "statemachine.asl.json").write_text("{}", encoding="utf-8")
    (pack / "workflow.json").write_text(
        json.dumps(
            {
                "domain": "third_domain",
                "version": 1,
                "state_machine_slug": "third",
                "asl_file": "statemachine.asl.json",
                "stages": [{"id": "detect", "label": "Detect"}],
                "statuses": [
                    {"state": "OPEN", "label": "Open", "tone": "neutral", "stage": "detect"}
                ],
                "actions": [
                    {
                        "id": "cancel",
                        "label": "Cancel",
                        "roles": ["tenant_admin"],
                        "needs_engagement": False,
                    }
                ],
                "timeouts": {
                    "step_seconds": 30,
                    "task_seconds": 60,
                    "state_machine_seconds": 60,
                },
                "steps": [
                    {
                        "phase": "open",
                        "function": "oerf-third-step-open",
                        "handler": "domains.third_domain.steps.open.handler",
                        "timeout_seconds": 30,
                        "step": "ThirdOpen",
                    }
                ],
                "runtime": {
                    "handlers": "domains.third_domain.runtime.handlers",
                    "config_adapter": None,
                    "transitions": {"OPEN": ["DONE"], "DONE": []},
                    "positions": {
                        "ThirdOpen": {
                            "stage": "OPEN",
                            "accepts": ["OPEN"],
                            "target": "DONE",
                        }
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    workflow = WorkflowRegistry(tmp_path).load("third_domain")

    assert workflow.runtime is not None
    assert workflow.runtime.transitions["OPEN"] == frozenset({"DONE"})
    assert workflow.runtime.positions["ThirdOpen"].target == "DONE"
    assert workflow.runtime.handlers == "domains.third_domain.runtime.handlers"


def test_registered_workflow_domains_lists_both_packs() -> None:
    domains = registered_workflow_domains()
    assert "building_fire_alert" in domains
    assert "cold_chain_excursion" in domains
