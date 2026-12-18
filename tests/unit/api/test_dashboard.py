"""Tenant isolation, SQS actions, and the T2 allowance publish flow."""

import json
from datetime import UTC, datetime

import pytest

from oerf.platform.api import dashboard
from oerf.platform.api.dashboard import (
    DashboardServices,
    MemoryActionQueue,
    MemoryAuditLog,
    MemoryCatalog,
    MemoryIncidentQuery,
    Principal,
    dispatch,
    handler,
)
from oerf.platform.api.drivers import MemoryDriverRoster
from oerf.platform.api.queries import DynamoIncidentQuery
from oerf.platform.incidents.dynamo import incident_pk
from oerf.platform.incidents.repository import IncidentRepository
from oerf.platform.storage.dynamo import key, s
from oerf.platform.tenancy.dynamo_config import DynamoConfigRepository
from oerf.platform.tenancy.publisher import ConfigPublisher
from tests.unit.support.fake_dynamo import FakeDynamoClient

CLOCK = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)


@pytest.mark.security
def test_incident_list_and_detail_stay_inside_the_claim_tenant() -> None:
    services = _services()
    t1 = Principal("t1", "ops_user", "user-1", True)

    listed = dispatch("GET", "/incidents", t1, {"tenant_id": "t2"}, services)
    detail = dispatch("GET", "/incidents/INC-2", t1, None, services)
    own = dispatch("GET", "/incidents/INC-1", t1, None, services)

    assert listed[0] == 403
    assert detail == (404, {"error": "not_found"})
    assert own[1]["shipment_id"] == "PH-2841"
    assert own[1]["tenant_id"] == "t1"
    assert "pk" not in own[1]


@pytest.mark.security
def test_desk_metadata_resolves_only_the_claim_tenant_pack() -> None:
    services = _services()
    principal = Principal("t2", "tenant_admin", "admin-1", True)

    status, metadata = dispatch("GET", "/desk/metadata", principal, None, services)
    denied = dispatch(
        "GET",
        "/desk/metadata",
        Principal(None, "ops_user", "guest", True),
        None,
        services,
    )

    assert status == 200
    assert metadata["domain"] == "cold_chain_excursion"
    assert metadata["desk"]["units"]["temperature"] == "°C"
    assert metadata["desk"]["stages"]
    assert "detect" == metadata["desk"]["stages"][0]["id"]
    assert metadata["desk"]["states"]["CANCELLED"]["tone"] == "grey"
    assert metadata["settings"]["product_profiles"][0]["range_c"] == [2, 8]
    assert "product_profiles" in metadata["schema"]["properties"]
    assert denied == (403, {"error": "tenant_required"})


def test_desk_metadata_uses_a_file_repository_for_local_config() -> None:
    services = DashboardServices(queries=MemoryIncidentQuery([]))

    status, metadata = dispatch(
        "GET",
        "/desk/metadata",
        Principal("t1", "tenant_admin", "user-1", True),
        None,
        services,
    )

    assert status == 200
    assert metadata["domain"] == "cold_chain_excursion"
    assert metadata["schema"]["type"] == "object"


def test_desk_metadata_hides_settings_from_non_admin_roles() -> None:
    """B3 #118: an ops_user gets labels and states, not the effective settings."""

    services = _services()
    admin = Principal("t2", "tenant_admin", "admin-1", True)
    ops = Principal("t2", "ops_user", "ops-1", True)

    admin_status, admin_body = dispatch("GET", "/desk/metadata", admin, None, services)
    ops_status, ops_body = dispatch("GET", "/desk/metadata", ops, None, services)

    assert admin_status == 200
    assert "settings" in admin_body
    assert ops_status == 200
    assert "settings" not in ops_body
    # The ops_user still sees the labels and states the desk needs.
    assert ops_body["desk"]["units"]["temperature"] == "°C"
    assert ops_body["desk"]["states"]["CANCELLED"]["tone"] == "grey"


