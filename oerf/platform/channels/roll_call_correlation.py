"""Correlate a quoted one-way reply back to its roll call (K20).

A broadcast sends one message per recipient through the one-way path, which
creates no ``ENG#`` task token and no ``OUTMSG#`` engagement row. To let a
resident's quoted reply satisfy the roll call, the router records a short-lived
correlation row per sent message, keyed by the provider message id. Inbound
looks that row up first: a roll-call message records a closed-vocabulary
response against the incident-table ``ROLLCALL#`` aggregate and does not resume
a task token.

Keys: ``PK=ROLLCALLMSG#{provider_msg_id}`` / ``SK=META`` on the routing table.
The row carries only ids and the recipient id: never a phone number or a body.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from oerf.platform.storage.dynamo import epoch_seconds, iso_z, key, n, s, text

RETENTION_SECONDS = 7 * 24 * 60 * 60


class DynamoRollCallCorrelation:
    def __init__(self, client: Any, routing_table: str, *, clock: Any = None) -> None:
        self._client = client
        self._table = routing_table
        self._clock = clock or (lambda: datetime.now(UTC))

    def remember(
        self,
        *,
        tenant_id: str,
        incident_id: str,
        broadcast_id: str,
        recipient_id: str,
        provider_msg_id: str,
        building_name: str = "",
    ) -> None:
        now = epoch_seconds(self._clock())
        item: dict[str, Any] = {
            **key(f"ROLLCALLMSG#{provider_msg_id}", "META"),
            "tenant_id": s(tenant_id),
            "incident_id": s(incident_id),
            "broadcast_id": s(broadcast_id),
            "recipient_id": s(recipient_id),
            "created_at": s(iso_z(self._clock())),
            "expires_at": n(now + RETENTION_SECONDS),
        }
        if building_name:
            item["building_name"] = s(building_name)
        self._client.put_item(TableName=self._table, Item=item)

    def lookup(self, provider_msg_id: str) -> dict[str, Any] | None:
        loaded = self._client.get_item(
            TableName=self._table,
            Key=key(f"ROLLCALLMSG#{provider_msg_id}", "META"),
        )
        item = loaded.get("Item")
        if not item:
            return None
        return {
            "tenant_id": text(item["tenant_id"]),
            "incident_id": text(item["incident_id"]),
            "broadcast_id": text(item["broadcast_id"]),
            "recipient_id": text(item["recipient_id"]),
            "building_name": text(item["building_name"]) if item.get("building_name") else "",
        }


#: The closed vocabulary a resident reply maps onto. B1: ``ok``/``okay`` are
#: acknowledgements, not a safety answer, so they are not "safe".
SAFE_WORDS = frozenset({"im safe", "i'm safe", "i am safe", "safe"})
HELP_WORDS = frozenset({"help", "i need help", "need help", "sos", "trapped"})


def safety_intent(text_value: str | None) -> str:
    """Map a resident reply onto ``im_safe`` / ``need_help`` / ``unclear``."""

    if not isinstance(text_value, str):
        return "unclear"
    folded = " ".join(text_value.strip().casefold().replace("_", " ").split())
    if folded in SAFE_WORDS:
        return "im_safe"
    if folded in HELP_WORDS:
        return "need_help"
    return "unclear"
