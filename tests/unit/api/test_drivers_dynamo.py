"""Dynamo-backed driver roster: audience remove restores the seed driver."""

from datetime import UTC, datetime

from oerf.platform.api.drivers import DynamoDriverRoster
from oerf.platform.channels.registry import DynamoPhoneRegistry
from oerf.platform.inbound.normalize import NormalizedMessage
from oerf.platform.sandbox.audience import DynamoAudienceStore
from oerf.platform.storage.dynamo import key, s, text
from tests.unit.support.fake_dynamo import FakeDynamoClient

NOW = datetime(2026, 11, 10, 9, 0, tzinfo=UTC)


def _message(message_id: str, sender: str) -> NormalizedMessage:
    return NormalizedMessage(
        provider_msg_id=message_id,
        channel="whatsapp",
        sender=sender,
        text="JOIN DRIVER",
        type="text",
        received_at="2026-11-10T09:00:00Z",
    )


def test_assign_rejects_same_tenant_non_driver_contact() -> None:
    client = FakeDynamoClient()
    tenant = "tenant"
    client.put_item(
        TableName=tenant,
        Item={
            **key("TENANT#t1", "SHIPMENT#PH-2841"),
            "shipment_id": s("PH-2841"),
            "driver": s("C-T1-DRV"),
        },
    )
    client.put_item(
        TableName=tenant,
        Item={
            **key("TENANT#t1", "CONTACT#C-T1-FAC"),
            "contact_id": s("C-T1-FAC"),
            "party_role": s("facility"),
            "label": s("Facility A"),
        },
    )

    roster = DynamoDriverRoster(client, tenant)
    assert roster.assign("t1", "PH-2841", "C-T1-FAC") is False

    shipment = client.get_item(
        TableName=tenant,
        Key=key("TENANT#t1", "SHIPMENT#PH-2841"),
    )["Item"]
    assert text(shipment["driver"]) == "C-T1-DRV"


def test_assign_audience_driver_on_pool_shipment() -> None:
    client = FakeDynamoClient()
    tenant = "tenant"
    routing = "routing"
    for shipment_id in ("PH-P01", "PH-P02"):
        client.put_item(
            TableName=tenant,
            Item={
                **key("TENANT#t1", f"SHIPMENT#{shipment_id}"),
                "shipment_id": s(shipment_id),
                "driver": s(""),
            },
        )
    registry = DynamoPhoneRegistry(client, routing, tenant)
    store = DynamoAudienceStore(client, tenant, routing, ("PH-P01", "PH-P02"))
    created = store.claim(_message("m-aud", "+155500019002"), NOW, registry)
    assert created.outcome == "created"
    contact_id = created.session.contact_id

    roster = DynamoDriverRoster(client, tenant, routing)
    assert roster.assign("t1", "PH-P02", contact_id) is True

    moved = client.get_item(
        TableName=tenant,
        Key=key("TENANT#t1", "SHIPMENT#PH-P02"),
    ).get("Item")
    assert moved is not None
    assert text(moved["driver"]) == contact_id


def test_remove_audience_driver_restores_seed_assignment() -> None:
    client = FakeDynamoClient()
    tenant = "tenant"
    routing = "routing"
    client.put_item(
        TableName=tenant,
        Item={
            **key("TENANT#t1", "SHIPMENT#PH-2841"),
            "shipment_id": s("PH-2841"),
            "driver": s("C-T1-DRV"),
        },
    )
    registry = DynamoPhoneRegistry(client, routing, tenant)
    store = DynamoAudienceStore(client, tenant, routing, ("PH-2841",))
    created = store.claim(_message("m-1", "+155500019001"), NOW, registry)
    assert created.outcome == "created"
    contact_id = created.session.contact_id

    roster = DynamoDriverRoster(client, tenant, routing)
    assert roster.remove("t1", contact_id) is True

    shipment = client.get_item(
        TableName=tenant,
        Key=key("TENANT#t1", "SHIPMENT#PH-2841"),
    )["Item"]
    assert text(shipment["driver"]) == "C-T1-DRV"
    assert (
        client.get_item(
            TableName=tenant,
            Key=key("TENANT#t1", f"CONTACT#{contact_id}"),
        ).get("Item")
        is None
    )