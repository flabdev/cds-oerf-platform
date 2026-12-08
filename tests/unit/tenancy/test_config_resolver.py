"""Tests for tenant and domain configuration resolution."""

import json
import shutil
from importlib.resources import files
from pathlib import Path

import pytest
from pydantic import ValidationError

from oerf.platform.tenancy.config_resolver import (
    ConfigInvalid,
    DomainNotFound,
    FileConfigRepository,
    ResolvedDocument,
    TenantNotFound,
    as_cold_chain,
    find_repo_root,
    get_config,
)


def test_t1_cold_chain_config_resolves_product_profiles() -> None:
    resolved = get_config(tenant_id="t1", domain="cold_chain_excursion")
    config = as_cold_chain(resolved)

    assert isinstance(resolved, ResolvedDocument)
    assert resolved.section["product_profiles"][0]["id"] == "PP-2-8-45"
    biologic = config.product_profile("PP-2-8-45")
    ambient = config.product_profile("PP-15-25-120")

    assert config.tenant_id == "t1"
    assert config.domain == "cold_chain_excursion"
    assert biologic.range_c == [2, 8]
    assert biologic.excursion_allowance_min == 45
    assert ambient.range_c == [15, 25]
    assert ambient.excursion_allowance_min == 120
    assert config.assessment.unload_min == 4
    assert config.trigger.condition == "above_upper"
    assert config.trigger.debounce_readings == 2
    assert config.communication_profile.tone == "direct"
    assert config.communication_profile.locale == "en"
    assert config.communication_profile.branding == "Acme Pharma Logistics"


def test_unknown_tenant_is_rejected() -> None:
    with pytest.raises(TenantNotFound, match="does not exist"):
        get_config(tenant_id="missing", domain="cold_chain_excursion")


def test_unknown_domain_is_rejected() -> None:
    with pytest.raises(DomainNotFound, match="not subscribed"):
        get_config(tenant_id="t1", domain="no_such_domain")


def test_blank_domain_is_rejected() -> None:
    with pytest.raises(DomainNotFound, match="non-empty"):
        get_config(tenant_id="t1", domain="  ")


def test_blank_tenant_is_rejected() -> None:
    with pytest.raises(ValidationError, match="non-empty"):
        get_config(tenant_id="  ", domain="cold_chain_excursion")


def test_tenant_override_replaces_domain_default(tmp_path: Path) -> None:
    root = _copy_config_tree(tmp_path)
    override = root / "sim" / "seed" / "t1" / "domains" / "cold_chain_excursion.json"
    document = json.loads(override.read_text(encoding="utf-8"))
    document["product_profiles"][0]["excursion_allowance_min"] = 30
    override.write_text(json.dumps(document), encoding="utf-8")

    config = as_cold_chain(
        get_config(
            tenant_id="t1",
            domain="cold_chain_excursion",
            repository=FileConfigRepository(root),
        )
    )

    assert config.product_profile("PP-2-8-45").excursion_allowance_min == 30
    assert config.assessment.unload_min == 4


def test_invalid_configuration_is_rejected(tmp_path: Path) -> None:
    root = _copy_config_tree(tmp_path)
    override = root / "sim" / "seed" / "t1" / "domains" / "cold_chain_excursion.json"
    document = json.loads(override.read_text(encoding="utf-8"))
    document["product_profiles"][0]["excursion_allowance_min"] = -1
    override.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ConfigInvalid, match="invalid"):
        get_config(
            tenant_id="t1",
            domain="cold_chain_excursion",
            repository=FileConfigRepository(root),
        )


def test_subscribed_domain_without_template_is_rejected(tmp_path: Path) -> None:
    root = _copy_config_tree(tmp_path)
    tenant_path = root / "sim" / "seed" / "t1" / "tenant.json"
    tenant = json.loads(tenant_path.read_text(encoding="utf-8"))
    tenant["domains"].append("missing_domain")
    tenant_path.write_text(json.dumps(tenant), encoding="utf-8")

    with pytest.raises(DomainNotFound, match="does not exist"):
        get_config(
            tenant_id="t1",
            domain="missing_domain",
            repository=FileConfigRepository(root),
        )


