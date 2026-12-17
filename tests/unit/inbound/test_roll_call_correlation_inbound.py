"""Inbound correlates a quoted resident reply to the correct roll call (K20)."""

from __future__ import annotations

from types import SimpleNamespace

from oerf.platform.channels.registry import ContactMatch, SenderResolution
from oerf.platform.channels.roll_call_correlation import safety_intent
from oerf.platform.inbound.handler import InboundDependencies, _record_roll_call_reply


class _Registry:
    def __init__(self, contact_id: str | tuple[str, ...], role: str = "resident") -> None:
        self.contact_ids = (contact_id,) if isinstance(contact_id, str) else contact_id
        self.role = role

    def resolve_sender(self, e164: str) -> SenderResolution:
        return SenderResolution(
            e164=e164,
            matches=[
                ContactMatch(
                    tenant_id="t3",
                    contact_id=contact_id,
                    role=self.role,
                    opt_in=True,
                    e164=e164,
                )
                for contact_id in self.contact_ids
            ],
            unknown=not self.contact_ids,
        )


class _RollCalls:
    def __init__(
        self,
        recipient_id: str = "C-T3-RES",
        pending: list[dict] | None = None,
    ) -> None:
        self.recipient_id = recipient_id
        self.pending = list(pending or [])
        self.recorded: list[tuple] = []

    def lookup(self, provider_msg_id: str) -> dict | None:
        if provider_msg_id != "wamid-roll-call-1":
            return None
        return {
            "tenant_id": "t3",
            "incident_id": "INC-000001",
            "broadcast_id": "roll-call",
            "recipient_id": self.recipient_id,
            "building_name": "Meridian Tower",
            "emergency_number": "112",
            "domain": "building_fire_alert",
            "resident_label": "Resident (T3)",
            "reply": {
                "answer_role": "resident",
                "notify_role": "security",
                "ack_message": "resident_ack",
                "help_ack_message": "resident_help_ack",
                "help_message": "security_help",
                "safe_words": ["Area clear"],
            },
        }

    def pending_matches(self, tenant_id: str, recipient_id: str) -> list[dict]:
        return [
            row for row in self.pending
            if row["tenant_id"] == tenant_id and row["recipient_id"] == recipient_id
        ]

    def record_response(self, *args) -> bool:
        self.recorded.append(args)
        return True


class _Router:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def invoke(self, **kwargs) -> dict:
        import json

        payload = kwargs.get("Payload")
        self.calls.append(json.loads(payload.decode("utf-8")))
        return {"StatusCode": 200}


def _dependencies(
    registry_contact: str | tuple[str, ...] = "C-T3-RES",
    pending: list[dict] | None = None,
    *,
    router: _Router | None = None,
    role: str = "resident",
) -> InboundDependencies:
    # The reply path returns before these unrelated stores are used.
    return InboundDependencies(
        dedupe=SimpleNamespace(),
        engagements=SimpleNamespace(),
        callbacks=SimpleNamespace(),
        registry=_Registry(registry_contact, role),
        roll_calls=_RollCalls(pending=pending),
        channel_router=router,
    )


def test_quoted_resident_reply_records_safe_intent_without_task_token() -> None:
    deps = _dependencies()
    message = SimpleNamespace(sender="+15550100021", text="I'm safe")

    disposition = _record_roll_call_reply(message, "wamid-roll-call-1", deps)

    assert disposition == "roll_call"
    assert deps.roll_calls.recorded == [
        ("t3", "INC-000001", "roll-call", "C-T3-RES", {"intent": safety_intent("I'm safe")})
    ]


def test_pack_declared_safe_word_maps_to_accounted_for() -> None:
    """A pack-declared safe answer is honored only for the configured role."""

    deps = _dependencies(registry_contact="C-T3-RES", role="resident")
    message = SimpleNamespace(sender="+15550100021", text="Area clear")

    disposition = _record_roll_call_reply(message, "wamid-roll-call-1", deps)

    assert disposition == "roll_call"
    assert deps.roll_calls.recorded == [
        ("t3", "INC-000001", "roll-call", "C-T3-RES", {"intent": "im_safe"})
    ]


def test_reply_from_another_contact_is_ignored_even_in_the_same_tenant() -> None:
    deps = _dependencies(registry_contact="C-T3-SEC")
    message = SimpleNamespace(sender="+15550100022", text="I'm safe")

    disposition = _record_roll_call_reply(message, "wamid-roll-call-1", deps)

    assert disposition == "ignored"
    assert deps.roll_calls.recorded == []


