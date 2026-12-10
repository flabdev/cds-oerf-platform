"""Desk driver roster: names and masked numbers, never E.164."""

from __future__ import annotations

from typing import Any, Protocol

from oerf.platform.channels.registry import DynamoPhoneRegistry
from oerf.platform.sandbox.audience import (
    DynamoAudienceStore,
    audience_tenant,
    mask_number,
    shipment_pool,
)
from oerf.platform.storage.dynamo import key, s
from oerf.platform.tenancy.context import TenantContext

_TEAM_PREFIX = "C-"


class DriverRoster(Protocol):
    def list_drivers(self, tenant_id: str) -> list[dict[str, str]]:
        """Driver rows with a display name and a masked number."""

    def assign(self, tenant_id: str, shipment_id: str, contact_id: str) -> bool:
        """Point one shipment at a driver contact. False when either row is missing."""

    def remove(self, tenant_id: str, contact_id: str) -> bool:
        """Delete an audience driver. Seeded team contacts stay."""


class MemoryDriverRoster:
    def __init__(
        self,
        contacts: list[dict[str, Any]] | None = None,
        shipments: list[dict[str, Any]] | None = None,
    ) -> None:
        self.contacts = list(contacts or [])
        self.shipments = list(shipments or [])

    def list_drivers(self, tenant_id: str) -> list[dict[str, str]]:
        context = TenantContext(tenant_id=tenant_id)
        assigned = {
            str(row.get("driver") or ""): str(row.get("shipment_id") or "")
            for row in self.shipments
            if str(row.get("tenant_id") or "") == context.tenant_id
        }
        rows: list[dict[str, str]] = []
        for contact in self.contacts:
            if str(contact.get("tenant_id") or "") != context.tenant_id:
                continue
            if str(contact.get("party_role") or contact.get("role") or "") != "driver":
                continue
            contact_id = str(contact.get("contact_id") or "")
            rows.append(
                {
                    "contact_id": contact_id,
                    "name": str(contact.get("label") or contact_id),
                    "number": mask_number(str(contact.get("e164") or "")),
                    "shipment_id": assigned.get(contact_id, ""),
                    "audience": "true" if contact.get("audience") else "false",
                }
            )
        return rows

    def assign(self, tenant_id: str, shipment_id: str, contact_id: str) -> bool:
        contact = next(
            (
                row
                for row in self.contacts
                if str(row.get("contact_id") or "") == contact_id
                and str(row.get("tenant_id") or "") == tenant_id
            ),
            None,
        )
        if contact is None:
            return False
        if str(contact.get("party_role") or contact.get("role") or "") != "driver":
            return False
        for row in self.shipments:
            if (
                str(row.get("tenant_id") or "") == tenant_id
                and str(row.get("shipment_id") or "") == shipment_id
            ):
                row["driver"] = contact_id
                return True
        return False

    def remove(self, tenant_id: str, contact_id: str) -> bool:
        if contact_id.startswith(_TEAM_PREFIX) or not contact_id.startswith("AUD-"):
            return False
        before = len(self.contacts)
        self.contacts = [
            row
            for row in self.contacts
            if not (
                str(row.get("tenant_id") or "") == tenant_id
                and str(row.get("contact_id") or "") == contact_id
            )
        ]
        for row in self.shipments:
            if str(row.get("driver") or "") == contact_id:
                row["driver"] = ""
        return len(self.contacts) < before


