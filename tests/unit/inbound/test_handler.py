"""Inbound SQS normalization, dedupe, correlation, and task-token callbacks."""

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from botocore.exceptions import ClientError

from oerf.platform.agent.qa_review import MemoryQAReviewStore
from oerf.platform.channels.engagement import MemoryEngagementStore
from oerf.platform.channels.registry import MemoryPhoneRegistry
from oerf.platform.inbound.dedupe import InboundDedupe
from oerf.platform.inbound.handler import (
    InboundDependencies,
    configure_dependencies,
    handler,
    process_message,
)
from oerf.platform.sandbox.audience import MemoryAudienceStore, list_drivers
from oerf.platform.sandbox.join import MemorySandboxStore

NOW = datetime(2026, 10, 20, 10, 20, tzinfo=UTC)
DEADLINE = datetime(2026, 10, 20, 11, 0, tzinfo=UTC)


class CallbackClient:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[dict[str, str]] = []
        self.error = error

    def send_task_success(self, *, taskToken: str, output: str) -> None:
        self.calls.append({"taskToken": taskToken, "output": output})
        if self.error:
            raise self.error


class FakeChannelRouter:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def invoke(self, **kwargs: Any) -> dict[str, int]:
        self.calls.append(kwargs)
        return {"StatusCode": 202}


@pytest.fixture
def setup_inbound():
    engagements = MemoryEngagementStore(clock=lambda: NOW)
    registry = MemoryPhoneRegistry()
    registry.register_contact("trusted-tenant", "contact-1", "driver", "+15550000001")
    dedupe = InboundDedupe(clock=lambda: NOW)
    callbacks = CallbackClient()

    class _NoopEvidence:
        def store(self, tenant_id, incident_id, message_id, media_id, mime_type):
            return None

    qa_reviews = MemoryQAReviewStore()
    qa_reviews.put(
        tenant_id="trusted-tenant",
        incident_id="incident-1",
        task_token="qa-secret-token",
    )
    deps = InboundDependencies(
        dedupe,
        engagements,
        callbacks,
        registry,
        _NoopEvidence(),
        qa_reviews=qa_reviews,
    )
    engagement = engagements.open_engagement(
        "trusted-tenant",
        "incident-1",
        "engagement-1",
        "driver",
        "confirm",
        "policy-1",
        "secret-task-token",
        {"shipment_id": "ship-1"},
        contact_id="contact-1",
        rung=1,
        deadline=DEADLINE,
    )
    engagements.register_outbound("outbound-1", engagement)
    return deps, engagements, registry, callbacks, engagement


def _provider(message_id: str = "incoming-1", *, text: str = "yes") -> dict[str, Any]:
    return {
        "provider": "whatsapp",
        "message_id": message_id,
        "from": "+15550000001",
        "timestamp": "2026-10-20T10:20:00Z",
        "text": text,
        "context_msg_id": "outbound-1",
    }


def test_valid_reply_resumes_correlated_engagement_with_sanitized_output(setup_inbound) -> None:
    deps, engagements, _registry, callbacks, opened = setup_inbound
    body = _provider()
    body["tenant_id"] = "attacker-tenant"
    body["task_token"] = "attacker-token"
    body["untrusted"] = "must not pass"

    assert process_message(body, deps) == "resumed"

    assert len(callbacks.calls) == 1
    call = callbacks.calls[0]
    assert call["taskToken"] == "secret-task-token"
    payload = json.loads(call["output"])
    assert payload == {
        "channel": "whatsapp",
        "provider_msg_id": "incoming-1",
        "received_at": "2026-10-20T10:20:00Z",
        "type": "text",
        "text": "yes",
        "media": [],
        "engagement": {
            "engagement_id": "engagement-1",
            "role": "driver",
            "ask": "confirm",
            "rung": 1,
        },
    }
    assert "tenant_id" not in payload and "task_token" not in payload
    answered = engagements.get(opened.tenant_id, opened.incident_id, opened.engagement_id)
    assert answered is not None and answered.status == "ANSWERED"
    assert answered.reply is None


def test_resume_output_is_the_task_result_not_a_lambda_response_envelope(setup_inbound) -> None:
    """A resumed step reads this object at its root, so it is sent unwrapped.

    ``Payload`` and ``StatusCode`` are the Lambda request/response envelope for the
    synchronous states. Adding that envelope here would nest the reply one level
    down and break the contract of the step that waits on the token.
    """
    deps, _engagements, _registry, callbacks, _opened = setup_inbound

    assert process_message(_provider(), deps) == "resumed"

    payload = json.loads(callbacks.calls[0]["output"])
    assert "Payload" not in payload
    assert set(payload) == {
        "channel",
        "provider_msg_id",
        "received_at",
        "type",
        "text",
        "media",
        "engagement",
    }


