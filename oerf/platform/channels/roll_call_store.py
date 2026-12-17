"""Durable roll-call state on the incident table (K20).

The aggregate lives at ``TENANT#{tid}#INC#{iid}`` / ``ROLLCALL#{broadcast_id}``.
A recipient index in the routing table supports a fail-closed fallback when the
Meta wamid quoted in a reply differs from the EUM send id.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from oerf.platform.channels.broadcast import RollCall
from oerf.platform.channels.roll_call_correlation import DynamoRollCallCorrelation
from oerf.platform.storage.dynamo import key, s, text
from oerf.platform.tenancy.context import TenantContext


class DynamoRollCallStore:
    """Persist roll-call aggregates and resolve unanswered recipient matches."""

    def __init__(
        self,
        client: Any,
        table_name: str,
        correlation: DynamoRollCallCorrelation | None = None,
        *,
        clock: Any = None,
    ) -> None:
        self._client = client
        self._table = table_name
        self._correlation = correlation
        self._clock = clock or (lambda: datetime.now(UTC))

    def create(self, roll_call: RollCall) -> RollCall:
        self._put(roll_call)
        return roll_call

    def get(self, tenant_id: str, incident_id: str, broadcast_id: str) -> RollCall | None:
        item = self._load(tenant_id, incident_id, broadcast_id)
        return _decode(item) if item is not None else None

    def pending_matches(self, tenant_id: str, recipient_id: str) -> list[dict[str, str]]:
        """Active roll calls where ``recipient_id`` is still unanswered."""

        if self._correlation is None:
            return []
        tenant = TenantContext(tenant_id=tenant_id).tenant_id
        now = self._clock().astimezone(UTC)
        matches: list[dict[str, str]] = []
        for candidate in self._correlation.pending_for_recipient(tenant, recipient_id):
            roll_call = self.get(tenant, candidate["incident_id"], candidate["broadcast_id"])
            if roll_call is None or recipient_id not in roll_call.pending_recipients:
                continue
            if now >= roll_call.deadline:
                continue
            matches.append(candidate)
        return matches

    def record_response(
        self,
        tenant_id: str,
        incident_id: str,
        broadcast_id: str,
        recipient_id: str,
        response: dict[str, Any],
    ) -> bool:
        """Record a closed-vocabulary response on the matching roll call."""

        roll_call = self.get(tenant_id, incident_id, broadcast_id)
        if roll_call is None or not roll_call.record_response(recipient_id, response):
            return False
        self._put(roll_call)
        return True

    def due_reminders(
        self,
        tenant_id: str,
        incident_id: str,
        broadcast_id: str,
        *,
        now: datetime,
        due_at: datetime,
        max_reminders: int = 1,
    ) -> tuple[str, ...]:
        """Pending recipients owed a reminder once ``due_at`` has passed.

        Returns the recipients still unanswered at the first reminder rung and
        records that one reminder has been sent, so a later loop does not repeat
        it. An accounted roll call, one past its deadline, or one already
        reminded returns empty.
        """

        roll_call = self.get(tenant_id, incident_id, broadcast_id)
        if roll_call is None:
            return ()
        if now < due_at or roll_call.accounted_for or now >= roll_call.deadline:
            return ()
        if roll_call.reminders_sent >= max_reminders:
            return ()
        pending = roll_call.pending_recipients
        if not pending:
            return ()
        roll_call.reminders_sent += 1
        self._put(roll_call)
        return pending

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
        recipients=tuple(str(value) for value in document.get("recipients", [])),
        deadline=parsed,
        escalation_list=tuple(str(value) for value in document.get("escalation_list", [])),
        responses=dict(document.get("responses", {})),
        history=list(document.get("history", [])),
        reminders_sent=int(document.get("reminders_sent", 0)),
        escalated=bool(document.get("escalated", False)),
    )
