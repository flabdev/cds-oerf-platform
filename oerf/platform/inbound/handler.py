"""Inbound SQS entry point: normalize, dedupe, correlate, and resume engagements.

Ordering for a provider message follows ``docs/interfaces.md`` section 5:
normalize, dedupe on ``INMSG#{provider_msg_id}``, opt-out keywords, correlate on
``OUTMSG#{context_msg_id}`` when quoted, and when that row is missing match
exactly one waiting engagement on ``ADDR#{channel}#{sender}``, validate sender
ownership, store inbound
media as evidence, and then resume the persisted task token. A dashboard action
skips opt-out and correlation: the API already wrote
``tenant_id``, ``incident_id`` and ``engagement_id`` from a verified token, so the
engagement is loaded with a tenant-scoped ``get``.

Boundaries this module keeps:

* The task token is never read from the message. Only the token stored with the
  engagement is resumed, and only once, because the replay guard then moves the
  engagement to ``ANSWERED``.
* The resumed payload carries the sanitized reply plus the engagement's own
  ``engagement_id``, ``role``, ``ask`` and ``rung``. Message text is capped, media
  entries are capped and projected to ``id``/``mime_type``, and nothing from the
  provider envelope (or the raw body) is forwarded wholesale.
* The callback value is the task result, so it is sent unwrapped. A
  ``lambda:invoke.waitForTaskToken`` step consumes this object at its state root;
  the Lambda request/response envelope (``Payload``, ``StatusCode``) belongs to the
  synchronous states. The placeholder ``Approval`` state in
  ``domains/cold_chain_excursion/statemachine.asl.json`` still carries the
  request/response ``OutputPath: $.Payload`` and resolves to ``__STUB_ARN__``; the
  engagement step that replaces it owns the reply contract (ADR-017), and OERF-203
  confirms the wiring against this output.
* Duplicate, unknown, late, or sender-mismatched messages are acknowledged and
  logged without a Step Functions call. Fire roll-call replies first use the
  quoted-message correlation. If the provider quote id does not map (EUM's send
  id can differ from Meta's wamid), inbound falls back only when the registered
  sender owns exactly one pending fire roll call; same-number/multi-incident
  ambiguity is ignored. Events this stage does not own (a status with no single
  waiting engagement, a reply with no owned engagement, an opt-out from an
  unregistered sender, or media from an unmatched sender) are acknowledged
  with no write and one line
  ``inbound.ignored reason=not_owned``. A failure before the callback releases the
  dedupe id and is reported as an SQS partial-batch failure so it can be retried.
* No ``states:SendTaskFailure`` is sent. The agreement in section 5 keeps reply
  classification in the engagement Interpret step (ADR-017), and the state machine
  already routes a decline or cancellation through its own decision branch. Failing
  the execution because a reply was unusable would let whoever holds a contacted
  number stop a workflow, so an unusable reply leaves the rung waiting instead.

The inbound Lambda asks End User Messaging Social to store WhatsApp media.
``GetWhatsAppMessageMedia`` with ``metadataOnly`` checks the type and size.
A second call writes the object through a presigned PUT the inbound role
signs. The handler does not download the bytes and does not read a Meta
token. A missing phone id fails closed. Throttling and a 5xx are retried.
A disallowed type, an oversize file, or an invalid media id is acknowledged
without a callback for that media item. A missing or ambiguous address match
is acknowledged without resuming. Exact ``JOIN`` is handled before
correlation: a number that is not on a non-sandbox tenant opens an ``sbx``
session. A production number is rejected without leaking its tenant.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, NoReturn, Protocol

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from oerf.platform.agent.qa_review import DynamoQAReviewStore
from oerf.platform.channels.engagement import DynamoEngagementStore, Engagement, EngagementStore
from oerf.platform.channels.optout import handle_reply, is_opt_out
from oerf.platform.channels.phone_id import _whatsapp_phone_number_id as _resolve_phone_number_id
from oerf.platform.channels.registry import (
    DynamoPhoneRegistry,
    PhoneRegistry,
    SenderResolution,
)
from oerf.platform.inbound.dedupe import MessageDedupePort
from oerf.platform.inbound.dynamo import DynamoMessageDedupe
from oerf.platform.inbound.normalize import (
    NormalizationError,
    NormalizedMessage,
    normalize_inbound,
    whatsapp_event_body,
    whatsapp_status_ids,
)
from oerf.platform.incidents.dynamo import DynamoIncidentStore
from oerf.platform.incidents.repository import (
    TERMINAL_STATES,
    IncidentNotFound,
    IncidentStore,
    StaleIncidentUpdate,
)
from oerf.platform.observability.logging import get_logger, log
from oerf.platform.sandbox.audience import (
    AUDIENCE_JOIN_INCIDENT,
    AudienceResult,
    AudienceStore,
    DynamoAudienceStore,
    audience_join_ack_facts,
    audience_join_ack_message,
    audience_tenant,
    handle_audience_message,
    is_audience_join,
    shipment_pool,
)
from oerf.platform.sandbox.join import (
    SANDBOX_JOIN_INCIDENT,
    SANDBOX_TENANT,
    DynamoSandboxStore,
    JoinResult,
    SandboxStore,
    handle_sandbox_message,
    is_join,
    sandbox_join_ack_facts,
    sandbox_join_ack_message,
)

logger = get_logger(__name__)
logger.setLevel(logging.INFO)
INCIDENT_TABLE_NAME = os.environ.get("INCIDENT_TABLE_NAME", "")
TENANT_TABLE_NAME = os.environ.get("TENANT_TABLE_NAME", "")
ROUTING_TABLE_NAME = os.environ.get("ROUTING_TABLE_NAME", "")
MAX_REPLY_TEXT = 4000
MAX_MEDIA_ITEMS = 10
MAX_MEDIA_FIELD = 256
MAX_CALLBACK_BYTES = 8192
_DEFAULT_MEDIA_MAX_BYTES = 10 * 1024 * 1024
_MEDIA_URL_TTL_SECONDS = 300
_MEDIA_REGION = "us-east-1"


def _media_region() -> str:
    """Media clients use the deployment region. The packaged default stays us-east-1."""

    return os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or _MEDIA_REGION


def _media_url_ttl() -> int:
    """PLATFORM#SETTINGS overrides the URL lifetime. A missing row keeps 300 seconds."""

    try:
        from oerf.platform.tenancy.published import platform_settings, published_store_from_env

        store = published_store_from_env()
        if store is None:
            return _MEDIA_URL_TTL_SECONDS
        return platform_settings(store).media_url_ttl_seconds
    except Exception:
        return _MEDIA_URL_TTL_SECONDS


def _opt_out_extra() -> tuple[str, ...]:
    from oerf.platform.tenancy.published import opt_out_extra

    return opt_out_extra()
WHATSAPP_PHONE_NUMBER_ID = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "")
WA_PHONE_NUMBER_ID_PARAM = os.environ.get("WA_PHONE_NUMBER_ID_PARAM", "").strip()
_MEDIA_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "application/pdf": ".pdf",
}
_THROTTLE_CODES = frozenset(
    {
        "Throttling",
        "ThrottlingException",
        "TooManyRequestsException",
        "RequestThrottled",
        "ProvisionedThroughputExceededException",
        "SlowDown",
    }
)
_QA_REVIEW_ROLES = frozenset({"tenant_admin", "platform_admin"})
DASHBOARD_ACTIONS = frozenset({"confirm_transfer", "pick_option", "cancel", "review_qa"})
CANCEL_ROLES = frozenset({"platform_admin", "tenant_admin", "ops_user"})
_FINISHED_EXECUTION = frozenset({"ExecutionDoesNotExist"})
_STATE_MACHINE = ":stateMachine:"


class MediaRejected(Exception):
    """The media item is not stored. The record is acknowledged and not retried."""


class MediaConfigError(Exception):
    """Media cannot be requested. The record fails closed and SQS retries it."""


class MediaEvidenceStore(Protocol):
    def store(
        self,
        tenant_id: str,
        incident_id: str,
        message_id: str,
        media_id: str,
        mime_type: str | None,
    ) -> str | None:
        """Store one provider media item and return its tenant-scoped S3 key."""


