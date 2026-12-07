"""Quoted one-way reroute replies (C17).

A reroute notice intentionally has no task token or engagement. This short-lived
correlation maps the provider message id to tenant/incident/contact ids so
inbound can recognize the driver's quoted "On my way" tap, verify ownership,
and ask the channel router to send a one-way acknowledgement. It never stores
phone numbers, message text, or task tokens.

Keys: ``PK=REROUTEMSG#{provider_msg_id}``, ``SK=META`` on the routing table.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from oerf.platform.storage.dynamo import epoch_seconds, iso_z, key, n, s, text

_RETENTION_SECONDS = 7 * 24 * 60 * 60


class DynamoRerouteCorrelation:
    def __init__(self, client: Any, routing_table: str, *, clock: Any = None) -> None:
        self._client = client
        self._table = routing_table
        self._clock = clock or (lambda: datetime.now(UTC))

    def remember(
        self,
        *,
        tenant_id: str,
        incident_id: str,
        contact_id: str,
        shipment_id: str,
        provider_msg_id: str,
    ) -> None:
        now = self._clock()
        self._client.put_item(
            TableName=self._table,
            Item={
                **key(f"REROUTEMSG#{provider_msg_id}", "META"),
                "tenant_id": s(tenant_id),
                "incident_id": s(incident_id),
                "contact_id": s(contact_id),
                "shipment_id": s(shipment_id),
                "created_at": s(iso_z(now)),
                "expires_at": n(epoch_seconds(now) + _RETENTION_SECONDS),
            },
        )

    def lookup(self, provider_msg_id: str) -> dict[str, str] | None:
        loaded = self._client.get_item(
            TableName=self._table,
            Key=key(f"REROUTEMSG#{provider_msg_id}", "META"),
        )
        item = loaded.get("Item")
        if not item:
            return None
        return {
            "tenant_id": text(item["tenant_id"]),
            "incident_id": text(item["incident_id"]),
            "contact_id": text(item["contact_id"]),
            "shipment_id": text(item["shipment_id"]),
        }