@pytest.mark.security
def test_duplicate_provider_message_does_not_resume_twice(setup_inbound) -> None:
    deps, _engagements, _registry, callbacks, _opened = setup_inbound
    assert process_message(_provider(), deps) == "resumed"

    assert process_message(_provider(), deps) == "duplicate"
    assert len(callbacks.calls) == 1


def test_opt_out_is_applied_before_correlation_and_never_resumes(setup_inbound) -> None:
    deps, engagements, registry, callbacks, opened = setup_inbound

    assert process_message(_provider(text="  stop "), deps) == "opt_out"

    assert callbacks.calls == []
    stopped = engagements.get(opened.tenant_id, opened.incident_id, opened.engagement_id)
    assert stopped is not None and stopped.status == "STOPPED"
    contact = registry.get_contact("trusted-tenant", "contact-1")
    assert contact is not None and contact.opt_in is False


def test_unknown_and_late_provider_replies_are_acknowledged(setup_inbound) -> None:
    deps, engagements, _registry, callbacks, opened = setup_inbound
    engagements.stop(opened.tenant_id, opened.incident_id, opened.engagement_id)

    assert process_message(_provider(), deps) == "ignored"
    assert callbacks.calls == []


@pytest.mark.security
def test_an_unregistered_sender_never_resumes_a_quoted_engagement(setup_inbound) -> None:
    deps, engagements, _registry, callbacks, opened = setup_inbound
    body = _provider()
    body["from"] = "+19999999999"

    assert process_message(body, deps) == "ignored"
    assert callbacks.calls == []
    waiting = engagements.get(opened.tenant_id, opened.incident_id, opened.engagement_id)
    assert waiting is not None and waiting.status == "WAITING"


@pytest.mark.security
def test_another_tenants_contact_cannot_resume_the_quoted_engagement(setup_inbound) -> None:
    deps, engagements, registry, callbacks, opened = setup_inbound
    registry.register_contact("other-tenant", "contact-2", "ops_manager", "+15550000002")
    body = _provider()
    body["from"] = "+15550000002"

    assert process_message(body, deps) == "ignored"
    assert callbacks.calls == []
    waiting = engagements.get(opened.tenant_id, opened.incident_id, opened.engagement_id)
    assert waiting is not None and waiting.status == "WAITING"


def test_callback_failure_is_returned_as_partial_batch_failure(setup_inbound) -> None:
    deps, _engagements, _registry, callbacks, _opened = setup_inbound
    callbacks.error = RuntimeError("Step Functions unavailable")

    configure_dependencies(deps)
    try:
        response = handler(
            {"Records": [{"messageId": "sqs-1", "body": json.dumps(_provider())}]}, None
        )
    finally:
        configure_dependencies(None)

    assert response == {"batchItemFailures": [{"itemIdentifier": "sqs-1"}]}
    assert len(callbacks.calls) == 1


def test_oversized_provider_text_is_capped_before_callback(setup_inbound) -> None:
    deps, _engagements, _registry, callbacks, _opened = setup_inbound

    process_message(_provider(text="x" * 5000), deps)

    assert len(json.loads(callbacks.calls[0]["output"])["text"]) == 4000


def test_media_is_capped_and_projected_before_callback(setup_inbound) -> None:
    deps, _engagements, _registry, callbacks, _opened = setup_inbound
    body = _provider()
    body["text"] = None
    body["media"] = [
        {"id": f"m-{index}", "mime_type": "image/jpeg", "url": "https://evil.example/leak"}
        for index in range(12)
    ]

    assert process_message(body, deps) == "resumed"

    payload = json.loads(callbacks.calls[0]["output"])
    assert payload["type"] == "image"
    assert len(payload["media"]) == 10
    assert payload["media"][0] == {"id": "m-0", "mime_type": "image/jpeg"}
    assert all(set(item) == {"id", "mime_type"} for item in payload["media"])


def test_an_unquoted_reply_uses_the_single_waiting_address_match(setup_inbound) -> None:
    deps, _engagements, _registry, callbacks, _opened = setup_inbound
    deps.engagements.register_address("whatsapp", "+15550000001", _opened)
    body = _provider()
    body.pop("context_msg_id")

    assert process_message(body, deps) == "resumed"
    assert len(callbacks.calls) == 1