def test_desk_metadata_serves_the_fire_pack_domain_schema() -> None:
    """B4: a fire tenant resolves its pack's ``domain_schema``, not a legacy
    ``schema.json`` the fire pack does not ship (which returned HTTP 503)."""

    services = DashboardServices(queries=MemoryIncidentQuery([]))
    principal = Principal("t3", "tenant_admin", "admin-3", True)

    status, metadata = dispatch("GET", "/desk/metadata", principal, None, services)

    assert status == 200
    assert metadata["domain"] == "building_fire_alert"
    assert metadata["domains"] == ["building_fire_alert"]
    # The fire pack ships only domain_schema.json; the desk must use it.
    assert metadata["schema"]["type"] == "object"
    assert "properties" in metadata["schema"]
    assert metadata["desk"]["labels"]["product"] == "Building"
    # B3 #120: fire labels are not temperature/°C.
    assert metadata["desk"]["labels"]["temperature"] == "Alarm signal"
    assert metadata["desk"]["units"]["temperature"] == ""


def test_desk_metadata_lists_every_subscribed_domain_and_honours_a_selector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B4: a two-domain tenant sees both domains and can pick one."""

    from oerf.platform.tenancy.config_resolver import FileConfigRepository

    real_domains = FileConfigRepository.domains

    def two_domains(self: FileConfigRepository, tenant_id: str) -> tuple[str, ...]:
        if tenant_id == "t1":
            return ("cold_chain_excursion", "building_fire_alert")
        return real_domains(self, tenant_id)

    monkeypatch.setattr(FileConfigRepository, "domains", two_domains)
    services = DashboardServices(queries=MemoryIncidentQuery([]))
    principal = Principal("t1", "tenant_admin", "admin-1", True)

    default = dispatch("GET", "/desk/metadata", principal, None, services)
    selected = dispatch(
        "GET", "/desk/metadata", principal, None, services, domain="building_fire_alert"
    )

    assert default[0] == 200
    assert default[1]["domains"] == ["cold_chain_excursion", "building_fire_alert"]
    assert default[1]["domain"] == "cold_chain_excursion"
    assert selected[0] == 200
    assert selected[1]["domain"] == "building_fire_alert"
    assert selected[1]["desk"]["labels"]["product"] == "Building"


def test_unauthenticated_request_is_rejected() -> None:
    response = handler({"httpMethod": "GET", "path": "/incidents"}, None)

    assert response["statusCode"] == 401


def test_rest_get_incident_returns_domain_from_the_handler_projection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The REST integration invokes ``dashboard.handler`` and ``_detail_body``."""

    client = FakeDynamoClient()
    for incident_id, domain in (("INC-151", "cold_chain_excursion"), ("INC-152", None)):
        item = {
            **key(incident_pk("t1", incident_id), "META"),
            "incident_id": s(incident_id),
            "tenant_id": s("t1"),
            "shipment_id": s("PH-2841"),
            "state": s("DIAGNOSING"),
            "opened_at": s("2026-10-20T09:00:00Z"),
        }
        if domain is not None:
            item["domain"] = s(domain)
        client.put_item(TableName="incidents", Item=item)
    queries = DynamoIncidentQuery(client, "incidents")
    monkeypatch.setattr(
        dashboard,
        "services_from_env",
        lambda: DashboardServices(queries=queries),
    )
    claims = {
        "sub": "user-1",
        "custom:tenant_id": "t1",
        "cognito:groups": "ops_user",
    }

    stored = handler(
        {
            "httpMethod": "GET",
            "path": "/incidents/INC-151",
            "requestContext": {"authorizer": {"claims": claims}},
        },
        None,
    )
    legacy = handler(
        {
            "httpMethod": "GET",
            "path": "/incidents/INC-152",
            "requestContext": {"authorizer": {"claims": claims}},
        },
        None,
    )

    assert stored["statusCode"] == 200
    body = json.loads(stored["body"])
    assert "domain" in body
    assert body["domain"] == "cold_chain_excursion"
    assert legacy["statusCode"] == 200
    assert json.loads(legacy["body"])["domain"] is None


