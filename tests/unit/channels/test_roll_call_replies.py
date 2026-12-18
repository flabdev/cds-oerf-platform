"""Quoted one-way replies satisfy a roll call (K20).

The router records a correlation row per sent recipient; inbound matches a
quoted reply to it and records the safety intent against the durable roll-call
aggregate. No task token is involved.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from oerf.platform.channels.broadcast import RollCall
from oerf.platform.channels.roll_call_correlation import (
    DynamoRollCallCorrelation,
    safety_intent,
)
from oerf.platform.channels.roll_call_store import DynamoRollCallStore
from tests.unit.support.fake_dynamo import FakeDynamoClient

ROUTING = "oerf-routing"
INCIDENT = "oerf-incident"
NOW = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)


def test_safety_intent_maps_the_closed_vocabulary() -> None:
    assert safety_intent("I'm safe") == "im_safe"
    assert safety_intent("safe") == "im_safe"
    assert safety_intent("I need help") == "need_help"
    assert safety_intent("hello?") == "unclear"
    assert safety_intent(None) == "unclear"


def test_correlation_round_trip() -> None:
    client = FakeDynamoClient()
    corr = DynamoRollCallCorrelation(client, ROUTING, clock=lambda: NOW)
    corr.remember(
        tenant_id="t3",
        incident_id="INC-1",
        broadcast_id="roll-call",
        recipient_id="C-T3-RES",
        provider_msg_id="wamid-1",
        building_name="Meridian Tower",
        emergency_number="112",
        domain="building_fire_alert",
        resident_label="Resident (T3)",
    )

    found = corr.lookup("wamid-1")

    assert found == {
        "tenant_id": "t3",
        "incident_id": "INC-1",
        "broadcast_id": "roll-call",
        "recipient_id": "C-T3-RES",
        "building_name": "Meridian Tower",
        "emergency_number": "112",
        "domain": "building_fire_alert",
        "resident_label": "Resident (T3)",
        "reply": {},
    }
    assert corr.lookup("wamid-missing") is None
    assert corr.pending_for_recipient("t3", "C-T3-RES") == [
        {
            "tenant_id": "t3",
            "incident_id": "INC-1",
            "broadcast_id": "roll-call",
            "recipient_id": "C-T3-RES",
            "building_name": "Meridian Tower",
            "emergency_number": "112",
            "domain": "building_fire_alert",
            "resident_label": "Resident (T3)",
            "reply": {},
        }
    ]
    assert corr.pending_for_recipient("t3", "C-T3-RES2") == []


def test_correlation_round_trips_the_pack_reply_block() -> None:
    """S2: the pack-declared roles and message names survive the store."""

    client = FakeDynamoClient()
    corr = DynamoRollCallCorrelation(client, ROUTING, clock=lambda: NOW)
    reply = {
        "answer_role": "resident",
        "notify_role": "security",
        "ack_message": "resident_ack",
        "help_ack_message": "resident_help_ack",
        "help_message": "security_help",
        "ignored": "dropped",
    }
    corr.remember(
        tenant_id="t3",
        incident_id="INC-1",
        broadcast_id="roll-call",
        recipient_id="C-T3-RES",
        provider_msg_id="wamid-2",
        domain="building_fire_alert",
        reply=reply,
    )

    found = corr.lookup("wamid-2")

    assert found is not None
    assert found["reply"] == {
        "answer_role": "resident",
        "notify_role": "security",
        "ack_message": "resident_ack",
        "help_ack_message": "resident_help_ack",
        "help_message": "security_help",
    }
    assert corr.lookup("wamid-missing") is None
    pending = corr.pending_for_recipient("t3", "C-T3-RES")
    assert len(pending) == 1
    assert pending[0]["reply"]["help_message"] == "security_help"
    assert corr.pending_for_recipient("t3", "C-T3-RES2") == []


def test_security_reply_without_quote_resolves_created_security_roll_call() -> None:
    """F2: the no-quote fallback sees a durable security aggregate and index."""

    client = FakeDynamoClient()
    correlation = DynamoRollCallCorrelation(client, "routing", clock=lambda: NOW)
    store = DynamoRollCallStore(client, "incident", correlation, clock=lambda: NOW)
    security = RollCall(
        tenant_id="t3",
        incident_id="INC-000001",
        broadcast_id="security-roll-call",
        recipients=("C-T3-SEC",),
        deadline=NOW + timedelta(minutes=5),
    )
    store.create(security)
    correlation.remember(
        tenant_id="t3",
        incident_id="INC-000001",
        broadcast_id="security-roll-call",
        recipient_id="C-T3-SEC",
        provider_msg_id="eum-security-id",
        reply={"kind": "security", "answer_role": "security"},
    )

    candidates = store.pending_matches("t3", "C-T3-SEC")
    assert len(candidates) == 1
    assert candidates[0]["broadcast_id"] == "security-roll-call"
    assert candidates[0]["reply"]["kind"] == "security"
    assert store.record_response(
        "t3", "INC-000001", "security-roll-call", "C-T3-SEC", {"intent": "need_help"}
    )
    loaded = store.get("t3", "INC-000001", "security-roll-call")
    assert loaded is not None
    assert loaded.responses["C-T3-SEC"]["intent"] == "need_help"


def test_a_quoted_reply_records_against_the_roll_call() -> None:
    client = FakeDynamoClient()
    corr = DynamoRollCallCorrelation(client, ROUTING, clock=lambda: NOW)
    store = DynamoRollCallStore(client, INCIDENT)
    store.create(
        RollCall(
            tenant_id="t3",
            incident_id="INC-1",
            broadcast_id="roll-call",
            recipients=("C-T3-RES", "C-T3-RES2"),
            deadline=NOW + timedelta(minutes=5),
        )
    )
    corr.remember(
        tenant_id="t3",
        incident_id="INC-1",
        broadcast_id="roll-call",
        recipient_id="C-T3-RES",
        provider_msg_id="wamid-1",
    )

    match = corr.lookup("wamid-1")
    assert match is not None
    recorded = store.record_response(
        match["tenant_id"],
        match["incident_id"],
        match["broadcast_id"],
        match["recipient_id"],
        {"intent": safety_intent("I'm safe")},
    )

    assert recorded is True
    loaded = store.get("t3", "INC-1", "roll-call")
    assert loaded is not None
    assert loaded.responses["C-T3-RES"] == {"intent": "im_safe"}
    assert loaded.accounted_for is False  # the second resident has not replied
