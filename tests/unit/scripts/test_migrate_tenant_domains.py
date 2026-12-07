"""META.domains is added only when the attribute is missing or unusable."""

import json

from oerf.platform.storage.dynamo import key, s
from oerf.platform.tenancy.dynamo_config import DynamoConfigRepository
from oerf.platform.tenancy.registry import DeviceBinding, TenantDomains, resolve_domain
from scripts.migrate_tenant_domains import (
    DEMO_TENANTS,
    migrate_tenants,
    planned_domains,
)
from scripts.seed_runtime import DEMO_TENANTS as SEED_TENANTS, seed_runtime
from tests.unit.support.fake_dynamo import FakeDynamoClient

TABLE = "tenant"
COLD_CHAIN_PAYLOAD = '["cold_chain_excursion"]'
FIRE_PAYLOAD = '["building_fire_alert"]'
PAYLOADS = {
    "t1": COLD_CHAIN_PAYLOAD,
    "t2": COLD_CHAIN_PAYLOAD,
    "sbx": COLD_CHAIN_PAYLOAD,
    "t3": FIRE_PAYLOAD,
}


def _meta(
    tenant_id: str,
    *,
    domains: str | None = None,
    domains_attr: dict | None = None,
) -> dict:
    item = {
        **key(f"TENANT#{tenant_id}", "META"),
        "tenant_id": s(tenant_id),
        "display_name": s(f"kept-{tenant_id}"),
    }
    if domains_attr is not None:
        item["domains"] = domains_attr
    elif domains is not None:
        item["domains"] = s(domains)
    return item


def test_the_seed_list_is_the_cold_chain_domain_for_each_demo_tenant() -> None:
    assert DEMO_TENANTS == SEED_TENANTS
    assert planned_domains() == PAYLOADS


def test_a_dry_run_does_not_write() -> None:
    client = FakeDynamoClient()
    client.put_item(TableName=TABLE, Item=_meta("t1"))
    client.put_item(TableName=TABLE, Item=_meta("t2", domains='["building_fire_alert"]'))

    before = client.writes
    result = migrate_tenants(client, TABLE, apply=False)

    assert result["t1"] == "would_set"
    assert result["t2"] == "unchanged"
    assert result["sbx"] == "missing_row"
    assert result["t3"] == "missing_row"
    assert client.writes == before
    assert "domains" not in client.get_item(TableName=TABLE, Key=key("TENANT#t1", "META"))["Item"]
    kept = client.get_item(TableName=TABLE, Key=key("TENANT#t2", "META"))["Item"]
    assert kept["domains"]["S"] == '["building_fire_alert"]'
    assert client.get_item(TableName=TABLE, Key=key("TENANT#sbx", "META")) == {}


def test_apply_sets_only_a_missing_attribute_and_a_second_run_changes_nothing() -> None:
    client = FakeDynamoClient()
    for tenant_id in DEMO_TENANTS:
        client.put_item(TableName=TABLE, Item=_meta(tenant_id))
    client.put_item(
        TableName=TABLE,
        Item=_meta("t2", domains='["building_fire_alert"]'),
    )

    first = migrate_tenants(client, TABLE, apply=True)
    second = migrate_tenants(client, TABLE, apply=True)

    assert first == {"t1": "set", "t2": "unchanged", "sbx": "set", "t3": "set"}
    assert second == {"t1": "unchanged", "t2": "unchanged", "sbx": "unchanged", "t3": "unchanged"}
    expected_by_tenant = {
        "t1": COLD_CHAIN_PAYLOAD,
        "t2": FIRE_PAYLOAD,
        "sbx": COLD_CHAIN_PAYLOAD,
        "t3": FIRE_PAYLOAD,
    }
    for tenant_id, expected in expected_by_tenant.items():
        item = client.get_item(TableName=TABLE, Key=key(f"TENANT#{tenant_id}", "META"))["Item"]
        assert item["domains"]["S"] == expected
        assert json.loads(item["domains"]["S"])
        assert item["display_name"]["S"] == f"kept-{tenant_id}"


def test_a_dry_run_lists_an_empty_or_unparseable_domains_attribute() -> None:
    client = FakeDynamoClient()
    client.put_item(TableName=TABLE, Item=_meta("t1", domains=""))
    client.put_item(TableName=TABLE, Item=_meta("t2", domains="[]"))
    client.put_item(TableName=TABLE, Item=_meta("sbx", domains='"cold_chain_excursion"'))

    before = client.writes
    result = migrate_tenants(client, TABLE, apply=False)

    assert result == {
        "t1": "would_set empty",
        "t2": "would_set empty",
        "sbx": "would_set unparseable",
        "t3": "missing_row",
    }
    assert client.writes == before
    stored = client.get_item(TableName=TABLE, Key=key("TENANT#t1", "META"))["Item"]
    assert stored["domains"]["S"] == ""


def test_apply_replaces_an_empty_or_unparseable_attribute_with_the_json_string() -> None:
    client = FakeDynamoClient()
    client.put_item(TableName=TABLE, Item=_meta("t1", domains=""))
    client.put_item(TableName=TABLE, Item=_meta("t2", domains_attr={"L": []}))
    client.put_item(TableName=TABLE, Item=_meta("sbx", domains="not-json"))
    client.put_item(TableName=TABLE, Item=_meta("t3", domains=""))

    result = migrate_tenants(client, TABLE, apply=True)

    assert result == {"t1": "set", "t2": "set", "sbx": "set", "t3": "set"}
    for tenant_id in DEMO_TENANTS:
        item = client.get_item(TableName=TABLE, Key=key(f"TENANT#{tenant_id}", "META"))["Item"]
        assert item["domains"] == {"S": PAYLOADS[tenant_id]}
        assert item["display_name"]["S"] == f"kept-{tenant_id}"
    assert migrate_tenants(client, TABLE, apply=True) == {
        tenant_id: "unchanged" for tenant_id in DEMO_TENANTS
    }


def test_a_meta_row_seeded_by_seed_runtime_is_a_no_op() -> None:
    client = FakeDynamoClient()
    seed_runtime(client, TABLE, "t1", apply=True)
    before = client.writes

    result = migrate_tenants(client, TABLE, apply=True)

    assert result["t1"] == "unchanged"
    assert client.writes == before
    stored = client.get_item(TableName=TABLE, Key=key("TENANT#t1", "META"))["Item"]["domains"]
    assert stored == {"S": COLD_CHAIN_PAYLOAD}


def test_the_resolver_reads_a_tenant_seeded_by_seed_runtime() -> None:
    client = FakeDynamoClient()
    seed_runtime(client, TABLE, "t1", apply=True)
    domains = DynamoConfigRepository(client, TABLE).domains("t1")

    resolved = resolve_domain(
        TenantDomains("t1", domains),
        DeviceBinding("t1", shipment_id="PH-2841"),
    )

    assert resolved == "cold_chain_excursion"


def test_apply_defaults_to_off() -> None:
    from scripts.migrate_tenant_domains import _parser

    dry = _parser().parse_args(["--stage", "dev", "--profile", "example"])
    applied = _parser().parse_args(["--stage", "main", "--profile", "example", "--apply"])
    assert dry.apply is False
    assert applied.apply is True
    assert applied.stage == "main"
