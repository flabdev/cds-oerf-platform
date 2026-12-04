import pytest

from oerf.platform.report.generator import (
    _report_layout,
    _report_sections,
    _validate_report_layout,
)
from oerf.platform.report.model import SECTIONS, ReportDocument
from oerf.platform.report.render import render_html
from oerf.platform.report.service import publish_report
from oerf.platform.report.store import MemoryReportStore

GENERATED = "2026-10-20T10:45:00Z"


def test_pack_layout_and_generic_signal_chart_render_safely() -> None:
    layout = _report_layout("cold_chain_excursion")
    document = ReportDocument(
        tenant_id="t1",
        incident_id="inc-1",
        generated_at=GENERATED,
        section_layout=layout,
        domain_sections={
            "signal_chart": [
                {"label": "t0", "value": "<script>alert(1)</script>", "email": "x@y.test"}
            ]
        },
    )

    html = render_html(document)

    assert layout[4]["id"] == "signal_chart"
    assert '<section id="signal_chart"><h2>Signal chart</h2>' in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "x@y.test" not in html


def test_generic_domain_section_uses_pack_order_and_filters_private_fields() -> None:
    document = ReportDocument(
        tenant_id="t1",
        incident_id="inc-2",
        generated_at=GENERATED,
        section_layout=[
            {"id": "incident", "title": "Case"},
            {"id": "fire_actions", "title": "Actions"},
        ],
        domain_sections={"fire_actions": {"dispatch": "sent", "recipient": "private"}},
    )
    store = MemoryReportStore()

    receipt = publish_report(document, store, pdf_backend="none")
    html = store.objects[receipt.s3_key].decode()

    assert receipt.sections == ["incident", "fire_actions"]
    assert "<h2>Actions</h2>" in html
    assert "dispatch=sent" in html
    assert "private" not in html


def test_builtin_evidence_filters_private_keys_case_insensitively() -> None:
    document = ReportDocument(
        tenant_id="t1",
        incident_id="inc-3",
        generated_at=GENERATED,
        evidence={"fault": "sensor alarm", "Email": "private@example.test"},
    )

    html = render_html(document)

    assert "sensor alarm" in html
    assert "private@example.test" not in html


def test_default_pack_report_sections_match_cold_chain_compatibility() -> None:
    assert tuple(item["id"] for item in _report_layout("cold_chain_excursion")) == SECTIONS


def test_report_pack_layout_rejects_duplicate_or_invalid_ids() -> None:
    with pytest.raises(ValueError, match="invalid"):
        _validate_report_layout([{"id": "ok"}, {"id": "ok"}])


def test_report_sections_accept_generic_measurements_and_pack_payloads() -> None:
    sections = _report_sections(
        {"report_sections": {"fire_actions": {"dispatch": "sent"}}},
        {"Act": {"report_sections": {"response": ["crew notified"]}}},
        [
            {"metric": "smoke_density", "value": 4.2, "unit": "ppm", "time": "t1"},
            {"metric": "door_open", "value": 1, "unit": "bool", "time": "t2"},
            {"temperature_c": 8.2, "ts": "t3"},
            {"metric": "invalid", "value": True, "time": "t4"},
        ],
    )

    assert sections["fire_actions"] == {"dispatch": "sent"}
    assert sections["response"] == ["crew notified"]
    assert "incident" not in sections
    assert sections["signal_chart"] == [
        {"metric": "smoke_density", "value": 4.2, "label": "t1", "unit": "ppm"},
        {"metric": "door_open", "value": 1, "label": "t2", "unit": "bool"},
        {"metric": "temperature_c", "value": 8.2, "label": "t3"},
    ]


def test_private_field_filter_normalizes_camel_and_nested_keys() -> None:
    document = ReportDocument(
        tenant_id="t1",
        incident_id="inc-4",
        generated_at=GENERATED,
        evidence={"fault": "sensor alarm", "ProviderMsgId": "message-private"},
        section_layout=[
            {"id": "evidence", "title": "Evidence"},
            {"id": "private_details", "title": "Details"},
        ],
        domain_sections={
            "private_details": {
                "contactId": "contact-private",
                "safe": "visible",
                "nested": {"taskToken": "token-private"},
            }
        },
    )

    html = render_html(document)

    assert "sensor alarm" in html
    assert "visible" in html
    assert "message-private" not in html
    assert "contact-private" not in html
    assert "token-private" not in html