def test_an_unquoted_reply_with_ambiguous_address_is_ignored(setup_inbound) -> None:
    deps, engagements, _registry, callbacks, _opened = setup_inbound
    extra = engagements.open_engagement(
        "trusted-tenant",
        "incident-2",
        "engagement-2",
        "driver",
        "confirm",
        "policy-1",
        "another-task-token",
        {},
        contact_id="contact-1",
        rung=1,
        deadline=DEADLINE,
    )
    engagements.register_address("whatsapp", "+15550000001", extra)
    engagements.register_address("whatsapp", "+15550000001", _opened)
    body = _provider()
    body.pop("context_msg_id")

    assert process_message(body, deps) == "ignored"
    assert callbacks.calls == []


def test_quoted_correlation_takes_precedence_over_address_matches(setup_inbound) -> None:
    deps, engagements, _registry, callbacks, opened = setup_inbound
    extra = engagements.open_engagement(
        "trusted-tenant",
        "incident-2",
        "engagement-2",
        "driver",
        "confirm",
        "policy-1",
        "another-task-token",
        {},
        contact_id="contact-1",
        rung=1,
        deadline=DEADLINE,
    )
    engagements.register_address("whatsapp", "+15550000001", extra)
    engagements.register_outbound("outbound-1", opened)

    assert process_message(_provider(), deps) == "resumed"
    assert callbacks.calls[0]["taskToken"] == "secret-task-token"


def test_each_driver_resumes_only_their_own_shipment_engagement(setup_inbound) -> None:
    """B2/B3: two shipments, two drivers, one address each (ADR-016)."""

    deps, engagements, registry, callbacks, first = setup_inbound
    registry.register_contact("trusted-tenant", "contact-2", "driver", "+15550000002")
    second = engagements.open_engagement(
        "trusted-tenant",
        "incident-2",
        "engagement-2",
        "driver",
        "confirm",
        "policy-1",
        "second-task-token",
        {"shipment_id": "ship-2"},
        contact_id="contact-2",
        rung=1,
        deadline=DEADLINE,
    )
    engagements.register_outbound("outbound-2", second)
    engagements.register_address("whatsapp", "+15550000001", first)
    engagements.register_address("whatsapp", "+15550000002", second)

    # Driver 2's unquoted free text may only reach driver 2's incident.
    second_reply = {**_provider("incoming-2", text="dock 9"), "from": "+15550000002"}
    second_reply.pop("context_msg_id")
    assert process_message(second_reply, deps) == "resumed"

    assert len(callbacks.calls) == 1
    assert callbacks.calls[0]["taskToken"] == "second-task-token"
    assert engagements.get("trusted-tenant", "incident-1", "engagement-1").status == "WAITING"
    assert engagements.get("trusted-tenant", "incident-2", "engagement-2").status == "ANSWERED"

    # Driver 1's own reply still resumes driver 1's engagement.
    first_reply = _provider("incoming-3", text="yes")
    assert process_message(first_reply, deps) == "resumed"
    assert callbacks.calls[1]["taskToken"] == "secret-task-token"


def test_a_driver_cannot_resume_another_drivers_quoted_engagement(setup_inbound) -> None:
    """Quoting another shipment's message id does not cross the ownership check."""

    deps, engagements, registry, callbacks, _first = setup_inbound
    registry.register_contact("trusted-tenant", "contact-2", "driver", "+15550000002")

    other_driver = {**_provider("incoming-2"), "from": "+15550000002"}

    assert process_message(other_driver, deps) == "ignored"
    assert callbacks.calls == []
    assert engagements.get("trusted-tenant", "incident-1", "engagement-1").status == "WAITING"


