"""Durable roll-call state on the incident table (K20).

``oerf.platform.channels.broadcast`` defines ``RollCall`` and an in-memory
store. A real fire alert spans many Lambda invocations, so the aggregate must
persist. This store keeps one row per ``(tenant, incident, broadcast_id)`` on
the incident table, reusing the ``RollCall`` aggregate. Replies are recorded
with ``record_response``; the row is read back by the next fire step.

Keys: ``PK=TENANT#{tid}#INC#{iid}``, ``SK=ROLLCALL#{broadcast_id}``. The row is
tenant- and incident-scoped, so another tenant's reply cannot satisfy it.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from oerf.platform.channels.broadcast import RollCall
from oerf.platform.storage.dynamo import key, s, text


class DynamoRollCallStore:
    """Persist ``RollCall`` aggregates on the incident table."""

    def __init__(self, client: Any, table_name: str) -> None:
        self._client = client
        self._table = table_name

    def create(self, roll_call: RollCall) -> RollCall:
        self._put(roll_call)
        return roll_call

    def get(self, tenant_id: str, incident_id: str, broadcast_id: str) -> RollCall | None:
        item = self._load(tenant_id, incident_id, broadcast_id)
        return _decode(item) if item is not None else None

    def record_response(
        self, tenant_id: str, incident_id: str, broadcast_id: str, recipient_id: str,
        response: dict[str, Any],
    ) -> bool:
        """Record a reply from a listed recipient; ``unclear`` is not a response."""

        roll_call = self.get(tenant_id, incident_id, broadcast_id)
        if roll_call is None:
            return False
        if not roll_call.record_response(recipient_id, response):
            return False
        self._put(roll_call)
        return True

    def _put(self, roll_call: RollCall) -> None:
        item = {
            **key(
                f"TENANT#{roll_call.tenant_id}#INC#{roll_call.incident_id}",
                f"ROLLCALL#{roll_call.broadcast_id}",
            ),
            "tenant_id": s(roll_call.tenant_id),
            "incident_id": s(roll_call.incident_id),
            "broadcast_id": s(roll_call.broadcast_id),
            "document": s(json.dumps(_encode(roll_call), sort_keys=True)),
        }
        self._client.put_item(TableName=self._table, Item=item)

    def _load(self, tenant_id: str, incident_id: str, broadcast_id: str) -> dict[str, Any] | None:
        loaded = self._client.get_item(
            TableName=self._table,
            Key=key(f"TENANT#{tenant_id}#INC#{incident_id}", f"ROLLCALL#{broadcast_id}"),
        )
        item = loaded.get("Item")
        return item if item else None


def _encode(roll_call: RollCall) -> dict[str, Any]:
    return {
        "recipients": list(roll_call.recipients),
        "deadline": roll_call.deadline.astimezone(UTC).isoformat(),
        "escalation_list": list(roll_call.escalation_list),
        "responses": dict(roll_call.responses),
        "history": list(roll_call.history),
        "reminders_sent": roll_call.reminders_sent,
        "escalated": roll_call.escalated,
    }


def _decode(item: dict[str, Any]) -> RollCall:
    document = json.loads(text(item["document"]))
    deadline = document.get("deadline")
    parsed = datetime.fromisoformat(deadline) if isinstance(deadline, str) else datetime.now(UTC)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return RollCall(
        tenant_id=text(item["tenant_id"]),
        incident_id=text(item["incident_id"]),
        broadcast_id=text(item["broadcast_id"]),
        recipients=tuple(str(item) for item in document.get("recipients", [])),
        deadline=parsed,
        escalation_list=tuple(str(item) for item in document.get("escalation_list", [])),
        responses=dict(document.get("responses", {})),
        history=list(document.get("history", [])),
        reminders_sent=int(document.get("reminders_sent", 0)),
        escalated=bool(document.get("escalated", False)),
    )
