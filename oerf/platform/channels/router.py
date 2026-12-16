"""Single Channel Router Lambda (ADR-008).

Routes outbound notifications with cascade fallback:
WhatsApp (or RCS) -> SMS -> Voice -> Email.
Supports simulated delivery during development when phone numbers/WABA
are in sandbox/approval, with seamless flip to real AWS End User Messaging.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from typing import Any

import boto3
from botocore.exceptions import ClientError
from pydantic import BaseModel, ConfigDict, Field

from oerf.platform.channels.engagement import EngagementStore
from oerf.platform.channels.phone_id import _whatsapp_phone_number_id as _resolve_phone_number_id
from oerf.platform.channels.providers.base import MessageProvider, ProviderResult
from oerf.platform.channels.registry import PhoneRegistry
from oerf.platform.channels.templates import (
    MissingFacts,
    MissingTemplate,
    parameter_values,
    render_message,
)
from oerf.platform.observability.logging import get_logger, log
from oerf.platform.sandbox.join import SANDBOX_TENANT, SandboxGate

logger = get_logger(__name__)
logger.setLevel(logging.INFO)

# Environment variables
ROUTING_TABLE_NAME = os.environ.get("ROUTING_TABLE_NAME", "")
SES_SOURCE_EMAIL = os.environ.get("SES_SOURCE_EMAIL", "")
WHATSAPP_PHONE_NUMBER_ID = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "")
WA_PHONE_NUMBER_ID_PARAM = os.environ.get("WA_PHONE_NUMBER_ID_PARAM", "").strip()
USE_MOCK_WHATSAPP = os.environ.get("USE_MOCK_WHATSAPP", "false").lower() == "true"
USE_MOCK_SMS = os.environ.get("USE_MOCK_SMS", "false").lower() == "true"
USE_MOCK_EMAIL = os.environ.get("USE_MOCK_EMAIL", "false").lower() == "true"

# URL-button templates. The index is the button's position in the approved
# template: a quick reply occupies index 0, so the URL button is not 0.
# ``ops_escalation_options`` is Call me, then Open dashboard (index 1).
# ``qa_report_ready`` is Release, Quarantine, Reject, then View report (index 3).
_URL_BUTTON_INDEX = {
    "ops_escalation_options": "1",
    "qa_report_ready": "3",
}
_URL_SAFE = re.compile(r"^[A-Za-z0-9_-]+$")


class InvalidButtonData(ValueError):
    """The URL-button suffix is missing or not one safe path segment."""


# Lazy-loaded AWS clients
_dynamodb = None
_ses = None


def get_dynamodb():
    global _dynamodb
    if _dynamodb is None:
        _dynamodb = boto3.resource("dynamodb")
    return _dynamodb


def get_ses():
    global _ses
    if _ses is None:
        _ses = boto3.client("sesv2")
    return _ses


def _whatsapp_phone_number_id() -> str:
    """Return the live WhatsApp phone-number id, resolved once per process."""

    return _resolve_phone_number_id(
        WA_PHONE_NUMBER_ID_PARAM,
        WHATSAPP_PHONE_NUMBER_ID,
        logger,
        channel="WHATSAPP",
    )


def _required_text(value: Any) -> str | None:
    """Return a stripped string, or None when the value is missing or blank."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _remember_roll_call_correlations(
    event: dict[str, Any], results: list[dict[str, Any]]
) -> None:
    """Record a correlation row per sent recipient so a quoted reply can match.

    Only ids are stored: never a phone number, message body, or task token. A
    missing routing table or a store error never fails the send.
    """

    if not ROUTING_TABLE_NAME:
        return
    tenant_id = _required_text(event.get("tenant_id"))
    incident_id = _required_text(event.get("incident_id"))
    broadcast_id = _required_text(event.get("broadcast_id"))
    if not tenant_id or not incident_id or not broadcast_id:
        return
    facts = event.get("facts") if isinstance(event.get("facts"), dict) else {}
    building_name = facts.get("building_name")
    building_name = building_name.strip() if isinstance(building_name, str) else ""
    emergency_number = facts.get("emergency_number")
    emergency_number = emergency_number.strip() if isinstance(emergency_number, str) else ""
    domain = event.get("domain")
    domain = domain.strip() if isinstance(domain, str) else ""
    labels = _recipient_labels(event.get("recipients"))
    reply = _recipient_reply(event.get("recipients"))
    try:
        from oerf.platform.channels.roll_call_correlation import DynamoRollCallCorrelation

        store = DynamoRollCallCorrelation(boto3.client("dynamodb"), ROUTING_TABLE_NAME)
        for result in results:
            provider_msg_id = result.get("provider_msg_id")
            recipient_id = result.get("recipient_id")
            if not isinstance(provider_msg_id, str) or not provider_msg_id.strip():
                continue
            if not isinstance(recipient_id, str) or not recipient_id.strip():
                continue
            store.remember(
                tenant_id=tenant_id,
                incident_id=incident_id,
                broadcast_id=broadcast_id,
                recipient_id=recipient_id,
                provider_msg_id=provider_msg_id,
                building_name=building_name,
                emergency_number=emergency_number,
                domain=domain,
                resident_label=labels.get(recipient_id, ""),
                reply=reply,
            )
    except Exception:  # noqa: BLE001 - correlation is best-effort, never fails the send
        log(logger, logging.WARNING, "roll-call correlation write failed", outcome="error")