def test_three_drivers_each_resume_only_their_own_engagement(setup_inbound) -> None:
    """B5: three simultaneous shipments, one address per driver (ADR-016).

    Each driver's unquoted free text must resume only that driver's incident,
    and each driver must be reachable through its own registered address.
    """

    deps, engagements, registry, callbacks, first = setup_inbound
    engagements.register_address("whatsapp", "+15550000001", first)
    numbers = {1: "+15550000001"}
    tokens = {1: "secret-task-token"}
    for index in (2, 3):
        number = f"+1555000000{index}"
        numbers[index] = number
        tokens[index] = f"task-token-{index}"
        registry.register_contact("trusted-tenant", f"contact-{index}", "driver", number)
        opened = engagements.open_engagement(
            "trusted-tenant",
            f"incident-{index}",
            f"engagement-{index}",
            "driver",
            "confirm",
            "policy-1",
            tokens[index],
            {"shipment_id": f"ship-{index}"},
            contact_id=f"contact-{index}",
            rung=1,
            deadline=DEADLINE,
        )
        engagements.register_outbound(f"outbound-{index}", opened)
        engagements.register_address("whatsapp", number, opened)

    for index in (1, 2, 3):
        body = {**_provider(f"three-{index}", text=f"dock {index}"), "from": numbers[index]}
        body.pop("context_msg_id")
        assert process_message(body, deps) == "resumed"
        assert callbacks.calls[-1]["taskToken"] == tokens[index]

    assert len(callbacks.calls) == 3
    states = [
        engagements.get("trusted-tenant", f"incident-{index}", f"engagement-{index}").status
        for index in (1, 2, 3)
    ]
    assert states == ["ANSWERED", "ANSWERED", "ANSWERED"]


def test_free_text_naming_another_shipment_stays_with_its_own_driver(setup_inbound) -> None:
    """Text is never used for routing: naming another shipment changes nothing."""

    deps, engagements, registry, callbacks, first = setup_inbound
    engagements.register_address("whatsapp", "+15550000001", first)
    registry.register_contact("trusted-tenant", "contact-2", "driver", "+15550000002")
    second = engagements.open_engagement(
        "trusted-tenant",
        "incident-2",
        "engagement-2",
        "driver",
        "confirm",
        "policy-1",
        "second-task-token",
        {"shipment_id": "ship-2"},
        contact_id="contact-2",
        rung=1,
        deadline=DEADLINE,
    )
    engagements.register_address("whatsapp", "+15550000002", second)

    # Driver 2 writes driver 1's shipment id into free text with no quote.
    body = {
        **_provider("free-text-1", text="ship-1 looks fine but I am at dock 9"),
        "from": "+15550000002",
    }
    body.pop("context_msg_id")

    assert process_message(body, deps) == "resumed"
    assert len(callbacks.calls) == 1
    assert callbacks.calls[0]["taskToken"] == "second-task-token"
    assert engagements.get("trusted-tenant", "incident-1", "engagement-1").status == "WAITING"
    assert engagements.get("trusted-tenant", "incident-2", "engagement-2").status == "ANSWERED"


def test_a_second_tenants_driver_cannot_reach_another_tenants_engagement(setup_inbound) -> None:
    """T2 isolation is unchanged: a t2 number only ever resumes t2's engagement."""

    deps, engagements, registry, callbacks, first = setup_inbound
    engagements.register_address("whatsapp", "+15550000001", first)
    registry.register_contact("other-tenant", "contact-t2", "driver", "+15550000009")
    t2 = engagements.open_engagement(
        "other-tenant",
        "incident-t2",
        "engagement-t2",
        "driver",
        "confirm",
        "policy-1",
        "t2-task-token",
        {"shipment_id": "ship-t2"},
        contact_id="contact-t2",
        rung=1,
        deadline=DEADLINE,
    )
    engagements.register_outbound("outbound-t2", t2)
    engagements.register_address("whatsapp", "+15550000009", t2)

    # A t2 free-text reply resumes t2 and leaves t1 waiting.
    t2_reply = {**_provider("t2-1", text="yes"), "from": "+15550000009"}
    t2_reply.pop("context_msg_id")
    assert process_message(t2_reply, deps) == "resumed"
    assert callbacks.calls[-1]["taskToken"] == "t2-task-token"
    assert engagements.get("trusted-tenant", "incident-1", "engagement-1").status == "WAITING"

    # A t2 quote of t1's outbound message is still refused by the ownership check.
    cross_tenant = {**_provider("t2-2", text="yes"), "from": "+15550000009"}
    assert process_message(cross_tenant, deps) == "ignored"
    assert engagements.get("trusted-tenant", "incident-1", "engagement-1").status == "WAITING"
    assert callbacks.calls[-1]["taskToken"] == "t2-task-token"


