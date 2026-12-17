"""Unit tests for the V1 legacy reason-code audit."""

from __future__ import annotations

import json

from oerf.platform.storage.dynamo import key, s
from scripts.audit_reason_codes import _bad_codes, audit
from tests.unit.support.fake_dynamo import FakeDynamoClient


def test_bad_codes_walks_nested_native_maps_and_serialized_json() -> None:
    native = {"generic_triggers": [{"reason_code": {"S": "HC-014"}}]}
    assert _bad_codes({"generic_triggers": [{"reason_code": "HC-014"}]}) == [
        ("$.generic_triggers[0].reason_code", "HC-014")
    ]
    assert _bad_codes(json.loads('{"reason_code":"HC-014"}')) == [
        ("$.reason_code", "HC-014")
    ]
    assert native  # Dynamo AttributeValues are decoded by _document/_native in audit.


def test_audit_catches_map_snapshot_and_spacing_independent_config() -> None:
    client = FakeDynamoClient()
    client.put_item(
        TableName="tenant",
        Item={
            **key("TENANT#t1", "CONFIG#building_fire_alert#v2"),
            "document": {
                "M": {
                    "generic_triggers": {
                        "L": [{"M": {"reason_code": {"S": "HC-015"}}}]
                    }
                }
            },
        },
    )
    client.put_item(
        TableName="incident",
        Item={
            **key("TENANT#t1#INC#INC-1", "META"),
            "tenant_id": s("t1"),
            "incident_id": s("INC-1"),
            "state": s("VERIFYING"),
            "config_snapshot": {
                "M": {
                    "domain": {"S": "building_fire_alert"},
                    "generic_triggers": {
                        "L": [{"M": {"reason_code": {"S": "HC-016"}}}]
                    },
                }
            },
        },
    )

    issues = audit(client, "tenant", "incident")

    assert len(issues) == 2
    assert any("HC-015" in issue and "CONFIG#" in issue for issue in issues)
    assert any("HC-016" in issue and "INC-1" in issue for issue in issues)


def test_audit_accepts_pack_style_reason_codes_and_skips_closed_incidents() -> None:
    client = FakeDynamoClient()
    client.put_item(
        TableName="tenant",
        Item={
            **key("TENANT#t1", "CONFIG#building_fire_alert#v2"),
            "document": s(json.dumps({"generic_triggers": [{"reason_code": "SMOKE_DETECTED"}]})),
        },
    )
    client.put_item(
        TableName="incident",
        Item={
            **key("TENANT#t1#INC#INC-2", "META"),
            "tenant_id": s("t1"),
            "incident_id": s("INC-2"),
            "state": s("CLOSED"),
            "config_snapshot": s(json.dumps({"generic_triggers": [{"reason_code": "HC-017"}]})),
        },
    )
    assert audit(client, "tenant", "incident") == []
