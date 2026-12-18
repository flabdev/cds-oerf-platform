"""Shared in-memory ports and fixtures for the building fire alert pack tests.

The fire step handlers are driven directly with these in-memory dependencies,
the same way the cold-chain handler tests do. Keeping them here lets more than
one test module exercise fire steps without importing from another test file.
"""

from __future__ import annotations

from datetime import UTC, datetime

from oerf.platform.agent.context import StepDependencies
from oerf.platform.agent.envelope import StepEnvelope
from oerf.platform.agent.idempotency import MemoryStepResultStore
from oerf.platform.incidents.repository import IncidentRepository
from oerf.platform.tenancy.resources import MemoryResourceCatalog

TENANT = "t3"
BUILDING = "BLD-1"
NOW = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)


class Contacts:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def list_contacts(self, tenant_id: str) -> list[dict]:
        return [dict(row) for row in self._rows if row.get("tenant_id") == tenant_id]


class Reporter:
    def publish(self, *, tenant_id: str, incident_id: str) -> dict:
        return {
            "report_key": f"reports/{tenant_id}/{incident_id}/v1.html",
            "s3_uri": f"s3://reports/{tenant_id}/{incident_id}/v1.html",
            "report_version": 1,
            "sha256": "0" * 64,
            "generated_at": "2026-12-06T10:05:00Z",
            "sections": ["incident", "roll_call"],
        }


def resources() -> MemoryResourceCatalog:
    return MemoryResourceCatalog(
        [
            {
                "tenant_id": TENANT,
                "resource_id": "AP-1",
                "type": "assembly_point",
                "lat": 17.47,
                "lon": 78.42,
            },
            {
                "tenant_id": TENANT,
                "resource_id": "FS-1",
                "type": "fire_station",
                "lat": 17.45,
                "lon": 78.40,
            },
        ]
    )


def dependencies(
    config_snapshot: dict | None = None,
    *,
    clock=None,
    roll_calls=None,
    contacts: list[dict] | None = None,
) -> StepDependencies:
    moment = clock or (lambda: NOW)
    incidents = IncidentRepository(clock=moment)
    incidents.create(
        tenant_id=TENANT,
        shipment_id=BUILDING,
        reason="SMOKE_DETECTED",
        config_version=1,
        config_snapshot=config_snapshot or {"domain": "building_fire_alert", "version": 1},
        domain="building_fire_alert",
    )
    return StepDependencies(
        incidents=incidents,
        results=MemoryStepResultStore(clock=moment),
        resources=resources(),
        reports=Reporter(),
        contacts=Contacts(
            contacts
            if contacts is not None
            else [
                {"tenant_id": TENANT, "contact_id": "C-1", "role": "resident"},
                {"tenant_id": TENANT, "contact_id": "C-2", "role": "resident"},
            ]
        ),
        roll_calls=roll_calls,
        clock=moment,
    )


def envelope(step: str, **workflow) -> StepEnvelope:
    return StepEnvelope(
        step=step,
        tenant_id=TENANT,
        incident_id="INC-000001",
        shipment_id=BUILDING,
        workflow=workflow,
    )
