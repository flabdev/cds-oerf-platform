"""Diagnose loads and ranks resources from the pack (K14).

Cold chain reads the legacy ``FACILITY#`` rows through the generic catalog and
keeps its order. A pack that ranks by distance gets a nearest-first order from
the trigger location.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from oerf.platform.agent import handlers
from oerf.platform.agent.context import StepDependencies
from oerf.platform.agent.envelope import StepEnvelope
from oerf.platform.agent.handlers import HANDLERS, _diagnose_candidates
from oerf.platform.agent.idempotency import MemoryStepResultStore
from oerf.platform.incidents.repository import IncidentRepository
from oerf.platform.tenancy.config_resolver import as_cold_chain, get_config
from oerf.platform.tenancy.resources import MemoryResourceCatalog
from oerf.platform.workflow import DomainResources, ResourceType

TENANT = "t1"
SHIPMENT = "PH-2841"
NOW = datetime(2026, 10, 20, 10, 16, tzinfo=UTC)


def _dependencies(resources: MemoryResourceCatalog) -> StepDependencies:
    config = as_cold_chain(get_config(TENANT, "cold_chain_excursion"))
    incidents = IncidentRepository(clock=lambda: NOW)
    incident = incidents.create(
        tenant_id=TENANT,
        shipment_id=SHIPMENT,
        reason="temperature excursion",
        config_version=config.version,
        config_snapshot=config.model_dump(),
        domain="cold_chain_excursion",
    )
    incidents.transition(TENANT, incident.incident_id, from_state="OPEN", to_state="DIAGNOSING")
    return StepDependencies(
        incidents=incidents,
        results=MemoryStepResultStore(clock=lambda: NOW),
        resources=resources,
        clock=lambda: NOW,
    )


def _envelope(**workflow: Any) -> StepEnvelope:
    return StepEnvelope(
        step="Diagnose",
        tenant_id=TENANT,
        incident_id="INC-000001",
        shipment_id=SHIPMENT,
        workflow=workflow,
    )


def _legacy_facilities() -> MemoryResourceCatalog:
    return MemoryResourceCatalog(
        [
            {
                "tenant_id": TENANT,
                "facility_id": "FAC-A",
                "name": "Facility A",
                "drive_min": 9,
                "capacity_available": True,
                "approved": True,
                "emergency_fee_usd": 250,
                "lat": 17.47,
                "lon": 78.42,
            },
            {
                "tenant_id": TENANT,
                "facility_id": "FAC-B",
                "name": "Facility B",
                "drive_min": 21,
                "capacity_available": True,
                "approved": True,
                "emergency_fee_usd": 300,
            },
        ]
    )


def test_cold_chain_diagnose_keeps_the_facility_candidates_and_order() -> None:
    dependencies = _dependencies(_legacy_facilities())
    envelope = _envelope(trigger={"temperature_c": 9.0, "timestamp": "2026-10-20T10:10:00Z"})

    result = HANDLERS["Diagnose"](envelope, dependencies)

    facilities = result.workflow["context"]["facilities"]
    assert [row["facility_id"] for row in facilities] == ["FAC-A", "FAC-B"]
    assert facilities[0]["drive_min"] == 9.0
    assert facilities[0]["emergency_fee_usd"] == 250.0
    assert facilities[0]["type"] == "facility"
    assert facilities[0]["lat"] == 17.47


def test_a_distance_ranked_pack_orders_candidates_nearest_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        handlers,
        "load_resources",
        lambda _domain: DomainResources(
            domain="building_fire_alert",
            ranking="distance",
            types=(ResourceType(id="assembly_point", label="Assembly point"),),
        ),
    )
    catalog = MemoryResourceCatalog(
        [
            {
                "tenant_id": TENANT,
                "resource_id": "FAR",
                "type": "assembly_point",
                "lat": 17.40,
                "lon": 78.40,
            },
            {
                "tenant_id": TENANT,
                "resource_id": "NEAR",
                "type": "assembly_point",
                "lat": 17.46,
                "lon": 78.41,
            },
        ]
    )
    dependencies = _dependencies(catalog)
    trigger = {
        "temperature_c": 9.0,
        "timestamp": "2026-10-20T10:10:00Z",
        "latitude": 17.45,
        "longitude": 78.41,
    }
    envelope = _envelope(trigger=trigger)

    candidates = _diagnose_candidates(
        TENANT, "building_fire_alert", envelope.workflow, {"trigger": trigger}, dependencies
    )

    assert [row["id"] for row in candidates] == ["NEAR", "FAR"]
    assert candidates[0]["type"] == "assembly_point"
    assert candidates[0]["lat"] == 17.46


def test_a_nested_location_origin_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """B3 #119: the trigger location may be nested under ``location``."""

    monkeypatch.setattr(
        handlers,
        "load_resources",
        lambda _domain: DomainResources(
            domain="building_fire_alert",
            ranking="distance",
            types=(ResourceType(id="assembly_point", label="Assembly point"),),
        ),
    )
    catalog = MemoryResourceCatalog(
        [
            {
                "tenant_id": TENANT,
                "resource_id": "FAR",
                "type": "assembly_point",
                "lat": 17.40,
                "lon": 78.40,
            },
            {
                "tenant_id": TENANT,
                "resource_id": "NEAR",
                "type": "assembly_point",
                "lat": 17.46,
                "lon": 78.41,
            },
        ]
    )
    dependencies = _dependencies(catalog)
    trigger = {
        "metric": "smoke_alarm",
        "location": {"latitude": 17.45, "longitude": 78.41},
    }
    envelope = _envelope(trigger=trigger)

    candidates = _diagnose_candidates(
        TENANT, "building_fire_alert", envelope.workflow, {"trigger": trigger}, dependencies
    )

    assert [row["id"] for row in candidates] == ["NEAR", "FAR"]


def test_a_tenant_with_none_of_the_primary_type_gets_no_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B3 #119: a pack's primary type filters the set; a mismatch is empty,
    not every type."""

    monkeypatch.setattr(
        handlers,
        "load_resources",
        lambda _domain: DomainResources(
            domain="building_fire_alert",
            ranking="distance",
            types=(ResourceType(id="assembly_point", label="Assembly point"),),
        ),
    )
    catalog = MemoryResourceCatalog(
        [
            {
                "tenant_id": TENANT,
                "resource_id": "FAC",
                "type": "facility",
                "lat": 17.40,
                "lon": 78.40,
            },
        ]
    )
    dependencies = _dependencies(catalog)
    envelope = _envelope(trigger={"latitude": 17.45, "longitude": 78.41})

    candidates = _diagnose_candidates(
        TENANT, "building_fire_alert", envelope.workflow, {}, dependencies
    )

    assert candidates == []
