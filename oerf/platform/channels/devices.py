"""Trusted device registry on the routing table.

Ingest reads ``DEVICE#{device_id}`` / ``META`` and does not write it. The
tenant and shipment on that row are the identity a temperature event may use.
``domain``, ``subject_type``, and ``subject_id`` name the subject the device
observes (ADR-044 §4). Cold-chain seed rows use ``subject_type`` ``shipment``
and the shipment id as ``subject_id``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from oerf.platform.storage.dynamo import device_pk, key, required_text, s

_SEED_ROOT = Path(__file__).resolve().parents[3] / "sim" / "seed"


def register_device(
    client: Any,
    table_name: str,
    *,
    device_id: str,
    tenant_id: str,
    shipment_id: str,
    asset_id: str,
    domain: str | None = None,
    subject_type: str | None = None,
    subject_id: str | None = None,
) -> None:
    """Put one device row. A later registration for the same id replaces it.

    ``shipment_id`` and ``asset_id`` stay so existing readers keep working.
    ``domain``, ``subject_type``, and ``subject_id`` are written when set.
    """

    device = required_text(device_id, "device_id")
    tenant = required_text(tenant_id, "tenant_id")
    shipment = required_text(shipment_id, "shipment_id")
    asset = required_text(asset_id, "asset_id")
    item = {
        **key(device_pk(device), "META"),
        "device_id": s(device),
        "tenant_id": s(tenant),
        "shipment_id": s(shipment),
        "asset_id": s(asset),
    }
    for name, value in (
        ("domain", domain),
        ("subject_type", subject_type),
        ("subject_id", subject_id),
    ):
        cleaned = value.strip() if isinstance(value, str) else ""
        if cleaned:
            item[name] = s(cleaned)
    client.put_item(TableName=table_name, Item=item)


def registration_fields(
    row: Mapping[str, Any], domains: tuple[str, ...] | list[str]
) -> dict[str, str]:
    """Domain and subject for one seeded shipment device.

    A row may name them. Otherwise a tenant subscribed to one domain supplies
    that domain, and the subject is the shipment.
    """

    listed = tuple(str(value).strip() for value in domains if str(value).strip())
    domain = str(row.get("domain") or "").strip()
    if not domain and len(listed) == 1:
        domain = listed[0]
    subject_type = str(row.get("subject_type") or "").strip() or "shipment"
    subject_id = str(row.get("subject_id") or "").strip() or str(row["shipment_id"])
    fields = {"subject_type": subject_type, "subject_id": subject_id}
    if domain:
        fields["domain"] = domain
    return fields


def expected_demo_devices(root: Path | None = None) -> dict[str, tuple[str, str]]:
    """Device id to ``(tenant_id, shipment_id)`` from ``sim/seed/*/shipments.json``."""

    mapping: dict[str, tuple[str, str]] = {}
    seed_root = root or _SEED_ROOT
    for path in sorted(seed_root.glob("*/shipments.json")):
        rows = json.loads(path.read_text(encoding="utf-8"))
        for row in rows:
            device = str(row.get("device") or "").strip()
            if not device:
                continue
            mapping[device] = (str(row["tenant_id"]), str(row["shipment_id"]))
    return mapping


def verify_demo_devices(client: Any, table_name: str, root: Path | None = None) -> list[str]:
    """Return device ids from the seed files that are missing or mismatched.

    Empty means every seeded ``DEVICE#`` row is present with the expected tenant
    and shipment. Call this after a deploy with ``demo:seedDevices=true``.
    """

    from oerf.platform.ingest.handler import DynamoDeviceResolver

    expected = expected_demo_devices(root)
    resolver = DynamoDeviceResolver(client, table_name)
    missing: list[str] = []
    for device_id, wanted in expected.items():
        found = resolver.resolve(device_id)
        if found != wanted:
            missing.append(device_id)
    return missing


def seed_demo_devices(client: Any, table_name: str, root: Path | None = None) -> list[str]:
    """Register the device on each shipment file under ``sim/seed``.

    ``device`` is the device id and ``truck`` is the asset. Returns the device ids written.
    """

    seed_root = root or _SEED_ROOT
    written: list[str] = []
    for path in sorted(seed_root.glob("*/shipments.json")):
        rows = json.loads(path.read_text(encoding="utf-8"))
        tenant_path = path.parent / "tenant.json"
        domains: tuple[str, ...] = ()
        if tenant_path.is_file():
            document = json.loads(tenant_path.read_text(encoding="utf-8"))
            raw = document.get("domains", [])
            if isinstance(raw, list):
                domains = tuple(str(item) for item in raw)
        for row in rows:
            device = str(row.get("device") or "").strip()
            if not device:
                continue
            register_device(
                client,
                table_name,
                device_id=device,
                tenant_id=str(row["tenant_id"]),
                shipment_id=str(row["shipment_id"]),
                asset_id=str(row.get("truck") or row["shipment_id"]),
                **registration_fields(row, domains),
            )
            written.append(device)
    return written


def seed_handler(event: dict[str, Any], _context: Any) -> dict[str, str]:
    """CloudFormation custom-resource entry point for demo device rows."""
    physical_id = str(
        event.get("PhysicalResourceId")
        or os.environ.get("SEED_PHYSICAL_ID", "oerf-demo-device-seed")
    )
    if event.get("RequestType") == "Delete":
        return {"PhysicalResourceId": physical_id}
    table_name = os.environ.get("ROUTING_TABLE_NAME", "").strip()
    if not table_name:
        raise RuntimeError("ROUTING_TABLE_NAME is required")
    import boto3

    seed_demo_devices(boto3.client("dynamodb"), table_name)
    return {"PhysicalResourceId": physical_id}
