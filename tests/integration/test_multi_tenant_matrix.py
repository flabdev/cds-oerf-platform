"""Multi-tenant test matrix (K21).

t1, t2, sbx (cold chain) and t3 (fire) in one deployment: tenant isolation,
per-tenant config and decision model, per-country channels, and publishing
during a running incident. These are credential-free and deterministic; the
matrix runs in CI with the rest of the unit suite.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from oerf.platform.incidents.repository import IncidentRepository
from oerf.platform.tenancy.config_resolver import (
    as_cold_chain,
    get_config,
)
from oerf.platform.tenancy.published import (
    MemoryRows,
    resolve_channels,
    resolve_profile,
)
from oerf.platform.workflow import load_resources, load_workflow
from sim.seed.load import load_seed

NOW = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)

#: tenant -> (domain, subscribed domains). The seed is the source of truth.
TENANTS = {
    "t1": "cold_chain_excursion",
    "t2": "cold_chain_excursion",
    "t3": "building_fire_alert",
    "sbx": "cold_chain_excursion",
}


@pytest.mark.parametrize("tenant,domain", sorted(TENANTS.items()))
def test_each_tenant_is_subscribed_to_its_domain(tenant: str, domain: str) -> None:
    seed = load_seed(tenant)

    assert seed["tenant"]["domains"] == [domain]


@pytest.mark.parametrize("tenant,domain", sorted(TENANTS.items()))
def test_each_tenant_resolves_only_its_own_domain(tenant: str, domain: str) -> None:
    config = get_config(tenant, domain)

    assert config.domain == domain
    other = "building_fire_alert" if domain == "cold_chain_excursion" else "cold_chain_excursion"
    with pytest.raises(Exception):
        get_config(tenant, other)


@pytest.mark.parametrize("tenant,domain", sorted(TENANTS.items()))
def test_each_tenants_pack_loads_its_own_workflow(tenant: str, domain: str) -> None:
    workflow = load_workflow(domain)

    assert workflow.domain == domain
    # The fire pack ranks by distance; cold chain keeps the allowance maths.
    resources = load_resources(domain)
    if domain == "building_fire_alert":
        assert resources.ranking == "distance"
        assert set(resources.ids()) == {"assembly_point", "fire_station"}
    else:
        assert resources.ranking == "allowance_projection"
        assert resources.ids() == ("facility",)


def test_a_cold_chain_tenant_and_a_fire_tenant_do_not_share_config() -> None:
    cold = as_cold_chain(get_config("t1", "cold_chain_excursion"))
    fire = get_config("t3", "building_fire_alert")

    assert cold.domain == "cold_chain_excursion"
    assert fire.domain == "building_fire_alert"
    # The cold-chain typed model refuses the fire document.
    with pytest.raises(Exception):
        as_cold_chain(fire)


def test_incidents_are_isolated_between_tenants() -> None:
    store = IncidentRepository(clock=lambda: NOW)
    first = store.create(
        tenant_id="t1", shipment_id="PH-2841", reason="TEMPERATURE_ABOVE_MAX"
    )
    second = store.create(tenant_id="t3", shipment_id="BLD-01", reason="SMOKE_DETECTED")

    assert first.incident_id == second.incident_id == "INC-000001"
    # Each tenant's incident is reachable only under its own tenant key.
    assert store.get("t1", "INC-000001").shipment_id == "PH-2841"
    assert store.get("t3", "INC-000001").shipment_id == "BLD-01"
    with pytest.raises(Exception):
        store.get("t2", "INC-000001")


@pytest.mark.parametrize("tenant", sorted(TENANTS))
def test_per_tenant_country_channel_row_selects_its_own_order(tenant: str) -> None:
    store = MemoryRows(
        profiles={tenant: {"country": "IN", "locale": "en", "time_zone": "Asia/Kolkata"}},
        channels={
            (tenant, "IN"): {"version": 2, "priority": ["whatsapp", "sms"], "locale": "en"},
            (tenant, "US"): {"version": 1, "priority": ["sms"], "locale": "en"},
        },
    )

    profile = resolve_profile(tenant, store)
    account = resolve_channels(tenant, store)

    assert profile.country == "IN"
    assert account.country == "IN"
    assert account.priority == ["whatsapp", "sms"]


def test_one_tenant_uses_a_channel_the_other_does_not() -> None:
    store = MemoryRows(
        profiles={
            "t1": {"country": "IN", "locale": "en", "time_zone": "Asia/Kolkata"},
            "t2": {"country": "US", "locale": "en", "time_zone": "UTC"},
        },
        channels={
            ("t1", "IN"): {"version": 1, "priority": ["whatsapp"], "locale": "en"},
            ("t2", "US"): {"version": 1, "priority": ["sms"], "locale": "en"},
        },
    )

    t1 = resolve_channels("t1", store)
    t2 = resolve_channels("t2", store)

    assert t1.allows("whatsapp") and not t1.allows("sms")
    assert t2.allows("sms") and not t2.allows("whatsapp")


def test_publishing_during_a_running_incident_keeps_the_pinned_snapshot() -> None:
    from oerf.platform.tenancy.dynamo_config import DynamoConfigRepository
    from oerf.platform.tenancy.publisher import ConfigPublisher
    from tests.unit.support.fake_dynamo import FakeDynamoClient

    repository = DynamoConfigRepository(FakeDynamoClient(), "tenant")
    repository.register_tenant("t2", ["cold_chain_excursion"])
    publisher = ConfigPublisher(repository, clock=lambda: NOW)
    publisher.save_draft("t2", "cold_chain_excursion", _profile(45))
    first = publisher.publish("t2", "cold_chain_excursion", published_by="tenant_admin")

    opened = as_cold_chain(get_config("t2", "cold_chain_excursion", repository=repository))
    incident = IncidentRepository(clock=lambda: NOW).create(
        tenant_id="t2",
        shipment_id="PH-1",
        reason="TEMPERATURE_ABOVE_MAX",
        config_version=opened.version,
        config_snapshot=opened.model_dump(),
    )

    # Publish a new version while the incident is running.
    publisher.save_draft("t2", "cold_chain_excursion", _profile(30))
    second = publisher.publish("t2", "cold_chain_excursion", published_by="tenant_admin")

    assert first.config_version == 1
    assert second.config_version == 2
    # The running incident keeps its pinned version 1.
    assert incident.config_version == 1
    assert incident.config_snapshot is not None
    assert incident.config_snapshot["version"] == 1
    live = as_cold_chain(get_config("t2", "cold_chain_excursion", repository=repository))
    assert live.version == 2


def test_decision_model_is_per_tenant(monkeypatch) -> None:
    from oerf.platform.tenancy import decision_model as dm

    monkeypatch.setenv("TENANT_TABLE_NAME", "tenant")
    model = dm.DecisionModel(
        min_confidence=0.8,
        data_egress_consent=True,
        questions={
            "critical_field": dm.QuestionDecision(
                providers=dm.ProviderFlags(jev=True),
                proposer_order=["jev"],
            )
        },
    )

    # The model enables Jev for one question only.
    assert model.allow("jev", "critical_field") is True
    assert model.allow("jev", "partner_request") is False

    # A tenant with a published row gets it; one without keeps deployment flags.
    monkeypatch.setattr(
        dm,
        "_override",
        lambda tenant, _domain, _table: (
            {"decision_model": model.model_dump()} if tenant == "t1" else {}
        ),
    )
    assert dm.published_decision_model("t1", "cold_chain_excursion") is not None
    assert dm.published_decision_model("t2", "cold_chain_excursion") is None


def _profile(allowance: float) -> dict:
    return {
        "product_profiles": [
            {
                "id": "PP-2-8-45",
                "name": "Biologic 2-8",
                "range_c": [2, 8],
                "excursion_allowance_min": allowance,
                "allowance_mode": "cumulative",
            }
        ]
    }

