"""Durable roll-call store: tenant/incident/broadcast scoped (K20)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from oerf.platform.channels.broadcast import RollCall
from oerf.platform.channels.roll_call_store import DynamoRollCallStore
from tests.unit.support.fake_dynamo import FakeDynamoClient

TABLE = "oerf-incident"
NOW = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)


def _roll_call(tenant: str = "t3", incident: str = "INC-1") -> RollCall:
    return RollCall(
        tenant_id=tenant,
        incident_id=incident,
        broadcast_id="roll-call",
        recipients=("C-1", "C-2"),
        deadline=NOW + timedelta(minutes=5),
        escalation_list=("security",),
    )


def test_round_trip_preserves_recipients_and_deadline() -> None:
    store = DynamoRollCallStore(FakeDynamoClient(), TABLE)
    store.create(_roll_call())

    loaded = store.get("t3", "INC-1", "roll-call")

    assert loaded is not None
    assert loaded.recipients == ("C-1", "C-2")
    assert loaded.deadline == NOW + timedelta(minutes=5)
    assert loaded.escalation_list == ("security",)
    assert loaded.accounted_for is False


def test_a_later_reply_replaces_an_earlier_one_and_keeps_history() -> None:
    """B1: "I'm safe" then "I'm trapped" ends as help, and history is kept."""

    store = DynamoRollCallStore(FakeDynamoClient(), TABLE)
    store.create(_roll_call())

    assert store.record_response("t3", "INC-1", "roll-call", "C-1", {"intent": "im_safe"})
    # A later help reply overrides the earlier safe reply (B1).
    assert store.record_response("t3", "INC-1", "roll-call", "C-1", {"intent": "need_help"})
    # A recipient not on the list is rejected.
    assert not store.record_response("t3", "INC-1", "roll-call", "C-9", {"intent": "im_safe"})

    loaded = store.get("t3", "INC-1", "roll-call")
    assert loaded is not None
    assert loaded.responses["C-1"] == {"intent": "need_help"}
    assert loaded.needs_help is True
    assert [entry["intent"] for entry in loaded.history if entry["recipient_id"] == "C-1"] == [
        "im_safe",
        "need_help",
    ]
    assert loaded.response_count == 1


def test_unclear_is_not_a_response_and_keeps_the_recipient_pending() -> None:
    """B1: an unclear reply is not recorded, so the resident is still reminded."""

    store = DynamoRollCallStore(FakeDynamoClient(), TABLE)
    store.create(_roll_call())

    assert not store.record_response("t3", "INC-1", "roll-call", "C-1", {"intent": "unclear"})
    assert store.record_response("t3", "INC-1", "roll-call", "C-1", {"intent": "im_safe"})

    loaded = store.get("t3", "INC-1", "roll-call")
    assert loaded is not None
    assert loaded.responses["C-1"] == {"intent": "im_safe"}
    assert [entry["intent"] for entry in loaded.history if entry["recipient_id"] == "C-1"] == [
        "im_safe",
    ]
    assert loaded.accounted_for is False  # the second resident has not replied


def test_another_tenant_cannot_satisfy_the_roll_call() -> None:
    store = DynamoRollCallStore(FakeDynamoClient(), TABLE)
    store.create(_roll_call(tenant="t3"))

    assert store.get("t1", "INC-1", "roll-call") is None


def test_reminder_marks_sent_without_clobbering_a_reply() -> None:
    """P1: marking a reminder sent must not erase a reply stored in between."""

    client = FakeDynamoClient()
    store = DynamoRollCallStore(client, TABLE)
    store.create(_roll_call())

    # Simulate the race: a resident reply is stored, then a reminder is marked.
    assert store.record_response("t3", "INC-1", "roll-call", "C-1", {"intent": "need_help"})
    due = store.due_reminders(
        "t3", "INC-1", "roll-call", now=NOW + timedelta(seconds=70),
        due_at=NOW + timedelta(seconds=60),
    )
    assert due == ("C-2",)  # only the silent resident is reminded

    loaded = store.get("t3", "INC-1", "roll-call")
    assert loaded is not None
    assert loaded.responses["C-1"] == {"intent": "need_help"}  # the reply survived
    assert loaded.needs_help is True
    assert loaded.reminders_sent == 1

    # A second pass does not remind again.
    again = store.due_reminders(
        "t3", "INC-1", "roll-call", now=NOW + timedelta(seconds=90),
        due_at=NOW + timedelta(seconds=60),
    )
    assert again == ()


def test_concurrent_resident_replies_merge_without_resetting_reminder_counter() -> None:
    """F1: concurrent SAFE/HELP updates retry on version and preserve both."""

    class RacingClient(FakeDynamoClient):
        armed = False
        injected = False

        def update_item(self, **kwargs):
            condition = kwargs.get("ConditionExpression", "")
            if self.armed and not self.injected and "#ver = :expected" in condition:
                self.injected = True
                item_key = kwargs["Key"]
                storage_key = (kwargs["TableName"], item_key["pk"]["S"], item_key["sk"]["S"])
                with self._guard:
                    current = self._items[storage_key]
                    # Simulate a second resident winning after this caller read.
                    current_doc = json.loads(current["document"]["S"])
                    current_doc["responses"]["C-2"] = {"intent": "need_help"}
                    current_doc["history"].append({"recipient_id": "C-2", "intent": "need_help"})
                    current["document"] = {
                        "S": json.dumps(current_doc, sort_keys=True)
                    }
                    current["version"] = {"N": str(int(current["version"]["N"]) + 1)}
                return super().update_item(**kwargs)
            return super().update_item(**kwargs)

    client = RacingClient()
    store = DynamoRollCallStore(client, TABLE)
    store.create(_roll_call())
    # Advance the reminder rung before arming the lost-update race.
    assert store.due_reminders(
        "t3", "INC-1", "roll-call", now=NOW + timedelta(seconds=70),
        due_at=NOW + timedelta(seconds=60),
    ) == ("C-1", "C-2")
    client.armed = True

    assert store.record_response("t3", "INC-1", "roll-call", "C-1", {"intent": "im_safe"})

    loaded = store.get("t3", "INC-1", "roll-call")
    assert loaded is not None
    assert loaded.responses == {"C-1": {"intent": "im_safe"}, "C-2": {"intent": "need_help"}}
    assert loaded.reminders_sent == 1


def test_all_recipients_accounted_for_completes() -> None:
    store = DynamoRollCallStore(FakeDynamoClient(), TABLE)
    store.create(_roll_call())
    store.record_response("t3", "INC-1", "roll-call", "C-1", {"intent": "im_safe"})
    store.record_response("t3", "INC-1", "roll-call", "C-2", {"intent": "im_safe"})

    loaded = store.get("t3", "INC-1", "roll-call")

    assert loaded is not None
    assert loaded.accounted_for is True
