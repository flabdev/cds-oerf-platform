"""DynamoDB incident and lock adapters, exercised with a fake client."""

import hashlib
import threading
from datetime import UTC, datetime

import pytest

from oerf.platform.inbound.dedupe import InboundDedupe, MessageDedupePort
from oerf.platform.inbound.dynamo import DynamoMessageDedupe
from oerf.platform.incidents.dynamo import DynamoIncidentStore, DynamoOpenIncidentLock
from oerf.platform.incidents.lock import OpenIncidentLock, OpenIncidentLockPort
from oerf.platform.incidents.repository import (
    IllegalTransition,
    IncidentNotFound,
    IncidentRepository,
    IncidentStore,
    StaleIncidentUpdate,
)
from oerf.platform.ingest.signals import COLD_CHAIN_TEMPERATURE
from tests.unit.support.fake_dynamo import FakeDynamoClient


def test_memory_and_dynamo_adapters_match_the_ports() -> None:
    client = FakeDynamoClient()
    assert isinstance(IncidentRepository(), IncidentStore)
    assert isinstance(DynamoIncidentStore(client, "incident"), IncidentStore)
    assert isinstance(OpenIncidentLock(), OpenIncidentLockPort)
    assert isinstance(DynamoOpenIncidentLock(client, "incident"), OpenIncidentLockPort)
    assert isinstance(InboundDedupe(), MessageDedupePort)
    assert isinstance(DynamoMessageDedupe(client, "routing"), MessageDedupePort)


def test_create_is_one_transaction_and_keeps_tenant() -> None:
    client = FakeDynamoClient()
    store = DynamoIncidentStore(client, "incident", clock=_clock)

    created = store.create(tenant_id="t1", shipment_id="PH-2841", reason="TEMPERATURE_ABOVE_MAX")

    assert created.incident_id == "INC-000001"
    assert created.tenant_id == "t1"
    assert created.pk == "TENANT#t1#INC#INC-000001"
    assert client.transactions == [["Put", "Put", "Put"]]
    assert store.lock.get_lock("t1", "PH-2841") == {
        "pk": "TENANT#t1#SHIP#PH-2841",
        "sk": "OPEN_INCIDENT",
        "incident_id": "INC-000001",
        "tenant_id": "t1",
    }
    events = store.events("t1", created.incident_id)
    assert [event.sk for event in events] == ["EVT#2026-10-20T10:16:00Z#0001"]
    assert events[0].state == "OPEN"
    loaded = client.get_item(
        TableName="incident",
        Key={"pk": {"S": created.pk}, "sk": {"S": events[0].sk}},
    )
    assert loaded["Item"]["tenant_id"]["S"] == "t1"


def test_record_note_appends_a_same_state_timeline_event() -> None:
    client = FakeDynamoClient()
    store = DynamoIncidentStore(client, "incident", clock=_clock)
    incident = store.create(
        tenant_id="t3",
        shipment_id="BLD-1",
        reason="SMOKE_DETECTED",
        config_version=1,
        config_snapshot={"domain": "building_fire_alert", "version": 1},
        domain="building_fire_alert",
    )

    assert store.record_note(
        "t3", incident.incident_id, "fire alert: security roll call send failed"
    )

    note = store.events("t3", incident.incident_id)[-1]
    assert note.previous_state == note.state == "OPEN"
    assert note.reason == "fire alert: security roll call send failed"


def test_create_persists_the_selected_profile_on_meta() -> None:
    client = FakeDynamoClient()
    store = DynamoIncidentStore(client, "incident", clock=_clock)

    created = store.create(
        tenant_id="t1",
        shipment_id="PH-2841",
        reason="TEMPERATURE_ABOVE_MAX",
        product_profile_id=" PP-15-25-120 ",
    )

    assert created.product_profile_id == "PP-15-25-120"
    loaded = client.get_item(
        TableName="incident",
        Key={"pk": {"S": created.pk}, "sk": {"S": "META"}},
    )
    assert loaded["Item"]["product_profile_id"]["S"] == "PP-15-25-120"
    assert store.get("t1", created.incident_id).product_profile_id == "PP-15-25-120"


def test_second_create_appends_without_overwriting() -> None:
    client = FakeDynamoClient()
    store = DynamoIncidentStore(client, "incident", clock=_clock)
    first = store.create(tenant_id="t1", shipment_id="PH-2841", reason="TEMPERATURE_ABOVE_MAX")

    second = store.create(
        tenant_id="t1",
        shipment_id="PH-2841",
        reason="TEMPERATURE_STILL_ABOVE_MAX",
    )

    assert second.incident_id == first.incident_id
    assert second.reason == "TEMPERATURE_ABOVE_MAX"
    assert second.opened_at == first.opened_at
    events = store.events("t1", first.incident_id)
    assert [event.sk[-4:] for event in events] == ["0001", "0002"]
    assert events[1].reason == "TEMPERATURE_STILL_ABOVE_MAX"
    assert events[1].state == "OPEN"


