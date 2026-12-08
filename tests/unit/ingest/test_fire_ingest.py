"""A fire detector event routes to the building fire alert domain (K20).

The ingest handler resolves the domain from the device, picks the fire config,
and starts the fire state machine (via ``STATE_MACHINE_ARNS``) rather than the
cold-chain default.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from domains.building_fire_alert.runtime.config import as_fire
from oerf.platform.incidents.debounce import MemoryDebounce
from oerf.platform.incidents.repository import IncidentRepository
from oerf.platform.ingest.handler import IngestDependencies, handler as ingest
from oerf.platform.tenancy.config_resolver import get_config

NOW = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
TENANT = "t3"
BUILDING = "BLD-01"


class _Devices:
    def resolve(self, device_id: str) -> tuple[str, str] | None:
        return {"SD-3001": (TENANT, BUILDING)}.get(device_id)


class _Shipments:
    def get(self, tenant_id: str, shipment_id: str) -> dict[str, Any] | None:
        return {
            "tenant_id": TENANT,
            "shipment_id": BUILDING,
            "product_profile_id": "BLD-DEFAULT",
        }


class _Configs:
    def get(self, tenant_id: str, domain: str):
        return as_fire(get_config(tenant_id, domain))

    def domains(self, tenant_id: str) -> tuple[str, ...]:
        return ("building_fire_alert",)


class _Dedupe:
    def __init__(self) -> None:
        self.ids: set[str] = set()

    def register(self, event_id: str, *, now: datetime) -> bool:
        if event_id in self.ids:
            return False
        self.ids.add(event_id)
        return True

    def forget(self, event_id: str) -> None:
        self.ids.discard(event_id)


class _Executions:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def start(self, *, name: str, input: dict[str, Any], domain: str | None = None) -> str:
        self.calls.append({"name": name, "input": input, "domain": domain})
        return f"arn:aws:states:us-east-1:123456789012:execution:test:{name}"


def _deps(executions: _Executions) -> IngestDependencies:
    return IngestDependencies(
        devices=_Devices(),
        shipments=_Shipments(),
        configs=_Configs(),
        debounce=MemoryDebounce(clock=lambda: NOW),
        incidents=IncidentRepository(clock=lambda: NOW),
        dedupe=_Dedupe(),
        executions=executions,
        state_machine_arn="arn:aws:states:us-east-1:123456789012:stateMachine:oerf-cold-chain",
        clock=lambda: NOW,
    )


def _event() -> dict[str, Any]:
    return {
        "id": "evt-fire-1",
        "source": "sim.fire",
        "detail-type": "SmokeDetector",
        "detail": {
            "device_id": "SD-3001",
            "value": 1,
            "ts": NOW.isoformat(),
            "lat": 17.47,
            "lon": 78.42,
            "seq": 1,
        },
    }


def test_fire_detector_event_starts_the_fire_domain() -> None:
    executions = _Executions()
    deps = _deps(executions)

    result = ingest(_event(), None, dependencies=deps)

    assert result["status"] == "triggered"
    assert executions.calls and executions.calls[0]["domain"] == "building_fire_alert"
    incident = deps.incidents.get(TENANT, result["incident_id"])
    assert incident.domain == "building_fire_alert"
    assert incident.reason == "SMOKE_DETECTED"


def test_heat_event_uses_the_configured_reason() -> None:
    executions = _Executions()
    deps = _deps(executions)

    def heat(seq: int, event_id: str) -> dict[str, Any]:
        return {
            "id": event_id,
            "source": "sim.fire",
            "detail-type": "HeatReading",
            "detail": {
                "device_id": "SD-3001",
                "heat_c": 60,
                "ts": NOW.isoformat(),
                "lat": 17.47,
                "lon": 78.42,
                "seq": seq,
            },
        }

    # The heat trigger debounces two readings, so the first is accepted.
    first = ingest(heat(1, "evt-heat-1"), None, dependencies=deps)
    assert first["status"] == "accepted"

    second = ingest(heat(2, "evt-heat-2"), None, dependencies=deps)

    assert second["status"] == "triggered"
    assert deps.incidents.get(TENANT, second["incident_id"]).reason == "HEAT_ALARM"
