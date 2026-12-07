"""A successful reroute stores a sender-scoped reply correlation (C17)."""

from __future__ import annotations

from oerf.platform.channels.one_way import DynamoFacilityReader, MemoryOutbox, send_one_way
from oerf.platform.storage.dynamo import key, n, s
from tests.unit.channels.test_one_way import _event, _ports, _Probe
from tests.unit.support.fake_dynamo import FakeDynamoClient


class _Correlation:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def remember(self, **row) -> None:
        self.rows.append(dict(row))


def test_driver_reroute_remembers_contact_and_provider_message_id() -> None:
    probe = _Probe()
    client = FakeDynamoClient()
    client.put_item(
        TableName="tenant",
        Item={
            **key("TENANT#t1", "FACILITY#FAC-A"),
            "name": s("Facility A"),
            "lat": n(17.47),
            "lon": n(78.42),
            "drive_min": n(9),
        },
    )
    ports = _ports(
        probe,
        MemoryOutbox(),
        facilities=DynamoFacilityReader(client, "tenant"),
    )
    ports.reroute_correlation = _Correlation()

    result = send_one_way(
        _event(
            "driver_reroute",
            shipment_id="PH-2841",
            action={"facility_id": "FAC-A", "drive_min": 9, "kind": "facility"},
        ),
        ports=ports,
    )

    assert result["status"] == "simulated"
    assert ports.reroute_correlation.rows == [
        {
            "tenant_id": "t1",
            "incident_id": "INC-000001",
            "contact_id": "C-T1-DRV",
            "shipment_id": "PH-2841",
            "provider_msg_id": "wa-1",
        }
    ]


def test_non_reroute_one_way_send_does_not_create_reroute_correlation() -> None:
    probe = _Probe()
    ports = _ports(probe, MemoryOutbox())
    ports.reroute_correlation = _Correlation()

    send_one_way(_event("driver_ack", answer="Running"), ports=ports)

    assert ports.reroute_correlation.rows == []


def test_outbox_replay_backfills_reroute_correlation_without_resending() -> None:
    probe = _Probe()
    outbox = MemoryOutbox()
    outbox.remember(
        "t1",
        "INC-000001:driver_reroute",
        status="simulated",
        provider_msg_id="wa-prior",
    )
    ports = _ports(probe, outbox)
    ports.reroute_correlation = _Correlation()

    result = send_one_way(
        _event(
            "driver_reroute",
            shipment_id="PH-2841",
            action={"facility_id": "FAC-A", "drive_min": 9, "kind": "facility"},
        ),
        ports=ports,
    )

    assert result == {"status": "skipped", "provider_msg_id": "wa-prior"}
    assert probe.calls == []
    assert ports.reroute_correlation.rows[0]["provider_msg_id"] == "wa-prior"

