"""Durable roll-call store: tenant/incident/broadcast scoped (K20)."""

from __future__ import annotations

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


def test_record_response_is_first_write_only() -> None:
    store = DynamoRollCallStore(FakeDynamoClient(), TABLE)
    store.create(_roll_call())

    assert store.record_response("t3", "INC-1", "roll-call", "C-1", {"intent": "im_safe"})
    # A second reply from the same recipient is rejected.
    assert not store.record_response("t3", "INC-1", "roll-call", "C-1", {"intent": "need_help"})
    # A recipient not on the list is rejected.
    assert not store.record_response("t3", "INC-1", "roll-call", "C-9", {"intent": "im_safe"})

    loaded = store.get("t3", "INC-1", "roll-call")
    assert loaded is not None
    assert loaded.response_count == 1


def test_another_tenant_cannot_satisfy_the_roll_call() -> None:
    store = DynamoRollCallStore(FakeDynamoClient(), TABLE)
    store.create(_roll_call(tenant="t3"))

    assert store.get("t1", "INC-1", "roll-call") is None


def test_all_recipients_accounted_for_completes() -> None:
    store = DynamoRollCallStore(FakeDynamoClient(), TABLE)
    store.create(_roll_call())
    store.record_response("t3", "INC-1", "roll-call", "C-1", {"intent": "im_safe"})
    store.record_response("t3", "INC-1", "roll-call", "C-2", {"intent": "im_safe"})

    loaded = store.get("t3", "INC-1", "roll-call")

    assert loaded is not None
    assert loaded.accounted_for is True