class DynamoDriverRoster:
    def __init__(self, client: Any, table_name: str, routing_table: str = "") -> None:
        self._client = client
        self._table = table_name
        self._routing = routing_table.strip()

    def list_drivers(self, tenant_id: str) -> list[dict[str, str]]:
        context = TenantContext(tenant_id=tenant_id)
        assigned = {
            _field(item, "driver"): _field(item, "shipment_id")
            for item in self._query(context.tenant_id, "SHIPMENT#")
            if _field(item, "driver")
        }
        rows: list[dict[str, str]] = []
        for item in self._query(context.tenant_id, "CONTACT#"):
            role = _field(item, "party_role") or _field(item, "role")
            if role != "driver":
                continue
            contact_id = _field(item, "contact_id")
            e164 = _field(item, "e164") or _field(item, "whatsapp")
            rows.append(
                {
                    "contact_id": contact_id,
                    "name": _field(item, "label") or contact_id,
                    "number": mask_number(e164),
                    "shipment_id": assigned.get(contact_id, ""),
                    "audience": "true" if _field(item, "audience") == "true" else "false",
                }
            )
        return rows

    def assign(self, tenant_id: str, shipment_id: str, contact_id: str) -> bool:
        if contact_id.startswith("AUD-") and self._routing:
            store = self._audience_store(tenant_id)
            registry = DynamoPhoneRegistry(self._client, self._routing, self._table)
            if store is None:
                return False
            return store.assign(contact_id, shipment_id, registry) is not None
        contact = self._client.get_item(
            TableName=self._table,
            Key=key(f"TENANT#{tenant_id}", f"CONTACT#{contact_id}"),
        ).get("Item")
        if not contact or not _contact_is_driver(contact):
            return False
        try:
            self._client.update_item(
                TableName=self._table,
                Key=key(f"TENANT#{tenant_id}", f"SHIPMENT#{shipment_id}"),
                UpdateExpression="SET driver = :driver",
                ConditionExpression="attribute_exists(pk)",
                ExpressionAttributeValues={":driver": s(contact_id)},
            )
        except Exception:
            return False
        return True

    def remove(self, tenant_id: str, contact_id: str) -> bool:
        if contact_id.startswith(_TEAM_PREFIX) or not contact_id.startswith("AUD-"):
            return False
        if self._routing:
            store = self._audience_store(tenant_id)
            if store is not None:
                registry = DynamoPhoneRegistry(self._client, self._routing, self._table)
                if any(session.contact_id == contact_id for session in store.sessions()):
                    store.remove(contact_id, registry)
                    return True
        had_contact = bool(
            self._client.get_item(
                TableName=self._table,
                Key=key(f"TENANT#{tenant_id}", f"CONTACT#{contact_id}"),
            ).get("Item")
        )
        if self._routing:
            DynamoPhoneRegistry(self._client, self._routing, self._table).remove_contact(
                tenant_id,
                contact_id,
            )
        else:
            self._client.delete_item(
                TableName=self._table,
                Key=key(f"TENANT#{tenant_id}", f"CONTACT#{contact_id}"),
            )
        self._client.delete_item(
            TableName=self._table,
            Key=key(f"TENANT#{tenant_id}", f"AUDIENCE#{contact_id}"),
        )
        for item in self._query(tenant_id, "SHIPMENT#"):
            if _field(item, "driver") != contact_id:
                continue
            shipment_id = _field(item, "shipment_id")
            if not shipment_id:
                continue
            self._client.update_item(
                TableName=self._table,
                Key=key(f"TENANT#{tenant_id}", f"SHIPMENT#{shipment_id}"),
                UpdateExpression="REMOVE driver",
            )
        return had_contact

    def _audience_store(self, tenant_id: str) -> DynamoAudienceStore | None:
        if tenant_id != audience_tenant():
            return None
        return DynamoAudienceStore(
            self._client,
            self._table,
            self._routing,
            shipment_pool(tenant_id),
        )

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
            rows.extend(response.get("Items") or [])
            start = response.get("LastEvaluatedKey")
            if not start:
                break
        return rows


def _field(item: dict[str, Any], name: str) -> str:
    attribute = item.get(name)
    if not isinstance(attribute, dict):
        return ""
    value = attribute.get("S")
    return value.strip() if isinstance(value, str) else ""


def _contact_is_driver(item: dict[str, Any]) -> bool:
    """True when the tenant contact row is a driver party."""

    role = _field(item, "party_role") or _field(item, "role")
    return role == "driver"

