"""Pack-driven runtime routing (K28).

The step phase map, its handler modules, and the cadence/message pack files are
resolved from each pack's manifest, not from a cold-chain literal. Cold chain
keeps its exact map; a second (or synthetic third) pack routes with no core
edit.
"""

from __future__ import annotations

import json
from pathlib import Path

from oerf.platform.agent import runtime
from oerf.platform.cadence.policy import load_policies
from oerf.platform.tenancy.published import load_message_catalog
from oerf.platform.workflow import load_workflow

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_cold_chain_phase_map_is_unchanged() -> None:
    assert runtime.PHASES["open"] == "OPEN"
    assert runtime.PHASES["context"] == "GatherContext"
    assert runtime.PHASES["verify"] == "Verify"
    assert runtime.PHASES["cancel"] == "Cancel"
    assert runtime.PHASES["secure_facility_fallback"] == "SecureFacilityFallback"
    assert runtime.PHASES["facility_decision"] == "FacilityDecision"
    assert runtime.MODULES["open"] == "domains.cold_chain_excursion.steps.open"
    assert runtime.MODULES["secure_facility_fallback"] == (
        "domains.cold_chain_excursion.steps.secure_facility"
    )


def test_fire_phase_map_comes_from_its_manifest() -> None:
    assert runtime.PHASES["fire_open"] == "FireOpen"
    assert runtime.PHASES["fire_broadcast"] == "FireBroadcast"
    assert runtime.PHASES["fire_close"] == "FireClose"
    assert runtime.MODULES["fire_open"] == "domains.building_fire_alert.steps.fire_open"
    assert runtime.MODULES["fire_broadcast"] == (
        "domains.building_fire_alert.steps.fire_broadcast"
    )


def test_phase_map_equals_the_packs_own_step_names() -> None:
    """Every pack's declared step names are present, with its handler module."""

    for domain in ("cold_chain_excursion", "building_fire_alert"):
        workflow = load_workflow(domain)
        for phase, step in workflow.step_names().items():
            assert runtime.PHASES[phase] == step, (domain, phase)
        for phase, module in workflow.step_handlers().items():
            step = workflow.step_names().get(phase)
            if step is None:
                continue
            assert runtime.MODULES[phase] == module.rsplit(".handler", 1)[0]


def test_cadence_and_messages_resolve_by_domain() -> None:
    cold = load_policies("cold_chain_excursion")
    fire = load_policies("building_fire_alert")

    assert "critical_field" in cold
    assert "roll_call" in fire
    # Default (no domain) keeps cold chain.
    assert set(load_policies()) == set(cold)

    fire_messages = load_message_catalog(domain="building_fire_alert")
    assert "resident_alert" in fire_messages["messages"]
    cold_messages = load_message_catalog(domain="cold_chain_excursion")
    assert "driver_checkin" in cold_messages["messages"]


def test_fire_messages_use_the_building_name_not_a_literal() -> None:
    """B2: fire templates name ``{building_name}`` and never hard-code a building."""

    from oerf.platform.channels.templates import render_message

    messages = load_message_catalog(domain="building_fire_alert")
    bodies = messages["messages"]

    for template_id, entry in bodies.items():
        for channel, body in entry.items():
            assert "Meridian" not in body, (template_id, channel)

    facts = {
        "building_name": "Harbour House",
        "emergency_number": "112",
        "fire_number": "101",
        "minutes": 5,
        "answer": "safe",
        "status": "responding",
        "next_step": "await the all-clear",
        "resource_name": "North gate",
        "directions": "turn left at the gate",
    }
    for template_id in ("resident_alert", "resident_reminder", "security_rollcall", "all_clear"):
        body = render_message(messages, template_id, "whatsapp", facts)
        assert "Harbour House" in body
        assert "Meridian" not in body
    # K20 life-safety: the resident alert names the emergency number.
    alert = render_message(messages, "resident_alert", "whatsapp", facts)
    assert "112" in alert


def test_a_synthetic_third_pack_routes_with_no_core_edit(tmp_path: Path) -> None:
    """A new pack's phases appear in the maps purely from its manifest."""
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
            }
        ),
        encoding="utf-8",
    )

    workflow = load_workflow_from(tmp_path, "third_domain")
    assert workflow.step_names() == {"open": "ThirdOpen"}
    assert workflow.step_handlers() == {"open": "domains.third_domain.steps.open.handler"}


def load_workflow_from(root: Path, domain: str):
    from oerf.platform.workflow.registry import WorkflowRegistry

    return WorkflowRegistry(root).load(domain)