def test_handler_allows_the_dashboard_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DASHBOARD_ORIGIN", "https://d111.cloudfront.net")

    response = handler({"httpMethod": "GET", "path": "/incidents"}, None)

    assert response["headers"]["Access-Control-Allow-Origin"] == "https://d111.cloudfront.net"
    assert response["headers"]["Access-Control-Allow-Headers"] == (
        "Content-Type,Authorization,Idempotency-Key"
    )


@pytest.mark.security
def test_action_is_queued_once_and_carries_no_task_token() -> None:
    services = _services()
    principal = Principal("t1", "ops_user", "user-1", True)
    body = {"action": "confirm_transfer", "action_id": "act-1", "engagement_id": "ENG-03"}

    first = dispatch(
        "POST", "/incidents/INC-1/actions", principal, body, services, idempotency_key="act-1"
    )
    second = dispatch(
        "POST", "/incidents/INC-1/actions", principal, body, services, idempotency_key="act-1"
    )

    assert first == (202, {"action_id": "act-1", "status": "queued"})
    assert second[1]["action_id"] == first[1]["action_id"]
    assert len(services.queue.messages) == 1
    assert services.queue.messages[0]["action"] == "confirm_transfer"
    assert "task_token" not in services.queue.messages[0]


@pytest.mark.security
def test_ops_user_cannot_publish_and_admin_publish_is_audited() -> None:
    services = _services()
    ops = Principal("t2", "ops_user", "ops-1", True)
    admin = Principal("t2", "tenant_admin", "admin-1", True)
    draft = _profiles(30)

    forbidden = dispatch(
        "PUT",
        "/admin/tenants/t2/domains/cold_chain_excursion/config",
        ops,
        draft,
        services,
    )
    saved = dispatch(
        "PUT",
        "/admin/tenants/t2/domains/cold_chain_excursion/config",
        admin,
        draft,
        services,
    )
    published = dispatch(
        "POST",
        "/admin/tenants/t2/domains/cold_chain_excursion/config/publish",
        admin,
        None,
        services,
    )
    current = dispatch(
        "GET",
        "/admin/tenants/t2/domains/cold_chain_excursion/config",
        admin,
        None,
        services,
    )

    assert forbidden[0] == 403
    assert saved == (200, {"saved": "draft"})
    assert published[0] == 200
    assert published[1]["config_version"] == 1
    assert current[1]["product_profiles"][0]["excursion_allowance_min"] == 30
    assert services.audits.events[-1]["operation"] == "publish"
    assert services.audits.events[-1]["tenant_id"] == "t2"
    incident = services.incidents.get("t2", services.opened_id)
    assert incident.config_snapshot["version"] == 1
    assert incident.config_snapshot["excursion_allowance_min"] == 45


@pytest.mark.security
def test_other_tenant_admin_cannot_edit_contacts() -> None:
    services = _services()
    admin = Principal("t1", "tenant_admin", "admin-1", True)

    response = dispatch(
        "PUT",
        "/admin/tenants/t2/contacts",
        admin,
        {"contacts": [{"contact_id": "C-1", "role": "driver", "e164": "+910000000201"}]},
        services,
    )

    assert response[0] == 403
    assert services.catalog.documents == {}


def test_cadence_editor_rejects_an_incomplete_policy() -> None:
    services = _services()
    admin = Principal("t2", "tenant_admin", "admin-1", True)

    rejected = dispatch(
        "PUT",
        "/admin/tenants/t2/domains/cold_chain_excursion/cadence",
        admin,
        {"policies": []},
        services,
    )
    saved = dispatch(
        "PUT",
        "/admin/tenants/t2/domains/cold_chain_excursion/cadence",
        admin,
        _cadence(),
        services,
    )

    assert rejected[0] == 400
    assert saved == (200, {"saved": "cadence"})


