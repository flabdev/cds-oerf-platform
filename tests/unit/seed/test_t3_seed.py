"""The T3 building fire alert seed loads and carries its domain subscription."""

import json

from oerf.platform.tenancy.config_resolver import FileConfigRepository, get_config
from scripts.seed_runtime import DEMO_TENANTS, seed_runtime
from sim.seed.load import load_seed
from tests.unit.support.fake_dynamo import FakeDynamoClient

TABLE = "tenant"


def test_t3_is_a_demo_tenant_with_the_fire_domain() -> None:
    seed = load_seed("t3")

    assert "t3" in DEMO_TENANTS
    assert seed["tenant"]["tenant_id"] == "t3"
    assert seed["tenant"]["PK"] == "TENANT#t3"
    assert seed["tenant"]["brand_name"] == "Meridian Tower"
    assert seed["tenant"]["demo"] is True
    assert seed["tenant"]["domains"] == ["building_fire_alert"]


def test_t3_seed_roles_resources_and_building() -> None:
    seed = load_seed("t3")

    roles = {contact["party_role"] for contact in seed["contacts"]}
    assert roles == {"resident", "security", "facility_manager", "fire_brigade"}
    assert all(contact["opt_in"] is True for contact in seed["contacts"])

    resource_ids = {row["resource_id"] for row in seed["resources"]}
    assert resource_ids == {"AP-01", "AP-02", "FS-01", "FS-02"}
    types = {row["type"] for row in seed["resources"]}
    assert types == {"assembly_point", "fire_station"}
    for row in seed["resources"]:
        assert isinstance(row["lat"], float)
        assert isinstance(row["lon"], float)
        assert row["roles"]
        assert row["capacity_available"] is True

    building = seed["shipments"][0]
    assert building["shipment_id"] == "BLD-01"
    assert building["subject_type"] == "building"
    assert building["device"] == "SD-3001"

    assert seed["domains/building_fire_alert"]["tenant_id"] == "t3"
    _assert_tenant_owned(seed)


def test_t3_seed_load_is_repeatable() -> None:
    assert load_seed("t3") == load_seed("t3")


def test_t3_config_resolves_from_the_seed_override() -> None:
    repository = FileConfigRepository()

    assert repository.domains("t3") == ("building_fire_alert",)
    document = get_config(tenant_id="t3", domain="building_fire_alert")

    assert document.domain == "building_fire_alert"
    assert document.section["assessment"]["search_radius_km"] == 2.5
    assert document.section["trigger"]["metric"] == "smoke_alarm"


def test_seed_runtime_writes_the_t3_rows() -> None:
    client = FakeDynamoClient()

    counts = seed_runtime(client, TABLE, "t3", apply=True, routing_table="routing")

    assert counts["meta"] == 1
    assert counts["shipments"] == 1
    assert counts["facilities"] == 4
    assert counts["contacts"] == 5
    assert counts["phones"] == 5
    assert counts["faultcodes"] == 0
    meta = client.get_item(TableName=TABLE, Key={"pk": {"S": "TENANT#t3"}, "sk": {"S": "META"}})
    assert json.loads(meta["Item"]["domains"]["S"]) == ["building_fire_alert"]
    stored = client.get_item(
        TableName=TABLE, Key={"pk": {"S": "TENANT#t3"}, "sk": {"S": "RESOURCE#fire_station#FS-01"}}
    )["Item"]
    assert stored["type"]["S"] == "fire_station"
    assert stored["roles"]["L"] == [{"S": "fire_brigade"}]


def _assert_tenant_owned(seed: dict[str, object]) -> None:
    for document in seed.values():
        records = document if isinstance(document, list) else [document]
        for record in records:
            assert isinstance(record, dict)
            assert record["tenant_id"] == "t3"
            assert str(record["PK"]).startswith("TENANT#t3")
