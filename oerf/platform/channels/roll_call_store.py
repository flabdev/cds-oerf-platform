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
from oerf.platform.storage.dynamo import is_conditional_failure, key, n, s, text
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
        if item is None:
            return None
        roll_call = _decode(item)
        # P1: ``reminders_sent`` may have been advanced by an attribute-only
        # update since the document was written; the live attribute wins.
        top = item.get("reminders_sent")
        if isinstance(top, dict) and "N" in top:
            try:
                roll_call.reminders_sent = int(top["N"])
            except (TypeError, ValueError):
                pass
        return roll_call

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
        """Record a response without dropping concurrent recipient updates.

        The document is updated with compare-and-swap on ``version``. A
        simultaneous reply loses the condition, reloads the latest document,
        merges its recipient's reply, and retries. The top-level reminder count
        is never overwritten by response writes (F1).
        """

        for _attempt in range(5):
            item = self._load(tenant_id, incident_id, broadcast_id)
            if item is None:
                return False
            roll_call = _decode(item)
            if not roll_call.record_response(recipient_id, response):
                return False
            version_attr = item.get("version")
            try:
                expected = int(version_attr["N"]) if isinstance(version_attr, dict) else 0
            except (KeyError, TypeError, ValueError):
                expected = 0
            condition = (
                "#ver = :expected"
                if isinstance(version_attr, dict)
                else "attribute_not_exists(#ver)"
            )
            try:
                self._client.update_item(
                    TableName=self._table,
                    Key=key(
                        f"TENANT#{tenant_id}#INC#{incident_id}",
                        f"ROLLCALL#{broadcast_id}",
                    ),
                    UpdateExpression="SET #doc = :document, #ver = :next",
                    ConditionExpression=condition,
                    ExpressionAttributeNames={"#doc": "document", "#ver": "version"},
                    ExpressionAttributeValues={
                        ":document": s(json.dumps(_encode(roll_call), sort_keys=True)),
                        ":expected": n(expected),
                        ":next": n(expected + 1),
                    },
                )
                return True
            except Exception as exc:  # noqa: BLE001 - conditional race retries from fresh state
                if not is_conditional_failure(exc):
                    raise
        return False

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

        P1: ``reminders_sent`` is a separate attribute updated with a condition,
        never by rewriting the whole record. A resident reply stored between this
        read and the write is therefore preserved.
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
        try:
            self._client.update_item(
                TableName=self._table,
                Key=key(
                    f"TENANT#{tenant_id}#INC#{incident_id}",
                    f"ROLLCALL#{broadcast_id}",
                ),
                UpdateExpression="SET #rs = if_not_exists(#rs, :zero) + :one",
                ConditionExpression="attribute_not_exists(#rs) OR #rs < :max",
                ExpressionAttributeNames={"#rs": "reminders_sent"},
                ExpressionAttributeValues={
                    ":zero": n(0),
                    ":one": n(1),
                    ":max": n(max_reminders),
                },
            )
        except Exception as exc:  # noqa: BLE001 - a lost race means another loop won
            if not is_conditional_failure(exc):
                raise
            return ()
        return pending


    def lookup(self, provider_msg_id: str) -> dict[str, Any] | None:
        """Resolve a provider message id to its roll-call correlation row."""

        if self._correlation is None:
            return None
        return self._correlation.lookup(provider_msg_id)

    def _put(self, roll_call: RollCall) -> None:
        item = {
            **key(
                f"TENANT#{roll_call.tenant_id}#INC#{roll_call.incident_id}",
                f"ROLLCALL#{roll_call.broadcast_id}",
            ),
            "tenant_id": s(roll_call.tenant_id),
            "incident_id": s(roll_call.incident_id),
            "broadcast_id": s(roll_call.broadcast_id),
            "reminders_sent": n(roll_call.reminders_sent),
            "version": n(0),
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
