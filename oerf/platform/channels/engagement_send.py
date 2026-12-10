"""One cadence send through ``send_rung``. The router handler is the only caller.

This module does not call a provider SDK. ``send_rung`` writes the task token
on ``ENG#`` before ``route_outbound``.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

from oerf.platform.channels.address import resolve_party_address
from oerf.platform.channels.engagement_workflow import AlreadyAnswered, PendingSend, send_rung
from oerf.platform.channels.router import OutboundRequest

_ROLE = "role"


def send_engagement(event: dict[str, Any], *, ports: Any | None = None) -> dict[str, Any]:
    """Store the token, then send the rung. The return is not the task success.

    A recall with no task token does not send. It returns
    ``already_answered`` when the row holds a reply, or ``pending`` when the
    caller should open the wait.
    """

    workflow = event.get("workflow")
    token = event.get("task_token")
    if not isinstance(workflow, dict):
        raise ValueError("engagement send needs a workflow")
    built = ports if ports is not None else _ports(_domain(workflow))
    if ports is None:
        from oerf.platform.tenancy.published import catalog_for, pinned_comms_version

        tenant = workflow.get("tenant_id")
        built.messages = catalog_for(
            tenant if isinstance(tenant, str) else None,
            built.messages,
            version=pinned_comms_version(workflow),
            domain=_domain(workflow),
        )
    token_text = token.strip() if isinstance(token, str) else ""
    if not token_text:
        result = send_rung(
            _ids_request(workflow),
            ask=_text(workflow, "ask"),
            policy_id=_text(workflow, "policy_id"),
            task_token="",
            rung=1,
            deadline=datetime(2026, 1, 1, tzinfo=UTC),
            engagements=built.engagements,
            registry=built.registry,
            providers=built.providers,
            messages=built.messages,
            response_intent=_response_intent(workflow),
        )
        if not isinstance(result, (AlreadyAnswered, PendingSend)):
            raise RuntimeError("a recall without a task token must not send")
        return _public(result)
    request, rung, deadline = _request(workflow, built, now=datetime.now(UTC))
    result = send_rung(
        request,
        ask=_text(workflow, "ask"),
        policy_id=_text(workflow, "policy_id"),
        task_token=token_text,
        rung=rung,
        deadline=deadline,
        engagements=built.engagements,
        registry=built.registry,
        providers=built.providers,
        messages=built.messages,
        response_intent=_response_intent(workflow),
    )
    return _public(result)


def _public(result: Any) -> dict[str, Any]:
    """The Lambda body. A recall result includes ``reply`` so the state machine can select it."""

    if isinstance(result, AlreadyAnswered):
        return {"status": "already_answered", "reply": result.reply}
    if isinstance(result, PendingSend):
        return {"status": "pending", "reply": None}
    return {
        "delivered": result.delivered,
        "simulated": result.simulated,
        "provider_msg_id": result.provider_msg_id,
        "channel": result.channel,
        "engagement_id": result.engagement_id,
    }


def _response_intent(workflow: dict[str, Any]) -> str | None:
    response = workflow.get("response")
    intent = response.get("intent") if isinstance(response, dict) else None
    return intent.strip() if isinstance(intent, str) and intent.strip() else None


def _ids_request(workflow: dict[str, Any]) -> OutboundRequest:
    """Ids only. A recall returns before this request is delivered."""

    return OutboundRequest(
        tenant_id=_text(workflow, "tenant_id"),
        incident_id=_text(workflow, "incident_id"),
        engagement_id=_text(workflow, "engagement_id"),
        role=_text(workflow, "role"),
        template_id="unused",
        contact_id="unused",
        recipient="+10000000000",
        channels=("whatsapp",),
    )


def _request(
    workflow: dict[str, Any],
    ports: Any,
    *,
    now: datetime | None = None,
) -> tuple[OutboundRequest, int, datetime]:
    cadence = workflow.get("cadence")
    if not isinstance(cadence, dict):
        raise ValueError("engagement send needs cadence")
    role = _text(workflow, _ROLE)
    facts = workflow.get("facts") if isinstance(workflow.get("facts"), dict) else {}
    shipment = facts.get("shipment") if isinstance(facts.get("shipment"), dict) else {}
    # A selected party (such as the reroute facility) may be supplied directly
    # by the parent workflow; shipment roles continue to resolve from shipment.
    contact_id = workflow.get("contact_id") or shipment.get(role)
    if not isinstance(contact_id, str) or not contact_id.strip():
        raise ValueError("the shipment has no contact for this role")
    recipient = resolve_party_address(
        _text(workflow, "tenant_id"),
        role,
        contact_id.strip(),
        registry=ports.registry,
        parameters=ports.parameters,
        live=not ports.mock_whatsapp,
    )
    message = cadence.get("message")
    channel = cadence.get("channel")
    rung = cadence.get("next_rung")
    deadline = cadence.get("deadline")
    if not isinstance(message, str) or not isinstance(channel, str):
        raise ValueError("engagement send needs cadence.message and cadence.channel")
    if not isinstance(rung, int) or not isinstance(deadline, str):
        raise ValueError("engagement send needs cadence.next_rung and cadence.deadline")
    rendered = _render_facts(facts)
    if message == "supervisor_escalation":
        # Drive time and other callers use minutes for a different fact.
        # This rung's minutes is only the silence, so a copied value is dropped
        # when the engagement has no start time.
        silence = _silence_minutes(workflow, now if now is not None else datetime.now(UTC))
        if silence is None:
            rendered.pop("minutes", None)
        else:
            rendered["minutes"] = silence
    return (
        OutboundRequest(
            tenant_id=_text(workflow, "tenant_id"),
            incident_id=_text(workflow, "incident_id"),
            engagement_id=_text(workflow, "engagement_id"),
            role=role,
            template_id=message,
            facts=rendered,
            contact_id=contact_id.strip(),
            recipient=recipient,
            channels=(channel,),
            inline_text=bool(cadence.get("inline_text", False)),
        ),
        rung,
        datetime.fromisoformat(deadline.replace("Z", "+00:00")),
    )


def _silence_minutes(workflow: dict[str, Any], now: datetime) -> int | None:
    """Whole minutes since the engagement's first message, rounded down.

    ``engagement_started_at`` is the first cadence plan, which is when the
    first message is due. The supervisor template's second parameter is this
    silence at send time, so the wait before the rung is included. A clock
    behind that start is zero. No start time leaves the fact unset.
    """

    origin = _timestamp(workflow.get("engagement_started_at"))
    if origin is None:
        history = workflow.get("history")
        first = history[0] if isinstance(history, list) and history else None
        sent_at = first.get("sent_at") if isinstance(first, dict) else None
        origin = _timestamp(sent_at)
    if origin is None:
        return None
    elapsed = (now - origin).total_seconds()
    if elapsed < 0:
        return 0
    return int(elapsed // 60)


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def _render_facts(facts: dict[str, Any]) -> dict[str, Any]:
    """Lift the template fields without dropping the gathered context.

    A scalar on the shipment or the trigger is copied up so a template can name
    it directly. This is not cold-chain specific: any scalar field works.
    """

    rendered = dict(facts)
    for source_name in ("shipment", "trigger"):
        source = facts.get(source_name)
        if not isinstance(source, dict):
            continue
        for key, value in source.items():
            if key not in rendered and not isinstance(value, (dict, list)):
                rendered[key] = value
    return rendered


def _text(workflow: dict[str, Any], name: str) -> str:
    value = workflow.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"engagement send needs {name}")
    return value.strip()


def _domain(workflow: dict[str, Any]) -> str | None:
    """The workflow's domain, for the pack whose messages/cadence to use."""

    value = workflow.get("domain")
    return value.strip() if isinstance(value, str) and value.strip() else None