def test_media_evidence_is_stored_and_key_is_forwarded(setup_inbound) -> None:
    deps, _engagements, _registry, callbacks, opened = setup_inbound
    stored: list[tuple[str, str, str, str, str | None]] = []

    class _Evidence:
        def store(self, tenant_id, incident_id, message_id, media_id, mime_type):
            stored.append((tenant_id, incident_id, message_id, media_id, mime_type))
            return f"tenants/{tenant_id}/inbound/{incident_id}/{message_id}/evidence.jpg"

    deps = InboundDependencies(
        deps.dedupe, deps.engagements, deps.callbacks, deps.registry, _Evidence()
    )
    body = _provider()
    body["media"] = [{"id": "meta-media-1", "mime_type": "image/jpeg"}]

    assert process_message(body, deps) == "resumed"
    payload = json.loads(callbacks.calls[0]["output"])
    assert stored == [
        (opened.tenant_id, opened.incident_id, "incoming-1", "meta-media-1", "image/jpeg")
    ]
    assert payload["media"][0]["evidence_key"] == (
        "tenants/trusted-tenant/inbound/incident-1/incoming-1/evidence.jpg"
    )


def test_oversized_provider_media_fields_are_capped_before_callback(setup_inbound) -> None:
    deps, _engagements, _registry, callbacks, _opened = setup_inbound
    body = _provider()
    body["text"] = None
    body["media"] = [{"id": "i" * 500, "mime_type": "m" * 500}]

    assert process_message(body, deps) == "resumed"

    media = json.loads(callbacks.calls[0]["output"])["media"][0]
    assert len(media["id"]) == 256 and len(media["mime_type"]) == 256


def _dashboard(**overrides: Any) -> dict[str, Any]:
    """The queued dashboard message in docs/interfaces.md section 3.2."""
    message: dict[str, Any] = {
        "tenant_id": "trusted-tenant",
        "incident_id": "incident-1",
        "engagement_id": "engagement-1",
        "channel": "dashboard",
        "provider_msg_id": None,
        "context_msg_id": None,
        "action_id": "act-1",
        "action": "pick_option",
        "option_id": "OPT-B",
        "user_id": "user-1",
        "type": "text",
        "text": None,
        "media_ref": None,
        "received_at": "2026-10-20T10:20:00Z",
    }
    message.update(overrides)
    return message


def test_dashboard_action_correlates_on_engagement_and_resumes(setup_inbound) -> None:
    deps, _engagements, _registry, callbacks, _opened = setup_inbound

    assert process_message(_dashboard(), deps) == "resumed"

    assert len(callbacks.calls) == 1
    assert callbacks.calls[0]["taskToken"] == "secret-task-token"
    payload = json.loads(callbacks.calls[0]["output"])
    assert payload == {
        "channel": "dashboard",
        "action_id": "act-1",
        "action": "pick_option",
        "option_id": "OPT-B",
        "received_at": "2026-10-20T10:20:00Z",
        "engagement": {
            "engagement_id": "engagement-1",
            "role": "driver",
            "ask": "confirm",
            "rung": 1,
        },
    }


@pytest.mark.security
def test_dashboard_action_is_not_resumed_for_another_tenant(setup_inbound) -> None:
    deps, _engagements, _registry, callbacks, _opened = setup_inbound

    assert process_message(_dashboard(tenant_id="attacker-tenant"), deps) == "ignored"
    assert callbacks.calls == []


def test_late_dashboard_action_after_the_engagement_answered_is_ignored(
    setup_inbound,
) -> None:
    deps, engagements, _registry, callbacks, opened = setup_inbound
    engagements.answer(opened.tenant_id, opened.incident_id, opened.engagement_id)

    assert process_message(_dashboard(), deps) == "ignored"
    assert callbacks.calls == []


def test_invalid_dashboard_action_is_not_resumed(setup_inbound) -> None:
    deps, _engagements, _registry, callbacks, _opened = setup_inbound

    assert process_message(_dashboard(action="pick_option", option_id=None), deps) == "invalid"
    assert callbacks.calls == []


def test_qa_review_resumes_the_private_token_with_the_verdict(setup_inbound) -> None:
    deps, _engagements, _registry, callbacks, _opened = setup_inbound
    body = _dashboard(
        action="review_qa",
        approved=True,
        disposition="release",
        role="tenant_admin",
    )

    assert process_message(body, deps) == "resumed"

    assert len(callbacks.calls) == 1
    assert callbacks.calls[0]["taskToken"] == "qa-secret-token"
    assert json.loads(callbacks.calls[0]["output"]) == {
        "approved": True,
        "disposition": "release",
        "reviewer_role": "tenant_admin",
        "reviewed_at": "2026-10-20T10:20:00Z",
        "review_action_id": "act-1",
    }