def test_unmapped_quote_falls_through_when_sender_has_one_pending_roll_call() -> None:
    pending = [{
        "tenant_id": "t3",
        "incident_id": "INC-000002",
        "broadcast_id": "roll-call",
        "recipient_id": "C-T3-RES",
    }]
    deps = _dependencies(pending=pending)
    message = SimpleNamespace(sender="+910000000201", text="SAFE")

    disposition = _record_roll_call_reply(message, "wamid-meta-not-indexed", deps)

    assert disposition == "roll_call"
    assert deps.roll_calls.recorded == [
        ("t3", "INC-000002", "roll-call", "C-T3-RES", {"intent": "im_safe"})
    ]


def test_unmapped_quote_with_shared_number_and_two_residents_fails_closed() -> None:
    pending = [
        {
            "tenant_id": "t3",
            "incident_id": "INC-000002",
            "broadcast_id": "roll-call",
            "recipient_id": "C-T3-RES",
        },
        {
            "tenant_id": "t3",
            "incident_id": "INC-000002",
            "broadcast_id": "roll-call",
            "recipient_id": "C-T3-RES2",
        },
    ]
    deps = _dependencies(registry_contact=("C-T3-RES", "C-T3-RES2"), pending=pending)
    message = SimpleNamespace(sender="+910000000201", text="SAFE")

    disposition = _record_roll_call_reply(message, "wamid-meta-not-indexed", deps)

    assert disposition == "ignored"
    assert deps.roll_calls.recorded == []


def test_unmapped_quote_with_multiple_incidents_fails_closed() -> None:
    pending = [
        {
            "tenant_id": "t3",
            "incident_id": "INC-000002",
            "broadcast_id": "roll-call",
            "recipient_id": "C-T3-RES",
        },
        {
            "tenant_id": "t3",
            "incident_id": "INC-000003",
            "broadcast_id": "roll-call",
            "recipient_id": "C-T3-RES",
        },
    ]
    deps = _dependencies(pending=pending)
    message = SimpleNamespace(sender="+910000000201", text="SAFE")

    disposition = _record_roll_call_reply(message, "wamid-meta-not-indexed", deps)

    assert disposition == "ignored"
    assert deps.roll_calls.recorded == []


def test_unmapped_quote_falls_through_to_regular_engagement_correlation() -> None:
    deps = _dependencies()
    message = SimpleNamespace(sender="+15550100021", text="hello")

    assert _record_roll_call_reply(message, "other-message", deps) is None


def _router_for(monkeypatch) -> _Router:
    monkeypatch.setenv("CHANNEL_ROUTER_FUNCTION_NAME", "oerf-dev-channel-router")
    return _Router()


def test_safe_reply_acknowledges_the_resident(monkeypatch) -> None:
    router = _router_for(monkeypatch)
    deps = _dependencies(router=router)
    message = SimpleNamespace(sender="+910000000201", text="SAFE")

    disposition = _record_roll_call_reply(message, "wamid-roll-call-1", deps)

    assert disposition == "roll_call"
    assert [call["message"] for call in router.calls] == ["resident_ack"]
    ack = router.calls[0]
    assert ack["step_name"] == "EngagementSendOneWay"
    assert ack["role"] == "resident"
    assert ack["domain"] == "building_fire_alert"
    assert ack["facts"]["answer"] == "safe"
    assert ack["facts"]["building_name"] == "Meridian Tower"


def test_help_reply_acknowledges_the_resident_and_alerts_security(monkeypatch) -> None:
    router = _router_for(monkeypatch)
    deps = _dependencies(router=router)
    message = SimpleNamespace(sender="+910000000201", text="HELP")

    disposition = _record_roll_call_reply(message, "wamid-roll-call-1", deps)

    assert disposition == "roll_call"
    messages = {call["message"]: call for call in router.calls}
    assert set(messages) == {"resident_help_ack", "security_help"}
    help_ack = messages["resident_help_ack"]
    assert help_ack["role"] == "resident"
    assert help_ack["facts"]["emergency_number"] == "112"
    security = messages["security_help"]
    assert security["role"] == "security"
    assert security["facts"]["resident"] == "Resident (T3)"
