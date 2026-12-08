"""Inbound handles the driver's quoted "On my way" reroute reply (C17)."""

from __future__ import annotations

import json
from io import BytesIO
from types import SimpleNamespace

from oerf.platform.channels.registry import ContactMatch, SenderResolution
from oerf.platform.inbound.handler import InboundDependencies, _handle_reroute_reply


class _Registry:
    def __init__(self, contact_id: str = "C-T1-DRV", tenant_id: str = "t1") -> None:
        self.contact_id = contact_id
        self.tenant_id = tenant_id

    def resolve_sender(self, sender: str) -> SenderResolution:
        return SenderResolution(
            e164=sender,
            matches=[
                ContactMatch(
                    tenant_id=self.tenant_id,
                    contact_id=self.contact_id,
                    role="driver",
                    opt_in=True,
                    e164=sender,
                )
            ],
            unknown=False,
        )


class _Reroutes:
    def lookup(self, provider_msg_id: str) -> dict | None:
        if provider_msg_id != "wamid-reroute-1":
            return None
        return {
            "tenant_id": "t1",
            "incident_id": "INC-000001",
            "contact_id": "C-T1-DRV",
            "shipment_id": "PH-2841",
        }


class _RouterClient:
    def __init__(self, *, status: str = "simulated") -> None:
        self.calls: list[dict] = []
        self.status = status

    def invoke(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "StatusCode": 200,
            "Payload": BytesIO(json.dumps({"status": self.status}).encode()),
        }


def _dependencies(*, registry=None, router=None) -> InboundDependencies:
    return InboundDependencies(
        dedupe=SimpleNamespace(),
        engagements=SimpleNamespace(),
        callbacks=SimpleNamespace(),
        registry=registry or _Registry(),
        reroutes=_Reroutes(),
        channel_router=router or _RouterClient(),
    )


def test_quoted_on_my_way_invokes_router_ack_without_task_token(monkeypatch) -> None:
    router = _RouterClient()
    monkeypatch.setenv("CHANNEL_ROUTER_FUNCTION_NAME", "oerf-dev-channel-router")
    dependencies = _dependencies(router=router)
    message = SimpleNamespace(sender="+15550100001", text="On my way")

    result = _handle_reroute_reply(message, "wamid-reroute-1", dependencies)

    assert result == "reroute_ack"
    request = router.calls[0]
    assert request["FunctionName"] == "oerf-dev-channel-router"
    payload = json.loads(request["Payload"])
    assert payload["step_name"] == "EngagementSendOneWay"
    assert payload["message"] == "driver_ack"
    assert payload["incident_id"] == "INC-000001"
    assert payload["facts"]["contact_id"] == "C-T1-DRV"
    assert payload["dedupe_key"] == "INC-000001:reroute_ack:C-T1-DRV"
    assert "task_token" not in payload


def test_a_different_contact_cannot_ack_the_reroute(monkeypatch) -> None:
    router = _RouterClient()
    monkeypatch.setenv("CHANNEL_ROUTER_FUNCTION_NAME", "oerf-dev-channel-router")
    dependencies = _dependencies(registry=_Registry(contact_id="C-T1-OTHER"), router=router)
    message = SimpleNamespace(sender="+15550100002", text="On my way")

    assert _handle_reroute_reply(message, "wamid-reroute-1", dependencies) == "ignored"
    assert router.calls == []


def test_non_on_my_way_reply_falls_through(monkeypatch) -> None:
    router = _RouterClient()
    monkeypatch.setenv("CHANNEL_ROUTER_FUNCTION_NAME", "oerf-dev-channel-router")
    dependencies = _dependencies(router=router)
    message = SimpleNamespace(sender="+15550100001", text="Call me")

    assert _handle_reroute_reply(message, "wamid-reroute-1", dependencies) is None
    assert router.calls == []


def test_failed_router_ack_is_returned_to_sqs_for_retry(monkeypatch) -> None:
    class _Failed(_RouterClient):
        def invoke(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "StatusCode": 200,
                "Payload": BytesIO(b'{"status":"failed"}'),
            }

    monkeypatch.setenv("CHANNEL_ROUTER_FUNCTION_NAME", "oerf-dev-channel-router")
    dependencies = _dependencies(router=_Failed())
    message = SimpleNamespace(sender="+15550100001", text="On my way")

    try:
        _handle_reroute_reply(message, "wamid-reroute-1", dependencies)
    except RuntimeError as exc:
        assert "did not acknowledge" in str(exc)
    else:
        raise AssertionError("failed channel-router ack must request retry")
