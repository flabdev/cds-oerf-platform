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

import json
from collections.abc import Mapping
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
        emergency_number: str = "",
        domain: str = "",
        resident_label: str = "",
        reply: Mapping[str, Any] | None = None,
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
        if emergency_number:
            item["emergency_number"] = s(emergency_number)
        if domain:
            item["domain"] = s(domain)
        if resident_label:
            item["resident_label"] = s(resident_label)
        # S2: the pack declares the answer role and the reply message names, so
        # inbound does not hard-code "resident"/"security" or the fire message
        # names. The whole block is one JSON string.
        reply_document = _clean_reply(reply)
        if reply_document:
            item["reply"] = s(json.dumps(reply_document, sort_keys=True))
        self._client.put_item(TableName=self._table, Item=item)
        # A quoted reply carries Meta's wamid, which may not be the EUM
        # messageId used above. Keep a recipient index for the safe, unique
        # active-roll-call fallback. Best-effort so a secondary-index write
        # cannot turn a successful broadcast into a send failure.
        try:
            index = {
                **key(
                    _recipient_pk(tenant_id, recipient_id),
                    _recipient_sk(incident_id, broadcast_id),
                ),
                "tenant_id": s(tenant_id),
                "incident_id": s(incident_id),
                "broadcast_id": s(broadcast_id),
                "recipient_id": s(recipient_id),
                "expires_at": n(now + RETENTION_SECONDS),
            }
            if building_name:
                index["building_name"] = s(building_name)
            if emergency_number:
                index["emergency_number"] = s(emergency_number)
            if domain:
                index["domain"] = s(domain)
            if resident_label:
                index["resident_label"] = s(resident_label)
            if reply_document:
                index["reply"] = s(json.dumps(reply_document, sort_keys=True))
            self._client.put_item(TableName=self._table, Item=index)
        except Exception:
            pass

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
            "emergency_number": (
                text(item["emergency_number"]) if item.get("emergency_number") else ""
            ),
            "domain": text(item["domain"]) if item.get("domain") else "",
            "resident_label": (
                text(item["resident_label"]) if item.get("resident_label") else ""
            ),
            "reply": _reply_document(item.get("reply")),
        }

    def pending_for_recipient(self, tenant_id: str, recipient_id: str) -> list[dict[str, str]]:
        """Index roll calls by recipient so a quoted Meta wamid can fail over safely.

        EUM's send response exposes its own message id while a quoted inbound
        reply carries Meta's wamid. The roll-call writer cannot map those ids.
        This recipient index enables a fallback only when inbound proves there
        is one unambiguous active roll call for the registered sender.
        """

        now = epoch_seconds(self._clock())
        pk = _recipient_pk(tenant_id, recipient_id)
        start: dict[str, Any] | None = None
        found: list[dict[str, str]] = []
        while True:
            request: dict[str, Any] = {
                "TableName": self._table,
                "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :prefix)",
                "ExpressionAttributeNames": {"#pk": "pk", "#sk": "sk"},
                "ExpressionAttributeValues": {":pk": s(pk), ":prefix": s("INC#")},
            }
            if start is not None:
                request["ExclusiveStartKey"] = start
            response = self._client.query(**request)
            for item in response.get("Items", []):
                expires = item.get("expires_at", {}).get("N")
                if not expires or int(expires) <= now:
                    continue
                found.append({
                    "tenant_id": text(item["tenant_id"]),
                    "incident_id": text(item["incident_id"]),
                    "broadcast_id": text(item["broadcast_id"]),
                    "recipient_id": text(item["recipient_id"]),
                    "building_name": (
                        text(item["building_name"]) if item.get("building_name") else ""
                    ),
                    "emergency_number": (
                        text(item["emergency_number"]) if item.get("emergency_number") else ""
                    ),
                    "domain": text(item["domain"]) if item.get("domain") else "",
                    "resident_label": (
                        text(item["resident_label"]) if item.get("resident_label") else ""
                    ),
                    "reply": _reply_document(item.get("reply")),
                })
            start = response.get("LastEvaluatedKey")
            if not start:
                return found


def _recipient_pk(tenant_id: str, recipient_id: str) -> str:
    return f"ROLLCALLCONTACT#{tenant_id}#{recipient_id}"


def _recipient_sk(incident_id: str, broadcast_id: str) -> str:
    return f"INC#{incident_id}#BROADCAST#{broadcast_id}"


#: The keys the pack may set on a roll-call correlation's ``reply`` block (S2):
#: the role that answers, the roles to notify on help, and the logical message
#: names inbound uses for the acknowledgement and the security alert.
_REPLY_KEYS = (
    "kind",
    "answer_role",
    "notify_role",
    "ack_message",
    "help_ack_message",
    "help_message",
    "safe_words",
)


def _clean_reply(reply: Mapping[str, Any] | None) -> dict[str, Any]:
    """Keep only known pack-declared reply fields in safe string shapes."""

    if not isinstance(reply, Mapping):
        return {}
    cleaned: dict[str, Any] = {}
    for name in _REPLY_KEYS:
        value = reply.get(name)
        if isinstance(value, str) and value.strip():
            cleaned[name] = value.strip()
        elif name == "safe_words" and isinstance(value, list):
            words = [item.strip() for item in value if isinstance(item, str) and item.strip()]
            if words:
                cleaned[name] = words
    return cleaned


def _reply_document(attribute: Any) -> dict[str, str]:
    """Decode the stored ``reply`` JSON string into the same clean mapping."""

    if not isinstance(attribute, Mapping):
        return {}
    raw = attribute.get("S") if "S" in attribute else attribute
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return _clean_reply(parsed)


#: The closed vocabulary a resident reply maps onto. B1: ``ok``/``okay`` are
#: acknowledgements, not a safety answer, so they are not "safe".
SAFE_WORDS = frozenset({"im safe", "i'm safe", "i am safe", "safe"})
HELP_WORDS = frozenset({"help", "i need help", "need help", "sos", "trapped"})

#: Security roll-call button labels (K29). The approved template buttons are
#: "Area clear" and "Need help", which the resident vocabulary does not carry.
SECURITY_SAFE_WORDS = frozenset({"area clear", "clear", "accounted"})
SECURITY_HELP_WORDS = frozenset({"need help", "help"})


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


def security_intent(text_value: str | None) -> str:
    """Map a security roll-call reply onto ``im_safe`` / ``need_help`` / ``unclear``.

    The approved ``oerf_security_rollcall`` buttons are "Area clear" and
    "Need help". This is a separate vocabulary from the resident one so a
    security reply can never satisfy resident accountability (K29).
    """

    if not isinstance(text_value, str):
        return "unclear"
    folded = " ".join(text_value.strip().casefold().replace("_", " ").split())
    if folded in SECURITY_SAFE_WORDS:
        return "im_safe"
    if folded in SECURITY_HELP_WORDS:
        return "need_help"
    return "unclear"