class WhatsAppMediaEvidenceStore:
    """Ask End User Messaging to write one WhatsApp media object into S3."""

    def __init__(self, bucket_name: str, *, social: Any = None, s3: Any = None) -> None:
        self._bucket = bucket_name
        self._social = social
        self._s3 = s3

    def _social_client(self) -> Any:
        if self._social is None:
            self._social = boto3.client("socialmessaging", region_name=_media_region())
        return self._social

    def _s3_client(self) -> Any:
        if self._s3 is None:
            self._s3 = boto3.client(
                "s3",
                region_name=_media_region(),
                config=Config(signature_version="s3v4"),
            )
        return self._s3

    def store(
        self,
        tenant_id: str,
        incident_id: str,
        message_id: str,
        media_id: str,
        mime_type: str | None,
    ) -> str:
        del mime_type
        phone_id = _whatsapp_phone_number_id()
        if not phone_id:
            log(logger, logging.ERROR, "wa_phone_id_missing", outcome="error", count=1)
            raise MediaConfigError("whatsapp phone number id is required")
        metadata = self._read_media(
            tenant_id,
            mediaId=media_id,
            originationPhoneNumberId=phone_id,
            metadataOnly=True,
        )
        extension = _media_extension(metadata.get("mimeType"))
        if extension is None:
            _reject_media(tenant_id)
        size = _file_size(metadata.get("fileSize"))
        if size is None or size > _media_max_bytes():
            _reject_media(tenant_id)
        message_ref = hashlib.sha256(message_id.encode("utf-8")).hexdigest()
        evidence_key = (
            f"tenants/{tenant_id}/inbound/{incident_id}/{message_ref}/{uuid.uuid4().hex}{extension}"
        )
        # Bucket default encryption is SSE-KMS aws/s3 (ADR-033). Signing an
        # encryption header would override that default, so the PUT signs none.
        url = self._s3_client().generate_presigned_url(
            ClientMethod="put_object",
            Params={"Bucket": self._bucket, "Key": evidence_key},
            ExpiresIn=_media_url_ttl(),
            HttpMethod="PUT",
        )
        self._read_media(
            tenant_id,
            mediaId=media_id,
            originationPhoneNumberId=phone_id,
            destinationS3PresignedUrl={"url": url, "headers": {}},
        )
        return evidence_key

    def _read_media(self, tenant_id: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = self._social_client().get_whatsapp_message_media(**kwargs)
        except ClientError as exc:
            if _retryable_media_error(exc):
                raise
            _reject_media(tenant_id)
        if not isinstance(response, dict):
            _reject_media(tenant_id)
        return response


def _reject_media(tenant_id: str) -> NoReturn:
    log(
        logger,
        logging.INFO,
        "inbound media rejected",
        tenant_id=tenant_id,
        outcome="rejected",
        count=1,
    )
    raise MediaRejected("rejected")


def _whatsapp_phone_number_id() -> str:
    """Return the live WhatsApp phone-number id, resolved once per process."""

    return _resolve_phone_number_id(WA_PHONE_NUMBER_ID_PARAM, WHATSAPP_PHONE_NUMBER_ID, logger)


def _media_extension(mime: Any) -> str | None:
    if not isinstance(mime, str):
        return None
    return _MEDIA_EXTENSIONS.get(mime.split(";", 1)[0].strip().lower())


def _file_size(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _media_max_bytes() -> int:
    raw = os.environ.get("INBOUND_MEDIA_MAX_BYTES", "").strip()
    if not raw:
        return _DEFAULT_MEDIA_MAX_BYTES
    try:
        value = int(raw)
    except ValueError:
        raise MediaConfigError("inbound media cap is invalid") from None
    if value <= 0:
        raise MediaConfigError("inbound media cap is invalid")
    return value


def _retryable_media_error(exc: ClientError) -> bool:
    error = exc.response.get("Error", {})
    code = str(error.get("Code", ""))
    status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    if code in _THROTTLE_CODES or status == 429:
        return True
    if isinstance(status, int) and status >= 500:
        return True
    if isinstance(status, int) and 400 <= status < 500:
        return False
    return True


def _evidence_store() -> MediaEvidenceStore | None:
    bucket = os.environ.get("EVIDENCE_BUCKET_NAME", "").strip()
    return WhatsAppMediaEvidenceStore(bucket) if bucket else None


def _persist_media(
    message: NormalizedMessage,
    tenant_id: str,
    incident_id: str,
    store: MediaEvidenceStore | None,
) -> list[dict[str, str | None]]:
    """Store provider media and project only safe metadata into the callback."""
    projected: list[dict[str, str | None]] = []
    for item in message.media[:MAX_MEDIA_ITEMS]:
        if store is None:
            raise RuntimeError("evidence bucket is required for inbound media")
        try:
            if not item.id:
                _reject_media(tenant_id)
            evidence_key = store.store(
                tenant_id,
                incident_id,
                message.provider_msg_id,
                item.id,
                item.mime_type,
            )
        except MediaRejected:
            continue
        projected.append(
            {
                "id": item.id[:MAX_MEDIA_FIELD],
                "mime_type": item.mime_type[:MAX_MEDIA_FIELD]
                if item.mime_type is not None
                else None,
                **({"evidence_key": evidence_key} if evidence_key else {}),
            }
        )
    return projected


class TaskCallbacks(Protocol):
    def send_task_success(self, *, taskToken: str, output: str) -> Any: ...


class ExecutionStop(Protocol):
    def stop_execution(self, *, executionArn: str, error: str, cause: str) -> Any: ...


@dataclass(frozen=True)
class InboundDependencies:
    dedupe: MessageDedupePort
    engagements: EngagementStore
    callbacks: TaskCallbacks
    registry: PhoneRegistry | None = None
    media_evidence: MediaEvidenceStore | None = None
    incidents: IncidentStore | None = None
    executions: ExecutionStop | None = None
    qa_reviews: Any | None = None
    roll_calls: Any | None = None
    reroutes: Any | None = None
    channel_router: Any | None = None
    state_machine_arn: str = ""
    sandbox: SandboxStore | None = None
    audience: AudienceStore | None = None
    sandbox_join_enabled: bool = True
    audience_join_enabled: bool = True
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))


_dependencies: InboundDependencies | None = None
_client: Any = None


def sandbox_join_enabled() -> bool:
    """True only when the stage sets ``SANDBOX_JOIN_ENABLED=true``. Main leaves it off."""

    return os.environ.get("SANDBOX_JOIN_ENABLED", "").strip().lower() == "true"


def audience_join_enabled() -> bool:
    """True only when the stage sets ``AUDIENCE_JOIN_ENABLED=true``. The default is off."""

    return os.environ.get("AUDIENCE_JOIN_ENABLED", "").strip().lower() == "true"


