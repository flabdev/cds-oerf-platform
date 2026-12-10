"""Tests for the cold-chain domain files and the T1 seed."""

import json

from jsonschema import Draft202012Validator

from oerf.platform.tenancy.config_resolver import as_cold_chain, find_repo_root, get_config
from sim.seed.load import load_seed

CATALOG_IDS = {
    "driver_checkin",
    "driver_reminder",
    "driver_call",
    "supervisor_escalation",
    "ops_approval",
    "approval_reminder",
    "facility_request",
    "facility_reminder",
    "driver_reroute",
    "driver_ack",
    "facility_ack",
    "transfer_confirm_request",
    "qa_report_ready",
    "qa_reminder",
    "final_question",
    "evidence_confirm",
    "evidence_unreadable",
    "concern_reply",
    "evidence_resubmitted",
    "status_update",
    "disambiguation",
    "auto_proceed_notice",
    "voice_note_unsupported",
    "ops_escalation_options",
    "qa_prewarn",
    "reopen_alert",
    "callback_request",
    "callback_ack",
    "transfer_escalation",
    "reroute_ack_escalation",
    "incident_cancelled",
    "judge_welcome",
    "sandbox_full",
    "audience_join_welcome",
    "audience_join_duplicate",
    "audience_join_rejected",
    "audience_join_daily_full",
    "audience_join_pool_full",
    "reopened_late_reply",
}


def test_defaults_match_the_domain_schema() -> None:
    domain_dir = find_repo_root() / "domains" / "cold_chain_excursion"
    schema = json.loads((domain_dir / "schema.json").read_text(encoding="utf-8"))
    defaults = json.loads((domain_dir / "defaults.json").read_text(encoding="utf-8"))

    errors = list(Draft202012Validator(schema).iter_errors(defaults))

    assert errors == []
    assert defaults["domain"] == "cold_chain_excursion"
    assert defaults["product_profiles"][0]["range_c"] == [2, 8]
    assert defaults["product_profiles"][0]["excursion_allowance_min"] == 45


def test_message_catalog_uses_only_specified_template_text() -> None:
    path = find_repo_root() / "domains" / "cold_chain_excursion" / "messages.json"
    catalog = json.loads(path.read_text(encoding="utf-8"))

    assert catalog["domain"] == "cold_chain_excursion"
    assert set(catalog["messages"]) == CATALOG_IDS
    assert catalog["messages"]["driver_checkin"]["sms"] == (
        "Temperature alert {shipment_id}. Pull over safely and check WhatsApp."
    )
    assert catalog["messages"]["facility_request"]["whatsapp"] == (
        "Emergency cold storage request for shipment {shipment_id}. Required range: {range}. "
        "Expected arrival in about {minutes} minutes. Can you accept it?"
    )
    assert catalog["messages"]["facility_reminder"]["whatsapp"] == (
        "Reminder: shipment {shipment_id} needs emergency cold storage at {facility_name} "
        "within about {minutes} minutes. Please accept or decline so we can plan."
    )


def test_t1_seed_contains_shipment_roles_and_facilities() -> None:
    seed = load_seed("t1")

    assert seed["tenant"]["tenant_id"] == "t1"
    assert seed["tenant"]["PK"] == "TENANT#t1"
    shipment = seed["shipments"][0]
    assert shipment["shipment_id"] == "PH-2841"
    assert shipment["product_profile"] == "PP-2-8-45"
    assert shipment["eta_min_at_excursion"] == 15
    reroute_shipment = seed["shipments"][1]
    assert reroute_shipment["shipment_id"] == "PH-2842"
    assert reroute_shipment["device"] == "RF-7783"
    assert reroute_shipment["driver"] == "C-T1-DRV-ANANDA"
    assert reroute_shipment["eta_min_at_excursion"] == 60
    roles = {contact["party_role"] for contact in seed["contacts"]}
    assert {"driver", "ops_manager", "qa", "facility"} <= roles
    drivers = [contact for contact in seed["contacts"] if contact["party_role"] == "driver"]
    assert {contact["contact_id"] for contact in drivers} == {
        "C-T1-DRV",
        "C-T1-DRV-ANANDA",
        "C-T1-DRV-VIVEK",
    }
    assert {contact["label"] for contact in drivers} == {"Mudita", "Ananda", "Vivek"}
    assert all("${PHONE_" in str(contact["whatsapp"]) for contact in drivers)
    facilities = {facility["facility_id"] for facility in seed["facilities"]}
    assert facilities == {"FAC-A", "FAC-B"}
    facility_a = next(item for item in seed["facilities"] if item["facility_id"] == "FAC-A")
    facility_b = next(item for item in seed["facilities"] if item["facility_id"] == "FAC-B")
    assert facility_a["drive_min"] == 9
    assert facility_a["emergency_fee_usd"] == 250
    assert facility_b["drive_min"] == 21
    assert facility_b["distance_km"] == 14
    assert facility_b["emergency_fee_usd"] == 300
    codes = {row["code"]: row for row in seed["faultcodes"]}
    assert set(codes) == {"E17", "E05", "E22", "E09"}
    assert codes["E17"]["SK"] == "FAULTCODE#E17"
    assert codes["E17"]["label"] == "compressor fault"
    assert codes["E05"]["label"] == "E05"
    assert codes["E22"]["label"] == "E22"
    assert codes["E09"]["label"] == "E09"
    assert all(row["synthetic_demo"] is True for row in codes.values())
    assert all("not an authoritative catalog" in row["note"] for row in codes.values())
    _assert_tenant_owned(seed)


def test_seed_load_is_repeatable() -> None:
    assert load_seed("t1") == load_seed("t1")


def test_resolved_t1_config_still_validates() -> None:
    config = as_cold_chain(get_config(tenant_id="t1", domain="cold_chain_excursion"))

    assert config.product_profile("PP-2-8-45").excursion_allowance_min == 45


def _assert_tenant_owned(seed: dict[str, object]) -> None:
    for name, document in seed.items():
        records = document if isinstance(document, list) else [document]
        for record in records:
            assert isinstance(record, dict)
            assert record["tenant_id"] == "t1"
            assert str(record["PK"]).startswith("TENANT#t1")