@pytest.mark.security
def test_review_qa_is_queued_for_admin_with_verdict_fields() -> None:
    services = _services()
    admin = Principal("t1", "tenant_admin", "admin-1", True)
    body = {
        "action": "review_qa",
        "action_id": "qa-review-1",
        "approved": True,
        "disposition": "release",
    }

    response = dispatch(
        "POST", "/incidents/INC-1/actions", admin, body, services, idempotency_key="qa-review-1"
    )

    assert response == (202, {"action_id": "qa-review-1", "status": "queued"})
    message = services.queue.messages[-1]
    assert message["action"] == "review_qa"
    assert message["approved"] is True
    assert message["disposition"] == "release"
    assert message["role"] == "tenant_admin"
    assert "task_token" not in message


@pytest.mark.security
def test_review_qa_forbids_ops_and_rejects_invalid_verdict() -> None:
    services = _services()
    ops = Principal("t1", "ops_user", "ops-1", True)
    admin = Principal("t1", "tenant_admin", "admin-1", True)

    forbidden = dispatch(
        "POST",
        "/incidents/INC-1/actions",
        ops,
        {
            "action": "review_qa",
            "action_id": "qa-review-2",
            "approved": True,
            "disposition": "release",
        },
        services,
    )
    invalid = dispatch(
        "POST",
        "/incidents/INC-1/actions",
        admin,
        {"action": "review_qa", "action_id": "qa-review-3", "approved": "true", "disposition": ""},
        services,
    )

    assert forbidden[0] == 403
    assert invalid[0] == 400
    assert services.queue.messages == []


def test_platform_admin_provisions_and_deletes_a_tenant() -> None:
    client = FakeDynamoClient()
    repository = DynamoConfigRepository(client, "tenant")
    services = DashboardServices(
        queries=MemoryIncidentQuery([]),
        repository=repository,
        publisher=ConfigPublisher(repository, clock=lambda: CLOCK),
        audits=MemoryAuditLog(),
        clock=lambda: CLOCK,
    )
    admin = Principal(None, "platform_admin", "admin", True)

    created = dispatch(
        "POST",
        "/admin/tenants",
        admin,
        {"tenant_id": "t9", "domains": ["cold_chain_excursion"]},
        services,
    )
    rejected = dispatch(
        "POST",
        "/admin/tenants",
        admin,
        {"tenant_id": "t8", "domains": ["missing_pack"], "phone": "no"},
        services,
    )
    removed = dispatch(
        "DELETE", "/admin/tenants/t9/config", admin, {}, services
    )
    ambiguous_delete = dispatch("DELETE", "/admin/tenants/t9", admin, {}, services)
    forbidden = dispatch(
        "DELETE",
        "/admin/tenants/t9/config",
        Principal("t9", "tenant_admin", "tenant-admin", True),
        {},
        services,
    )

    assert created[0] == 201
    assert created[1]["domains"] == ["cold_chain_excursion"]
    assert rejected[0] == 400
    assert removed[0] == 200
    assert removed[1]["deleted_config_rows"] >= 1
    assert ambiguous_delete[0] == 404
    assert removed[1].get("deleted") is None
    assert forbidden[0] == 403
    assert services.audits.events[-1]["operation"] == "delete_tenant_config"


def test_admin_lists_assigns_and_removes_drivers_without_showing_e164() -> None:
    services = _services()
    admin = Principal("t1", "tenant_admin", "admin-1", True)
    ops = Principal("t1", "ops_user", "ops-1", True)

    listed = dispatch("GET", "/drivers", ops, None, services)
    assigned = dispatch(
        "POST",
        "/shipments/PH-2841/driver",
        admin,
        {"contact_id": "C-T1-DRV"},
        services,
    )
    forbidden_remove = dispatch("DELETE", "/drivers/C-T1-DRV", admin, None, services)
    removed = dispatch("DELETE", "/drivers/AUD-ABCD", admin, None, services)

    assert listed[0] == 200
    assert listed[1]["drivers"][0]["name"] == "Driver A"
    assert listed[1]["drivers"][0]["number"].startswith("•••")
    assert "+91" not in json.dumps(listed[1])
    assert assigned == (200, {"shipment_id": "PH-2841", "contact_id": "C-T1-DRV"})
    assert forbidden_remove[0] == 403
    assert removed == (200, {"removed": "AUD-ABCD"})
    assert dispatch("GET", "/drivers", ops, None, services)[1]["drivers"][0]["shipment_id"] == (
        "PH-2841"
    )