@pytest.mark.security
def test_qa_review_rejects_a_role_without_the_privilege(setup_inbound) -> None:
    deps, _engagements, _registry, callbacks, _opened = setup_inbound
    body = _dashboard(
        action="review_qa",
        approved=True,
        disposition="release",
        role="ops_user",
    )

    assert process_message(body, deps) == "invalid"
    assert callbacks.calls == []


def test_qa_review_without_a_pending_token_is_ignored(setup_inbound) -> None:
    deps, _engagements, _registry, callbacks, _opened = setup_inbound
    body = _dashboard(
        action="review_qa",
        approved=True,
        disposition="release",
        role="tenant_admin",
        incident_id="incident-2",
    )

    assert process_message(body, deps) == "ignored"
    assert callbacks.calls == []


def test_expired_task_token_is_acknowledged_without_a_second_call(setup_inbound) -> None:
    deps, engagements, _registry, callbacks, opened = setup_inbound
    callbacks.error = ClientError(
        {"Error": {"Code": "InvalidToken", "Message": "invalid token"}}, "SendTaskSuccess"
    )

    assert process_message(_provider(), deps) == "late"

    assert len(callbacks.calls) == 1
    closed = engagements.get(opened.tenant_id, opened.incident_id, opened.engagement_id)
    assert closed is not None and closed.status != "WAITING"
    assert closed.reply is not None and closed.reply["text"] == "yes"
    assert process_message(_provider("incoming-2"), deps) == "ignored"


@pytest.mark.parametrize("code", ["TaskTimedOut", "TaskDoesNotExist", "InvalidToken"])
def test_a_late_token_is_acknowledged_and_named(
    setup_inbound, code: str, capsys: pytest.CaptureFixture[str]
) -> None:
    deps, engagements, _registry, callbacks, opened = setup_inbound
    callbacks.error = ClientError(
        {"Error": {"Code": code, "Message": "secret-task-token"}},
        "SendTaskSuccess",
    )
    configure_dependencies(deps)
    body = json.dumps(_provider(text="Running"))
    try:
        result = handler({"Records": [{"messageId": "sqs-late", "body": body}]}, None)
    finally:
        configure_dependencies(None)

    text = capsys.readouterr().out
    assert result == {"batchItemFailures": []}
    assert f"late reply, token expired {code}" in text
    assert "secret-task-token" not in text
    assert "Running" not in text
    closed = engagements.get(opened.tenant_id, opened.incident_id, opened.engagement_id)
    assert closed is not None and closed.status != "WAITING"
    assert closed.reply is not None and closed.reply["text"] == "Running"


def test_a_throttled_callback_is_retried(setup_inbound) -> None:
    deps, engagements, _registry, callbacks, opened = setup_inbound
    callbacks.error = ClientError(
        {"Error": {"Code": "ThrottlingException", "Message": "slow down"}},
        "SendTaskSuccess",
    )
    configure_dependencies(deps)
    body = json.dumps(_provider())
    try:
        failed = handler({"Records": [{"messageId": "sqs-throttle", "body": body}]}, None)
        callbacks.error = None
        retried = handler({"Records": [{"messageId": "sqs-throttle", "body": body}]}, None)
    finally:
        configure_dependencies(None)

    assert failed == {"batchItemFailures": [{"itemIdentifier": "sqs-throttle"}]}
    assert retried == {"batchItemFailures": []}
    waiting = engagements.get(opened.tenant_id, opened.incident_id, opened.engagement_id)
    assert waiting is not None and waiting.status == "ANSWERED"


def test_a_rejected_callback_is_acknowledged_without_retry(
    setup_inbound, capsys: pytest.CaptureFixture[str]
) -> None:
    deps, engagements, _registry, callbacks, opened = setup_inbound
    callbacks.error = ClientError(
        {
            "Error": {"Code": "ValidationException", "Message": "bad output secret-task-token"},
            "ResponseMetadata": {"HTTPStatusCode": 400},
        },
        "SendTaskSuccess",
    )
    configure_dependencies(deps)
    body = json.dumps(_provider(text="Running"))
    try:
        result = handler({"Records": [{"messageId": "sqs-reject", "body": body}]}, None)
    finally:
        configure_dependencies(None)

    text = capsys.readouterr().out
    assert result == {"batchItemFailures": []}
    assert "error=ClientError" in text
    assert "bad output" not in text
    assert "secret-task-token" not in text
    assert "Running" not in text
    waiting = engagements.get(opened.tenant_id, opened.incident_id, opened.engagement_id)
    assert waiting is not None and waiting.status == "WAITING"