def _recipient_labels(recipients: Any) -> dict[str, str]:
    """Map each broadcast recipient id to its human label, when one is set."""

    labels: dict[str, str] = {}
    if not isinstance(recipients, list):
        return labels
    for item in recipients:
        if not isinstance(item, dict):
            continue
        recipient_id = item.get("recipient_id")
        label = item.get("label")
        if isinstance(recipient_id, str) and recipient_id.strip():
            if isinstance(label, str) and label.strip():
                labels[recipient_id.strip()] = label.strip()
    return labels


def _recipient_reply(recipients: Any) -> dict[str, str]:
    """The pack-declared reply block, taken from the broadcast recipients (S2).

    The pack's roll-call step puts the answer role, the notify role, and the
    logical message names on each recipient. The router stores that block on the
    correlation row so inbound does not hard-code a domain's roles or message
    names. Keys are read from the first recipient that carries a ``reply``
    mapping; every recipient of one broadcast shares it.
    """

    if not isinstance(recipients, list):
        return {}
    for item in recipients:
        if not isinstance(item, dict):
            continue
        reply = item.get("reply")
        if isinstance(reply, dict) and reply:
            return {str(key): str(value) for key, value in reply.items() if str(key)}
    return {}


def record_outbound_message(
    tenant_id: str,
    incident_id: str,
    message_id: str,
    channel: str,
    recipient: str,
    status: str,
) -> None:
    """Write a legacy MSG# audit row. Resume tokens live on ENG# / OUTMSG#."""
    if not ROUTING_TABLE_NAME:
        logger.warning("ROUTING_TABLE_NAME not set, skipping routing record")
        return

    table = get_dynamodb().Table(ROUTING_TABLE_NAME)
    now = int(time.time())
    expires_at = now + (7 * 86400)  # 7-day retention

    table.put_item(
        Item={
            "pk": f"TENANT#{tenant_id}#INCIDENT#{incident_id}",
            "sk": f"MSG#{message_id}",
            "tenant_id": tenant_id,
            "incident_id": incident_id,
            "message_id": message_id,
            "channel": channel,
            "recipient": recipient,
            "status": status,
            "created_at": now,
            "expires_at": expires_at,
        }
    )


def _stage_url_templates() -> bool:
    """True only when the compute stack set the dev URL-template flag.

    Absent or any value other than ``true`` keeps today's template names.
    The variable is set only for ``stage=dev`` with ``whatsapp:stageUrlTemplates``.
    """

    return os.environ.get("WHATSAPP_STAGE_URL_TEMPLATES", "").strip().lower() == "true"


def _logical_template(template_id: str) -> str:
    name = template_id.strip()
    if name.startswith("oerf_dev_"):
        return name[len("oerf_dev_") :]
    if name.startswith("oerf_"):
        return name[len("oerf_") :]
    return name