def build_dependencies(*, clock: Callable[[], datetime] | None = None) -> InboundDependencies:
    """Build runtime adapters lazily from the OERF-301 environment contract.

    The inbound function receives ``INCIDENT_TABLE_NAME``,
    ``ROUTING_TABLE_NAME`` and ``TENANT_TABLE_NAME`` from the compute stack,
    with read/write access to the incident and routing tables. Missing
    configuration fails the invocation rather than acknowledging records that
    were never processed. ``clock`` is injectable for deterministic expiry and
    dedupe behavior.
    """
    global _client
    if not ROUTING_TABLE_NAME or not INCIDENT_TABLE_NAME or not TENANT_TABLE_NAME:
        raise RuntimeError(
            "INCIDENT_TABLE_NAME, TENANT_TABLE_NAME and ROUTING_TABLE_NAME are required"
        )
    if _client is None:
        _client = boto3.client("dynamodb")
    moment = clock or (lambda: datetime.now(UTC))
    stepfunctions = boto3.client("stepfunctions")
    join_enabled = sandbox_join_enabled()
    audience_enabled = audience_join_enabled()
    return InboundDependencies(
        dedupe=DynamoMessageDedupe(_client, ROUTING_TABLE_NAME),
        engagements=DynamoEngagementStore(_client, INCIDENT_TABLE_NAME, ROUTING_TABLE_NAME),
        callbacks=stepfunctions,
        registry=DynamoPhoneRegistry(_client, ROUTING_TABLE_NAME, TENANT_TABLE_NAME),
        media_evidence=_evidence_store(),
        incidents=DynamoIncidentStore(_client, INCIDENT_TABLE_NAME, tenant_table=TENANT_TABLE_NAME),
        qa_reviews=DynamoQAReviewStore(_client, INCIDENT_TABLE_NAME, clock=moment),
        roll_calls=_roll_call_replies(_client),
        reroutes=_reroute_replies(_client),
        channel_router=(
            boto3.client("lambda")
            if os.environ.get("CHANNEL_ROUTER_FUNCTION_NAME", "").strip()
            else None
        ),
        executions=stepfunctions,
        state_machine_arn=os.environ.get("STATE_MACHINE_ARN", ""),
        sandbox=DynamoSandboxStore(_client, ROUTING_TABLE_NAME, TENANT_TABLE_NAME)
        if join_enabled
        else None,
        audience=DynamoAudienceStore(
            _client,
            TENANT_TABLE_NAME,
            ROUTING_TABLE_NAME,
            shipment_pool(),
        )
        if audience_enabled
        else None,
        sandbox_join_enabled=join_enabled,
        audience_join_enabled=audience_enabled,
        clock=moment,
    )


def _reroute_replies(client: Any) -> Any | None:
    """A reader/writer for reroute acknowledgements."""

    if not ROUTING_TABLE_NAME:
        return None
    from oerf.platform.channels.reroute_correlation import DynamoRerouteCorrelation

    return DynamoRerouteCorrelation(client, ROUTING_TABLE_NAME)


def _roll_call_replies(client: Any) -> Any | None:
    """A reader/writer for roll-call replies, or None when routing is unset."""

    if not ROUTING_TABLE_NAME or not INCIDENT_TABLE_NAME:
        return None
    from oerf.platform.channels.roll_call_correlation import DynamoRollCallCorrelation
    from oerf.platform.channels.roll_call_store import DynamoRollCallStore

    correlation = DynamoRollCallCorrelation(client, ROUTING_TABLE_NAME)
    store = DynamoRollCallStore(client, INCIDENT_TABLE_NAME, correlation)

    class _Replies:
        def lookup(self, provider_msg_id: str) -> dict[str, Any] | None:
            return correlation.lookup(provider_msg_id)

        def pending_matches(self, tenant_id: str, recipient_id: str) -> list[dict[str, str]]:
            return store.pending_matches(tenant_id, recipient_id)

        def record_response(
            self,
            tenant_id: str,
            incident_id: str,
            broadcast_id: str,
            recipient_id: str,
            response: dict[str, Any],
        ) -> bool:
            return store.record_response(
                tenant_id, incident_id, broadcast_id, recipient_id, response
            )

    return _Replies()


def handler(event: dict[str, Any], context: Any) -> dict[str, list[dict[str, str]]]:
    """Process SQS records and return an AWS partial-batch response."""
    del context
    dependencies = _dependencies or build_dependencies()
    records = event.get("Records") if isinstance(event, dict) else None
    messages = records if isinstance(records, list) else []
    failures: list[dict[str, str]] = []
    for record in messages:
        message_id = record.get("messageId") if isinstance(record, dict) else None
        accepted: str | None = None
        try:
            if not isinstance(record, dict):
                raise ValueError("SQS record must be an object")
            body = json.loads(record.get("body") or "")
            if not isinstance(body, dict):
                raise ValueError("SQS body must be a JSON object")
            accepted = _dedupe_id(body)
            process_message(body, dependencies)
        except Exception as exc:
            # Class name only. The message and the payload can carry a reply or a token.
            log(
                logger,
                logging.ERROR,
                "Inbound record processing failed; requesting SQS retry "
                f"error={type(exc).__name__}",
                outcome="error",
                count=1,
            )
            # The id was accepted before the failure, so it is released only
            # then, and only so a retried record can finish the callback.
            if accepted is not None:
                _release(dependencies.dedupe, accepted)
            if isinstance(message_id, str) and message_id:
                failures.append({"itemIdentifier": message_id})
    # Record content is untrusted, so the batch is reported by count only.
    log(
        logger,
        logging.INFO,
        f"Processed inbound records={len(messages)} failures={len(failures)}",
        outcome="received",
        count=len(failures),
    )
    return {"batchItemFailures": failures}


def process_message(body: dict[str, Any], dependencies: InboundDependencies) -> str:
    """Process one provider message or dashboard action; return its disposition."""
    if body.get("channel") == "dashboard":
        return _process_dashboard(body, dependencies)
    prepared = whatsapp_event_body(body)
    if prepared is None:
        # A status for a recipient with no single waiting engagement is not
        # this stage's send. Skip the OUTMSG# write. One waiting engagement
        # still stores the wamid so a later quote can correlate.
        if whatsapp_status_ids(body) and not _status_has_one_waiting(body, dependencies):
            _log_not_owned("status")
            return "ignored"
        _record_whatsapp_status(body, dependencies)
        log(
            logger,
            logging.INFO,
            "Ignoring WhatsApp event with no inbound message",
            outcome="ignored",
            count=1,
        )
        return "ignored"
    message, context_id = _normalize_provider(prepared)
    # A message id already accepted follows the dedupe path, including a
    # second delivery after the engagement was answered. An id this stage
    # has never accepted, and does not own, is dropped before that write.
    if dependencies.dedupe.stored(message.provider_msg_id) is None:
        unowned = _unowned_kind(message, context_id, dependencies)
        if unowned is not None:
            _log_not_owned(unowned)
            return "ignored"
    received = _parse_received_at(message.received_at)
    if dependencies.dedupe.register(
        message_id=message.provider_msg_id,
        channel=message.channel,
        received_at=received,
    ).is_duplicate:
        log(
            logger,
            logging.INFO,
            f"Ignoring duplicate inbound id={message.provider_msg_id}",
            outcome="duplicate",
            count=1,
        )
        return "duplicate"
    if dependencies.registry is None:
        raise RuntimeError("provider inbound requires a sender registry")
    if context_id is not None and dependencies.reroutes is not None:
        disposition = _handle_reroute_reply(message, context_id, dependencies)
        if disposition is not None:
            return disposition
    if dependencies.roll_calls is not None:
        recorded = _record_roll_call_reply(message, context_id or "", dependencies)
        if recorded is not None:
            log(
                logger,
                logging.INFO,
                "Recorded a roll-call reply",
                outcome="roll_call",
                count=1,
            )
            return recorded
    if dependencies.sandbox is not None and dependencies.sandbox_join_enabled:
        joined = handle_sandbox_message(
            message,
            registry=dependencies.registry,
            store=dependencies.sandbox,
            now=dependencies.clock(),
        )
        if joined.outcome != "ignored":
            _send_sandbox_join_ack(message, joined, dependencies)
            log(
                logger,
                logging.INFO,
                "Handled sandbox JOIN",
                outcome=f"sandbox_{joined.outcome}",
                count=1,
            )
            return f"sandbox_{joined.outcome}"
    if (
        dependencies.audience is not None
        and dependencies.audience_join_enabled
        and is_audience_join(message.text)
    ):
        audience = handle_audience_message(
            message,
            registry=dependencies.registry,
            store=dependencies.audience,
            now=dependencies.clock(),
        )
        if audience.outcome != "ignored":
            _send_audience_join_ack(message, audience, dependencies)
            log(
                logger,
                logging.INFO,
                "Handled audience driver join",
                outcome=f"audience_{audience.outcome}",
                count=1,
            )
            return f"audience_{audience.outcome}"
    reply = handle_reply(
        message.text,
        context_id,
        message.sender,
        engagements=dependencies.engagements,
        registry=dependencies.registry,
    )
    if reply.kind == "opt_out":
        log(
            logger,
            logging.INFO,
            f"Handled provider opt-out; stopped={len(reply.stopped_ids)}",
            outcome="opt_out",
            count=len(reply.stopped_ids),
        )
        return "opt_out"
    engagement = reply.engagement
    if engagement is None:
        candidates = dependencies.engagements.for_address(message.channel, message.sender)
        if len(candidates) != 1:
            log(
                logger,
                logging.INFO,
                "Ignoring unquoted reply without one waiting engagement"
                if context_id is None
                else "Ignoring unknown or late provider reply",
                outcome="ignored",
                count=len(candidates),
            )
            return "ignored"
        engagement = candidates[0]
    resolution = dependencies.registry.resolve_sender(message.sender)
    if not _sender_owns_engagement(engagement, resolution):
        log(
            logger,
            logging.WARNING,
            "Ignoring reply from a sender that does not own the engagement",
            tenant_id=engagement.tenant_id,
            incident_id=engagement.incident_id,
            engagement_id=engagement.engagement_id,
            outcome="ignored",
            count=1,
        )
        return "ignored"
    media = _persist_media(
        message,
        engagement.tenant_id,
        engagement.incident_id,
        dependencies.media_evidence,
    )
    return _resume(engagement, _provider_payload(message, media), dependencies)


