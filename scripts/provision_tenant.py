"""Create or delete one tenant. Dry-run unless ``--yes``.

    python -m scripts.provision_tenant --tenant acme --domain cold_chain_excursion
    python -m scripts.provision_tenant --tenant acme --domain cold_chain_excursion --yes
    python -m scripts.provision_tenant --tenant acme --delete --yes

``--yes`` writes the tenant table named by ``--table`` or ``TENANT_TABLE_NAME``.
The body is a tenant id and domain ids. This command does not read a phone
number, create a Cognito user, or store a secret.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from oerf.platform.tenancy.config_errors import ConfigInvalid, DomainNotFound
from oerf.platform.tenancy.lifecycle import check_domains, check_tenant_id


def plan(tenant_id: str, domains: list[str], *, delete: bool) -> dict[str, Any]:
    """The change a later ``--yes`` would write. This does not call AWS."""

    checked = check_tenant_id(tenant_id)
    if delete:
        return {"tenant_id": checked, "operation": "delete"}
    if not domains:
        raise ConfigInvalid("at least one --domain is required")
    return {
        "tenant_id": checked,
        "operation": "provision",
        "domains": check_domains(domains),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create or delete a tenant. Dry-run unless --yes.")
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--domain", action="append", default=[])
    parser.add_argument("--delete", action="store_true")
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--table", default="")
    parser.add_argument("--region", default="")
    args = parser.parse_args(argv)
    try:
        planned = plan(args.tenant, list(args.domain), delete=args.delete)
    except (ConfigInvalid, DomainNotFound) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(planned))
    if not args.yes:
        return 0
    table = args.table.strip() or os.environ.get("TENANT_TABLE_NAME", "").strip()
    if not table:
        print("TENANT_TABLE_NAME or --table is required to write", file=sys.stderr)
        return 2
    _write(planned, table, args.region.strip() or os.environ.get("AWS_REGION", "us-east-1"))
    return 0


def _write(planned: dict[str, Any], table: str, region: str) -> None:
    import boto3

    from oerf.platform.tenancy.dynamo_config import DynamoConfigRepository
    from oerf.platform.tenancy.lifecycle import delete_tenant_rows, provision
    from oerf.platform.tenancy.publisher import ConfigPublisher

    client = boto3.client("dynamodb", region_name=region)
    if planned["operation"] == "delete":
        deleted = delete_tenant_rows(client, table, planned["tenant_id"])
        print(json.dumps({"deleted": deleted}))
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
