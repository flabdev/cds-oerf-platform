"""One-to-many broadcast and roll-call state, with recipient-level replies.

Each recipient is sent as an individual one-way message; a shared provider
message is never used to correlate replies. State is keyed by tenant, incident,
and broadcast id so another tenant cannot satisfy a roll-call.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from oerf.platform.channels.one_way import send_one_way


@dataclass
class RollCall:
    """Aggregate state for one broadcast's individually-addressed recipients."""

    tenant_id: str
    incident_id: str
    broadcast_id: str
    recipients: tuple[str, ...]
    deadline: datetime
    escalation_list: tuple[str, ...] = ()
    responses: dict[str, dict[str, Any]] = field(default_factory=dict)
    history: list[dict[str, Any]] = field(default_factory=list)
    reminders_sent: int = 0
    escalated: bool = False

    def __post_init__(self) -> None:
        if not all(
            value.strip()
            for value in (self.tenant_id, self.incident_id, self.broadcast_id)
        ):
            raise ValueError("tenant_id, incident_id, and broadcast_id are required")
        if not self.recipients or any(not item.strip() for item in self.recipients):
            raise ValueError("roll-call recipients must be non-empty")
        if len(set(self.recipients)) != len(self.recipients):
            raise ValueError("roll-call recipients must be unique")
        if self.deadline.tzinfo is None or self.deadline.utcoffset() is None:
            raise ValueError("roll-call deadline must be timezone-aware")

    @property
    def response_count(self) -> int:
        """Live number of recipients who have replied."""
        return len(self.responses)

    @property
    def recipient_count(self) -> int:
        """Number of recipients in this roll-call."""
        return len(self.recipients)

    @property
    def accounted_for(self) -> bool:
        return len(self.responses) == len(self.recipients)

    @property
    def needs_help(self) -> bool:
        """Whether any reply was a help request (B1, S1).

        S1: this is sticky over the whole history. A later "I'm safe" replaces
        the current reply but does not clear an earlier HELP; the desk keeps
        showing it until a person clears it. ``history`` keeps every reply, so
        a help that was later overridden is still visible here.
        """

        for entry in (*self.responses.values(), *self.history):
            if isinstance(entry, dict) and entry.get("intent") == "need_help":
                return True
        return False

    @property
    def status(self) -> str:
        if self.accounted_for:
            return "COMPLETE"
        if datetime.now(UTC) >= self.deadline:
            return "TIMED_OUT"
        return "WAITING"

    @property
    def pending_recipients(self) -> tuple[str, ...]:
        return tuple(recipient for recipient in self.recipients if recipient not in self.responses)

    def record_response(self, recipient_id: str, response: dict[str, Any]) -> bool:
        """Record a reply from a listed recipient (B1).

        An ``unclear`` reply is not a response: the recipient stays pending so
        they are re-asked and reminded. Any other reply is recorded and
        replaces an earlier one (a later ``need_help`` overrides an earlier
        safe reply, and vice versa); every reply is kept in ``history``. A
        recipient not on the list is rejected.
        """

        if recipient_id not in self.recipients:
            return False
        entry = dict(response)
        intent = entry.get("intent")
        if intent == "unclear":
            # Not a response: the recipient stays pending so they are re-asked
            # and reminded. Nothing is recorded (B1).
            return False
        self.responses[recipient_id] = entry
        self.history.append({"recipient_id": recipient_id, **entry})
        return True

    def reminder_batch(
        self, *, max_reminders: int = 1, now: datetime | None = None
    ) -> tuple[str, ...]:
        """Return remaining recipients once per reminder rung, before deadline."""
        current = now or datetime.now(UTC)
        if self.accounted_for or current >= self.deadline:
            return ()
        if self.reminders_sent >= max_reminders:
            return ()
        pending = self.pending_recipients
        if pending:
            self.reminders_sent += 1
        return pending

    def timeout_escalation(self, *, now: datetime | None = None) -> tuple[str, ...]:
        """Return the escalation list once after deadline if replies remain."""
        current = now or datetime.now(UTC)
        if current < self.deadline or self.accounted_for or self.escalated:
            return ()
        self.escalated = True
        return self.escalation_list


class MemoryRollCallStore:
    """In-memory roll-call repository; production callers can supply a durable store."""

    def __init__(self) -> None:
        self._items: dict[tuple[str, str, str], RollCall] = {}

    def create(self, roll_call: RollCall) -> RollCall:
        key = (roll_call.tenant_id, roll_call.incident_id, roll_call.broadcast_id)
        if key in self._items:
            raise ValueError("broadcast_id already exists for this incident")
        self._items[key] = roll_call
        return roll_call

    def get(self, tenant_id: str, incident_id: str, broadcast_id: str) -> RollCall | None:
        return self._items.get((tenant_id, incident_id, broadcast_id))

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
        """Pending recipients owed a reminder once ``due_at`` has passed."""

        roll_call = self.get(tenant_id, incident_id, broadcast_id)
        if roll_call is None or now < due_at:
            return ()
        return roll_call.reminder_batch(max_reminders=max_reminders, now=now)


def broadcast(
    event: dict[str, Any],
    recipients: list[dict[str, str]],
    *,
    sender: Any | None = None,
) -> list[dict[str, Any]]:
    """Send one message per recipient using the existing one-way, deduped path.

    Each entry requires ``recipient_id`` and ``role``; optional ``contact_id``
    overrides the contact in ``facts``. Individual sends preserve provider
    messaging-policy enforcement and never create reply correlation records.
    """
    dedupe_key = _required(event, "dedupe_key")
    prepared: list[tuple[str, str, str | None]] = []
    recipient_ids: set[str] = set()
    for target in recipients:
        if not isinstance(target, dict):
            raise ValueError("each recipient must be an object")
        recipient_id = _required(target, "recipient_id")
        role = _required(target, "role")
        contact_id = _required(target, "contact_id") if target.get("contact_id") else None
        if recipient_id in recipient_ids:
            raise ValueError("recipient_id values must be unique")
        recipient_ids.add(recipient_id)
        prepared.append((recipient_id, role, contact_id))

    send = sender or send_one_way
    results: list[dict[str, Any]] = []
    for recipient_id, role, contact_id in prepared:
        per_recipient = dict(event)
        per_recipient["role"] = role
        per_recipient["dedupe_key"] = f"{dedupe_key}:{recipient_id}"
        facts = dict(event.get("facts")) if isinstance(event.get("facts"), dict) else {}
        if contact_id:
            facts["contact_id"] = contact_id
        per_recipient["facts"] = facts
        # B3 #116: one recipient's failure must not lose the ones already sent.
        # Each send is caught and reported as that recipient's outcome, so the
        # caller sees a partial result rather than an all-or-nothing error.
        try:
            outcome = send(per_recipient)
        except Exception:  # noqa: BLE001 - a per-recipient failure is data, not a crash
            results.append({"recipient_id": recipient_id, "status": "failed"})
            continue
        results.append({"recipient_id": recipient_id, **outcome})
    return results


def _required(source: dict[str, Any], key: str) -> str:
    value = source.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string")
    return value.strip()