def deployed_template_name(template_id: str) -> str:
    """The WABA template name for this logical name and the stage flag.

    The two URL-button templates use ``oerf_dev_<logical>`` only when
    ``WHATSAPP_STAGE_URL_TEMPLATES`` is true. Every other name stays
    ``oerf_<logical>``. A caller that already passed ``oerf_<logical>``
    keeps that spelling.
    """

    logical = _logical_template(template_id)
    if logical in _URL_BUTTON_INDEX and _stage_url_templates():
        return f"oerf_dev_{logical}"
    if logical in _URL_BUTTON_INDEX or not template_id.startswith("oerf_"):
        return f"oerf_{logical}"
    return template_id


def _url_button_text(
    logical: str,
    incident_id: str | None,
    report_id: str | None,
) -> str | None:
    """The URL suffix, or None when this template has no URL button.

    ``ops_escalation_options`` uses the incident id. ``qa_report_ready`` uses
    the report id. The value is one path segment: letters, digits, ``-``,
    and ``_``. ``#`` and anything else is rejected so the suffix cannot carry
    a tenant, a phone number, or free text.
    """

    if logical not in _URL_BUTTON_INDEX:
        return None
    raw = incident_id if logical == "ops_escalation_options" else report_id
    if isinstance(raw, str) and _URL_SAFE.fullmatch(raw):
        return raw
    raise InvalidButtonData("url button parameter is missing or not url-safe")


def send_whatsapp(
    recipient: str,
    message: str,
    template_id: str | None = None,
    parameters: tuple[str, ...] = (),
    *,
    incident_id: str | None = None,
    report_id: str | None = None,
) -> dict[str, Any]:
    """Send WhatsApp via AWS End User Messaging Social, simulating if configured.

    A mocked send returns a synthetic id and does not call the API. A live
    send with a template id uses the stage's deployed name and the parameters
    in template order. The two URL-button templates also send the button
    suffix. Session text remains for callers that have no template.
    """
    msg_id = f"wa-{uuid.uuid4().hex[:12]}"
    if USE_MOCK_WHATSAPP:
        log(logger, logging.INFO, "send_simulated", channel="WHATSAPP", outcome="simulated")
        return {
            "success": False,
            "message_id": msg_id,
            "channel": "WHATSAPP",
            "status": "SIMULATED",
        }

    phone_number_id = _whatsapp_phone_number_id()
    if not phone_number_id:
        log(
            logger,
            logging.WARNING,
            "wa_phone_id_missing",
            channel="WHATSAPP",
            outcome="error",
            count=1,
        )
        return {
            "success": False,
            "error": "wa_phone_id_missing",
            "channel": "WHATSAPP",
        }

    # Live integration via AWS End User Messaging (Social Messaging)
    try:
        eum = boto3.client("socialmessaging")
        payload = _whatsapp_payload(
            recipient,
            message,
            template_id,
            parameters,
            incident_id=incident_id,
            report_id=report_id,
        )
        resp = eum.send_whatsapp_message(
            originationPhoneNumberId=phone_number_id,
            metaApiVersion="v20.0",
            message=json.dumps(payload).encode("utf-8"),
        )
        # SendWhatsAppMessage returns messageId. That is not the Meta wamid
        # a quoted reply puts on context.id. messages[].id, when present, is
        # that wamid. Store every id the response actually carries.
        message_ids = _send_message_ids(resp) or [msg_id]
        return {
            "success": True,
            "message_id": message_ids[0],
            "message_ids": message_ids,
            "channel": "WHATSAPP",
            "status": "SENT",
        }
    except ValueError:
        raise
    except Exception as exc:
        log(logger, logging.ERROR, "send_failed", channel="WHATSAPP", outcome="error")
        return {"success": False, "error": str(exc), "channel": "WHATSAPP"}


def _send_message_ids(response: Any) -> list[str]:
    """Ids from a SendWhatsAppMessage response, without the recipient or body."""

    if not isinstance(response, dict):
        return []
    found: list[str] = []

    def add(value: object) -> None:
        if not isinstance(value, str):
            return
        item = value.strip()
        if item and item not in found:
            found.append(item)

    add(response.get("messageId"))
    messages = response.get("messages")
    if isinstance(messages, list):
        for message in messages:
            if isinstance(message, dict):
                add(message.get("id"))
    for key, value in response.items():
        if key == "ResponseMetadata":
            continue
        if isinstance(value, str) and value.strip().startswith("wamid."):
            add(value)
    return found


