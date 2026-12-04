"""Resource catalog: ``RESOURCE#{type}#{id}`` and legacy ``FACILITY#`` rows (K14)."""

from oerf.platform.tenancy.resources import (
    DynamoResourceCatalog,
    MemoryResourceCatalog,
    normalize_resource,
)
from tests.unit.support.fake_dynamo import FakeDynamoClient

TABLE = "oerf-tenant"


def _resource_item(
    *,
    resource_type: str,
    resource_id: str,
    lat: str | None = None,
    lon: str | None = None,
    roles: list[str] | None = None,
) -> dict:
    item: dict = {
        "pk": {"S": "TENANT#t1"},
        "sk": {"S": f"RESOURCE#{resource_type}#{resource_id}"},
        "tenant_id": {"S": "t1"},
        "resource_id": {"S": resource_id},
        "type": {"S": resource_type},
        "capacity_available": {"BOOL": True},
    }
    if lat is not None:
        item["lat"] = {"N": lat}
    if lon is not None:
        item["lon"] = {"N": lon}
    if roles is not None:
        item["roles"] = {"L": [{"S": role} for role in roles]}
    return item


def _facility_item(facility_id: str) -> dict:
    return {
        "pk": {"S": "TENANT#t1"},
        "sk": {"S": f"FACILITY#{facility_id}"},
        "tenant_id": {"S": "t1"},
        "facility_id": {"S": facility_id},
        "name": {"S": f"Facility {facility_id}"},
        "drive_min": {"N": "9"},
        "capacity_available": {"BOOL": True},
        "approved": {"BOOL": True},
        "lat": {"N": "17.47"},
        "lon": {"N": "78.42"},
    }


def test_dynamo_catalog_reads_resource_rows_with_type_and_location() -> None:
    client = FakeDynamoClient()
    client.put_item(
        TableName=TABLE,
        Item=_resource_item(
            resource_type="assembly_point",
            resource_id="AP-1",
            lat="17.47",
            lon="78.42",
            roles=["security"],
        ),
    )

    rows = DynamoResourceCatalog(client, TABLE).list_resources("t1")

    assert len(rows) == 1
    row = rows[0]
    assert row["resource_id"] == "AP-1"
    assert row["type"] == "assembly_point"
    assert row["lat"] == 17.47
    assert row["lon"] == 78.42
    assert row["roles"] == ["security"]


def test_dynamo_catalog_reads_legacy_facility_rows() -> None:
    client = FakeDynamoClient()
    client.put_item(TableName=TABLE, Item=_facility_item("FAC-A"))

    rows = DynamoResourceCatalog(client, TABLE).list_resources("t1")

    assert len(rows) == 1
    row = rows[0]
    assert row["facility_id"] == "FAC-A"
    assert row["type"] == "facility"
    assert row["drive_min"] == 9.0
    assert row["approved"] is True
    assert row["lat"] == 17.47


def test_dynamo_catalog_filters_by_type() -> None:
    client = FakeDynamoClient()
    client.put_item(
        TableName=TABLE,
        Item=_resource_item(resource_type="assembly_point", resource_id="AP-1"),
    )
    client.put_item(
        TableName=TABLE,
        Item=_resource_item(resource_type="responder", resource_id="R-1"),
    )

    catalog = DynamoResourceCatalog(client, TABLE)

    assert [row["resource_id"] for row in catalog.list_resources("t1")] == ["AP-1", "R-1"]
    assert [row["resource_id"] for row in catalog.list_resources("t1", "responder")] == ["R-1"]


def test_legacy_facilities_can_be_switched_off() -> None:
    client = FakeDynamoClient()
    client.put_item(TableName=TABLE, Item=_facility_item("FAC-A"))

    rows = DynamoResourceCatalog(client, TABLE, legacy_facilities=False).list_resources("t1")

    assert rows == []


def test_memory_catalog_normalizes_plain_rows() -> None:
    catalog = MemoryResourceCatalog(
        [
            {
                "tenant_id": "t1",
                "facility_id": "FAC-A",
                "drive_min": 9,
                "capacity_available": True,
                "approved": True,
            },
            {"tenant_id": "t2", "resource_id": "OTHER", "type": "facility"},
        ]
    )

    rows = catalog.list_resources("t1")

    assert [row["resource_id"] for row in rows] == ["FAC-A"]
    assert rows[0]["type"] == "facility"


def test_normalize_resource_infers_type_from_a_legacy_facility_id() -> None:
    normalized = normalize_resource({"facility_id": "FAC-A", "drive_min": 9})

    assert normalized["type"] == "facility"
    assert normalized["resource_id"] == "FAC-A"
    assert normalized["facility_id"] == "FAC-A"