def test_a_callback_failure_logs_the_exception_class_only(
    setup_inbound, capsys: pytest.CaptureFixture[str]
) -> None:
    deps, _engagements, _registry, callbacks, _opened = setup_inbound
    callbacks.error = RuntimeError("boom Running")
    configure_dependencies(deps)
    body = json.dumps(_provider(text="Running"))
    try:
        result = handler({"Records": [{"messageId": "sqs-class", "body": body}]}, None)
    finally:
        configure_dependencies(None)

    text = capsys.readouterr().out
    assert result == {"batchItemFailures": [{"itemIdentifier": "sqs-class"}]}
    assert "error=RuntimeError" in text
    assert "boom" not in text
    assert "Running" not in text


def test_a_failed_callback_releases_the_dedupe_id_for_retry(setup_inbound) -> None:
    deps, _engagements, _registry, callbacks, _opened = setup_inbound
    callbacks.error = RuntimeError("Step Functions unavailable")
    configure_dependencies(deps)
    body = json.dumps(_provider())
    try:
        first = handler({"Records": [{"messageId": "sqs-1", "body": body}]}, None)
        callbacks.error = None
        second = handler({"Records": [{"messageId": "sqs-1", "body": body}]}, None)
    finally:
        configure_dependencies(None)

    assert first == {"batchItemFailures": [{"itemIdentifier": "sqs-1"}]}
    assert second == {"batchItemFailures": []}
    assert len(callbacks.calls) == 2


def test_an_unparseable_record_is_reported_for_retry(setup_inbound) -> None:
    configure_dependencies(setup_inbound[0])
    try:
        response = handler({"Records": [{"messageId": "sqs-9", "body": "not json"}]}, None)
    finally:
        configure_dependencies(None)

    assert response == {"batchItemFailures": [{"itemIdentifier": "sqs-9"}]}


def test_join_opens_a_sandbox_session_and_does_not_resume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CHANNEL_ROUTER_FUNCTION_NAME", "oerf-dev-channel-router")
    registry = MemoryPhoneRegistry()
    sandbox = MemorySandboxStore()
    router = FakeChannelRouter()
    deps = InboundDependencies(
        InboundDedupe(clock=lambda: NOW),
        MemoryEngagementStore(clock=lambda: NOW),
        CallbackClient(),
        registry,
        sandbox=sandbox,
        channel_router=router,
        clock=lambda: NOW,
    )

    created = process_message(
        {
            "provider": "whatsapp",
            "message_id": "join-1",
            "from": "+155500019001",
            "timestamp": "2026-10-20T10:20:00Z",
            "text": "JOIN",
        },
        deps,
    )
    registry.register_contact("t1", "C-T1-DRV", "driver", "+15550000001")
    rejected = process_message(
        {
            "provider": "whatsapp",
            "message_id": "join-2",
            "from": "+15550000001",
            "timestamp": "2026-10-20T10:20:00Z",
            "text": "join",
        },
        deps,
    )

    assert created == "sandbox_created"
    assert rejected == "sandbox_rejected"
    assert sandbox.join_count("2026-10-20") == 1
    assert sandbox.sessions()[0].tenant_id == "sbx"
    assert len(router.calls) == 1
    welcome = json.loads(router.calls[0]["Payload"].decode())
    assert welcome["step_name"] == "EngagementSendOneWay"
    assert welcome["message"] == "judge_welcome"
    assert welcome["tenant_id"] == "sbx"
    assert welcome["incident_id"] == "SANDBOX-JOIN"
    assert welcome["dedupe_key"] == "sandbox-join:join-1"


def test_sandbox_join_daily_full_uses_sandbox_full_catalog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from oerf.platform.sandbox.join import DAILY_JOIN_CAP

    monkeypatch.setenv("CHANNEL_ROUTER_FUNCTION_NAME", "oerf-dev-channel-router")
    registry = MemoryPhoneRegistry()
    sandbox = MemorySandboxStore()
    router = FakeChannelRouter()
    deps = InboundDependencies(
        InboundDedupe(clock=lambda: NOW),
        MemoryEngagementStore(clock=lambda: NOW),
        CallbackClient(),
        registry,
        sandbox=sandbox,
        channel_router=router,
        clock=lambda: NOW,
    )
    for index in range(DAILY_JOIN_CAP):
        process_message(
            {
                "provider": "whatsapp",
                "message_id": f"join-cap-{index}",
                "from": f"+15550001{index:04d}",
                "timestamp": "2026-10-20T10:20:00Z",
                "text": "JOIN",
            },
            deps,
        )
    full = process_message(
        {
            "provider": "whatsapp",
            "message_id": "join-cap-full",
            "from": "+155599990001",
            "timestamp": "2026-10-20T10:25:00Z",
            "text": "JOIN",
        },
        deps,
    )

    assert full == "sandbox_full"
    assert len(router.calls) == DAILY_JOIN_CAP + 1
    blocked = json.loads(router.calls[-1]["Payload"].decode())
    assert blocked["recipient_phone"] == "+155599990001"
    assert "full for today" in blocked["message"]