def _provider_ids(sent: ProviderResult) -> list[str]:
    """The primary id plus any other id a reply or status event may quote."""

    found: list[str] = []
    for item in (*sent.provider_msg_ids, sent.provider_msg_id):
        if item and item not in found:
            found.append(item)
    return found


def _whatsapp_payload(
    recipient: str,
    message: str,
    template_id: str | None,
    parameters: tuple[str, ...],
    *,
    incident_id: str | None = None,
    report_id: str | None = None,
) -> dict[str, Any]:
    """A Utility template when the rung names one, otherwise session text."""

    if not template_id:
        return {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": recipient,
            "type": "text",
            "text": {"preview_url": False, "body": message},
        }
    name = deployed_template_name(template_id)
    stage = "dev" if _stage_url_templates() else "default"
    log(
        logger,
        logging.INFO,
        "whatsapp_template",
        channel="WHATSAPP",
        outcome="send",
        template=name,
        stage=stage,
    )
    logical = _logical_template(template_id)
    template: dict[str, Any] = {"name": name, "language": {"code": "en"}}
    components: list[dict[str, Any]] = []
    if parameters:
        components.append(
            {
                "type": "body",
                "parameters": [{"type": "text", "text": str(value)} for value in parameters],
            }
        )
    button = _url_button_text(logical, incident_id, report_id)
    if button is not None:
        components.append(
            {
                "type": "button",
                "sub_type": "url",
                "index": _URL_BUTTON_INDEX[logical],
                "parameters": [{"type": "text", "text": button}],
            }
        )
    if components:
        template["components"] = components
    return {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": recipient,
        "type": "template",
        "template": template,
    }


def send_sms(recipient: str, message: str) -> dict[str, Any]:
    """Send SMS via Amazon SNS, or simulate when USE_MOCK_SMS is true.

    SMS stays on SNS (OERF-116). Pinpoint origination is not configured here.
    """
    msg_id = f"sms-{uuid.uuid4().hex[:12]}"
    if USE_MOCK_SMS:
        log(logger, logging.INFO, "send_simulated", channel="SMS", outcome="simulated")
        return {"success": False, "message_id": msg_id, "channel": "SMS", "status": "SIMULATED"}

    try:
        sns = boto3.client("sns")
        resp = sns.publish(PhoneNumber=recipient, Message=message)
        actual_msg_id = resp.get("MessageId") or msg_id
        return {"success": True, "message_id": actual_msg_id, "channel": "SMS", "status": "SENT"}
    except Exception as exc:
        log(logger, logging.ERROR, "send_failed", channel="SMS", outcome="error")
        return {"success": False, "error": str(exc), "channel": "SMS"}


def send_email(recipient: str, subject: str, body: str) -> dict[str, Any]:
    """Send email via Amazon SESv2, simulating only when explicitly configured."""
    msg_id = f"email-{uuid.uuid4().hex[:12]}"
    if USE_MOCK_EMAIL:
        log(logger, logging.INFO, "send_simulated", channel="EMAIL", outcome="simulated")
        return {
            "success": False,
            "message_id": msg_id,
            "channel": "EMAIL",
            "status": "SIMULATED",
        }

    if not SES_SOURCE_EMAIL:
        # Never report a delivery the router cannot actually perform.
        logger.warning("SES_SOURCE_EMAIL not configured, email cannot be delivered")
        return {
            "success": False,
            "error": "SES_SOURCE_EMAIL not configured",
            "channel": "EMAIL",
        }

    try:
        ses = get_ses()
        ses.send_email(
            FromEmailAddress=SES_SOURCE_EMAIL,
            Destination={"ToAddresses": [recipient]},
            Content={
                "Simple": {
                    "Subject": {"Data": subject},
                    "Body": {"Text": {"Data": body}},
                }
            },
        )
        return {"success": True, "message_id": msg_id, "channel": "EMAIL", "status": "SENT"}
    except ClientError as exc:
        log(logger, logging.ERROR, "send_failed", channel="EMAIL", outcome="error")
        return {"success": False, "error": str(exc), "channel": "EMAIL"}


