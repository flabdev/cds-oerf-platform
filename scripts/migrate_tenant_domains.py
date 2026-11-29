"""Backfill ``domains`` on demo tenant META rows that do not have it yet.

Operator tool. Never runs in Lambda or CI. The default is a dry run;
``--apply`` writes. The update is conditional: a row that already has
``domains`` is left as it is, and a missing META row is not created.

The value is the JSON string of that tenant's seed ``domains`` list
(``["cold_chain_excursion"]`` for t1, t2, and sbx). The config reader
``json.loads`` that string. ``scripts.reset`` and ``make dev-reset`` do not
write this attribute.

    python -m scripts.migrate_tenant_domains --stage dev --profile <profile>
    python -m scripts.migrate_tenant_domains --stage dev --profile <profile> --apply

``--stage main`` also needs ``ALLOW_MAIN=1``.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from oerf.platform.storage.dynamo import is_conditional_failure, key, s
from sim.seed.load import load_seed

DEMO_TENANTS = ("t1", "t2", "sbx")
REGION = "us-east-1"


def planned_domains() -> dict[str, str]:
    """JSON string each demo tenant's seed says to store, keyed by tenant id."""

    found: dict[str, str] = {}
    for tenant_id in DEMO_TENANTS:
        raw = load_seed(tenant_id)["tenant"].get("domains")
        if not isinstance(raw, list) or not raw:
            raise SystemExit(f"{tenant_id} seed has no domains list")
        if not all(isinstance(item, str) and item.strip() for item in raw):
            raise SystemExit(f"{tenant_id} seed domains are not strings")
        found[tenant_id] = json.dumps([item.strip() for item in raw])
    return found


def migrate_tenants(client: Any, table_name: str, *, apply: bool) -> dict[str, str]:
    """Set ``domains`` only where META exists and the attribute does not.

    Returns one status per demo tenant: ``set``, ``would_set``, ``unchanged``,
    or ``missing_row``.
    """

    payloads = planned_domains()
    return {
        tenant_id: _migrate_one(
            client, table_name, tenant_id, payloads[tenant_id], apply=apply
        )
        for tenant_id in DEMO_TENANTS
    }


def _migrate_one(
    client: Any,
    table_name: str,
    tenant_id: str,
    payload: str,
    *,
    apply: bool,
) -> str:
    item_key = key(f"TENANT#{tenant_id}", "META")
    current = client.get_item(TableName=table_name, Key=item_key).get("Item")
    if not current:
        return "missing_row"
    if "domains" in current:
        return "unchanged"
    if not apply:
        return "would_set"
    try:
        client.update_item(
            TableName=table_name,
            Key=item_key,
            UpdateExpression="SET #domains = :domains",
            ConditionExpression="attribute_exists(#pk) AND attribute_not_exists(#domains)",
            ExpressionAttributeNames={"#domains": "domains", "#pk": "pk"},
            ExpressionAttributeValues={":domains": s(payload)},
        )
    except Exception as exc:
        if is_conditional_failure(exc):
            return "unchanged"
        raise
    return "set"


def main(argv: list[str] | None = None) -> int:
    """Read the tenant table. Write only when ``--apply`` is set."""

    from scripts._stage import remember_stage, require_stack, resolve_stage
    from scripts.seed_runtime import table_names

    args = _parser().parse_args(argv)
    target = remember_stage(resolve_stage(args.stage))
    import boto3

    session = boto3.Session(profile_name=args.profile, region_name=REGION)
    stack = require_stack(args.stack, target.data_stack)
    table_name, _routing = table_names(session, stack)
    target.announce(tables={"tenant": table_name})
    results = migrate_tenants(
        session.client("dynamodb", region_name=REGION),
        table_name,
        apply=args.apply,
    )
    verb = "applied" if args.apply else "dry-run"
    for tenant_id in DEMO_TENANTS:
        print(f"{verb} {tenant_id} domains {results[tenant_id]}")
    return 0


def _parser() -> argparse.ArgumentParser:
    from scripts._stage import add_stage_argument

    parser = argparse.ArgumentParser(
        description="Add domains to demo tenant META rows that do not have the attribute."
    )
    parser.add_argument("--profile", required=True)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write. Without this flag the command only reports.",
    )
    parser.add_argument("--stack", default=None, help="Must be this stage's data stack")
    add_stage_argument(parser)
    return parser


if __name__ == "__main__":
    sys.exit(main())