def _sender_owns_engagement(engagement: Engagement, resolution: SenderResolution) -> bool:
    """A reply may only resume an engagement opened to that same contact.

    Correlation supplies the engagement, and the registry supplies the sender's
    tenant and contact. Requiring both to agree keeps one tenant's contact from
    resuming another tenant's rung by quoting a message id, and keeps a shared
    number bound to the contact the engagement was actually opened to.
    """
    return any(
        match.tenant_id == engagement.tenant_id and match.contact_id == engagement.contact_id
        for match in resolution.matches
    )


def _normalize_provider(body: dict[str, Any]) -> tuple[NormalizedMessage, str | None]:
    """Normalize a webhook or frozen canonical provider SQS envelope."""
    raw = body.get("payload")
    payload = raw if isinstance(raw, dict) else body
    context_id = _nonblank(body.get("context_msg_id")) or _nonblank(payload.get("context_msg_id"))
    if "provider" in payload:
        return normalize_inbound(payload), context_id
    message_id, sender, timestamp = (
        payload.get("provider_msg_id"),
        payload.get("sender"),
        payload.get("received_at"),
    )
    media = payload.get("media", [])
    if not isinstance(message_id, str) or not isinstance(sender, str):
        raise NormalizationError("provider_msg_id and sender are required")
    if not isinstance(timestamp, str) or not isinstance(media, list):
        raise NormalizationError("received_at and media are invalid")
    normalized = normalize_inbound(
        {
            "provider": "whatsapp",
            "message_id": message_id,
            "from": sender,
            "timestamp": timestamp,
            "text": payload.get("text"),
            "media": media,
        }
    )
    return normalized, context_id


def _process_dashboard(body: dict[str, Any], dependencies: InboundDependencies) -> str:
    action_id = _nonblank(body.get("action_id"))
    tenant_id = _nonblank(body.get("tenant_id"))
    incident_id = _nonblank(body.get("incident_id"))
    engagement_id = _nonblank(body.get("engagement_id"))
    timestamp = _nonblank(body.get("received_at"))
    if not action_id or not tenant_id or not incident_id or not timestamp:
        raise ValueError(
            "dashboard action requires action_id, tenant_id, incident_id and received_at"
        )
    if dependencies.dedupe.register(
        message_id=action_id,
        channel="dashboard",
        received_at=_parse_received_at(timestamp),
        tenant_id=tenant_id,
    ).is_duplicate:
        log(
            logger,
            logging.INFO,
            f"Ignoring duplicate dashboard action id={action_id}",
            tenant_id=tenant_id,
            incident_id=incident_id,
            outcome="duplicate",
            count=1,
        )
        return "duplicate"
    if body.get("action") == "cancel":
        return _cancel(body, tenant_id, incident_id, engagement_id, action_id, dependencies)
    if body.get("action") == "review_qa":
        return _review_qa(body, tenant_id, incident_id, action_id, dependencies)
    if not engagement_id:
        log(
            logger,
            logging.INFO,
            f"Ignoring dashboard action without engagement id={action_id}",
            tenant_id=tenant_id,
            incident_id=incident_id,
            outcome="ignored",
            count=1,
        )
        return "ignored"
    engagement = dependencies.engagements.get(tenant_id, incident_id, engagement_id)
    if engagement is None or engagement.status != "WAITING":
        log(
            logger,
            logging.INFO,
            f"Ignoring unknown or late dashboard action id={action_id}",
            tenant_id=tenant_id,
            incident_id=incident_id,
            outcome="ignored",
            count=1,
        )
        return "ignored"
    action, option_id = body.get("action"), _nonblank(body.get("option_id"))
    if action not in DASHBOARD_ACTIONS or (action == "pick_option" and not option_id):
        log(
            logger,
            logging.WARNING,
            f"Ignoring invalid dashboard action id={action_id}",
            tenant_id=tenant_id,
            incident_id=incident_id,
            outcome="invalid",
            count=1,
        )
        return "invalid"
    payload: dict[str, Any] = {
        "channel": "dashboard",
        "action_id": action_id,
        "action": action,
        "received_at": timestamp,
    }
    if action == "pick_option":
        payload["option_id"] = option_id
    return _resume(engagement, payload, dependencies)


def _review_qa(
    body: dict[str, Any],
    tenant_id: str,
    incident_id: str,
    action_id: str,
    dependencies: InboundDependencies,
) -> str:
    """Resume the QA task using only its server-side callback token."""
    if dependencies.qa_reviews is None:
        raise RuntimeError("QA review store is not configured")
    role = _nonblank(body.get("role"))
    approved = body.get("approved")
    disposition = _nonblank(body.get("disposition"))
    if role not in _QA_REVIEW_ROLES or not isinstance(approved, bool) or not disposition:
        return "invalid"
    task_token = dependencies.qa_reviews.get(tenant_id=tenant_id, incident_id=incident_id)
    if task_token is None:
        return "ignored"
    output = json.dumps(
        {
            "approved": approved,
            "disposition": disposition,
            "reviewer_role": role,
            "reviewed_at": _nonblank(body.get("received_at")),
            "review_action_id": action_id,
        },
        separators=(",", ":"),
    )
    try:
        dependencies.callbacks.send_task_success(taskToken=task_token, output=output)
    except Exception as exc:
        if _error_code(exc) in _LATE_TOKEN:
            dependencies.qa_reviews.delete(tenant_id=tenant_id, incident_id=incident_id)
            return "ignored"
        raise
    dependencies.qa_reviews.delete(tenant_id=tenant_id, incident_id=incident_id)
    return "resumed"


def _cancel(
    body: dict[str, Any],
    lookup_tenant: str,
    lookup_incident: str,
    engagement_id: str | None,
    action_id: str,
    dependencies: InboundDependencies,
) -> str:
    """Stop the ingest execution and cancel the stored incident.

    The message tenant only selects the row. The engagement, when present,
    and then the incident row supply the tenant that is cancelled. A body
    execution ARN is ignored. This path does not resume a task token.
    """

    role = _nonblank(body.get("role"))
    if role not in CANCEL_ROLES:
        log(
            logger,
            logging.WARNING,
            f"Ignoring cancel from an unauthorised role id={action_id}",
            outcome="denied",
            count=1,
        )
        return "ignored"
    if dependencies.incidents is None or dependencies.executions is None:
        raise RuntimeError("incident store and step functions are required to cancel")
    tenant_id, incident_id = _cancel_target(
        dependencies, lookup_tenant, lookup_incident, engagement_id
    )
    if tenant_id is None or incident_id is None:
        log(
            logger,
            logging.INFO,
            f"Ignoring cancel with no stored incident id={action_id}",
            tenant_id=lookup_tenant,
            incident_id=lookup_incident,
            outcome="ignored",
            count=1,
        )
        return "ignored"
    try:
        incident = dependencies.incidents.get(tenant_id, incident_id)
    except IncidentNotFound:
        log(
            logger,
            logging.INFO,
            f"Ignoring cancel for a missing incident id={action_id}",
            tenant_id=tenant_id,
            incident_id=incident_id,
            outcome="ignored",
            count=1,
        )
        return "ignored"
    if incident.tenant_id != tenant_id or incident.incident_id != incident_id:
        return "ignored"
    if incident.state in TERMINAL_STATES:
        log(
            logger,
            logging.INFO,
            f"Ignoring cancel for a terminal incident id={action_id}",
            tenant_id=incident.tenant_id,
            incident_id=incident.incident_id,
            outcome="ignored",
            count=1,
        )
        return "ignored"
    _stop_execution(dependencies, incident.tenant_id, incident.incident_id)
    try:
        dependencies.incidents.transition(
            incident.tenant_id,
            incident.incident_id,
            from_state=incident.state,
            to_state="CANCELLED",
        )
    except StaleIncidentUpdate:
        latest = dependencies.incidents.get(incident.tenant_id, incident.incident_id)
        if latest.state not in TERMINAL_STATES:
            raise
    log(
        logger,
        logging.INFO,
        f"Cancelled incident id={action_id}",
        tenant_id=incident.tenant_id,
        incident_id=incident.incident_id,
        outcome="cancelled",
        count=1,
    )
    return "cancelled"


