"""The domain-pack workflow registry drives deployment and metadata (K13).

These tests read the pack files only. They do not call AWS and they do not
synthesize CloudFormation. The infra parity asserted here is the same parity
``tests/unit/test_data_stack.py`` and ``tests/unit/test_statemachine_definition.py``
check through a synthesized template.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from infra import step_functions as sf
from infra.naming import Stage
from oerf.platform.tenancy.config_errors import ConfigInvalid
from oerf.platform.workflow import (
    COLD_CHAIN_DOMAIN,
    WorkflowRegistry,
    cold_chain_workflow,
    load_workflow,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
COLD_CHAIN_ASL = REPO_ROOT / "domains" / "cold_chain_excursion" / "statemachine.asl.json"
COLD_CHAIN_ENGAGE = REPO_ROOT / "domains" / "cold_chain_excursion" / "engage_party.asl.json"

_PLACEHOLDER = re.compile(r"__[A-Z0-9_]+_ARN__")


# --------------------------------------------------------------------------
# Cold-chain parity: the registry reproduces what the platform already shipped
# --------------------------------------------------------------------------


def test_cold_chain_metadata_is_readable() -> None:
    workflow = cold_chain_workflow()

    assert workflow.domain == "cold_chain_excursion"
    assert workflow.state_machine_slug == "cold-chain"
    assert [stage.id for stage in workflow.stages] == [
        "detect",
        "understand",
        "assess",
        "coordinate",
        "act",
        "verify",
        "close",
    ]
    assert workflow.stage_for("OPEN") == "detect"
    assert workflow.stage_for("IN_TRANSIT") == "act"
    assert workflow.stage_for("CLOSED") == "close"
    # Escalated and cancelled are not on the seven-stage track.
    assert workflow.stage_for("ESCALATED") is None
    assert workflow.stage_for("CANCELLED") is None
    # An unknown state has no status.
    assert workflow.status("NOT_A_STATE") is None


def test_cold_chain_cancelled_is_never_green() -> None:
    workflow = cold_chain_workflow()

    assert workflow.status("CANCELLED").tone == "grey"
    assert workflow.status("CLOSED").tone == "green"


def test_cold_chain_actions_carry_their_roles() -> None:
    workflow = cold_chain_workflow()

    assert {action.id for action in workflow.actions} == {
        "cancel",
        "confirm_transfer",
        "pick_option",
        "review_qa",
    }
    qa = workflow.action("review_qa")
    assert qa is not None
    assert qa.roles == ("platform_admin", "tenant_admin")
    assert qa.needs_engagement is False
    assert workflow.action("confirm_transfer").needs_engagement is True


def test_cold_chain_timeouts_match_the_pack() -> None:
    timeouts = cold_chain_workflow().timeouts

    assert timeouts.step_seconds == 30
    assert timeouts.task_seconds == 60
    assert timeouts.state_machine_seconds == 691200


def test_the_module_constants_are_the_cold_chain_pack_projection() -> None:
    workflow = cold_chain_workflow()

    assert sf.STEP_FUNCTION_NAMES == workflow.step_function_names()
    assert sf.STEP_HANDLERS == workflow.step_handlers()
    assert sf.ASL_STEP_PLACEHOLDERS == workflow.asl_step_placeholders()
    assert sf.ENGAGE_FUNCTION_NAMES == workflow.engage_function_names()
    assert sf.ASL_ENGAGE_PLACEHOLDERS == workflow.asl_engage_placeholders()
    assert sf.CHANNEL_ROUTER_NAME == workflow.channel_router
    assert sf.COLD_CHAIN_DOMAIN == workflow.domain


def test_the_manifest_covers_every_asl_placeholder() -> None:
    """Every ``__STEP_*`` and ``__ENGAGE_*`` token in the ASL is in the map."""

    workflow = cold_chain_workflow()
    main = set(_PLACEHOLDER.findall(COLD_CHAIN_ASL.read_text(encoding="utf-8")))
    engage = set(_PLACEHOLDER.findall(COLD_CHAIN_ENGAGE.read_text(encoding="utf-8")))

    step_tokens = {token for token in main if token.startswith("__STEP_")}
    engage_tokens = {token for token in engage if token.startswith("__ENGAGE_")}

    assert step_tokens == set(workflow.asl_step_placeholders())
    assert engage_tokens == set(workflow.asl_engage_placeholders())
    # The shared placeholders are not pack steps: the router and the nested
    # engagement machine. C0 wired every cold-chain task, so no task points at
    # the stub in the deployed definition.
    assert "__CHANNEL_ROUTER_ARN__" in main
    assert "__ENGAGE_PARTY_ARN__" in main
    assert "__CHANNEL_ROUTER_ARN__" in engage
    assert "__STUB_ARN__" not in main


def test_the_default_loader_matches_the_installed_package() -> None:
    assert load_workflow(COLD_CHAIN_DOMAIN) == cold_chain_workflow()
    assert WorkflowRegistry(REPO_ROOT / "domains").registered_domains() == (
        "building_fire_alert",
        "cold_chain_excursion",
    )


def test_the_real_fire_pack_loads_through_the_registry() -> None:
    """K20's pack is a real directory, not only a tmp fixture."""

    workflow = WorkflowRegistry(REPO_ROOT / "domains").load("building_fire_alert")

    assert workflow.domain == "building_fire_alert"
    assert workflow.state_machine_slug == "building-fire"
    assert workflow.asl_path().is_file()
    assert workflow.engage_asl_path().is_file()
    assert workflow.step_handlers()["open"] == (
        "domains.building_fire_alert.steps.fire_open.handler"
    )
    assert workflow.step_function_names()["broadcast"] == "oerf-fire-step-broadcast"