def _eligible(
    tenant_id: str,
    requested: Any,
    account: Any,
    *,
    version: int | None = None,
) -> list[str]:
    """Drop a channel the country row does not list. No row keeps the request."""

    from oerf.platform.tenancy.published import (
        ChannelAccount,
        eligible_priority,
        published_store_from_env,
        resolve_channels,
    )

    channels = list(requested) if isinstance(requested, list) else ["WHATSAPP", "SMS", "EMAIL"]
    parsed: ChannelAccount | None = None
    if isinstance(account, dict):
        parsed = ChannelAccount.model_validate(account)
    else:
        try:
            store = published_store_from_env()
        except Exception:
            store = None
        if store is not None:
            try:
                parsed = resolve_channels(tenant_id, store, version=version)
            except Exception:
                parsed = None
    if parsed is None:
        return channels
    return eligible_priority(channels, parsed)


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Lambda entry point for channel router.

    An engagement rung stores its task token on ``ENG#`` and sends through
    ``send_rung``. The legacy payload below does not.

    Expected event payload:
    {
        "tenant_id": "T1",
        "incident_id": "INC-001",
        "recipient_role": "driver",
        "recipient_phone": "+910000000101",
        "recipient_email": "driver@example.com",
        "message": "Cold-chain alert: temperature exceeded limit.",
        "subject": "OERF Alert: Excursion Detected",
        "channel_priority": ["WHATSAPP", "SMS", "EMAIL"]
    }
    """
    if event.get("step_name") == "EngagementSendViaRouter":
        from oerf.platform.channels.engagement_send import send_engagement

        return send_engagement(event)
    if event.get("step_name") == "EngagementSendOneWay":
        from oerf.platform.channels.one_way import send_one_way

        return send_one_way(event)
    if event.get("step_name") == "EngagementBroadcast":
        from oerf.platform.channels.broadcast import broadcast

        recipients = event.get("recipients")
        if not isinstance(recipients, list) or not recipients:
            return {"status": "failed", "error": "recipients_required", "results": []}
        try:
            results = broadcast(event, recipients)
        except (TypeError, ValueError):
            return {"status": "failed", "error": "invalid_broadcast", "results": []}
        _remember_roll_call_correlations(event, results)
        statuses = [result.get("status") for result in results]
        complete = all(status in {"sent", "simulated", "skipped"} for status in statuses)
        return {
            "status": "sent" if complete else "partial",
            "results": results,
            "recipient_count": len(results),
            "sent_count": sum(status == "sent" for status in statuses),
            "simulated_count": sum(status == "simulated" for status in statuses),
            "skipped_count": sum(status == "skipped" for status in statuses),
            "failed_count": sum(
                status not in {"sent", "simulated", "skipped"} for status in statuses
            ),
        }
    tenant_id = _required_text(event.get("tenant_id"))
    incident_id = event.get("incident_id", "unknown")
    if tenant_id is None:
        logger.error("Rejected route: tenant_required")
        return {"success": False, "error": "tenant_required", "attempts": []}
    recipient_phone = event.get("recipient_phone")
    recipient_email = event.get("recipient_email")
    message = event.get("message", "")
    subject = event.get("subject", "OERF Alert")
    from oerf.platform.tenancy.published import pinned_channels_version

    channel_priority = event.get("channel_priority", ["WHATSAPP", "SMS", "EMAIL"])
    channel_priority = _eligible(
        tenant_id,
        channel_priority,
        event.get("channel_account"),
        version=pinned_channels_version(event),
    )

    result = {"success": False, "attempts": []}

    for channel in channel_priority:
        ch_upper = channel.upper()
        res = {"channel": ch_upper, "success": False}

        if ch_upper == "WHATSAPP" and recipient_phone:
            res = send_whatsapp(recipient_phone, message)
        elif ch_upper == "SMS" and recipient_phone:
            res = send_sms(recipient_phone, message)
        elif ch_upper == "EMAIL" and recipient_email:
            res = send_email(recipient_email, subject, message)

        result["attempts"].append(res)

        if res.get("status") == "SIMULATED":
            result["success"] = False
            result["simulated"] = True
            result["channel"] = ch_upper
            break

        if res.get("success"):
            result["success"] = True
            result["delivered_channel"] = ch_upper
            result["message_id"] = res.get("message_id")

            delivered_to = recipient_phone if ch_upper in ("WHATSAPP", "SMS") else recipient_email

            record_outbound_message(
                tenant_id=tenant_id,
                incident_id=incident_id,
                message_id=res["message_id"],
                channel=ch_upper,
                recipient=delivered_to or "",
                status=res.get("status", "SENT"),
            )
            break

    if result.get("simulated"):
        outcome = "simulated"
    elif result.get("success"):
        outcome = "sent"
    else:
        outcome = "not_sent"
    channel = result.get("delivered_channel") or result.get("channel") or ""
    if not isinstance(channel, str) or not channel.strip():
        channel = "none" if outcome in ("error", "not_sent") else ""
    log(
        logger,
        logging.INFO,
        "route_complete",
        tenant_id=tenant_id,
        incident_id=incident_id if isinstance(incident_id, str) else None,
        channel=channel,
        outcome=outcome,
        count=len(result["attempts"]),
    )
    return result


DEFAULT_CHANNELS = ("whatsapp", "sms", "voice", "email")
_VOICE_REPLY = " Reply on WhatsApp."


class OutboundRequest(BaseModel):
    """One send from the cadence or workflow. Providers are not called directly."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str
    incident_id: str
    engagement_id: str
    role: str
    template_id: str
    facts: dict[str, Any] = Field(default_factory=dict)
    contact_id: str
    recipient: str
    email: str | None = None
    channels: tuple[str, ...] = DEFAULT_CHANNELS
    rcs_roles: tuple[str, ...] = ()
    inbound_rcs: bool = False
    session_text: bool = False
    inline_text: bool = False