def _cancel_target(
    dependencies: InboundDependencies,
    lookup_tenant: str,
    lookup_incident: str,
    engagement_id: str | None,
) -> tuple[str | None, str | None]:
    """Return the stored tenant and incident, ignoring a mismatched body."""

    if not engagement_id:
        return lookup_tenant, lookup_incident
    engagement = dependencies.engagements.get(lookup_tenant, lookup_incident, engagement_id)
    if engagement is None:
        return None, None
    if engagement.tenant_id != lookup_tenant or engagement.incident_id != lookup_incident:
        return None, None
    return engagement.tenant_id, engagement.incident_id


def _stop_execution(dependencies: InboundDependencies, tenant_id: str, incident_id: str) -> None:
    """Stop the execution, or accept that it is already gone.

    A successful ``StopExecution`` covers an execution that is still running
    and one the service accepts because it has already finished. The only
    error treated the same way is ``ExecutionDoesNotExist``. Throttling,
    access denied, and every other error propagate. The caller has not
    changed the incident yet, and the SQS handler returns that record as a
    partial-batch failure.
    """

    arn = _execution_arn(dependencies.state_machine_arn, tenant_id, incident_id)
    executions = dependencies.executions
    if executions is None:
        raise RuntimeError("step functions are required to cancel")
    try:
        executions.stop_execution(executionArn=arn, error="Cancelled", cause="dashboard_cancel")
    except ClientError as exc:
        if not _is_finished_execution(exc):
            raise


def _execution_arn(state_machine_arn: str, tenant_id: str, incident_id: str) -> str:
    """The execution ARN ingest would have started for this tenant and incident."""

    from oerf.platform.ingest.handler import _execution_name

    if _STATE_MACHINE not in state_machine_arn:
        raise RuntimeError("STATE_MACHINE_ARN is required to cancel")
    prefix, machine = state_machine_arn.split(_STATE_MACHINE, 1)
    return f"{prefix}:execution:{machine}:{_execution_name(tenant_id, incident_id)}"


def _is_finished_execution(exc: BaseException) -> bool:
    code = None
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code")
    return code in _FINISHED_EXECUTION


def _resume(
    engagement: Engagement, payload: dict[str, Any], dependencies: InboundDependencies
) -> str:
    """Send a bounded allowlisted response, then consume the waiting engagement."""
    if engagement.status != "WAITING":
        log(
            logger,
            logging.INFO,
            f"Ignoring non-waiting engagement={engagement.engagement_id}",
            tenant_id=engagement.tenant_id,
            incident_id=engagement.incident_id,
            engagement_id=engagement.engagement_id,
            outcome="ignored",
        )
        return "ignored"
    resumed = {**payload, "engagement": _engagement_block(engagement)}
    output = json.dumps(resumed, separators=(",", ":"), ensure_ascii=False)
    if len(output.encode("utf-8")) > MAX_CALLBACK_BYTES:
        raise ValueError("sanitized callback payload exceeds maximum size")
    try:
        dependencies.callbacks.send_task_success(taskToken=engagement.task_token, output=output)
    except Exception as exc:
        code = _error_code(exc)
        if code in _LATE_TOKEN:
            # The wait already ended. Close the row, keep the reply, and acknowledge.
            log(
                logger,
                logging.INFO,
                f"late reply, token expired {code}",
                tenant_id=engagement.tenant_id,
                incident_id=engagement.incident_id,
                engagement_id=engagement.engagement_id,
                outcome="ignored",
            )
            dependencies.engagements.answer(
                engagement.tenant_id,
                engagement.incident_id,
                engagement.engagement_id,
                reply=resumed,
            )
            return "late"
        if _transient_callback(exc):
            raise
        log(
            logger,
            logging.ERROR,
            f"Inbound callback rejected error={type(exc).__name__}",
            tenant_id=engagement.tenant_id,
            incident_id=engagement.incident_id,
            engagement_id=engagement.engagement_id,
            outcome="error",
            count=1,
        )
        return "rejected"
    dependencies.engagements.answer(
        engagement.tenant_id, engagement.incident_id, engagement.engagement_id
    )
    return "resumed"


def _engagement_block(engagement: Engagement) -> dict[str, Any]:
    """The role/ask contract of the rung being answered, minus its token and facts."""
    return {
        "engagement_id": engagement.engagement_id,
        "role": engagement.role,
        "ask": engagement.ask,
        "rung": engagement.rung,
    }


def _provider_payload(
    message: NormalizedMessage,
    media: list[dict[str, str | None]] | None = None,
) -> dict[str, Any]:
    """Strip the provider envelope and cap user-controlled values before callback."""
    return {
        "channel": message.channel,
        "provider_msg_id": message.provider_msg_id,
        "received_at": message.received_at,
        "type": message.type,
        "text": message.text[:MAX_REPLY_TEXT] if message.text is not None else None,
        "media": media
        if media is not None
        else [
            {
                "id": item.id[:MAX_MEDIA_FIELD] if item.id is not None else None,
                "mime_type": (
                    item.mime_type[:MAX_MEDIA_FIELD] if item.mime_type is not None else None
                ),
            }
            for item in message.media[:MAX_MEDIA_ITEMS]
        ],
    }


