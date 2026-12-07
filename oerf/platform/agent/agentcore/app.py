"""AgentCore runtime for the OERF decision-support advisory (OERF-206).

The runtime is invoked by the Interpret step when context ``agentcore:enabled``
is true. It reads the incident and the tenant tables with a read-only role and
returns an advisory. It writes nothing, sends nothing, and holds no task token.

``POST /invocations`` accepts ``tenant_id``, ``incident_id``, ``task``,
``inputs``, and ``trace_id``. It never echoes them. The response is either an
advisory (``{"status": "advisory", "fallback": false, ...}``) or the documented
fallback (``{"status": "placeholder", "fallback": true}``); a caller always
keeps its deterministic path either way.
"""

from __future__ import annotations

import json
import logging
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from oerf.platform.agent.agentcore.decision import (
    Advisory,
    DynamoIncidentReader,
    IncidentMissing,
    IncidentReader,
    TenantMismatch,
    advise,
    policy_for,
    resolve_config,
)
from oerf.platform.evidence.policy import dynamo_readers
from oerf.platform.observability.logging import get_logger, log

logger = get_logger(__name__)
logger.setLevel(logging.INFO)

_ENVELOPE = ("tenant_id", "incident_id", "task", "inputs", "trace_id")
_PLACEHOLDER: dict[str, object] = {"status": "placeholder", "fallback": True}
_PORT = 8080
_MAX_BODY_BYTES = 64 * 1024
#: The only task that returns a classifier proposal. Everything else is advisory.
_INTERPRET_TASK = "interpret"

_client: Any = None
_incidents: IncidentReader | None = None


def handle(event: object) -> dict[str, object]:
    """Read one incident and return an advisory, or the documented fallback.

    Anything unrecognized, unavailable, or inconsistent returns the fallback:
    the caller's deterministic path then owns the decision. No error message
    echoes the body. ``task=interpret`` (OERF-211) is the one other path: it
    returns the bounded classifier proposal, or the same fallback.
    """

    envelope = _envelope(event)
    if envelope is None:
        return dict(_PLACEHOLDER)
    task = event.get("task") if isinstance(event, dict) else None
    if task == _INTERPRET_TASK:
        return _interpret(event)
    try:
        return _advisory(envelope)
    except (IncidentMissing, TenantMismatch):
        log(
            logger,
            logging.WARNING,
            f"agent advisory refused for incident {envelope['incident_id']}",
            tenant_id=envelope["tenant_id"],
            incident_id=envelope["incident_id"],
            outcome="refused",
            count=1,
        )
    except Exception:  # noqa: BLE001 - the runtime never 500s a calling workflow
        log(
            logger,
            logging.ERROR,
            f"agent advisory failed for incident {envelope['incident_id']}",
            tenant_id=envelope["tenant_id"],
            incident_id=envelope["incident_id"],
            outcome="error",
            count=1,
        )
    return dict(_PLACEHOLDER)


def _interpret(event: dict[str, object]) -> dict[str, object]:
    """Return the bounded classifier proposal, or the documented fallback.

    The nested ``proposal`` carries no ``valid`` flag: the Interpret caller
    validates it and owns ``response.intent`` and ``response.valid``. The reply
    text is used here and never logged, traced, or echoed.
    """

    from oerf.platform.agent.agentcore import classifier

    inputs = event.get("inputs")
    reply_text = inputs.get("reply_text") if isinstance(inputs, dict) else None
    if not isinstance(reply_text, str) or not reply_text.strip():
        return dict(_PLACEHOLDER)
    question_prompt = inputs.get("question_prompt") if isinstance(inputs, dict) else None
    if not isinstance(question_prompt, str) or not question_prompt.strip():
        question_prompt = None
    tenant_id = str(event.get("tenant_id", ""))
    domain = event.get("domain")
    if not isinstance(domain, str) or not domain.strip():
        return dict(_PLACEHOLDER)
    try:
        policy = _interpret_policy(tenant_id, domain.strip())
        agent = classifier.build_agent()
        proposal = classifier.classify_reply(
            reply_text,
            policy=policy,
            agent=agent,
            question_prompt=question_prompt,
        )
    except Exception:  # noqa: BLE001 - a classifier failure is the fallback
        log(
            logger,
            logging.ERROR,
            f"classifier failed for incident {event.get('incident_id', '')}",
            tenant_id=tenant_id,
            incident_id=str(event.get("incident_id", "")),
            outcome="error",
            count=1,
        )
        return dict(_PLACEHOLDER)
    if proposal is None:
        return dict(_PLACEHOLDER)
    return {"status": "proposal", "fallback": False, "proposal": proposal}