class DeliveryAttempt(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    channel: str
    delivered: bool
    provider_msg_id: str | None = None
    reason: str | None = None
    tenant_id: str
    incident_id: str
    engagement_id: str


class DeliveryResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    delivered: bool
    channel: str | None = None
    provider_msg_id: str | None = None
    attempts: list[DeliveryAttempt]
    reason: str | None = None
    simulated: bool = False
    tenant_id: str
    incident_id: str
    engagement_id: str


def route_outbound(
    request: OutboundRequest,
    *,
    registry: PhoneRegistry,
    engagements: EngagementStore,
    providers: dict[str, MessageProvider],
    messages: dict[str, Any],
    sandbox: SandboxGate | None = None,
    correlate: bool = True,
) -> DeliveryResult:
    """Validate opt-in, render a template, fall back across channels, then correlate."""

    if (
        sandbox is not None
        and request.tenant_id == SANDBOX_TENANT
        and not sandbox.channel_send_allowed()
    ):
        return _result(request, [], delivered=False, channel="dashboard", reason="simulated")

    attempts: list[DeliveryAttempt] = []
    if not _opted_in(registry, request.tenant_id, request.contact_id):
        return _result(request, attempts, reason="OPT_OUT")

    for channel in request.channels:
        if not _opted_in(registry, request.tenant_id, request.contact_id):
            return _result(request, attempts, reason="OPT_OUT")
        if channel == "rcs" and not _rcs_allowed(request):
            attempts.append(_attempt(request, channel, delivered=False, reason="rcs_unavailable"))
            continue
        if request.inline_text:
            body = request.template_id
        else:
            try:
                body = render_message(messages, request.template_id, channel, request.facts)
            except MissingTemplate:
                attempts.append(_attempt(request, channel, delivered=False, reason="no_template"))
                continue
            except MissingFacts as exc:
                log(
                    logger,
                    logging.WARNING,
                    f"missing_facts {exc}",
                    channel=channel.upper(),
                    outcome="error",
                    tenant_id=request.tenant_id,
                    engagement_id=request.engagement_id,
                )
                attempts.append(
                    _attempt(request, channel, delivered=False, reason="missing_facts")
                )
                continue
        if channel == "voice" and "WhatsApp" not in body:
            body = f"{body}{_VOICE_REPLY}"
        provider = providers.get(channel)
        if provider is None:
            attempts.append(
                _attempt(request, channel, delivered=False, reason="provider_unavailable")
            )
            continue
        recipient = request.email if channel == "email" else request.recipient
        if not recipient:
            attempts.append(_attempt(request, channel, delivered=False, reason="no_recipient"))
            continue
        parameters = (
            tuple(parameter_values(messages, request.template_id, channel, request.facts))
            if channel == "whatsapp" and not request.session_text and not request.inline_text
            else ()
        )
        sent_template = "" if request.session_text or request.inline_text else request.template_id
        report_id = request.facts.get("report_id")
        try:
            sent = provider.send(
                recipient,
                body,
                sent_template,
                parameters=parameters,
                incident_id=request.incident_id,
                report_id=report_id if isinstance(report_id, str) else None,
            )
        except InvalidButtonData:
            if channel != "whatsapp" or not _stage_url_templates():
                raise
            log(
                logger,
                logging.WARNING,
                "invalid_button_data",
                channel="WHATSAPP",
                outcome="error",
                tenant_id=request.tenant_id,
                engagement_id=request.engagement_id,
            )
            attempts.append(
                _attempt(request, channel, delivered=False, reason="invalid_button_data")
            )
            continue
        attempts.append(
            _attempt(
                request,
                channel,
                delivered=sent.delivered,
                provider_msg_id=sent.provider_msg_id,
                reason=sent.reason,
            )
        )
        message_ids = _provider_ids(sent)
        if sent.simulated:
            if correlate and message_ids:
                engagement = engagements.get(
                    request.tenant_id, request.incident_id, request.engagement_id
                )
                if engagement is None:
                    raise ValueError(f"engagement {request.engagement_id!r} is not open")
                for message_id in message_ids:
                    engagements.register_outbound(message_id, engagement)
                engagements.register_address(channel, recipient, engagement)
            return _result(
                request,
                attempts,
                delivered=False,
                channel=channel,
                provider_msg_id=sent.provider_msg_id,
                reason="simulated",
                simulated=True,
            )
        if not sent.delivered or not message_ids:
            continue
        if correlate:
            engagement = engagements.get(
                request.tenant_id, request.incident_id, request.engagement_id
            )
            if engagement is None:
                raise ValueError(f"engagement {request.engagement_id!r} is not open")
            for message_id in message_ids:
                engagements.register_outbound(message_id, engagement)
            engagements.register_address(channel, recipient, engagement)
        return _result(
            request,
            attempts,
            delivered=True,
            channel=channel,
            provider_msg_id=sent.provider_msg_id,
        )
    reason = attempts[-1].reason if attempts else "not_delivered"
    return _result(request, attempts, reason=reason)


def _rcs_allowed(request: OutboundRequest) -> bool:
    return request.inbound_rcs and request.role in request.rcs_roles


def _opted_in(registry: PhoneRegistry, tenant_id: str, contact_id: str) -> bool:
    contact = registry.get_contact(tenant_id, contact_id)
    return contact is not None and contact.opt_in


def _attempt(
    request: OutboundRequest,
    channel: str,
    *,
    delivered: bool,
    provider_msg_id: str | None = None,
    reason: str | None = None,
) -> DeliveryAttempt:
    return DeliveryAttempt(
        channel=channel,
        delivered=delivered,
        provider_msg_id=provider_msg_id,
        reason=reason,
        tenant_id=request.tenant_id,
        incident_id=request.incident_id,
        engagement_id=request.engagement_id,
    )


def _result(
    request: OutboundRequest,
    attempts: list[DeliveryAttempt],
    *,
    delivered: bool = False,
    channel: str | None = None,
    provider_msg_id: str | None = None,
    reason: str | None = None,
    simulated: bool = False,
) -> DeliveryResult:
    return DeliveryResult(
        delivered=delivered,
        channel=channel,
        provider_msg_id=provider_msg_id,
        attempts=attempts,
        reason=reason,
        simulated=simulated,
        tenant_id=request.tenant_id,
        incident_id=request.incident_id,
        engagement_id=request.engagement_id,
    )
