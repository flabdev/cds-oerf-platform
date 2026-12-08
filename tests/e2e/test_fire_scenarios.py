"""Credential-free connected-step walk for the building fire alert domain (K20).

Starts at the real ingest handler with a `sim.fire` detector event, resolves the
fire domain and its state machine, and walks the fire workflow with the
production step handlers and in-memory ports. AWS and provider channels are
replaced by deterministic ports. Proves detector -> broadcast/roll-call ->
accounted for -> report -> closed with no change to cold-chain behaviour.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from oerf.platform.agent.context import StepDependencies
from oerf.platform.agent.handlers import HANDLERS
from oerf.platform.agent.idempotency import MemoryStepResultStore
from oerf.platform.channels.roll_call_store import DynamoRollCallStore
from oerf.platform.incidents.debounce import MemoryDebounce
from oerf.platform.incidents.repository import IncidentRepository
from oerf.platform.ingest.handler import IngestDependencies, handler as ingest
from oerf.platform.tenancy.contacts import MemoryContactCatalog
from oerf.platform.tenancy.resources import MemoryResourceCatalog
from tests.unit.support.fake_dynamo import FakeDynamoClient

ROOT = Path(__file__).resolve().parents[2]
START = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
TENANT = "t3"
BUILDING = "BLD-01"


class _Clock:
    def __init__(self) -> None:
        self.current = START

    def __call__(self) -> datetime:
        return self.current


class _Devices:
    def resolve(self, device_id: str) -> tuple[str, str] | None:
        return {"SD-3001": (TENANT, BUILDING)}.get(device_id)


class _Shipments:
    def get(self, tenant_id: str, shipment_id: str) -> dict[str, Any] | None:
        if tenant_id != TENANT:
            return None
        return {
            "tenant_id": TENANT,
            "shipment_id": BUILDING,
            "subject_type": "building",
            "product_profile_id": "BLD-DEFAULT",
        }


class _Configs:
    def get(self, tenant_id: str, domain: str):
        from domains.building_fire_alert.runtime.config import as_fire
        from oerf.platform.tenancy.config_resolver import get_config

        return as_fire(get_config(tenant_id, domain))

    def domains(self, tenant_id: str) -> tuple[str, ...]:
        return ("building_fire_alert",)


class _Dedupe:
    def __init__(self) -> None:
        self.ids: set[str] = set()

    def register(self, event_id: str, *, now: datetime) -> bool:
        del now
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
        return f"arn:aws:states:us-east-1:123456789012:execution:offline:{name}"


class _Reports:
    def publish(self, *, tenant_id: str, incident_id: str) -> dict[str, Any]:
        return {
            "report_key": f"reports/{tenant_id}/{incident_id}/v1.html",
            "s3_uri": f"s3://offline/reports/{tenant_id}/{incident_id}/v1.html",
            "report_version": 1,
            "sha256": "a" * 64,
            "locked": False,
            "generated_at": START.isoformat(),
            "sections": ["incident", "roll_call"],
        }


def _seed_rows(name: str) -> list[dict[str, Any]]:
    return json.loads((ROOT / "sim" / "seed" / TENANT / name).read_text(encoding="utf-8"))


def _fire_event() -> dict[str, Any]:
    return {
        "id": "evt-fire-1",
        "source": "sim.fire",
        "detail-type": "SmokeDetector",
        "detail": {
            "device_id": "SD-3001",
            "value": 1,
            "ts": START.isoformat(),
            "lat": 17.47,
            "lon": 78.42,
            "seq": 1,
        },
    }


def test_fire_detector_event_opens_the_fire_domain() -> None:
    clock = _Clock()
    executions = _Executions()
    deps = IngestDependencies(
        devices=_Devices(),
        shipments=_Shipments(),
        configs=_Configs(),
        debounce=MemoryDebounce(clock=clock),
        incidents=IncidentRepository(clock=clock),
        dedupe=_Dedupe(),
        executions=executions,
        state_machine_arn="arn:aws:states:us-east-1:123456789012:stateMachine:oerf-cold-chain",
        clock=clock,
    )

    result = ingest(_fire_event(), None, dependencies=deps)

    assert result["status"] == "triggered"
    assert executions.calls and executions.calls[0]["domain"] == "building_fire_alert"
    incident = deps.incidents.get(TENANT, result["incident_id"])
    assert incident.domain == "building_fire_alert"


def _fire_dependencies() -> StepDependencies:
    clock = _Clock()
    incidents = IncidentRepository(clock=clock)
    incidents.create(
        tenant_id=TENANT,
        shipment_id=BUILDING,
        reason="SMOKE_DETECTED",
        config_version=1,
        config_snapshot={"domain": "building_fire_alert", "version": 1},
        domain="building_fire_alert",
    )
    resources = MemoryResourceCatalog(
        [dict(row) for row in _seed_rows("resources.json")]
    )
    contacts = MemoryContactCatalog([dict(row) for row in _seed_rows("contacts.json")])
    # One client backs both the incident-table roll call and the routing-table
    # correlation, so a quoted reply reaches the same aggregate the step wrote.
    client = FakeDynamoClient()
    return StepDependencies(
        incidents=incidents,
        results=MemoryStepResultStore(clock=clock),
        resources=resources,
        contacts=contacts,
        roll_calls=DynamoRollCallStore(client, "incident"),
        reports=_Reports(),
        clock=clock,
    )


def test_fire_workflow_walks_detector_to_closed() -> None:
    deps = _fire_dependencies()
    trigger = {
        "metric": "smoke_alarm",
        "value": 1,
        "location": {"latitude": 17.47, "longitude": 78.42},
    }
    workflow = {
        "domain": "building_fire_alert",
        "trigger": trigger,
        "shipment": {"building_id": BUILDING},
    }

    def run(step: str, wf: dict[str, Any]):
        from oerf.platform.agent.envelope import StepEnvelope

        envelope = StepEnvelope(
            step=step, tenant_id=TENANT, incident_id="INC-000001",
            shipment_id=BUILDING, workflow=wf,
        )
        return HANDLERS[step](envelope, deps)

    result = run("FireOpen", workflow)
    result = run("FireContext", result.workflow)
    assert result.incident_state == "ALERTING"

    result = run("FireBroadcast", result.workflow)
    assert result.incident_state == "ROLL_CALL"
    recipients = result.workflow["roll_call"]["recipients"]
    assert {row["recipient_id"] for row in recipients} == {"C-T3-RES", "C-T3-RES2"}

    result = run("FireAssess", result.workflow)
    assert result.incident_state == "ASSESSING"
    assert result.workflow["assessment"]["recommended_assembly_point"] in {"AP-01", "AP-02"}
    assert result.workflow["assessment"]["recommended_fire_station"] in {"FS-01", "FS-02"}

    result = run("FireCoordinate", result.workflow)
    result = run("FireAct", result.workflow)
    assert result.incident_state == "RESPONDING"

    # Every resident replied through the durable roll call.
    store = deps.roll_calls
    for row in recipients:
        store.record_response(
            TENANT, "INC-000001", "roll-call", row["recipient_id"], {"intent": "im_safe"}
        )
    result = run("FireVerify", result.workflow)
    assert result.workflow["verification"]["accounted_for"] is True

    result = run("FireRecordAccounted", result.workflow)
    result = run("FireBeginDisposition", result.workflow)
    result = run("FireGenerateReport", result.workflow)
    assert "report" in result.workflow
    result = run("FireClose", result.workflow)
    assert result.incident_state == "CLOSED"
