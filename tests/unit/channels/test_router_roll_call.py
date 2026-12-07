"""The router records one roll-call correlation per sent recipient (K20)."""

from __future__ import annotations

from oerf.platform.channels import router
from tests.unit.support.fake_dynamo import FakeDynamoClient


def test_broadcast_correlation_records_recipient_ids_only(monkeypatch) -> None:
    client = FakeDynamoClient()
    monkeypatch.setattr(router, "ROUTING_TABLE_NAME", "routing")
    monkeypatch.setattr(router.boto3, "client", lambda _service: client)

    router._remember_roll_call_correlations(
        {
            "tenant_id": "t3",
            "incident_id": "INC-1",
            "broadcast_id": "roll-call",
        },
        [
            {"recipient_id": "C-T3-RES", "status": "sent", "provider_msg_id": "wamid-1"},
            {"recipient_id": "C-T3-RES2", "status": "simulated", "provider_msg_id": None},
        ],
    )

    item = client.get_item(
        TableName="routing", Key={"pk": {"S": "ROLLCALLMSG#wamid-1"}, "sk": {"S": "META"}}
    )["Item"]
    assert item["tenant_id"]["S"] == "t3"
    assert item["incident_id"]["S"] == "INC-1"
    assert item["broadcast_id"]["S"] == "roll-call"
    assert item["recipient_id"]["S"] == "C-T3-RES"
    assert "phone" not in item
    assert "body" not in item


def test_missing_broadcast_id_does_not_fall_back_to_dedupe_key(monkeypatch) -> None:
    # A one-way broadcast without an explicit stable broadcast_id cannot be
    # safely correlated, so no mapping is written.
    monkeypatch.setattr(router, "ROUTING_TABLE_NAME", "")
    router._remember_roll_call_correlations(
        {"tenant_id": "t3", "incident_id": "INC-1", "dedupe_key": "INC-1:rollcall"},
        [{"recipient_id": "C-T3-RES", "status": "sent", "provider_msg_id": "wamid-1"}],
    )