# --------------------------------------------------------------------------
# A second pack routes through the same loader with no change to core code
# --------------------------------------------------------------------------

_SECOND_PACK = "sample_fire"


def test_a_second_pack_resolves_its_own_handlers_and_asl(tmp_path: Path) -> None:
    _write_pack(tmp_path, _SECOND_PACK)
    registry = WorkflowRegistry(tmp_path)

    assert registry.registered_domains() == (COLD_CHAIN_DOMAIN, _SECOND_PACK)

    workflow = registry.load(_SECOND_PACK)

    assert workflow.state_machine_slug == "fire-alarm"
    assert workflow.step_function_names() == {
        "detect": "oerf-fire-detect",
        "broadcast": "oerf-fire-broadcast",
    }
    assert workflow.step_handlers()["broadcast"] == (
        "domains.sample_fire.steps.broadcast.handler"
    )
    assert workflow.asl_step_placeholders() == {
        "__STEP_DETECT_ARN__": "detect",
        "__STEP_BROADCAST_ARN__": "broadcast",
    }
    # Its ASL is its own file, not the cold-chain machine.
    asl = workflow.asl_path()
    assert asl == tmp_path / _SECOND_PACK / "fire.asl.json"
    assert asl.is_file()
    assert "cold_chain" not in str(asl)


def test_the_second_pack_deploys_under_the_same_name_helper(tmp_path: Path) -> None:
    """A pack's functions become names without a new code path in infra."""

    _write_pack(tmp_path, _SECOND_PACK)
    workflow = WorkflowRegistry(tmp_path).load(_SECOND_PACK)

    main = sf.step_function_names(workflow, Stage("main"))
    dev = sf.step_function_names(workflow, Stage("dev"))

    assert main == {"detect": "oerf-fire-detect", "broadcast": "oerf-fire-broadcast"}
    assert dev == {"detect": "oerf-dev-fire-detect", "broadcast": "oerf-dev-fire-broadcast"}
    # The cold-chain projection is untouched by loading another pack.
    assert sf.STEP_FUNCTION_NAMES["open"] == "oerf-step-open"


def test_two_packs_do_not_collide_on_a_domain_or_a_function(tmp_path: Path) -> None:
    _write_pack(tmp_path, _SECOND_PACK)
    registry = WorkflowRegistry(tmp_path)

    fire = registry.load(_SECOND_PACK)
    cold = registry.load(COLD_CHAIN_DOMAIN)

    assert fire.domain != cold.domain
    assert fire.state_machine_slug != cold.state_machine_slug
    assert not set(fire.step_function_names().values()) & set(cold.step_function_names().values())



# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------


def test_a_status_pointing_at_an_unknown_stage_is_rejected(tmp_path: Path) -> None:
    _write_pack(tmp_path, _SECOND_PACK, status_stage="not_a_stage")

    with pytest.raises(ConfigInvalid, match="not a declared stage"):
        WorkflowRegistry(tmp_path).load(_SECOND_PACK)


def test_a_missing_step_handler_is_rejected(tmp_path: Path) -> None:
    _write_pack(tmp_path, _SECOND_PACK)
    path = tmp_path / _SECOND_PACK / "workflow.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["steps"][0].pop("handler")
    path.write_text(json.dumps(document) + "\n", encoding="utf-8")

    with pytest.raises(ConfigInvalid, match="handler"):
        WorkflowRegistry(tmp_path).load(_SECOND_PACK)


def test_a_manifest_declaring_another_domain_is_rejected(tmp_path: Path) -> None:
    _write_pack(tmp_path, _SECOND_PACK)
    path = tmp_path / _SECOND_PACK / "workflow.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["domain"] = "something_else"
    path.write_text(json.dumps(document) + "\n", encoding="utf-8")

    with pytest.raises(ConfigInvalid, match="does not match"):
        WorkflowRegistry(tmp_path).load(_SECOND_PACK)


def test_only_packs_with_a_workflow_manifest_are_listed(tmp_path: Path) -> None:
    _write_pack(tmp_path, _SECOND_PACK)
    # A config-only pack: pack.json but no workflow manifest.
    orphan = tmp_path / "config_only"
    orphan.mkdir()
    (orphan / "pack.json").write_text(
        json.dumps({"id": "config_only", "version": 1, "domain_schema": "domain_schema.json"})
        + "\n",
        encoding="utf-8",
    )

    assert WorkflowRegistry(tmp_path).registered_domains() == (
        COLD_CHAIN_DOMAIN,
        _SECOND_PACK,
    )



# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def _write_pack(root: Path, domain_id: str, *, status_stage: str = "alert") -> Path:
    domain = root / domain_id
    domain.mkdir()
    (domain / "pack.json").write_text(
        json.dumps({"id": domain_id, "version": 1, "domain_schema": "domain_schema.json"}) + "\n",
        encoding="utf-8",
    )
    (domain / "fire.asl.json").write_text(
        json.dumps({"StartAt": "Detect", "States": {"Detect": {"Type": "Succeed"}}}) + "\n",
        encoding="utf-8",
    )
    manifest = {
        "domain": domain_id,
        "version": 1,
        "state_machine_slug": "fire-alarm",
        "asl_file": "fire.asl.json",
        "stages": [{"id": "alert", "label": "Alert"}],
        "statuses": [
            {"state": "FIRING", "label": "Firing", "tone": "red", "stage": status_stage},
        ],
        "actions": [
            {
                "id": "evacuate",
                "label": "Evacuate",
                "roles": ["ops_user"],
                "needs_engagement": True,
            }
        ],
        "timeouts": {"step_seconds": 30, "task_seconds": 60, "state_machine_seconds": 3600},
        "steps": [
            {
                "phase": "detect",
                "function": "oerf-fire-detect",
                "handler": "domains.building_fire_alert.steps.detect.handler",
                "timeout_seconds": 30,
            },
            {
                "phase": "broadcast",
                "function": "oerf-fire-broadcast",
                "handler": "domains.sample_fire.steps.broadcast.handler",
                "timeout_seconds": 30,
            },
        ],
    }
    (domain / "workflow.json").write_text(json.dumps(manifest) + "\n", encoding="utf-8")

    # The two-packs assertions also need a cold-chain manifest beside it.
    cold = root / COLD_CHAIN_DOMAIN
    if not cold.exists():
        cold.mkdir()
        (cold / "pack.json").write_text(
            json.dumps(
                {"id": COLD_CHAIN_DOMAIN, "version": 1, "domain_schema": "domain_schema.json"}
            )
            + "\n",
            encoding="utf-8",
        )
        source = REPO_ROOT / "domains" / COLD_CHAIN_DOMAIN / "workflow.json"
        (cold / "workflow.json").write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    return domain