def _parse_received_at(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("received_at must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise ValueError("received_at must include timezone")
    return parsed.astimezone(UTC)


def _dedupe_id(body: dict[str, Any]) -> str | None:
    """The id this record would dedupe under, or None when it cannot be parsed."""
    if body.get("channel") == "dashboard":
        return _nonblank(body.get("action_id"))
    raw = body.get("payload")
    payload = raw if isinstance(raw, dict) else body
    direct = (
        _nonblank(payload.get("provider_msg_id"))
        or _nonblank(payload.get("message_id"))
        or _nonblank(body.get("action_id"))
    )
    if direct:
        return direct
    try:
        prepared = whatsapp_event_body(body)
    except Exception:
        return None
    if not isinstance(prepared, dict):
        return None
    return _nonblank(prepared.get("provider_msg_id")) or _nonblank(prepared.get("message_id"))


def _log_not_owned(kind: str) -> None:
    """One line for an event this stage must not act on. No number and no body."""

    log(
        logger,
        logging.INFO,
        f"inbound.ignored reason=not_owned kind={kind}",
        outcome="ignored",
        count=1,
    )


def _status_has_one_waiting(body: dict[str, Any], dependencies: InboundDependencies) -> bool:
    """True when any status recipient has exactly one waiting engagement."""

    for _wamid, recipient in whatsapp_status_ids(body):
        if len(dependencies.engagements.for_address("whatsapp", recipient)) == 1:
            return True
    return False


def _unowned_kind(
    message: NormalizedMessage,
    context_id: str | None,
    dependencies: InboundDependencies,
) -> str | None:
    """Kind token when this stage must ignore the message before any write.

    A registered sender's opt-out is owned: the existing path records it.
    Exact JOIN is owned by the sandbox path, including an unknown number.
    A quote that misses, or a reply with no quote, is owned when exactly one
    waiting engagement matches the sender. That is the case where both stages
    act if both have that engagement. Anything else writes nothing.
    """

    if is_join(message.text):
        return None
    if is_audience_join(message.text) and dependencies.audience_join_enabled:
        return None
    if is_opt_out(message.text, extra=_opt_out_extra()):
        if dependencies.registry is None:
            return None
        if dependencies.registry.resolve_sender(message.sender).unknown:
            return "opt_out"
        return None
    if context_id and dependencies.engagements.correlate(context_id) is not None:
        return None
    if context_id and dependencies.reroutes is not None:
        if dependencies.reroutes.lookup(context_id) is not None:
            return None
    if context_id and dependencies.roll_calls is not None:
        roll_call = dependencies.roll_calls.lookup(context_id)
        if roll_call is not None:
            return None
    # EUM/Meta id translation can fail for a quoted one-way roll-call reply.
    # Allow an unquoted resident reply only when both the sender's registered
    # contact and its active roll-call are unambiguous; otherwise fail closed.
    if dependencies.registry is not None and dependencies.roll_calls is not None:
        resident_ids = {
            (match.tenant_id, match.contact_id)
            for match in dependencies.registry.resolve_sender(message.sender).matches
            if match.role == "resident"
        }
        if len(resident_ids) == 1:
            tenant_id, contact_id = next(iter(resident_ids))
            matcher = getattr(dependencies.roll_calls, "pending_matches", None)
            if callable(matcher) and len(matcher(tenant_id, contact_id)) == 1:
                return None
    waiting = dependencies.engagements.for_address(message.channel, message.sender)
    if len(waiting) == 1:
        return None
    if message.media or message.type != "text":
        return "media"
    if context_id:
        return "button"
    return "text"


def _record_whatsapp_status(body: dict[str, Any], dependencies: InboundDependencies) -> None:
    """Store the status wamid on OUTMSG# when one engagement is waiting.

    A status event does not resume. ``statuses[].id`` is the Meta wamid the
    reply's ``context.id`` will quote. ``SendWhatsAppMessage`` ``messageId``
    is a different id, so the quote misses unless this row exists.
    """

    for wamid, recipient in whatsapp_status_ids(body):
        matches = dependencies.engagements.for_address("whatsapp", recipient)
        if len(matches) != 1:
            continue
        try:
            dependencies.engagements.register_outbound(wamid, matches[0])
        except ValueError:
            continue


def _release(dedupe: MessageDedupePort, message_id: str) -> None:
    """Let a retried record run again after a failure before completion."""
    try:
        dedupe.forget(message_id)
    except Exception:
        log(
            logger,
            logging.WARNING,
            f"Could not release dedupe id={message_id} for retry",
            outcome="error",
            count=1,
        )


def _handle_reroute_reply(
    message: Any, context_id: str, dependencies: InboundDependencies
) -> str | None:
    """Acknowledge a quoted ``On my way`` tap through the channel router.

    The reroute remains a one-way send: there is no engagement, task token,
    callback, or execution resume. The sender must own the exact contact that
    received the reroute.
    """

    correlation = dependencies.reroutes.lookup(context_id)
    if correlation is None:
        return None
    text_value = getattr(message, "text", None)
    if not isinstance(text_value, str) or " ".join(text_value.casefold().split()) not in {
        "on my way",
        "on_my_way",
    }:
        return None
    if dependencies.registry is None:
        return "ignored"
    owns_contact = any(
        match.tenant_id == correlation["tenant_id"]
        and match.contact_id == correlation["contact_id"]
        and match.role == "driver"
        for match in dependencies.registry.resolve_sender(message.sender).matches
    )
    if not owns_contact:
        return "ignored"
    if dependencies.channel_router is None:
        raise RuntimeError("CHANNEL_ROUTER_FUNCTION_NAME is required for reroute acknowledgement")
    function_name = os.environ.get("CHANNEL_ROUTER_FUNCTION_NAME", "").strip()
    if not function_name:
        raise RuntimeError("CHANNEL_ROUTER_FUNCTION_NAME is required for reroute acknowledgement")
    response = dependencies.channel_router.invoke(
        FunctionName=function_name,
        InvocationType="RequestResponse",
        Payload=json.dumps(
            {
                "step_name": "EngagementSendOneWay",
                "tenant_id": correlation["tenant_id"],
                "incident_id": correlation["incident_id"],
                "role": "driver",
                "message": "driver_ack",
                "channel": "whatsapp",
                "facts": {
                    "answer": "On my way",
                    "shipment_id": correlation["shipment_id"],
                    "contact_id": correlation["contact_id"],
                },
                "dedupe_key": (
                    f"{correlation['incident_id']}:reroute_ack:{correlation['contact_id']}"
                ),
            },
            separators=(",", ":"),
        ).encode(),
    )
    status_code = response.get("StatusCode", 0)
    if status_code != 200 or response.get("FunctionError"):
        raise RuntimeError("channel router invocation failed for reroute acknowledgement")
    payload = response.get("Payload")
    if payload is not None:
        result = json.loads(payload.read())
        if not isinstance(result, dict) or result.get("status") not in {
            "sent",
            "simulated",
            "skipped",
        }:
            raise RuntimeError("channel router did not acknowledge the reroute reply")
    return "reroute_ack"


def _record_roll_call_reply(
    message: Any, context_id: str, dependencies: InboundDependencies
) -> str | None:
    """Record a quoted, or uniquely correlated unquoted, resident reply.

    EUM's send response exposes its message id while a reply quotes Meta's
    wamid. Exact correlation is preferred. On a miss, fallback uses the
    registered sender only when it maps to one resident contact with exactly
    one active pending roll call. Shared-number/multi-incident ambiguity is
    ignored. A task token is never resumed.
    """

    from oerf.platform.channels.roll_call_correlation import safety_intent

    if dependencies.registry is None or dependencies.roll_calls is None:
        return None
    resolution = dependencies.registry.resolve_sender(message.sender)
    correlation = dependencies.roll_calls.lookup(context_id) if context_id else None
    # S2: the pack declares the answer role and the message names on the
    # correlation row. Fall back to the fire defaults when a row predates it.
    reply = correlation.get("reply") if isinstance(correlation, dict) else None
    reply = reply if isinstance(reply, dict) else {}
    raw_text = getattr(message, "text", None)
    if correlation is not None and reply.get("kind") == "security":
        # K29: a security roll-call reply is recorded on the timeline and, on
        # "Need help", escalated. It never touches the resident aggregate.
        addressed = any(
            match.tenant_id == correlation["tenant_id"]
            and match.contact_id == correlation["recipient_id"]
            and match.role == str(reply.get("answer_role") or "security")
            for match in resolution.matches
        )
        if not addressed:
            return "ignored"
        return _record_security_reply(correlation, raw_text, dependencies, reply)
    answer_role = str(reply.get("answer_role") or "resident")
    if correlation is not None:
        owns_recipient = any(
            match.tenant_id == correlation["tenant_id"]
            and match.contact_id == correlation["recipient_id"]
            and match.role == answer_role
            for match in resolution.matches
        )
        if not owns_recipient:
            return "ignored"
    else:
        # Try the resident answer role first, then the security role, so a guard
        # whose quoted wamid did not match still gets through (P5).
        status, correlation = _fallback_correlation(
            resolution, dependencies, answer_role, context_id
        )
        if status == "none" and answer_role != "security":
            status, correlation = _fallback_correlation(
                resolution, dependencies, "security", context_id
            )
        if status == "ignored":
            return "ignored"
        if status == "none" or correlation is None:
            return None
        reply = correlation.get("reply") if isinstance(correlation, dict) else None
        reply = reply if isinstance(reply, dict) else {}
        if reply.get("kind") == "security":
            return _record_security_reply(
                correlation, getattr(message, "text", None), dependencies, reply
            )
        answer_role = str(reply.get("answer_role") or "resident")

    raw_text = getattr(message, "text", None)
    intent = safety_intent(raw_text)
    safe_words = reply.get("safe_words")
    if intent == "unclear" and isinstance(raw_text, str) and isinstance(safe_words, list):
        folded = " ".join(raw_text.strip().casefold().replace("_", " ").split())
        configured = {
            " ".join(word.strip().casefold().replace("_", " ").split())
            for word in safe_words
            if isinstance(word, str) and word.strip()
        }
        if folded in configured:
            intent = "im_safe"
    recorded = dependencies.roll_calls.record_response(
        correlation["tenant_id"],
        correlation["incident_id"],
        correlation["broadcast_id"],
        correlation["recipient_id"],
        {"intent": intent},
    )
    if recorded and intent in {"im_safe", "need_help"}:
        _acknowledge_resident_reply(correlation, intent, dependencies, reply)
    if intent == "need_help" and recorded:
        _alert_security_on_help(correlation, message, dependencies, reply)
    if intent == "unclear":
        return "roll_call_unclear"
    return "roll_call" if recorded else "roll_call_duplicate"


def _one_way_notify(
    dependencies: InboundDependencies,
    *,
    tenant_id: str,
    incident_id: str,
    role: str,
    message: str,
    facts: dict[str, Any],
    dedupe_key: str,
    domain: str = "",
) -> None:
    """Best-effort one-way WhatsApp send through the channel router.

    Used for roll-call acknowledgements and notices. Resident acknowledgements
    (``resident_ack``, ``resident_help_ack``) go as session text; the security
    notices (``security_help``, ``security_escalation``, ``all_clear_security``)
    use their approved Meta templates. A missing router or a send error is
    logged and never fails the inbound record.
    """

    if dependencies.channel_router is None:
        return
    function_name = os.environ.get("CHANNEL_ROUTER_FUNCTION_NAME", "").strip()
    if not function_name:
        return
    payload: dict[str, Any] = {
        "step_name": "EngagementSendOneWay",
        "tenant_id": tenant_id,
        "incident_id": incident_id,
        "role": role,
        "message": message,
        "channel": "whatsapp",
        "facts": facts,
        "dedupe_key": dedupe_key,
    }
    if domain:
        payload["domain"] = domain
    try:
        dependencies.channel_router.invoke(
            FunctionName=function_name,
            InvocationType="Event",
            Payload=json.dumps(payload, separators=(",", ":")).encode(),
        )
    except Exception:  # noqa: BLE001 - best-effort, never blocks the inbound record
        log(logger, logging.WARNING, "one-way notify failed", outcome="error")


def _acknowledge_resident_reply(
    correlation: dict[str, Any],
    intent: str,
    dependencies: InboundDependencies,
    reply: dict[str, Any] | None = None,
) -> None:
    """Reply to the resident on WhatsApp after a recorded SAFE/HELP answer.

    The answer role and the logical message names come from the pack's reply
    block (S2), falling back to the fire defaults when the row predates it.
    """

    reply = reply or {}
    building_name = correlation.get("building_name", "")
    domain = correlation.get("domain", "")
    role = str(reply.get("answer_role") or "resident")
    if intent == "need_help":
        message = str(reply.get("help_ack_message") or "resident_help_ack")
        facts: dict[str, Any] = {
            "contact_id": correlation["recipient_id"],
            "emergency_number": correlation.get("emergency_number", ""),
            "building_name": building_name,
        }
    else:
        message = str(reply.get("ack_message") or "resident_ack")
        facts = {
            "contact_id": correlation["recipient_id"],
            "answer": "safe",
            "building_name": building_name,
        }
    _one_way_notify(
        dependencies,
        tenant_id=correlation["tenant_id"],
        incident_id=correlation["incident_id"],
        role=role,
        message=message,
        facts=facts,
        dedupe_key=(
            f"{correlation['incident_id']}:ack:{correlation['recipient_id']}:{intent}"
        ),
        domain=domain,
    )


def _send_sandbox_join_ack(
    message: NormalizedMessage,
    joined: JoinResult,
    dependencies: InboundDependencies,
) -> None:
    """Best-effort WhatsApp reply after sandbox JOIN. Inbound never fails on send errors."""

    logical = sandbox_join_ack_message(joined)
    if logical is None or dependencies.registry is None:
        return
    if dependencies.channel_router is None:
        return
    function_name = os.environ.get("CHANNEL_ROUTER_FUNCTION_NAME", "").strip()
    if not function_name:
        return
    facts = sandbox_join_ack_facts(joined)
    contact_id = facts.get("contact_id")
    try:
        if contact_id:
            dependencies.channel_router.invoke(
                FunctionName=function_name,
                InvocationType="Event",
                Payload=json.dumps(
                    {
                        "step_name": "EngagementSendOneWay",
                        "tenant_id": SANDBOX_TENANT,
                        "incident_id": SANDBOX_JOIN_INCIDENT,
                        "role": "driver",
                        "message": logical,
                        "channel": "whatsapp",
                        "facts": facts,
                        "dedupe_key": f"sandbox-join:{message.provider_msg_id}",
                    },
                    separators=(",", ":"),
                ).encode(),
            )
            return
        from oerf.platform.channels.templates import MissingTemplate, render_message
        from oerf.platform.storage.dynamo import canonical_e164, required_text
        from oerf.platform.tenancy.config_resolver import find_repo_root
        from oerf.platform.tenancy.published import catalog_for

        catalog_path = find_repo_root() / "domains" / "cold_chain_excursion" / "messages.json"
        file_messages = json.loads(catalog_path.read_text(encoding="utf-8"))["messages"]
        try:
            messages = catalog_for(SANDBOX_TENANT, {}, domain="cold_chain_excursion")
        except Exception:
            messages = file_messages
        else:
            messages = {**file_messages, **messages}
        try:
            body = render_message(messages, logical, "whatsapp", {})
        except MissingTemplate:
            body = render_message(file_messages, logical, "whatsapp", {})
        recipient = canonical_e164(required_text(message.sender, "sender"))
        dependencies.channel_router.invoke(
            FunctionName=function_name,
            InvocationType="Event",
            Payload=json.dumps(
                {
                    "tenant_id": SANDBOX_TENANT,
                    "incident_id": SANDBOX_JOIN_INCIDENT,
                    "recipient_phone": recipient,
                    "message": body,
                    "channel_priority": ["WHATSAPP"],
                },
                separators=(",", ":"),
            ).encode(),
        )
    except Exception as exc:
        log(
            logger,
            logging.WARNING,
            "Sandbox join acknowledgement was not sent",
            outcome="sandbox_ack_failed",
            count=1,
            error_type=type(exc).__name__,
        )


def _send_audience_join_ack(
    message: NormalizedMessage,
    audience: AudienceResult,
    dependencies: InboundDependencies,
) -> None:
    """Best-effort WhatsApp reply after JOIN DRIVER. Inbound never fails on send errors."""

    logical = audience_join_ack_message(audience)
    if logical is None or dependencies.registry is None:
        return
    if dependencies.channel_router is None:
        return
    function_name = os.environ.get("CHANNEL_ROUTER_FUNCTION_NAME", "").strip()
    if not function_name:
        return
    tenant_id = audience_tenant()
    facts = audience_join_ack_facts(
        audience,
        registry=dependencies.registry,
        sender=message.sender,
    )
    contact_id = facts.get("contact_id")
    try:
        if contact_id:
            dependencies.channel_router.invoke(
                FunctionName=function_name,
                InvocationType="Event",
                Payload=json.dumps(
                    {
                        "step_name": "EngagementSendOneWay",
                        "tenant_id": tenant_id,
                        "incident_id": AUDIENCE_JOIN_INCIDENT,
                        "role": "driver",
                        "message": logical,
                        "channel": "whatsapp",
                        "facts": facts,
                        "dedupe_key": f"audience-join:{message.provider_msg_id}",
                    },
                    separators=(",", ":"),
                ).encode(),
            )
            return
        from oerf.platform.channels.templates import MissingTemplate, render_message
        from oerf.platform.storage.dynamo import canonical_e164, required_text
        from oerf.platform.tenancy.config_resolver import find_repo_root
        from oerf.platform.tenancy.published import catalog_for

        catalog_path = find_repo_root() / "domains" / "cold_chain_excursion" / "messages.json"
        file_messages = json.loads(catalog_path.read_text(encoding="utf-8"))["messages"]
        try:
            messages = catalog_for(tenant_id, {}, domain="cold_chain_excursion")
        except Exception:
            messages = file_messages
        else:
            messages = {**file_messages, **messages}
        try:
            body = render_message(messages, logical, "whatsapp", {})
        except MissingTemplate:
            body = render_message(file_messages, logical, "whatsapp", {})
        recipient = canonical_e164(required_text(message.sender, "sender"))
        dependencies.channel_router.invoke(
            FunctionName=function_name,
            InvocationType="Event",
            Payload=json.dumps(
                {
                    "tenant_id": tenant_id,
                    "incident_id": AUDIENCE_JOIN_INCIDENT,
                    "recipient_phone": recipient,
                    "message": body,
                    "channel_priority": ["WHATSAPP"],
                },
                separators=(",", ":"),
            ).encode(),
        )
    except Exception as exc:
        log(
            logger,
            logging.WARNING,
            "Audience join acknowledgement was not sent",
            outcome="audience_ack_failed",
            count=1,
            error_type=type(exc).__name__,
        )


def _fallback_correlation(
    resolution: Any, dependencies: InboundDependencies, answer_role: str, context_id: str
) -> tuple[str, dict[str, Any] | None]:
    """Resolve one active pending roll call for a quoted-but-unindexed reply (P5).

    Mirrors the resident fallback: accept only when the sender maps to exactly
    one registered ``answer_role`` contact with exactly one active pending roll
    call. Returns ``("ok", correlation)``, ``("ignored", None)`` for an
    ambiguous/mismatched sender, or ``("none", None)`` to keep falling through.
    The security role uses the same rule.
    """

    owners = {
        (match.tenant_id, match.contact_id)
        for match in resolution.matches
        if match.role == answer_role
    }
    if len(owners) != 1:
        if not owners:
            return ("none", None)
        return ("ignored" if context_id else "none", None)
    matcher = getattr(dependencies.roll_calls, "pending_matches", None)
    if not callable(matcher):
        return ("none", None)
    tenant_id, recipient_id = next(iter(owners))
    candidates = matcher(tenant_id, recipient_id)
    if len(candidates) > 1:
        return ("ignored", None)
    if not candidates:
        return ("none", None)
    return ("ok", candidates[0])


def _record_security_reply(
    correlation: dict[str, Any],
    raw_text: Any,
    dependencies: InboundDependencies,
    reply: dict[str, Any],
) -> str:
    """Record a security roll-call reply on the incident timeline (K29).

    A security "Need help" escalates to the pack's security-help role via a
    one-way notice; an "Area clear" is logged as an acknowledgement. The reply
    is never written to the resident roll-call aggregate, so it cannot satisfy
    resident accountability.
    """

    from oerf.platform.channels.roll_call_correlation import security_intent

    intent = security_intent(raw_text if isinstance(raw_text, str) else None)
    if intent == "unclear":
        return "roll_call_unclear"
    incident_id = str(correlation.get("incident_id") or "")
    tenant_id = str(correlation.get("tenant_id") or "")
    recipient_id = str(correlation.get("recipient_id") or "")
    store = dependencies.roll_calls
    recorder = getattr(store, "record_response", None) if store is not None else None
    if not callable(recorder) or not recorder(
        tenant_id,
        incident_id,
        str(correlation.get("broadcast_id") or "security-roll-call"),
        recipient_id,
        {"intent": intent},
    ):
        return "roll_call_duplicate" if callable(recorder) else "roll_call_unrecorded"
    guard = (
        str(correlation.get("resident_label") or "").strip()
        or str(correlation.get("recipient_id") or "a guard")
    )
    answer = "help" if intent == "need_help" else "clear"
    _one_way_notify(
        dependencies,
        tenant_id=tenant_id,
        incident_id=incident_id,
        role=str(reply.get("answer_role") or "security"),
        message=str(reply.get("ack_message") or "security_ack"),
        facts={
            "contact_id": correlation.get("recipient_id", ""),
            "answer": answer,
            "building_name": correlation.get("building_name", ""),
        },
        dedupe_key=f"{incident_id}:security-ack:{correlation.get('recipient_id', '')}:{intent}",
        domain=correlation.get("domain", ""),
    )
    if intent == "need_help":
        _one_way_notify(
            dependencies,
            tenant_id=tenant_id,
            incident_id=incident_id,
            role=str(reply.get("notify_role") or "facility_manager"),
            message=str(reply.get("help_message") or "security_help"),
            facts={
                "answer": "need_help",
                "building_name": correlation.get("building_name", ""),
                "resident": guard,
            },
            dedupe_key=f"{incident_id}:security-help:{correlation.get('recipient_id', '')}",
            domain=correlation.get("domain", ""),
        )
        noted = _note_incident(
            dependencies,
            tenant_id,
            incident_id,
            f"security roll call: {guard} asked for help",
        )
        return "roll_call_note_failed" if not noted else "roll_call"
    noted = _note_incident(
        dependencies,
        tenant_id,
        incident_id,
        f"security roll call: {guard} reported area clear",
    )
    return "roll_call_note_failed" if not noted else "roll_call"


def _note_incident(
    dependencies: InboundDependencies, tenant_id: str, incident_id: str, reason: str
) -> bool:
    """Record a best-effort incident-timeline note; false when unavailable."""

    if dependencies.incidents is None or not tenant_id or not incident_id:
        return False
    recorder = getattr(dependencies.incidents, "record_note", None)
    if not callable(recorder):
        return False
    try:
        return bool(recorder(tenant_id, incident_id, reason))
    except Exception:  # noqa: BLE001 - report failure; never fail inbound delivery
        log(logger, logging.WARNING, "incident note failed", outcome="error")
        return False


def _alert_security_on_help(
    correlation: dict[str, Any],
    message: Any,
    dependencies: InboundDependencies,
    reply: dict[str, Any] | None = None,
) -> None:
    """Send a one-way help notice as soon as a resident asks for help.

    Best-effort: a missing router or a send error never fails the inbound
    record. No task token is created; this is a one-way notice to security.
    The notify role and the message name come from the pack's reply block (S2),
    falling back to the fire defaults. The resident's label is included so
    security knows who needs help.
    """

    reply = reply or {}
    role = str(reply.get("notify_role") or "security")
    message_name = str(reply.get("help_message") or "security_help")
    resident = (
        str(correlation.get("resident_label") or "").strip()
        or str(correlation.get("recipient_id") or "a resident")
    )
    _one_way_notify(
        dependencies,
        tenant_id=correlation["tenant_id"],
        incident_id=correlation["incident_id"],
        role=role,
        message=message_name,
        facts={
            "answer": "need_help",
            "building_name": correlation.get("building_name", ""),
            "resident": resident,
        },
        dedupe_key=f"{correlation['incident_id']}:help:{correlation['recipient_id']}",
        domain=correlation.get("domain", ""),
    )


def _nonblank(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


_LATE_TOKEN = frozenset({"TaskDoesNotExist", "InvalidToken", "TaskTimedOut"})


def _error_code(exc: BaseException) -> str | None:
    response = exc.response if isinstance(exc, ClientError) else getattr(exc, "response", None)
    error = response.get("Error", {}) if isinstance(response, Mapping) else {}
    code = error.get("Code") if isinstance(error, Mapping) else None
    return code if isinstance(code, str) and code.strip() else None


def _transient_callback(exc: BaseException) -> bool:
    """Throttling and other transient SendTaskSuccess errors are retried."""

    code = _error_code(exc)
    if code in _THROTTLE_CODES:
        return True
    response = exc.response if isinstance(exc, ClientError) else getattr(exc, "response", None)
    meta = response.get("ResponseMetadata", {}) if isinstance(response, Mapping) else {}
    status = meta.get("HTTPStatusCode") if isinstance(meta, Mapping) else None
    if status == 429 or (isinstance(status, int) and status >= 500):
        return True
    if isinstance(status, int) and 400 <= status < 500:
        return False
    if code:
        return False
    return True


def configure_dependencies(dependencies: InboundDependencies | None) -> None:
    """Install injected dependencies for tests/local runs; None restores AWS setup."""
    global _dependencies
    _dependencies = dependencies
