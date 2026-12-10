"""Dashboard REST contract.

Incident reads come from the query port OERF-208 implements. Actions are
enqueued. This module does not change incident state and does not hold a
task token.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from jsonschema import Draft202012Validator

from oerf.platform.api.claims import (
    DEFAULT_ROLE,
    GROUPS_CLAIM,
    PLATFORM_ADMIN_GROUP,
    TENANT_CLAIM,
    parse_cognito_groups,
    resolve_role,
)
from oerf.platform.api.drivers import DriverRoster, DynamoDriverRoster
from oerf.platform.tenancy.config_errors import DomainNotFound
from oerf.platform.tenancy.config_resolver import ConfigInvalid, FileConfigRepository
from oerf.platform.tenancy.dynamo_config import DynamoConfigRepository
from oerf.platform.tenancy.lifecycle import delete_tenant_config, provision, reject_secrets
from oerf.platform.tenancy.publisher import ConfigPublisher
from oerf.platform.tenancy.schema_registry import require_domain_id
from oerf.platform.workflow import load_workflow

_ACTIONS = frozenset({"confirm_transfer", "pick_option", "cancel", "review_qa"})
_ACTION_FIELDS = frozenset(
    {"action", "action_id", "engagement_id", "option_id", "reason", "approved", "disposition"}
)
_ACTION_ROLES = frozenset({"platform_admin", "tenant_admin", "ops_user"})
_NEEDS_ENGAGEMENT = frozenset({"confirm_transfer", "pick_option"})
_CATALOGS = frozenset({"contacts", "facilities", "faultcodes"})
_ADMIN_ROLES = frozenset({PLATFORM_ADMIN_GROUP, "tenant_admin"})


class IncidentQuery(Protocol):
    def list_incidents(
        self,
        tenant_id: str,
        *,
        limit: int = 50,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Return one page of tenant-scoped incident summaries."""

    def get_incident(self, tenant_id: str, incident_id: str) -> dict[str, Any] | None:
        """Return one incident detail, or None when this tenant has no such row."""


class ActionQueue(Protocol):
    def send(self, *, body: dict[str, Any], dedup_id: str) -> bool:
        """Enqueue one action. A repeated dedup id does not add a second message."""


class CatalogStore(Protocol):
    def get(self, tenant_id: str, kind: str) -> dict[str, Any]:
        """Return the stored catalog document, or an empty document."""

    def put(self, tenant_id: str, kind: str, document: dict[str, Any]) -> None:
        """Replace the catalog document for one tenant."""


class AuditLog(Protocol):
    def record(self, event: dict[str, Any]) -> None: ...


@dataclass
class Principal:
    tenant_id: str | None
    role: str
    sub: str | None
    authenticated: bool


@dataclass
class DashboardServices:
    queries: IncidentQuery
    repository: DynamoConfigRepository | None = None
    publisher: ConfigPublisher | None = None
    catalog: CatalogStore | None = None
    queue: ActionQueue | None = None
    audits: AuditLog | None = None
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    cadence_schema: dict[str, Any] | None = None
    config_files: FileConfigRepository | None = None
    drivers: DriverRoster | None = None


