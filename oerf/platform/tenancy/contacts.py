"""Contact rows on the tenant table, for a domain that broadcasts to many.

Cold chain resolves one party per role. The building fire alert pack broadcasts
to every resident, so it needs the whole list. This catalog returns the
tenant's ``CONTACT#`` rows decoded to plain dicts; a ``role`` filter is
optional. Ids, roles and channels are the row's values.
"""

from __future__ import annotations

from typing import Any, Protocol

from oerf.platform.storage.dynamo import s
from oerf.platform.tenancy.context import TenantContext


class ContactCatalog(Protocol):
    def list_contacts(
        self, tenant_id: str, role: str | None = None
    ) -> list[dict[str, Any]]:
        """Return this tenant's contact rows, optionally of one role."""


class MemoryContactCatalog:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def list_contacts(self, tenant_id: str, role: str | None = None) -> list[dict[str, Any]]:
        context = TenantContext(tenant_id=tenant_id)
        rows = [
            dict(row)
            for row in self._rows
            if str(row.get("tenant_id") or context.tenant_id) == context.tenant_id
        ]
        if role is None:
            return rows
        return [row for row in rows if row.get("role") == role]


class DynamoContactCatalog:
    """``TENANT#{tenant}`` / ``CONTACT#…`` on the tenant table."""

    def __init__(self, client: Any, table_name: str) -> None:
        self._client = client
        self._table = table_name

    def list_contacts(self, tenant_id: str, role: str | None = None) -> list[dict[str, Any]]:
        context = TenantContext(tenant_id=tenant_id)
        rows: list[dict[str, Any]] = []
        start: dict[str, Any] | None = None
        while True:
            kwargs: dict[str, Any] = {
                "TableName": self._table,
                "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :prefix)",
                "ExpressionAttributeNames": {"#pk": "pk", "#sk": "sk"},
                "ExpressionAttributeValues": {
                    ":pk": s(f"TENANT#{context.tenant_id}"),
                    ":prefix": s("CONTACT#"),
                },
            }
            if start is not None:
                kwargs["ExclusiveStartKey"] = start
            response = self._client.query(**kwargs)
            rows.extend(_row(item) for item in response.get("Items", []))
            start = response.get("LastEvaluatedKey")
            if not start:
                break
        if role is None:
            return rows
        return [row for row in rows if row.get("role") == role]


def _row(item: dict[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = {"tenant_id": _text(item, "tenant_id")}
    for name in ("contact_id", "label", "timezone"):
        value = _text(item, name)
        if value:
            row[name] = value
    role = _text(item, "party_role") or _text(item, "role")
    if role:
        row["role"] = role
        row["party_role"] = role
    opt_in = item.get("opt_in")
    if isinstance(opt_in, dict) and "BOOL" in opt_in:
        row["opt_in"] = bool(opt_in["BOOL"])
    return row


def _text(item: dict[str, Any], name: str) -> str:
    attribute = item.get(name)
    if not isinstance(attribute, dict):
        return ""
    value = attribute.get("S")
    return value.strip() if isinstance(value, str) else ""