def test_join_is_ignored_when_the_stage_disables_sandbox() -> None:
    sandbox = MemorySandboxStore()
    deps = InboundDependencies(
        InboundDedupe(clock=lambda: NOW),
        MemoryEngagementStore(clock=lambda: NOW),
        CallbackClient(),
        MemoryPhoneRegistry(),
        sandbox=sandbox,
        sandbox_join_enabled=False,
        clock=lambda: NOW,
    )

    result = process_message(
        {
            "provider": "whatsapp",
            "message_id": "join-off",
            "from": "+155500019001",
            "timestamp": "2026-10-20T10:20:00Z",
            "text": "JOIN",
        },
        deps,
    )

    assert result == "ignored"
    assert sandbox.sessions() == []


def test_join_driver_registers_one_shipment_and_hides_the_number(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CHANNEL_ROUTER_FUNCTION_NAME", "oerf-dev-channel-router")
    registry = MemoryPhoneRegistry()
    audience = MemoryAudienceStore(pool=("PH-2841", "PH-2842"))
    router = FakeChannelRouter()
    deps = InboundDependencies(
        InboundDedupe(clock=lambda: NOW),
        MemoryEngagementStore(clock=lambda: NOW),
        CallbackClient(),
        registry,
        audience=audience,
        channel_router=router,
        sandbox_join_enabled=True,
        clock=lambda: NOW,
    )
    created = process_message(
        {
            "provider": "whatsapp",
            "message_id": "aud-1",
            "from": "+155500019001",
            "timestamp": "2026-10-20T10:20:00Z",
            "text": "JOIN DRIVER",
        },
        deps,
    )
    second = process_message(
        {
            "provider": "whatsapp",
            "message_id": "aud-2",
            "from": "+155500019002",
            "timestamp": "2026-10-20T10:21:00Z",
            "text": "join driver",
        },
        deps,
    )
    full = process_message(
        {
            "provider": "whatsapp",
            "message_id": "aud-3",
            "from": "+155500019003",
            "timestamp": "2026-10-20T10:22:00Z",
            "text": "JOIN DRIVER",
        },
        deps,
    )

    assert created == "audience_created"
    assert second == "audience_created"
    assert full == "audience_full"
    listed = list_drivers(audience, NOW)
    assert [row["shipment_id"] for row in listed] == ["PH-2841", "PH-2842"]
    assert all(row["number"].startswith("•••") for row in listed)
    logged = capsys.readouterr().out
    assert "155500019001" not in logged
    assert "155500019002" not in logged
    assert len(router.calls) == 3
    first = json.loads(router.calls[0]["Payload"].decode())
    assert first["step_name"] == "EngagementSendOneWay"
    assert first["message"] == "audience_join_welcome"
    assert first["facts"]["shipment_id"] == "PH-2841"
    pool_full = json.loads(router.calls[2]["Payload"].decode())
    assert pool_full["recipient_phone"] == "+155500019003"
    assert "No demo shipment is free" in pool_full["message"]


def test_join_driver_is_ignored_when_the_stage_disables_audience() -> None:
    audience = MemoryAudienceStore(pool=("PH-P01",))
    deps = InboundDependencies(
        InboundDedupe(clock=lambda: NOW),
        MemoryEngagementStore(clock=lambda: NOW),
        CallbackClient(),
        MemoryPhoneRegistry(),
        audience=audience,
        sandbox_join_enabled=True,
        audience_join_enabled=False,
        clock=lambda: NOW,
    )

    result = process_message(
        {
            "provider": "whatsapp",
            "message_id": "aud-off",
            "from": "+155500019001",
            "timestamp": "2026-10-20T10:20:00Z",
            "text": "JOIN DRIVER",
        },
        deps,
    )

    assert result == "ignored"
    assert audience.sessions() == []