def _interpret_policy(tenant_id: str, domain: str) -> Any:
    """The tenant's evidence policy, so only a catalog-known code survives.

    Any read or resolution failure degrades to a policy with an empty catalog:
    a fault-code proposal then fails closed, and a proposal with no code still
    works. Nothing here raises.
    """

    from oerf.platform.agent.agentcore.decision import policy_for
    from oerf.platform.evidence.policy import FALLBACK_MIN_CONFIDENCE, EvidencePolicy

    _, client = _readers()
    tenant_table = os.environ.get("TENANT_TABLE_NAME", "")
    if not tenant_table or client is None:
        # No catalog to read: the policy knows no code, so a code proposal
        # fails closed rather than advancing on an unverified extraction.
        return EvidencePolicy(tenant_id=tenant_id, min_confidence=FALLBACK_MIN_CONFIDENCE)
    try:
        tenant_reader, config_reader = dynamo_readers(client, tenant_table)
        return policy_for(tenant_id, domain, tenant=tenant_reader, config=config_reader)
    except Exception:  # noqa: BLE001 - an unreadable catalog is an empty catalog
        log(
            logger,
            logging.WARNING,
            f"tenant {tenant_id} evidence policy unreadable",
            tenant_id=tenant_id,
            outcome="unavailable",
            count=1,
        )
        return EvidencePolicy(tenant_id=tenant_id, min_confidence=FALLBACK_MIN_CONFIDENCE)


def _advisory(envelope: dict[str, str]) -> dict[str, object]:
    """Build the advisory for one validated envelope."""

    reader, client = _readers()
    incident_table = os.environ.get("INCIDENT_TABLE_NAME", "")
    tenant_table = os.environ.get("TENANT_TABLE_NAME", "")
    if not incident_table:
        raise IncidentMissing("INCIDENT_TABLE_NAME is not configured")
    if client is None and reader is None:
        return dict(_PLACEHOLDER)

    stored = (reader or DynamoIncidentReader(client, incident_table)).incident(
        envelope["tenant_id"], envelope["incident_id"]
    )
    if stored is None:
        raise IncidentMissing(f"incident {envelope['incident_id']} does not exist")

    # The stored row owns the tenant. The envelope only names it.
    if str(stored.get("tenant_id", "")) != envelope["tenant_id"]:
        raise TenantMismatch("the envelope tenant does not own that incident")

    readable = tenant_table and client is not None
    tenant_reader, config_reader = (
        dynamo_readers(client, tenant_table) if readable else (None, None)
    )
    domain = stored.get("domain")
    if not isinstance(domain, str) or not domain.strip():
        raise ValueError("stored incident has no domain")
    policy = policy_for(
        envelope["tenant_id"], domain, tenant=tenant_reader, config=config_reader
    )
    config = resolve_config(envelope["tenant_id"], domain, repository=config_reader)

    note = _model_note(stored, policy)
    advisory = advise(incident=stored, policy=policy, config=config, model_note=note)
    return _response(advisory)


def _response(advisory: Advisory) -> dict[str, object]:
    return advisory.to_event()


def _model_note(incident: dict[str, Any], policy: Any) -> str | None:
    """Ask the agent for one note, when the SDK is installed.

    The prompt carries the state, the reason token, and the verified fault
    codes only. An unverified code the model claims stays unverified, because
    ``decision.advise`` compares every note against the tenant catalog.
    """

    from oerf.platform.agent.agentcore import advisory as advisory_module

    evidence = incident.get("evidence_analysis")
    codes: list[str] = []
    if isinstance(evidence, dict):
        raw = evidence.get("fault_codes")
        if isinstance(raw, list):
            codes = [
                code for code in raw if isinstance(code, str) and policy.knows_fault_code(code)
            ]
    state = str(incident.get("state") or incident.get("status") or "UNKNOWN")
    reason = str(incident.get("reason") or "UNKNOWN")
    agent = advisory_module.build_agent()
    return advisory_module.note_for(state, reason, codes, agent=agent)


def _envelope(event: object) -> dict[str, str] | None:
    """Validate the invocation body, or return ``None`` for the fallback."""

    if not isinstance(event, dict):
        return None
    if not all(name in event for name in _ENVELOPE):
        return None
    tenant_id = event.get("tenant_id")
    incident_id = event.get("incident_id")
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        return None
    if not isinstance(incident_id, str) or not incident_id.strip():
        return None
    return {"tenant_id": tenant_id.strip(), "incident_id": incident_id.strip()}


def _readers() -> tuple[IncidentReader | None, Any]:
    """The injected readers, or the module client the runtime built."""

    return _incidents, _client


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path.split("?", 1)[0] != "/ping":
            self._send(404, {"status": "placeholder", "fallback": True})
            return
        self._send(200, {"status": "Healthy"})

    def do_POST(self) -> None:
        if self.path.split("?", 1)[0] != "/invocations":
            self._send(404, _PLACEHOLDER)
            return
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length < 0 or length > _MAX_BODY_BYTES:
            self._send(200, dict(_PLACEHOLDER))
            return
        raw = self.rfile.read(length) if length else b""
        try:
            event = json.loads(raw) if raw else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            event = {}
        self._send(200, handle(event))

    def log_message(self, fmt: str, *args: object) -> None:
        """Drop request logs. The body can carry tenant data."""

        return

    def _send(self, status: int, body: dict[str, object]) -> None:
        encoded = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


def serve(port: int = _PORT) -> None:
    """Build the read-only readers once, then listen for invocations."""

    global _client
    if os.environ.get("INCIDENT_TABLE_NAME"):
        import boto3

        _client = boto3.client("dynamodb")
    server = ThreadingHTTPServer(("0.0.0.0", port), _Handler)
    server.serve_forever()


if __name__ == "__main__":
    serve()