def test_concurrent_creates_open_one_incident() -> None:
    store = DynamoIncidentStore(FakeDynamoClient(), "incident", clock=_clock)
    barrier = threading.Barrier(2)
    created: list[str] = []

    def attempt() -> None:
        barrier.wait()
        created.append(
            store.create(
                tenant_id="t1",
                shipment_id="PH-2841",
                reason="TEMPERATURE_ABOVE_MAX",
            ).incident_id
        )

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(set(created)) == 1
    winner = created[0]
    assert store.lock.get_lock("t1", "PH-2841")["incident_id"] == winner
    assert [event.sk[-4:] for event in store.events("t1", winner)] == ["0001", "0002"]


def test_record_reading_writes_an_idempotent_read_row_for_open_incident() -> None:
    client = FakeDynamoClient()
    store = DynamoIncidentStore(client, "incident", clock=_clock)
    memory = IncidentRepository(clock=_clock)
    incident = store.create(tenant_id="t1", shipment_id="PH-2841", reason="TEMPERATURE_ABOVE_MAX")
    remembered = memory.create(
        tenant_id="t1",
        shipment_id="PH-2841",
        reason="TEMPERATURE_ABOVE_MAX",
    )
    stamp = "2026-10-20T10:16:00Z"
    expires_at = int(datetime(2026, 10, 20, 10, 16, tzinfo=UTC).timestamp()) + 90 * 24 * 60 * 60
    suffix = hashlib.sha256(b"event-1").hexdigest()
    sk = f"READ#{stamp}#000000000007#{suffix}"

    measurement = COLD_CHAIN_TEMPERATURE.normalize(
        {"temperature_c": 8.4, "ts": "2026-10-20T10:16:00Z", "lat": 17.4, "lon": 78.3}
    )
    assert store.record_reading(
        "t1", "PH-2841", **_reading(), measurement=measurement
    ) is True
    assert memory.record_reading(
        "t1", "PH-2841", **_reading(), measurement=measurement
    ) is True
    assert store.record_reading("t1", "PH-2841", **_reading()) is False
    assert memory.record_reading("t1", "PH-2841", **_reading()) is False

    rows = client.query(
        TableName="incident",
        KeyConditionExpression="pk = :pk AND begins_with(sk, :prefix)",
        ExpressionAttributeValues={":pk": {"S": incident.pk}, ":prefix": {"S": "READ#"}},
    )["Items"]
    assert len(rows) == 1
    assert set(rows[0]) == {
        "pk", "sk", "tenant_id", "ts", "temperature_c", "expires_at",
        "metric", "value", "unit", "location", "time",
    }
    assert rows[0]["pk"]["S"] == incident.pk
    assert rows[0]["sk"]["S"] == sk
    assert rows[0]["tenant_id"]["S"] == "t1"
    assert rows[0]["ts"]["S"] == stamp
    assert rows[0]["temperature_c"]["N"] == "8.4"
    assert rows[0]["metric"]["S"] == "temperature_c"
    assert rows[0]["value"]["N"] == "8.4"
    assert rows[0]["unit"]["S"] == "Cel"
    assert rows[0]["time"]["S"] == stamp
    assert rows[0]["location"]["M"] == {
        "latitude": {"N": "17.4"},
        "longitude": {"N": "78.3"},
    }
    assert rows[0]["expires_at"]["N"] == str(expires_at)
    remembered_rows = memory.readings("t1", remembered.incident_id)
    assert remembered_rows == [
        {
            "pk": remembered.pk,
            "sk": sk,
            "tenant_id": "t1",
            "ts": stamp,
            "temperature_c": 8.4,
            "metric": "temperature_c",
            "value": 8.4,
            "unit": "Cel",
            "location": {"latitude": 17.4, "longitude": 78.3},
            "time": stamp,
            "expires_at": expires_at,
        }
    ]
    assert remembered_rows[0]["sk"] == rows[0]["sk"]["S"]
    assert store.readings("t1", incident.incident_id) == [
        {
            "ts": stamp,
            "temperature_c": 8.4,
            "sk": sk,
            "metric": "temperature_c",
            "value": 8.4,
            "unit": "Cel",
            "time": stamp,
            "location": {"latitude": 17.4, "longitude": 78.3},
        }
    ]