def _ports(domain: str | None = None) -> Any:
    import boto3

    from oerf.platform.channels import router as router_module
    from oerf.platform.channels.engagement import DynamoEngagementStore
    from oerf.platform.channels.providers.aws import (
        EmailProvider,
        SmsProvider,
        VoiceProvider,
        WhatsAppProvider,
    )
    from oerf.platform.channels.registry import DynamoPhoneRegistry
    from oerf.platform.tenancy.published import load_message_catalog

    incident = os.environ["INCIDENT_TABLE_NAME"]
    tenant = os.environ["TENANT_TABLE_NAME"]
    routing = os.environ["ROUTING_TABLE_NAME"]
    client = boto3.client("dynamodb")
    ssm = boto3.client("ssm")

    class _Parameters:
        def get(self, name: str) -> str:
            try:
                found = ssm.get_parameter(Name=name, WithDecryption=True)
            except ssm.exceptions.ParameterNotFound:
                # A missing per-contact number is not an error: the caller falls
                # back to the shared role number. An empty string means "absent".
                return ""
            parameter = found.get("Parameter") if isinstance(found, dict) else None
            value = parameter.get("Value") if isinstance(parameter, dict) else None
            return value if isinstance(value, str) else ""

    class _Ports:
        engagements = DynamoEngagementStore(client, incident, routing)
        registry = DynamoPhoneRegistry(client, routing, tenant)
        providers = {
            "whatsapp": WhatsAppProvider(),
            "sms": SmsProvider(),
            "email": EmailProvider(),
            "voice": VoiceProvider(),
        }
        messages = load_message_catalog(domain=domain)
        parameters = _Parameters()
        mock_whatsapp = router_module.USE_MOCK_WHATSAPP

    return _Ports()
