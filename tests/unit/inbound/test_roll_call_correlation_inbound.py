"""Inbound correlates a quoted resident reply to the correct roll call (K20)."""

from __future__ import annotations

from types import SimpleNamespace

from oerf.platform.channels.registry import ContactMatch, SenderResolution
from oerf.platform.channels.roll_call_correlation import safety_intent
from oerf.platform.inbound.handler import InboundDependencies, _record_roll_call_reply


class _Registry:
    def __init__(self, contact_id: str) -> None:
        self.contact_id = contact_id

    def resolve_sender(self, e164: str) -> SenderResolution:
        return SenderResolution(
            e164=e164,
            matches=[
                ContactMatch(
                    tenant_id="t3",
                    contact_id=self.contact_id,
                    role="resident",
                    opt_in=True,
                    e164=e164,
                )
            ],
            unknown=False,
        )


class _RollCalls:
    def __init__(self, recipient_id: str = "C-T3-RES") -> None:
        self.recipient_id = recipient_id
        self.recorded: list[tuple] = []

    def lookup(self, provider_msg_id: str) -> dict | None:
        if provider_msg_id != "wamid-roll-call-1":
            return None
        return {
            "tenant_id": "t3",
            "incident_id": "INC-000001",
            "broadcast_id": "roll-call",
            "recipient_id": self.recipient_id,
        }

    def record_response(self, *args) -> bool:
        self.recorded.append(args)
        return True


def _dependencies(registry_contact: str = "C-T3-RES") -> InboundDependencies:
    # The reply path returns before these unrelated stores are used.
    return InboundDependencies(
        dedupe=SimpleNamespace(),
        engagements=SimpleNamespace(),
        callbacks=SimpleNamespace(),
        registry=_Registry(registry_contact),
        roll_calls=_RollCalls(),
    )


def test_quoted_resident_reply_records_safe_intent_without_task_token() -> None:
    deps = _dependencies()
    message = SimpleNamespace(sender="+15550100021", text="I'm safe")

    disposition = _record_roll_call_reply(message, "wamid-roll-call-1", deps)

    assert disposition == "roll_call"
    assert deps.roll_calls.recorded == [
        ("t3", "INC-000001", "roll-call", "C-T3-RES", {"intent": safety_intent("I'm safe")})
    ]


def test_reply_from_another_contact_is_ignored_even_in_the_same_tenant() -> None:
    deps = _dependencies(registry_contact="C-T3-SEC")
    message = SimpleNamespace(sender="+15550100022", text="I'm safe")

    disposition = _record_roll_call_reply(message, "wamid-roll-call-1", deps)

    assert disposition == "ignored"
    assert deps.roll_calls.recorded == []


def test_unmapped_quote_falls_through_to_regular_engagement_correlation() -> None:
    deps = _dependencies()
    message = SimpleNamespace(sender="+15550100021", text="hello")

    assert _record_roll_call_reply(message, "other-message", deps) is None
