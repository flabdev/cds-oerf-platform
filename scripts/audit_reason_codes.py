"""Read-only audit for legacy HC-0xx generic-trigger reason codes (V1).

Usage:
    python -m scripts.audit_reason_codes --profile <profile> --stage dev
    python -m scripts.audit_reason_codes --profile <profile> --stage main  # ALLOW_MAIN=1

Scans CONFIG# documents and open incident snapshots without relying on DynamoDB
``contains`` over strings (snapshots may be native DynamoDB maps). It prints only
row identifiers and JSON paths, never full tenant configuration.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping
from typing import Any

from scripts._stage import REGION, add_stage_argument, remember_stage, resolve_stage

_BAD_REASON = re.compile(r"^HC-[A-Za-z0-9_-]+$")


def _native(value: Any) -> Any:
    """Decode a low-level DynamoDB AttributeValue recursively."""

    if not isinstance(value, Mapping):
        return value
    if len(value) == 1:
        if "S" in value:
            return value["S"]
        if "N" in value:
            raw = value["N"]
            try:
                return int(raw) if "." not in raw else float(raw)
            except (TypeError, ValueError):
                return raw
        if "BOOL" in value:
            return value["BOOL"]
        if "NULL" in value:
            return None
        if "M" in value:
            return {key: _native(item) for key, item in value["M"].items()}
        if "L" in value:
            return [_native(item) for item in value["L"]]
    return {key: _native(item) for key, item in value.items()}


def _document(item: Mapping[str, Any], field: str) -> Any:
    raw = item.get(field)
    decoded = _native(raw)
    if isinstance(decoded, str):
        try:
            return json.loads(decoded)
        except json.JSONDecodeError:
            return decoded
    return decoded


def _bad_codes(value: Any, path: str = "$") -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    if isinstance(value, Mapping):
        for key, child in value.items():
            child_path = f"{path}.{key}"
            if (
                key == "reason_code"
                and isinstance(child, str)
                and _BAD_REASON.fullmatch(child.strip())
            ):
                found.append((child_path, child.strip()))
            else:
                found.extend(_bad_codes(child, child_path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found.extend(_bad_codes(child, f"{path}[{index}]"))
    return found


def _scan(client: Any, table: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    start = None
    while True:
        request: dict[str, Any] = {"TableName": table}
        if start:
            request["ExclusiveStartKey"] = start
        response = client.scan(**request)
        rows.extend(response.get("Items", []))
        start = response.get("LastEvaluatedKey")
        if not start:
            return rows


def audit(client: Any, tenant_table: str, incident_table: str) -> list[str]:
    issues: list[str] = []
    for item in _scan(client, tenant_table):
        sk = _native(item.get("sk"))
        if not isinstance(sk, str) or not sk.startswith("CONFIG#") or "#DRAFT" in sk:
            continue
        doc = _document(item, "document")
        if doc is None:
            doc = {key: _native(value) for key, value in item.items()}
        for path, code in _bad_codes(doc):
            issues.append(f"tenant row {sk} {path}={code}")
    for item in _scan(client, incident_table):
        state = _native(item.get("state"))
        if state in {"CLOSED", "CANCELLED"}:
            continue
        sk = _native(item.get("sk"))
        if sk != "META":
            continue
        snapshot = _document(item, "config_snapshot")
        for path, code in _bad_codes(snapshot):
            incident = (
                _native(item.get("incident_id"))
                or _native(item.get("shipment_id"))
                or "unknown"
            )
            issues.append(f"incident {incident} state={state or 'unknown'} {path}={code}")
    return issues


def _outputs(session: Any, stack: str) -> dict[str, str]:
    response = session.client("cloudformation", region_name=REGION).describe_stacks(StackName=stack)
    return {
        item.get("OutputKey"): str(item.get("OutputValue") or "").strip()
        for item in response["Stacks"][0].get("Outputs") or []
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--stack", default=None, help="Override this stage's data stack")
    add_stage_argument(parser)
    args = parser.parse_args(argv)
    target = remember_stage(resolve_stage(args.stage))
    import boto3

    session = boto3.Session(profile_name=args.profile, region_name=REGION)
    stack = args.stack or target.data_stack
    outputs = _outputs(session, stack)
    target.announce(
        tables={
            "tenant": outputs.get("TenantTableName", ""),
            "incident": outputs.get("IncidentTableName", ""),
        }
    )
    tenant = outputs.get("TenantTableName", "")
    incident = outputs.get("IncidentTableName", "")
    if not tenant or not incident:
        print("stack is missing TenantTableName or IncidentTableName outputs", file=sys.stderr)
        return 2
    issues = audit(session.client("dynamodb", region_name=REGION), tenant, incident)
    if issues:
        for issue in issues:
            print(issue)
        print(f"found {len(issues)} unsupported HC-0xx reason code(s)", file=sys.stderr)
        return 1
    print("no unsupported HC-0xx reason codes found")
    return 0


if __name__ == "__main__":
    sys.exit(main())
