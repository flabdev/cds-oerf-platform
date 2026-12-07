"""Reroute message correlation stores only scoped ids and expiry (C17)."""

from datetime import UTC, datetime

from oerf.platform.channels.reroute_correlation import DynamoRerouteCorrelation
from tests.unit.support.fake_dynamo import FakeDynamoClient


def test_reroute_correlation_is_contact_scoped_and_expires() -> None:
    client = FakeDynamoClient()
    store = DynamoRerouteCorrelation(
        client,
        "routing",
        clock=lambda: datetime(2026, 12, 8, tzinfo=UTC),
    )
    store.remember(
        tenant_id="t1",
        incident_id="INC-000001",
        contact_id="C-T1-DRV",
        shipment_id="PH-2841",
        provider_msg_id="wamid-reroute",
    )

    row = store.lookup("wamid-reroute")

    assert row == {
        "tenant_id": "t1",
        "incident_id": "INC-000001",
        "contact_id": "C-T1-DRV",
        "shipment_id": "PH-2841",
    }
    item = client.get_item(
        TableName="routing",
        Key={"pk": {"S": "REROUTEMSG#wamid-reroute"}, "sk": {"S": "META"}},
    )["Item"]
    assert "phone" not in item
    assert "body" not in item
    assert int(item["expires_at"]["N"]) > 0