def test_domain_and_seed_files_are_package_resources() -> None:
    defaults = files("domains").joinpath("cold_chain_excursion", "defaults.json")
    schema = files("domains").joinpath("cold_chain_excursion", "schema.json")
    pack = files("domains").joinpath("cold_chain_excursion", "pack.json")
    domain_schema = files("domains").joinpath("cold_chain_excursion", "domain_schema.json")
    tenant = files("sim").joinpath("seed", "t1", "tenant.json")

    assert defaults.is_file()
    assert schema.is_file()
    assert pack.is_file()
    assert domain_schema.is_file()
    assert tenant.is_file()
    repository = FileConfigRepository()
    assert repository.read_defaults("cold_chain_excursion")["domain"] == "cold_chain_excursion"


def _copy_config_tree(tmp_path: Path) -> Path:
    source = find_repo_root()
    shutil.copytree(source / "domains", tmp_path / "domains")
    shutil.copytree(source / "sim" / "seed", tmp_path / "sim" / "seed")
    return tmp_path


def test_legacy_string_communication_profile_snapshot_runs_next_step(tmp_path: Path) -> None:
    """B10: pre-v2 incidents pinning communication_profile='cp_default_v1' still run."""

    from datetime import UTC, datetime

    from oerf.platform.agent.context import StepDependencies, pinned_config
    from oerf.platform.agent.envelope import StepEnvelope
    from oerf.platform.agent.handlers import assess
    from oerf.platform.agent.idempotency import MemoryStepResultStore
    from oerf.platform.incidents.repository import IncidentRepository
    from oerf.platform.tenancy.config_resolver import ResolvedConfig

    defaults = FileConfigRepository().read_defaults("cold_chain_excursion")
    # Mirror INC-000152: pre-v2 snapshot with string communication_profile and no generic_triggers.
    legacy_snapshot = {**defaults, "tenant_id": "t1", "communication_profile": "cp_default_v1"}
    legacy_snapshot.pop("generic_triggers", None)

    resolved = ResolvedConfig.model_validate(legacy_snapshot)
    assert resolved.communication_profile.tone == "direct"
    assert resolved.communication_profile.locale == "en"
    assert resolved.communication_profile.branding == "Acme Pharma Logistics"

    now = datetime(2026, 12, 2, 10, 15, tzinfo=UTC)
    incidents = IncidentRepository(clock=lambda: now)
    incident = incidents.create(
        tenant_id="t1",
        shipment_id="PH-2841",
        reason="ABOVE_MAX",
        config_version=1,
        config_snapshot=legacy_snapshot,
    )
    incidents.transition("t1", incident.incident_id, from_state="OPEN", to_state="DIAGNOSING")
    dependencies = StepDependencies(
        incidents=incidents,
        results=MemoryStepResultStore(),
        clock=lambda: now,
    )

    pinned = pinned_config(incidents.get("t1", incident.incident_id), dependencies)
    assert pinned.resolved.communication_profile.branding == "Acme Pharma Logistics"

    envelope = StepEnvelope(
        step="Assess",
        tenant_id="t1",
        incident_id=incident.incident_id,
        shipment_id="PH-2841",
        workflow={
            "domain": "cold_chain_excursion",
            "ship_time": "2026-12-02T10:10:00Z",
            "context": {
                "product_profile_id": "PP-2-8-45",
                "range_c": [2, 8],
                "allowance_minutes": 45,
                "trigger": {"temperature_c": 8.6, "timestamp": "2026-12-02T10:10:00Z"},
                "facilities": [
                    {
                        "facility_id": "FAC-A",
                        "name": "Cold Store A",
                        "drive_min": 12,
                        "capacity_available": True,
                        "approved": True,
                        "emergency_fee_usd": 200,
                    }
                ],
            },
            "diagnosis_result": {"status": "answered", "intent": "unit_stopped"},
        },
    )
    after = assess(envelope, dependencies)
    assert after.workflow["assessment"]["has_feasible_options"] is True
    assert after.workflow["assessment"]["recommended_option"] == "continue"

    # Stored CONFIG# rows holding legacy string communication_profile also resolve via get_config.
    root = _copy_config_tree(tmp_path)
    tenant_config_path = root / "sim" / "seed" / "t1" / "domains" / "cold_chain_excursion.json"
    stored = json.loads(tenant_config_path.read_text(encoding="utf-8"))
    stored["communication_profile"] = "cp_default_v1"
    tenant_config_path.write_text(json.dumps(stored), encoding="utf-8")

    live = as_cold_chain(
        get_config("t1", "cold_chain_excursion", repository=FileConfigRepository(root))
    )
    assert live.communication_profile.tone == "direct"
    assert live.communication_profile.locale == "en"
    assert live.communication_profile.branding == "Acme Pharma Logistics"
