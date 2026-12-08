"""Provision or delete one tenant's configuration. Dry-run unless ``--yes``.

    python -m scripts.provision_tenant --tenant acme --domain cold_chain_excursion
    python -m scripts.provision_tenant --tenant acme --domain cold_chain_excursion --yes
    python -m scripts.provision_tenant --tenant acme --delete-config --yes

``--yes`` writes the tenant table named by ``--table`` or ``TENANT_TABLE_NAME``.
The delete operation clears only ``TENANT#{id}`` configuration rows on that
one table. It does not delete incidents, routing rows, S3 objects, or Cognito
users. Use an explicit ``--stage``; ``main`` also requires ``ALLOW_MAIN=1``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from oerf.platform.tenancy.config_errors import ConfigInvalid, DomainNotFound
from oerf.platform.tenancy.lifecycle import check_domains, check_tenant_id
from scripts._stage import add_stage_argument, remember_stage, resolve_stage


def plan(tenant_id: str, domains: list[str], *, delete_config: bool) -> dict[str, Any]:
    """The change a later ``--yes`` would write. This does not call AWS."""

    checked = check_tenant_id(tenant_id)
    if delete_config:
        return {"tenant_id": checked, "operation": "delete_config"}
    if not domains:
        raise ConfigInvalid("at least one --domain is required")
    return {
        "tenant_id": checked,
        "operation": "provision",
        "domains": check_domains(domains),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Provision or delete a tenant's configuration. Dry-run unless --yes.",
        allow_abbrev=False,
    )
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--domain", action="append", default=[])
    parser.add_argument("--delete-config", action="store_true", help="Delete config rows only")
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--table", default="")
    parser.add_argument("--region", default="")
    add_stage_argument(parser)
    args = parser.parse_args(argv)
    try:
        planned = plan(args.tenant, list(args.domain), delete_config=args.delete_config)
    except (ConfigInvalid, DomainNotFound) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(planned))
    if not args.yes:
        return 0
    # ADR-037 (B3 #113): a write names its stage. ``main`` needs ALLOW_MAIN=1.
    target = remember_stage(resolve_stage(args.stage))
    table = args.table.strip() or os.environ.get("TENANT_TABLE_NAME", "").strip()
    if not table:
        print("TENANT_TABLE_NAME or --table is required to write", file=sys.stderr)
        return 2
    print(f"stage={target.name} table={table}", file=sys.stderr)
    _write(planned, table, args.region.strip() or os.environ.get("AWS_REGION", "us-east-1"))
    return 0


def _write(planned: dict[str, Any], table: str, region: str) -> None:
    import boto3

    from oerf.platform.tenancy.dynamo_config import DynamoConfigRepository
    from oerf.platform.tenancy.lifecycle import delete_tenant_config, provision
    from oerf.platform.tenancy.publisher import ConfigPublisher

    client = boto3.client("dynamodb", region_name=region)
    if planned["operation"] == "delete_config":
        deleted = delete_tenant_config(client, table, planned["tenant_id"])
        print(json.dumps({"deleted_config_rows": deleted}))
        return
    repository = DynamoConfigRepository(client, table)
    result = provision(
        repository,
        planned["tenant_id"],
        planned["domains"],
        actor="provision_tenant",
        publisher=ConfigPublisher(repository),
    )
    print(json.dumps({"tenant_id": result["tenant_id"], "published": result["published"]}))


if __name__ == "__main__":
    raise SystemExit(main())
