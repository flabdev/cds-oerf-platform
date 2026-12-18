"""Broadcast fan-out and roll-call state tests."""

from datetime import UTC, datetime, timedelta

import pytest

from oerf.platform.channels.broadcast import MemoryRollCallStore, RollCall, broadcast

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def test_router_dispatches_broadcast_and_rejects_empty_recipient_list(monkeypatch) -> None:
    monkeypatch.setattr(
        "oerf.platform.channels.broadcast.broadcast",
        lambda event, recipients: [
            {"recipient_id": "driver", "status": "sent", "provider_msg_id": "m1"}
        ],
    )
    from oerf.platform.channels.router import handler

    result = handler(
        {"step_name": "EngagementBroadcast", "recipients": [{"recipient_id": "driver"}]},
        None,
    )
    assert result["status"] == "sent"
    assert result["recipient_count"] == 1
    assert result["sent_count"] == 1
    assert result["failed_count"] == 0
    assert handler({"step_name": "EngagementBroadcast", "recipients": []}, None) == {
        "status": "failed",
        "error": "recipients_required",
        "results": [],
        "recipient_count": 0,
        "sent_count": 0,
        "simulated_count": 0,
        "skipped_count": 0,
        "failed_count": 0,
    }


def test_broadcast_validates_all_recipients_before_sending() -> None:
    sent: list[dict] = []

    def sender(event: dict) -> dict:
        sent.append(event)
        return {"status": "sent"}

    base = {"tenant_id": "t1", "incident_id": "inc-1", "dedupe_key": "bc-1"}
    with pytest.raises(ValueError):
        broadcast(
            base,
            [
                {"recipient_id": "driver", "role": "driver"},
                {"recipient_id": "", "role": "qa"},
            ],
            sender=sender,
        )
    with pytest.raises(ValueError):
        broadcast(
            base,
            [
                {"recipient_id": "driver", "role": "driver"},
                {"recipient_id": "driver", "role": "qa"},
            ],
            sender=sender,
        )
    assert sent == []


def test_broadcast_fans_out_to_each_recipient_with_independent_dedupe_key() -> None:
    sent: list[dict] = []

    def sender(event: dict) -> dict:
        sent.append(event)
        return {"status": "sent", "provider_msg_id": f"provider-{len(sent)}"}

    outcomes = broadcast(
        {
            "tenant_id": "t1",
            "incident_id": "inc-1",
            "message": "roll_call",
            "dedupe_key": "inc-1:roll_call",
        },
        [
            {"recipient_id": "driver-1", "role": "driver", "contact_id": "c1"},
            {"recipient_id": "qa-1", "role": "qa", "contact_id": "c2"},
        ],
        sender=sender,
    )
    assert [item["role"] for item in sent] == ["driver", "qa"]
    assert [item["dedupe_key"] for item in sent] == [
        "inc-1:roll_call:driver-1",
        "inc-1:roll_call:qa-1",
    ]
    assert sent[0]["facts"]["contact_id"] == "c1"
    assert outcomes[1]["provider_msg_id"] == "provider-2"


def test_a_mid_broadcast_send_error_keeps_the_partial_results() -> None:
    """B3 #116: one recipient's failure is reported, not lost as a whole failure."""

    sent: list[str] = []

    def sender(event: dict) -> dict:
        recipient = event["dedupe_key"].rsplit(":", 1)[-1]
        sent.append(recipient)
        if recipient == "qa-1":
            raise RuntimeError("provider timeout")
        return {"status": "sent", "provider_msg_id": f"provider-{recipient}"}

    outcomes = broadcast(
        {"tenant_id": "t1", "incident_id": "inc-1", "dedupe_key": "inc-1:roll_call"},
        [
            {"recipient_id": "driver-1", "role": "driver"},
            {"recipient_id": "qa-1", "role": "qa"},
            {"recipient_id": "supervisor-1", "role": "supervisor"},
        ],
        sender=sender,
    )

    # The failure did not stop the fan-out: the third recipient was still sent.
    assert sent == ["driver-1", "qa-1", "supervisor-1"]
    assert [item["status"] for item in outcomes] == ["sent", "failed", "sent"]
    assert outcomes[0]["recipient_id"] == "driver-1"
    assert outcomes[1]["recipient_id"] == "qa-1"


def test_roll_call_aggregates_replies_and_only_reminds_pending_recipients() -> None:
    roll = RollCall(
        tenant_id="t1",
        incident_id="inc-1",
        broadcast_id="bc-1",
        recipients=("driver", "qa", "supervisor"),
        deadline=NOW + timedelta(days=365),
        escalation_list=("operations",),
    )
    assert roll.recipient_count == 3
    assert roll.record_response("driver", {"answer": "safe"})
    assert not roll.record_response("unknown", {"answer": "safe"})
    assert roll.response_count == 1
    assert roll.pending_recipients == ("qa", "supervisor")
    assert roll.reminder_batch(now=NOW) == ("qa", "supervisor")
    assert roll.reminder_batch(now=NOW) == ()
    assert roll.status == "WAITING"
    assert roll.record_response("qa", {"answer": "received"})
    assert roll.record_response("supervisor", {"answer": "on way"})
    assert roll.accounted_for
    assert roll.status == "COMPLETE"
    assert roll.timeout_escalation(now=NOW + timedelta(minutes=6)) == ()


def test_roll_call_rejects_ambiguous_recipient_sets_and_naive_deadlines() -> None:

    with pytest.raises(ValueError, match="unique"):
        RollCall(
            tenant_id="t1",
            incident_id="inc-1",
            broadcast_id="bc-1",
            recipients=("driver", "driver"),
            deadline=NOW,
        )
    with pytest.raises(ValueError, match="timezone-aware"):
        RollCall(
            tenant_id="t1",
            incident_id="inc-1",
            broadcast_id="bc-1",
            recipients=("driver",),
            deadline=datetime(2026, 12, 3, 12, 0),
        )


def test_roll_call_timeout_escalates_once_and_store_is_tenant_scoped() -> None:
    roll = RollCall(
        tenant_id="t1",
        incident_id="inc-1",
        broadcast_id="bc-1",
        recipients=("driver",),
        deadline=NOW,
        escalation_list=("ops-lead",),
    )
    assert roll.timeout_escalation(now=NOW) == ("ops-lead",)
    assert roll.timeout_escalation(now=NOW + timedelta(seconds=1)) == ()
    store = MemoryRollCallStore()
    store.create(roll)
    assert store.get("t1", "inc-1", "bc-1") is roll
    assert store.get("t2", "inc-1", "bc-1") is None
