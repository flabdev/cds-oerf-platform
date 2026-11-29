"""META.domains is added only when the attribute is missing."""

import json

from oerf.platform.storage.dynamo import key, s
from scripts.migrate_tenant_domains import (
    DEMO_TENANTS,
    migrate_tenants,
    planned_domains,
)
from scripts.seed_runtime import DEMO_TENANTS as SEED_TENANTS
from tests.unit.support.fake_dynamo import FakeDynamoClient

TABLE = "tenant"
PAYLOAD = '["cold_chain_excursion"]'


def _meta(tenant_id: str, *, domains: str | None = None) -> dict:
    item = {
        **key(f"TENANT#{tenant_id}", "META"),
        "tenant_id": s(tenant_id),
        "display_name": s(f"kept-{tenant_id}"),
    }
    if domains is not None:
        item["domains"] = s(domains)
    return item


def test_the_seed_list_is_the_cold_chain_domain_for_each_demo_tenant() -> None:
    assert DEMO_TENANTS == SEED_TENANTS
    assert planned_domains() == {tenant_id: PAYLOAD for tenant_id in DEMO_TENANTS}


def test_a_dry_run_does_not_write() -> None:
    client = FakeDynamoClient()
    client.put_item(TableName=TABLE, Item=_meta("t1"))
    client.put_item(TableName=TABLE, Item=_meta("t2", domains='["building_fire_alert"]'))

    before = client.writes
    result = migrate_tenants(client, TABLE, apply=False)

    assert result["t1"] == "would_set"
    assert result["t2"] == "unchanged"
    assert result["sbx"] == "missing_row"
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

    assert first == {"t1": "set", "t2": "unchanged", "sbx": "set"}
    assert second == {"t1": "unchanged", "t2": "unchanged", "sbx": "unchanged"}
    expected_by_tenant = {
        "t1": PAYLOAD,
        "t2": '["building_fire_alert"]',
        "sbx": PAYLOAD,
    }
    for tenant_id, expected in expected_by_tenant.items():
        item = client.get_item(TableName=TABLE, Key=key(f"TENANT#{tenant_id}", "META"))["Item"]
        assert item["domains"]["S"] == expected
        assert json.loads(item["domains"]["S"])
        assert item["display_name"]["S"] == f"kept-{tenant_id}"


def test_apply_defaults_to_off() -> None:
    from scripts.migrate_tenant_domains import _parser

    dry = _parser().parse_args(["--stage", "dev", "--profile", "example"])
    applied = _parser().parse_args(["--stage", "main", "--profile", "example", "--apply"])
    assert dry.apply is False
    assert applied.apply is True
    assert applied.stage == "main"