def test_readings_returns_sorted_persisted_rows() -> None:
    client = FakeDynamoClient()
    store = DynamoIncidentStore(client, "incident", clock=_clock)
    incident = store.create(tenant_id="t1", shipment_id="PH-2841", reason="TEMPERATURE_ABOVE_MAX")
    assert store.record_reading(
        "t1",
        "PH-2841",
        event_id="later",
        timestamp="2026-10-20T10:16:00Z",
        temperature_c=7.4,
        sequence=2,
    )
    assert store.record_reading(
        "t1",
        "PH-2841",
        event_id="earlier",
        timestamp="2026-10-20T10:15:00Z",
        temperature_c=6.4,
        sequence=1,
    )

    rows = store.readings("t1", incident.incident_id)

    assert [(row["ts"], row["temperature_c"]) for row in rows] == [
        ("2026-10-20T10:15:00Z", 6.4),
        ("2026-10-20T10:16:00Z", 7.4),
    ]
    assert [row["sk"] for row in rows] == sorted(row["sk"] for row in rows)


def test_readings_without_an_open_incident_are_not_persisted() -> None:
    store = DynamoIncidentStore(FakeDynamoClient(), "incident", clock=_clock)
    memory = IncidentRepository(clock=_clock)

    assert store.record_reading("t1", "PH-2841", **_reading()) is False
    assert memory.record_reading("t1", "PH-2841", **_reading()) is False


def test_transition_appends_the_next_sequence() -> None:
    store = DynamoIncidentStore(FakeDynamoClient(), "incident", clock=_clock)
    incident = store.create(tenant_id="t1", shipment_id="PH-2841", reason="TEMPERATURE_ABOVE_MAX")

    result = store.transition("t1", incident.incident_id, from_state="OPEN", to_state="DIAGNOSING")

    assert result.state == "DIAGNOSING"
    assert [event.sk[-4:] for event in store.events("t1", incident.incident_id)] == [
        "0001",
        "0002",
    ]


def test_illegal_transition_does_not_write() -> None:
    client = FakeDynamoClient()
    store = DynamoIncidentStore(client, "incident", clock=_clock)
    incident = store.create(tenant_id="t1", shipment_id="PH-2841", reason="TEMPERATURE_ABOVE_MAX")
    writes = client.writes

    with pytest.raises(IllegalTransition):
        store.transition("t1", incident.incident_id, from_state="OPEN", to_state="CLOSED")

    assert client.writes == writes
    assert store.get("t1", incident.incident_id).state == "OPEN"


def test_stale_transition_does_not_overwrite() -> None:
    store = DynamoIncidentStore(FakeDynamoClient(), "incident", clock=_clock)
    incident = store.create(tenant_id="t1", shipment_id="PH-2841", reason="TEMPERATURE_ABOVE_MAX")
    barrier = threading.Barrier(2)
    outcomes: list[object] = []

    def attempt() -> None:
        barrier.wait()
        try:
            outcomes.append(
                store.transition(
                    "t1",
                    incident.incident_id,
                    from_state="OPEN",
                    to_state="DIAGNOSING",
                )
            )
        except StaleIncidentUpdate as exc:
            outcomes.append(exc)

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sum(isinstance(item, StaleIncidentUpdate) for item in outcomes) == 1
    assert store.get("t1", incident.incident_id).state == "DIAGNOSING"


def test_missing_incident_is_rejected() -> None:
    store = DynamoIncidentStore(FakeDynamoClient(), "incident", clock=_clock)

    with pytest.raises(IncidentNotFound):
        store.transition("t1", "INC-000099", from_state="OPEN", to_state="DIAGNOSING")


def test_cancel_removes_the_lock_in_the_same_transaction() -> None:
    client = FakeDynamoClient()
    store = DynamoIncidentStore(client, "incident", clock=_clock)
    incident = store.create(tenant_id="t1", shipment_id="PH-2841", reason="TEMPERATURE_ABOVE_MAX")

    store.transition("t1", incident.incident_id, from_state="OPEN", to_state="CANCELLED")

    assert store.get("t1", incident.incident_id).state == "CANCELLED"
    assert store.lock.get_lock("t1", "PH-2841") is None
    assert client.transactions[-1] == ["Update", "Put", "Delete"]


def _reading() -> dict[str, object]:
    return {
        "event_id": "event-1",
        "timestamp": "2026-10-20T10:16:00+00:00",
        "temperature_c": 8.4,
        "sequence": 7,
    }


def _clock() -> datetime:
    return datetime(2026, 10, 20, 10, 16, tzinfo=UTC)