def test_assign_driver_rejects_a_non_driver_contact() -> None:
    services = _services()
    admin = Principal("t1", "tenant_admin", "admin-1", True)
    roster = services.drivers
    assert isinstance(roster, MemoryDriverRoster)
    roster.contacts.append(
        {
            "tenant_id": "t1",
            "contact_id": "C-T1-OPS",
            "party_role": "ops_manager",
            "label": "Ops lead",
            "e164": "910000000002",
        }
    )

    status, body = dispatch(
        "POST",
        "/shipments/PH-2841/driver",
        admin,
        {"contact_id": "C-T1-OPS"},
        services,
    )

    assert status == 404
    assert body == {"error": "not_found"}


def _services() -> DashboardServices:
    repository = DynamoConfigRepository(FakeDynamoClient(), "tenant")
    repository.register_tenant("t2", ["cold_chain_excursion"])
    incidents = IncidentRepository()
    opened = incidents.create(
        tenant_id="t2",
        shipment_id="VX-3101",
        reason="excursion",
        config_version=1,
        config_snapshot={"version": 1, "excursion_allowance_min": 45},
    )
    services = DashboardServices(
        queries=MemoryIncidentQuery(
            [
                {
                    "tenant_id": "t1",
                    "incident_id": "INC-1",
                    "state": "ASSESSING",
                    "stage": "ASSESSING",
                    "shipment_id": "PH-2841",
                    "allowance_remaining": 41.9,
                    "timeline": ["opened"],
                    "options": [{"id": "FACILITY_A"}],
                    "recommendation": "FACILITY_A",
                    "approval": None,
                    "evidence": {"fault_code": "E17"},
                    "engagement_status": "WAITING",
                },
                {
                    "tenant_id": "t2",
                    "incident_id": "INC-2",
                    "state": "OPEN",
                    "shipment_id": "VX-3101",
                },
            ]
        ),
        repository=repository,
        publisher=ConfigPublisher(repository, clock=lambda: CLOCK),
        catalog=MemoryCatalog(),
        queue=MemoryActionQueue(),
        audits=MemoryAuditLog(),
        clock=lambda: CLOCK,
        drivers=MemoryDriverRoster(
            contacts=[
                {
                    "tenant_id": "t1",
                    "contact_id": "C-T1-DRV",
                    "party_role": "driver",
                    "label": "Driver A",
                    "e164": "910000000001",
                },
                {
                    "tenant_id": "t1",
                    "contact_id": "AUD-ABCD",
                    "party_role": "driver",
                    "label": "Audience ABCD",
                    "e164": "910000000099",
                    "audience": True,
                },
            ],
            shipments=[{"tenant_id": "t1", "shipment_id": "PH-2841", "driver": ""}],
        ),
    )
    services.incidents = incidents
    services.opened_id = opened.incident_id
    return services


def _profiles(allowance: float) -> dict:
    return {
        "product_profiles": [
            {
                "id": "PP-2-8-45",
                "name": "Biologic 2-8",
                "range_c": [2, 8],
                "excursion_allowance_min": allowance,
                "allowance_mode": "cumulative",
            }
        ]
    }


def _cadence() -> dict:
    return {
        "policies": [
            {
                "policy_id": "approval_fast",
                "urgency": "normal",
                "respect_quiet_hours": True,
                "exhaust_after": "PT2M",
                "exhaust_action": {"action": "auto_proceed_or_escalate"},
                "rungs": [
                    {
                        "after": "PT0S",
                        "anchor": "engagement_start",
                        "action": "send",
                        "channel": "whatsapp",
                        "message": "ops_approval",
                    }
                ],
            }
        ]
    }