class MemoryIncidentQuery:
    def __init__(self, incidents: list[dict[str, Any]]) -> None:
        self._incidents = incidents

    def list_incidents(
        self,
        tenant_id: str,
        *,
        limit: int = 50,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        rows = [item for item in self._incidents if item.get("tenant_id") == tenant_id]
        rows.sort(key=lambda item: str(item.get("incident_id")))
        start = 0
        if cursor:
            start = next(
                (
                    index + 1
                    for index, item in enumerate(rows)
                    if item.get("incident_id") == cursor
                ),
                len(rows),
            )
        size = min(max(limit, 1), 50)
        page = rows[start : start + size]
        next_cursor = page[-1]["incident_id"] if start + size < len(rows) and page else None
        return {"incidents": page, "next_cursor": next_cursor}

    def get_incident(self, tenant_id: str, incident_id: str) -> dict[str, Any] | None:
        for item in self._incidents:
            if item.get("tenant_id") == tenant_id and item.get("incident_id") == incident_id:
                return item
        return None


class MemoryActionQueue:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self._seen: set[str] = set()

    def send(self, *, body: dict[str, Any], dedup_id: str) -> bool:
        fresh = dedup_id not in self._seen
        self._seen.add(dedup_id)
        if fresh:
            self.messages.append(body)
        return fresh


class MemoryCatalog:
    def __init__(self) -> None:
        self.documents: dict[tuple[str, str], dict[str, Any]] = {}

    def get(self, tenant_id: str, kind: str) -> dict[str, Any]:
        return dict(self.documents.get((tenant_id, kind), {}))

    def put(self, tenant_id: str, kind: str, document: dict[str, Any]) -> None:
        self.documents[(tenant_id, kind)] = dict(document)


class MemoryAuditLog:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def record(self, event: dict[str, Any]) -> None:
        self.events.append(dict(event))


def principal_from_event(event: dict[str, Any]) -> Principal:
    """Read Cognito claims. A tenant in the URL is not a claim."""

    authorizer = event.get("requestContext", {}).get("authorizer", {})
    claims = authorizer.get("claims") or authorizer.get("jwt", {}).get("claims") or {}
    if not claims and authorizer.get("tenant_id"):
        claims = authorizer
    if not claims:
        return Principal(None, DEFAULT_ROLE, None, False)
    groups = parse_cognito_groups(claims.get(GROUPS_CLAIM))
    tenant = claims.get(TENANT_CLAIM) or claims.get("tenant_id")
    return Principal(
        tenant_id=str(tenant).strip() if tenant else None,
        role=resolve_role(groups),
        sub=claims.get("sub"),
        authenticated=True,
    )


def dispatch(
    method: str,
    path: str,
    principal: Principal,
    body: dict[str, Any] | None,
    services: DashboardServices,
    *,
    idempotency_key: str | None = None,
    limit: int = 50,
    cursor: str | None = None,
    domain: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Route one authorized dashboard call. Returns the status and JSON body."""

    if not principal.authenticated:
        return 401, {"error": "unauthorized"}
    payload = body or {}
    if _conflicts(principal, payload.get("tenant_id")):
        return 403, {"error": "tenant_mismatch"}

    incident_id = _match(r"^/incidents/([^/]+)$", path)
    action_id = _match(r"^/incidents/([^/]+)/actions$", path)
    if method == "GET" and path == "/desk/metadata":
        return _desk_metadata(principal, services, requested_domain=domain)
    if method == "GET" and path == "/incidents":
        return _list(principal, services, limit=limit, cursor=cursor)
    if method == "GET" and path == "/drivers":
        return _drivers(principal, services)
    shipment_id = _match(r"^/shipments/([^/]+)/driver$", path)
    if method == "POST" and shipment_id:
        return _assign_driver(principal, shipment_id, payload, services)
    driver_id = _match(r"^/drivers/([^/]+)$", path)
    if method == "DELETE" and driver_id:
        return _remove_driver(principal, driver_id, services)
    if method == "GET" and incident_id and "/actions" not in path:
        return _detail(principal, incident_id, services)
    if method == "POST" and action_id:
        return _action(principal, action_id, payload, services, idempotency_key)
    if path.startswith("/admin/"):
        return _admin(method, path, principal, payload, services)
    return 404, {"error": "not_found"}


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """API Gateway proxy entry. Services are built from the environment."""

    principal = principal_from_event(event)
    raw = event.get("body") or "{}"
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        parsed = {}
    headers = {str(key).lower(): value for key, value in (event.get("headers") or {}).items()}
    query = event.get("queryStringParameters") or {}
    status, body = dispatch(
        str(event.get("httpMethod") or "GET"),
        str(event.get("path") or "/"),
        principal,
        parsed if isinstance(parsed, dict) else {},
        services_from_env(),
        idempotency_key=headers.get("idempotency-key"),
        limit=_limit(query.get("limit")),
        cursor=query.get("cursor"),
        domain=query.get("domain"),
    )
    return {
        "statusCode": status,
        "headers": _response_headers(),
        "body": json.dumps(body),
    }


def _response_headers() -> dict[str, str]:
    """CORS for the dashboard origin. A missing origin leaves the header off."""

    headers = {"Content-Type": "application/json"}
    origin = os.environ.get("DASHBOARD_ORIGIN", "").strip()
    if not origin or origin == "*":
        return headers
    headers["Access-Control-Allow-Origin"] = origin
    headers["Access-Control-Allow-Headers"] = "Content-Type,Authorization,Idempotency-Key"
    headers["Access-Control-Allow-Methods"] = "GET,POST,PUT,DELETE,OPTIONS"
    return headers


def services_from_env() -> DashboardServices:
    """Construct AWS-backed services when the lambda environment is configured."""

    import os

    import boto3

    from oerf.platform.api.queries import DynamoIncidentQuery, SqsActionQueue

    table = os.environ.get("INCIDENT_TABLE_NAME", "").strip()
    tenant_table = os.environ.get("TENANT_TABLE_NAME", "").strip()
    queue_url = (
        os.environ.get("INBOUND_QUEUE_URL", "").strip()
        or os.environ.get("ACTION_QUEUE_URL", "").strip()
    )
    if table:
        dynamodb = boto3.client("dynamodb")
        queries: IncidentQuery = DynamoIncidentQuery(
            dynamodb,
            table,
            tenant_table=tenant_table,
        )
    else:
        dynamodb = None
        queries = MemoryIncidentQuery([])
    queue = SqsActionQueue(boto3.client("sqs"), queue_url) if queue_url else None
    repository = (
        DynamoConfigRepository(dynamodb, tenant_table)
        if dynamodb is not None and tenant_table
        else None
    )
    publisher = ConfigPublisher(repository) if repository is not None else None
    routing_table = os.environ.get("ROUTING_TABLE_NAME", "").strip()
    roster = (
        DynamoDriverRoster(dynamodb, tenant_table, routing_table)
        if dynamodb is not None and tenant_table
        else None
    )
    return DashboardServices(
        queries=queries,
        queue=queue,
        repository=repository,
        publisher=publisher,
        drivers=roster,
    )


def _desk_metadata(
    principal: Principal,
    services: DashboardServices,
    *,
    requested_domain: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Resolve a subscribed pack and its effective settings (B4).

    A tenant may subscribe to more than one domain, so the response names every
    subscribed domain in ``domains`` and resolves one of them into ``domain``,
    ``pack``, ``desk``, ``schema`` and ``settings``. ``requested_domain`` (the
    desk's ``?domain=``) selects which; without it the first subscribed domain
    is used. The schema is the pack's ``domain_schema`` (``read_domain_schema``),
    not the legacy combined ``schema.json`` the fire pack does not ship.
    """

    denied = _need_tenant(principal)
    if denied:
        return denied
    tenant_id = principal.tenant_id or ""
    repository = services.repository
    store: Any = (
        repository
        if repository is not None
        else (services.config_files or FileConfigRepository())
    )
    try:
        domains = store.domains(tenant_id)
        if not domains:
            return 404, {"error": "domain_not_subscribed"}
        if requested_domain:
            domain = require_domain_id(requested_domain)
            if domain not in domains:
                return 404, {"error": "domain_not_subscribed"}
        else:
            domain = domains[0]
        pack = store.read_pack(domain)
        schema = store.read_domain_schema(domain)
        settings = _deep_merge(
            store.read_defaults(domain),
            store.read_tenant_config(tenant_id, domain),
        )
        desk = _desk_contract(pack, domain)
    except (ConfigInvalid, DomainNotFound, ValueError) as exc:
        return 503, {"error": "configuration_invalid", "message": str(exc)}
    body: dict[str, Any] = {
        "domain": domain,
        "domains": list(domains),
        "pack": pack,
        "desk": desk,
        "schema": schema,
    }
    # B3 #118: the effective settings may carry secrets-adjacent values, so only
    # a tenant admin (or platform admin) sees them. Another role gets labels and
    # states only.
    if principal.role in _ADMIN_ROLES:
        body["settings"] = settings
    return 200, body


def _desk_contract(pack: dict[str, Any], domain: str) -> dict[str, Any]:
    """Combine pack labels/units with workflow-owned stage and status metadata."""

    desk = dict(pack.get("desk", {}))
    workflow = load_workflow(domain)
    desk["stages"] = [{"id": stage.id, "label": stage.label} for stage in workflow.stages]
    desk["states"] = {
        status.state: {
            "label": status.label,
            "tone": status.tone,
            "stage": status.stage,
        }
        for status in workflow.statuses
    }
    return desk


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(merged.get(key), dict) and isinstance(value, dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _drivers(
    principal: Principal, services: DashboardServices
) -> tuple[int, dict[str, Any]]:
    denied = _need_tenant(principal)
    if denied:
        return denied
    if services.drivers is None:
        return 200, {"drivers": []}
    return 200, {"drivers": services.drivers.list_drivers(principal.tenant_id or "")}


def _assign_driver(
    principal: Principal,
    shipment_id: str,
    body: dict[str, Any],
    services: DashboardServices,
) -> tuple[int, dict[str, Any]]:
    denied = _need_tenant(principal)
    if denied:
        return denied
    if principal.role not in _ADMIN_ROLES:
        return 403, {"error": "forbidden"}
    contact_id = str(body.get("contact_id") or "").strip()
    if not contact_id or services.drivers is None:
        return 400, {"error": "invalid_driver"}
    if not services.drivers.assign(principal.tenant_id or "", shipment_id, contact_id):
        return 404, {"error": "not_found"}
    _audit(services, principal, principal.tenant_id or "", "assign_driver")
    return 200, {"shipment_id": shipment_id, "contact_id": contact_id}


def _remove_driver(
    principal: Principal, contact_id: str, services: DashboardServices
) -> tuple[int, dict[str, Any]]:
    denied = _need_tenant(principal)
    if denied:
        return denied
    if principal.role not in _ADMIN_ROLES:
        return 403, {"error": "forbidden"}
    if services.drivers is None or not services.drivers.remove(
        principal.tenant_id or "", contact_id
    ):
        return 403, {"error": "forbidden"}
    _audit(services, principal, principal.tenant_id or "", "remove_driver")
    return 200, {"removed": contact_id}


def _list(
    principal: Principal,
    services: DashboardServices,
    *,
    limit: int,
    cursor: str | None,
) -> tuple[int, dict[str, Any]]:
    denied = _need_tenant(principal)
    if denied:
        return denied
    page = services.queries.list_incidents(principal.tenant_id or "", limit=limit, cursor=cursor)
    rows = [_summary_row(item) for item in page["incidents"]]
    return 200, {"incidents": rows, "next_cursor": page.get("next_cursor")}


def _detail(
    principal: Principal, incident_id: str, services: DashboardServices
) -> tuple[int, dict[str, Any]]:
    denied = _need_tenant(principal)
    if denied:
        return denied
    item = services.queries.get_incident(principal.tenant_id or "", incident_id)
    if item is None:
        return 404, {"error": "not_found"}
    return 200, _detail_body(item)


def _action(
    principal: Principal,
    incident_id: str,
    body: dict[str, Any],
    services: DashboardServices,
    idempotency_key: str | None,
) -> tuple[int, dict[str, Any]]:
    denied = _need_tenant(principal)
    if denied:
        return denied
    if principal.role not in _ACTION_ROLES:
        return 403, {"error": "forbidden"}
    parsed = _action_body(body)
    if parsed and idempotency_key and idempotency_key != parsed["action_id"]:
        return 400, {"error": "invalid_body"}
    if parsed is None:
        return 400, {"error": "invalid_body"}
    if parsed["action"] == "review_qa" and principal.role not in {"platform_admin", "tenant_admin"}:
        return 403, {"error": "forbidden"}
    if services.queue is None:
        return 503, {"error": "queue_unavailable"}
    action_id = parsed["action_id"]
    # tenant_id + incident_id is the canonical incident key TENANT#{tid}#INC#{iid}.
    message = {
        "tenant_id": principal.tenant_id,
        "incident_id": incident_id,
        "engagement_id": parsed["engagement_id"],
        "channel": "dashboard",
        "provider_msg_id": None,
        "context_msg_id": None,
        "action_id": action_id,
        "action": parsed["action"],
        "option_id": parsed["option_id"],
        "user_id": principal.sub,
        "role": principal.role,
        "type": "text",
        "text": None,
        "media_ref": None,
        "received_at": services.clock().strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if parsed["action"] == "review_qa":
        message["approved"] = parsed["approved"]
        message["disposition"] = parsed["disposition"]
    try:
        services.queue.send(body=message, dedup_id=action_id)
    except Exception:
        return 503, {"error": "queue_unavailable"}
    return 202, {"action_id": action_id, "status": "queued"}


def _admin(
    method: str,
    path: str,
    principal: Principal,
    body: dict[str, Any],
    services: DashboardServices,
) -> tuple[int, dict[str, Any]]:
    if path == "/admin/tenants" and method == "GET":
        if principal.role != PLATFORM_ADMIN_GROUP:
            return 403, {"error": "forbidden"}
        if services.repository is None:
            return 200, {"tenants": []}
        return 200, {"tenants": sorted(services.repository.list_tenant_ids())}
    if path == "/admin/tenants" and method == "POST":
        if principal.role != PLATFORM_ADMIN_GROUP or services.repository is None:
            return 403, {"error": "forbidden"}
        tenant_id = str(body.get("tenant_id") or "").strip()
        domains = body.get("domains")
        if not tenant_id or not isinstance(domains, list) or not domains:
            return 400, {"error": "invalid_tenant"}
        try:
            reject_secrets(body)
            result = provision(
                services.repository,
                tenant_id,
                [str(item) for item in domains],
                actor=principal.sub or principal.role,
                publisher=services.publisher,
            )
        except (ConfigInvalid, DomainNotFound) as exc:
            return 400, {"error": "invalid_tenant", "message": str(exc)}
        _audit(services, principal, tenant_id, "register_tenant")
        return 201, {"tenant_id": result["tenant_id"], "domains": result["domains"]}

    tenant_id = _match(r"/admin/tenants/([^/]+)(?:/.*)?", path)
    if tenant_id is None:
        return 404, {"error": "not_found"}
    scoped = _admin_tenant(principal, tenant_id)
    if scoped is None:
        return 403, {"error": "forbidden"}
    if method == "DELETE" and path == f"/admin/tenants/{tenant_id}/config":
        if principal.role != PLATFORM_ADMIN_GROUP or services.repository is None:
            return 403, {"error": "forbidden"}
        deleted = delete_tenant_config(
            services.repository._client,
            services.repository._table,
            tenant_id,
        )
        _audit(services, principal, tenant_id, "delete_tenant_config")
        return 200, {"deleted_config_rows": deleted}

    catalog = _match(r"^/admin/tenants/[^/]+/(contacts|facilities|faultcodes)$", path)
    if catalog:
        return _catalog(method, scoped, catalog, body, services, principal)
    domain = _match(r"^/admin/tenants/[^/]+/domains/([^/]+)/config$", path)
    if domain and method == "GET":
        return _published(scoped, domain, services)
    if domain and method == "PUT":
        return _draft(scoped, domain, body, services, principal)
    if path.endswith("/config/validate") and method == "POST":
        domain_name = _match(r"^/admin/tenants/[^/]+/domains/([^/]+)/config/validate$", path)
        return _validate(scoped, domain_name, services)
    if path.endswith("/config/publish") and method == "POST":
        domain_name = _match(r"^/admin/tenants/[^/]+/domains/([^/]+)/config/publish$", path)
        return _publish(scoped, domain_name, principal, services)
    cadence_domain = _match(r"^/admin/tenants/[^/]+/domains/([^/]+)/cadence$", path)
    if cadence_domain:
        return _cadence(method, scoped, cadence_domain, body, services, principal)
    return 404, {"error": "not_found"}


def _catalog(
    method: str,
    tenant_id: str,
    kind: str,
    body: dict[str, Any],
    services: DashboardServices,
    principal: Principal,
) -> tuple[int, dict[str, Any]]:
    if kind not in _CATALOGS or services.catalog is None:
        return 404, {"error": "not_found"}
    if method == "GET":
        return 200, services.catalog.get(tenant_id, kind)
    if method != "PUT":
        return 404, {"error": "not_found"}
    if not isinstance(body, dict) or not body:
        return 400, {"error": "invalid_document"}
    services.catalog.put(tenant_id, kind, body)
    _audit(services, principal, tenant_id, f"put_{kind}")
    return 200, {"saved": kind}


def _published(
    tenant_id: str, domain: str, services: DashboardServices
) -> tuple[int, dict[str, Any]]:
    if services.repository is None:
        return 404, {"error": "not_found"}
    return 200, services.repository.read_tenant_config(tenant_id, domain)


def _draft(
    tenant_id: str,
    domain: str,
    body: dict[str, Any],
    services: DashboardServices,
    principal: Principal,
) -> tuple[int, dict[str, Any]]:
    if services.publisher is None:
        return 503, {"error": "publisher_unavailable"}
    services.publisher.save_draft(tenant_id, domain, body)
    _audit(services, principal, tenant_id, "save_draft")
    return 200, {"saved": "draft"}


def _validate(
    tenant_id: str, domain: str | None, services: DashboardServices
) -> tuple[int, dict[str, Any]]:
    if domain is None or services.publisher is None:
        return 404, {"error": "not_found"}
    issues = services.publisher.validate_draft(tenant_id, domain)
    return 200, {"issues": [issue.model_dump() for issue in issues]}


def _publish(
    tenant_id: str,
    domain: str | None,
    principal: Principal,
    services: DashboardServices,
) -> tuple[int, dict[str, Any]]:
    if domain is None or services.publisher is None:
        return 404, {"error": "not_found"}
    author = principal.sub or principal.role
    try:
        published = services.publisher.publish(tenant_id, domain, published_by=author)
    except ConfigInvalid as exc:
        return 400, {"error": "invalid_config", "message": str(exc)}
    _audit(services, principal, tenant_id, "publish")
    return 200, published.model_dump()


def _cadence(
    method: str,
    tenant_id: str,
    domain: str,
    body: dict[str, Any],
    services: DashboardServices,
    principal: Principal,
) -> tuple[int, dict[str, Any]]:
    if services.catalog is None:
        return 503, {"error": "catalog_unavailable"}
    kind = f"cadence:{domain}"
    if method == "GET":
        return 200, services.catalog.get(tenant_id, kind)
    if method != "PUT":
        return 404, {"error": "not_found"}
    schema = services.cadence_schema or _cadence_schema(domain)
    errors = list(Draft202012Validator(schema).iter_errors(body))
    if errors:
        return 400, {"error": "invalid_cadence", "message": errors[0].message}
    services.catalog.put(tenant_id, kind, body)
    _audit(services, principal, tenant_id, "put_cadence")
    return 200, {"saved": "cadence"}


def _cadence_schema(domain: str) -> dict[str, Any]:
    """The cadence schema of the routed domain's pack (K28)."""

    from oerf.platform.workflow.pack_data import read_pack_json

    return read_pack_json(domain, "cadence_schema.json")


def _audit(
    services: DashboardServices, principal: Principal, tenant_id: str, operation: str
) -> None:
    if services.audits is None:
        return
    services.audits.record(
        {
            "actor": principal.sub,
            "role": principal.role,
            "tenant_id": tenant_id,
            "operation": operation,
            "at": services.clock().strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
    )


def _detail_body(item: dict[str, Any]) -> dict[str, Any]:
    """The desk detail. Private step output and engagement documents stay off."""

    recommendation = item.get("recommendation")
    if not isinstance(recommendation, dict):
        recommendation = None
    options = item.get("options")
    if not isinstance(options, list):
        options = recommendation["options"] if recommendation else []
    status = item.get("engagement_status")
    engagement = item.get("engagement_id")
    return {
        "incident_id": item.get("incident_id"),
        "tenant_id": item.get("tenant_id"),
        "shipment_id": item.get("shipment_id"),
        "driver_label": item.get("driver_label") or "",
        "state": item.get("state"),
        "stage": item.get("stage") or item.get("state"),
        "version": item.get("version") if isinstance(item.get("version"), int) else 1,
        "reason": item.get("reason") or "",
        "opened_at": item.get("opened_at") or "",
        "config_version": item.get("config_version"),
        "config_snapshot": item.get("config_snapshot"),
        "product_profile_id": item.get("product_profile_id") or None,
        "domain": item.get("domain") if isinstance(item.get("domain"), str) else None,
        "allowance_remaining": item.get("allowance_remaining"),
        "range_c": item.get("range_c"),
        "evidence": item.get("evidence")
        if isinstance(item.get("evidence"), dict)
        else {"fault_codes": []},
        "recommendation": recommendation,
        "options": options,
        "engagement_id": engagement if isinstance(engagement, str) and engagement.strip() else None,
        "engagement_status": status if isinstance(status, str) and status.strip() else None,
        "qa_review_pending": item.get("qa_review_pending") is True,
        "timeline": item.get("timeline") if isinstance(item.get("timeline"), list) else [],
        "readings": item.get("readings") if isinstance(item.get("readings"), list) else [],
    }


def _summary_row(item: dict[str, Any]) -> dict[str, Any]:
    state = item.get("state")
    version = item.get("version")
    row = {
        "incident_id": item.get("incident_id"),
        "state": state,
        "stage": item.get("stage") or state,
        "version": 1 if version is None else int(version),
    }
    shipment_id = item.get("shipment_id")
    if isinstance(shipment_id, str) and shipment_id.strip():
        row["shipment_id"] = shipment_id.strip()
    return row


def _action_body(body: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(body, dict) or set(body) - _ACTION_FIELDS:
        return None
    action = body.get("action")
    action_id = body.get("action_id")
    if action not in _ACTIONS or not isinstance(action_id, str) or not action_id.strip():
        return None
    engagement = body.get("engagement_id")
    if action in _NEEDS_ENGAGEMENT and not _text(engagement):
        return None
    option = body.get("option_id")
    if action == "pick_option" and not _text(option):
        return None
    approved = body.get("approved")
    disposition = body.get("disposition")
    if action == "review_qa":
        if not isinstance(approved, bool) or not _text(disposition):
            return None
    elif approved is not None or disposition is not None:
        return None
    if option is not None and not isinstance(option, str):
        return None
    if "reason" in body and not isinstance(body.get("reason"), str):
        return None
    return {
        "action": action,
        "action_id": action_id.strip(),
        "engagement_id": engagement.strip() if _text(engagement) else None,
        "option_id": option.strip() if _text(option) else None,
        "approved": approved,
        "disposition": disposition.strip() if _text(disposition) else None,
    }


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _limit(raw: Any) -> int:
    try:
        return min(max(int(raw), 1), 50)
    except (TypeError, ValueError):
        return 50


def _conflicts(principal: Principal, requested: Any) -> bool:
    if not isinstance(requested, str) or not requested.strip():
        return False
    if principal.role == PLATFORM_ADMIN_GROUP:
        return False
    return requested.strip() != principal.tenant_id


def _need_tenant(principal: Principal) -> tuple[int, dict[str, Any]] | None:
    if not principal.tenant_id:
        return 403, {"error": "tenant_required"}
    return None


def _admin_tenant(principal: Principal, tenant_id: str) -> str | None:
    if principal.role not in _ADMIN_ROLES:
        return None
    if principal.role != PLATFORM_ADMIN_GROUP and principal.tenant_id != tenant_id:
        return None
    return tenant_id


def _match(pattern: str, path: str) -> str | None:
    found = re.fullmatch(pattern, path)
    if found is None:
        return None
    return found.group(1)
