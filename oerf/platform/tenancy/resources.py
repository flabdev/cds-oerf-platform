"""Resource rows on the tenant table: ``RESOURCE#{type}#{id}`` (K14).

A resource is a facility, an assembly point, a responder, or anything else a
pack chooses between. The row carries its type, an optional location
(``lat``/``lon``), the roles that own it, and whether it has capacity. Cold
chain stores ``FACILITY#{id}`` rows from before this table existed; the catalog
reads those too, so a deployed tenant keeps working unchanged (ADR-044 section
5, section 7). Ids, locations, and drive times are always the row's values.
"""

from __future__ import annotations

from typing import Any, Protocol

from oerf.platform.storage.dynamo import s
from oerf.platform.tenancy.context import TenantContext

RESOURCE_PREFIX = "RESOURCE#"
LEGACY_FACILITY_PREFIX = "FACILITY#"

#: The type a legacy ``FACILITY#`` row belongs to when it does not say.
LEGACY_FACILITY_TYPE = "facility"


class ResourceCatalog(Protocol):
    def list_resources(
        self, tenant_id: str, resource_type: str | None = None
    ) -> list[dict[str, Any]]:
        """Return this tenant's resource rows, optionally of one type."""


class MemoryResourceCatalog:
    """Rows already decoded, for tests and local runs."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def list_resources(
        self, tenant_id: str, resource_type: str | None = None
    ) -> list[dict[str, Any]]:
        context = TenantContext(tenant_id=tenant_id)
        rows = [
            normalize_resource(dict(row))
            for row in self._rows
            if str(row.get("tenant_id") or context.tenant_id) == context.tenant_id
        ]
        if resource_type is None:
            return rows
        return [row for row in rows if row.get("type") == resource_type]


class DynamoResourceCatalog:
    """``TENANT#{tenant}`` / ``RESOURCE#…`` plus legacy ``FACILITY#…`` rows."""

    def __init__(self, client: Any, table_name: str, *, legacy_facilities: bool = True) -> None:
        self._client = client
        self._table = table_name
        self._legacy = legacy_facilities

    def list_resources(
        self, tenant_id: str, resource_type: str | None = None
    ) -> list[dict[str, Any]]:
        context = TenantContext(tenant_id=tenant_id)
        rows: list[dict[str, Any]] = []
        for prefix in self._prefixes(resource_type):
            for item in self._query(context.tenant_id, prefix):
                rows.append(normalize_resource(_row(item, prefix)))
        return rows

    def _prefixes(self, resource_type: str | None) -> list[str]:
        if resource_type is None:
            prefixes = [RESOURCE_PREFIX]
        else:
            prefixes = [f"{RESOURCE_PREFIX}{resource_type}#"]
        if self._legacy and (resource_type is None or resource_type == LEGACY_FACILITY_TYPE):
            prefixes.append(LEGACY_FACILITY_PREFIX)
        return prefixes

    def _query(self, tenant_id: str, prefix: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        start: dict[str, Any] | None = None
        while True:
            kwargs: dict[str, Any] = {
                "TableName": self._table,
                "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :prefix)",
                "ExpressionAttributeNames": {"#pk": "pk", "#sk": "sk"},
                "ExpressionAttributeValues": {
                    ":pk": s(f"TENANT#{tenant_id}"),
                    ":prefix": s(prefix),
                },
            }
            if start is not None:
                kwargs["ExclusiveStartKey"] = start
            response = self._client.query(**kwargs)
            rows.extend(response.get("Items", []))
            start = response.get("LastEvaluatedKey")
            if not start:
                return rows


def normalize_resource(row: dict[str, Any]) -> dict[str, Any]:
    """Map an already-decoded row onto the generic resource shape.

    Legacy ``FACILITY#`` rows keep their ``facility_id`` and gain the
    ``type`` ``facility`` so one caller reads both. Unknown extra attributes
    are dropped: the resource shape is the contract, not the raw item.
    """

    resource_id = (
        _clean(row.get("resource_id"))
        or _clean(row.get("facility_id"))
        or _clean(row.get("id"))
    )
    resource_type = _clean(row.get("type")) or _clean(row.get("resource_type"))
    if not resource_type:
        resource_type = LEGACY_FACILITY_TYPE if _clean(row.get("facility_id")) else ""
    normalized: dict[str, Any] = {
        "resource_id": resource_id,
        "id": resource_id,
        "type": resource_type,
    }
    if _clean(row.get("facility_id")):
        normalized["facility_id"] = _clean(row.get("facility_id"))
    name = _clean(row.get("name"))
    if name:
        normalized["name"] = name
    lat = _plain_number(row.get("lat"))
    lon = _plain_number(row.get("lon"))
    if lat is not None and lon is not None:
        normalized["lat"] = lat
        normalized["lon"] = lon
    roles = _plain_strings(row.get("roles"))
    if roles:
        normalized["roles"] = roles
    capacity = row.get("capacity_available")
    if isinstance(capacity, bool):
        normalized["capacity_available"] = capacity
    approved = row.get("approved")
    if isinstance(approved, bool):
        normalized["approved"] = approved
    for source, target in (
        ("drive_min", "drive_min"),
        ("distance_km", "distance_km"),
        ("emergency_fee_usd", "emergency_fee_usd"),
    ):
        number = _plain_number(row.get(source))
        if number is not None:
            normalized[target] = number
    contact_id = _clean(row.get("contact_id"))
    if contact_id:
        normalized["contact_id"] = contact_id
    return normalized


def _row(item: dict[str, Any], prefix: str) -> dict[str, Any]:
    """Decode one DynamoDB item. The ``type`` is read from the key when absent."""

    row: dict[str, Any] = {"tenant_id": _text(item, "tenant_id")}
    for name in ("resource_id", "facility_id", "type", "resource_type", "name", "contact_id"):
        value = _text(item, name)
        if value:
            row[name] = value
    for name in ("lat", "lon", "drive_min", "distance_km", "emergency_fee_usd"):
        value = _number(item, name)
        if value is not None:
            row[name] = value
    for name in ("capacity_available", "approved"):
        value = _bool(item, name)
        if value is not None:
            row[name] = value
    roles = _attribute_strings(item, "roles")
    if roles:
        row["roles"] = roles
    if not row.get("type"):
        sort_key = _text(item, "sk")
        if sort_key.startswith(RESOURCE_PREFIX):
            segments = sort_key.split("#")
            if len(segments) >= 2 and segments[1]:
                row["type"] = segments[1]
        elif prefix == LEGACY_FACILITY_PREFIX or sort_key.startswith(LEGACY_FACILITY_PREFIX):
            row["type"] = LEGACY_FACILITY_TYPE
    if not row.get("resource_id") and not row.get("facility_id"):
        sort_key = _text(item, "sk")
        if "#" in sort_key:
            row["resource_id"] = sort_key.rsplit("#", 1)[-1]
    return row


def _text(item: dict[str, Any], name: str) -> str:
    attribute = item.get(name)
    if not isinstance(attribute, dict):
        return ""
    value = attribute.get("S")
    return value.strip() if isinstance(value, str) else ""


def _number(item: dict[str, Any], name: str) -> float | None:
    attribute = item.get(name)
    if not isinstance(attribute, dict) or "N" not in attribute:
        return None
    return float(attribute["N"])


def _bool(item: dict[str, Any], name: str) -> bool | None:
    attribute = item.get(name)
    if not isinstance(attribute, dict) or "BOOL" not in attribute:
        return None
    return bool(attribute["BOOL"])


def _attribute_strings(item: dict[str, Any], name: str) -> list[str]:
    attribute = item.get(name)
    if not isinstance(attribute, dict) or "L" not in attribute:
        return []
    values: list[str] = []
    for entry in attribute["L"]:
        if isinstance(entry, dict) and isinstance(entry.get("S"), str):
            values.append(entry["S"].strip())
    return [value for value in values if value]


def _clean(value: Any) -> str:
    return value.strip() if isinstance(value, str) and value.strip() else ""


def _plain_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _plain_strings(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]
