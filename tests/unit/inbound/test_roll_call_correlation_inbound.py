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
        resident_safe_words: list[str] | None = None,
    ) -> None:
        self.recipient_id = recipient_id
        self.pending = list(pending or [])
        self.recorded: list[tuple] = []
        self.resident_safe_words = (
            ["Area clear"] if resident_safe_words is None else resident_safe_words
        )

    def lookup(self, provider_msg_id: str) -> dict | None:
        if provider_msg_id == "wamid-security-1":
            return {
                "tenant_id": "t3",
                "incident_id": "INC-000001",
                "broadcast_id": "security-roll-call",
                "recipient_id": "C-T3-SEC",
                "building_name": "Meridian Tower",
                "domain": "building_fire_alert",
                "resident_label": "Security desk (T3)",
                "reply": {
                    "kind": "security",
                    "answer_role": "security",
                    "notify_role": "facility_manager",
                    "ack_message": "security_ack",
                    "help_message": "security_help",
                    "safe_words": ["Area clear"],
                },
            }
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
                "safe_words": list(self.resident_safe_words),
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
    incidents: object | None = None,
    resident_safe_words: list[str] | None = None,
) -> InboundDependencies:
    # The reply path returns before these unrelated stores are used.
    return InboundDependencies(
        dedupe=SimpleNamespace(),
        engagements=SimpleNamespace(),
        callbacks=SimpleNamespace(),
        registry=_Registry(registry_contact, role),
        roll_calls=_RollCalls(pending=pending, resident_safe_words=resident_safe_words),
        channel_router=router,
        incidents=incidents,
    )


class _Notes:
    def __init__(self) -> None:
        self.notes: list[tuple[str, str, str]] = []

    def note(self, tenant_id: str, incident_id: str, reason: str) -> None:
        self.notes.append((tenant_id, incident_id, reason))


def test_security_area_clear_is_logged_on_the_timeline() -> None:
    """K29: a guard 'Area clear' is recorded; it is not resident accountability."""

    notes = _Notes()
    deps = _dependencies(
        registry_contact="C-T3-SEC", role="security", incidents=notes
    )
    message = SimpleNamespace(sender="+15550100022", text="Area clear")

    disposition = _record_roll_call_reply(message, "wamid-security-1", deps)

    assert disposition == "roll_call"
    assert len(notes.notes) == 1
    assert "area clear" in notes.notes[0][2].lower()
    # The resident aggregate is untouched by a security reply.
    assert deps.roll_calls.recorded == []


def test_security_need_help_escalates_and_logs(monkeypatch) -> None:
    """K29: a guard 'Need help' logs and notifies the escalation role."""

    notes = _Notes()
    router = _router_for(monkeypatch)
    deps = _dependencies(
        registry_contact="C-T3-SEC", role="security", incidents=notes, router=router
    )
    message = SimpleNamespace(sender="+15550100022", text="Need help")

    disposition = _record_roll_call_reply(message, "wamid-security-1", deps)

    assert disposition == "roll_call"
    assert notes.notes and "help" in notes.notes[0][2].lower()
    assert router.calls
    assert router.calls[-1]["role"] == "facility_manager"
    assert router.calls[-1]["message"] == "security_help"
    assert deps.roll_calls.recorded == []


def test_security_unclear_reply_is_not_logged() -> None:
    """K29: an unrecognised security reply changes nothing."""

    notes = _Notes()
    deps = _dependencies(registry_contact="C-T3-SEC", role="security", incidents=notes)
    message = SimpleNamespace(sender="+15550100022", text="what?")

    disposition = _record_roll_call_reply(message, "wamid-security-1", deps)

    assert disposition == "roll_call_unclear"
    assert notes.notes == []
    assert deps.roll_calls.recorded == []


def test_security_area_clear_sends_an_ack(monkeypatch) -> None:
    """P3: a guard who taps "Area clear" hears back from security_ack."""

    router = _router_for(monkeypatch)
    notes = _Notes()
    deps = _dependencies(
        registry_contact="C-T3-SEC", role="security", incidents=notes, router=router
    )
    message = SimpleNamespace(sender="+15550100022", text="Area clear")

    disposition = _record_roll_call_reply(message, "wamid-security-1", deps)

    assert disposition == "roll_call"
    assert [call["message"] for call in router.calls] == ["security_ack"]
    ack = router.calls[0]
    assert ack["role"] == "security"
    assert ack["facts"]["answer"] == "clear"


def test_security_need_help_sends_an_ack_and_the_escalation(monkeypatch) -> None:
    """P3: a guard who taps "Need help" hears back, and help escalates."""

    router = _router_for(monkeypatch)
    notes = _Notes()
    deps = _dependencies(
        registry_contact="C-T3-SEC", role="security", incidents=notes, router=router
    )
    message = SimpleNamespace(sender="+15550100022", text="Need help")

    disposition = _record_roll_call_reply(message, "wamid-security-1", deps)

    assert disposition == "roll_call"
    messages = {call["message"]: call for call in router.calls}
    assert set(messages) == {"security_ack", "security_help"}
    assert messages["security_ack"]["facts"]["answer"] == "help"
    assert messages["security_help"]["role"] == "facility_manager"


def test_unmapped_security_quote_falls_through_to_the_security_roll_call() -> None:
    """P5: a guard reply whose quoted wamid did not match still records (K29)."""

    pending = [
        {
            "tenant_id": "t3",
            "incident_id": "INC-000002",
            "broadcast_id": "security-roll-call",
            "recipient_id": "C-T3-SEC",
            "reply": {
                "kind": "security",
                "answer_role": "security",
                "notify_role": "facility_manager",
                "ack_message": "security_ack",
                "help_message": "security_help",
            },
        }
    ]
    notes = _Notes()
    deps = _dependencies(
        registry_contact="C-T3-SEC", role="security", pending=pending, incidents=notes
    )
    message = SimpleNamespace(sender="+15550100022", text="Need help")

    disposition = _record_roll_call_reply(message, "wamid-meta-not-indexed", deps)

    assert disposition == "roll_call"
    assert notes.notes and "help" in notes.notes[0][2].lower()
    assert deps.roll_calls.recorded == []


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


def test_default_config_a_resident_area_clear_is_unclear() -> None:
    """P2: with no pack safe_words, a resident's "Area clear" stays unclear.

    "Area clear" is the security vocabulary; it must not count as a resident
    answer again (the default safe_words is []).
    """

    deps = _dependencies(resident_safe_words=[])
    message = SimpleNamespace(sender="+15550100021", text="Area clear")

    disposition = _record_roll_call_reply(message, "wamid-roll-call-1", deps)

    assert disposition == "roll_call_unclear"
    assert deps.roll_calls.recorded == [
        ("t3", "INC-000001", "roll-call", "C-T3-RES", {"intent": "unclear"})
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
