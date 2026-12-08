"""Create, subscribe, and delete a tenant.

There is no self-service signup. The body names a tenant and the domain packs
it subscribes to. Phone numbers and secrets are not accepted.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from oerf.platform.storage.dynamo import s
from oerf.platform.tenancy.config_errors import ConfigInvalid, DomainNotFound
from oerf.platform.tenancy.config_resolver import FileConfigRepository
from oerf.platform.tenancy.schema_registry import require_domain_id

_TENANT_ID = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
_FIELDS = frozenset({"tenant_id", "domains"})


def check_tenant_id(tenant_id: str) -> str:
    if not isinstance(tenant_id, str) or _TENANT_ID.fullmatch(tenant_id) is None:
        raise ConfigInvalid("tenant_id must match ^[a-z][a-z0-9_-]{1,31}$")
    return tenant_id


def reject_secrets(body: Mapping[str, Any]) -> None:
    """Registration names a tenant and its domains. Nothing else is stored."""

    extra = [name for name in body if name not in _FIELDS]
    if extra:
        raise ConfigInvalid("tenant registration accepts tenant_id and domains only")


def check_domains(domains: list[str]) -> list[str]:
    known = set(FileConfigRepository().schema_registry.registered_domains())
    checked: list[str] = []
    for domain in domains:
        require_domain_id(domain)
        if domain not in known:
            raise DomainNotFound(f"domain {domain!r} does not exist")
        checked.append(domain)
    return checked


def provision(
    repository: Any,
    tenant_id: str,
    domains: list[str],
    *,
    actor: str,
    publisher: Any | None = None,
) -> dict[str, Any]:
    """Register the tenant and publish each domain that has no config yet."""

    checked_id = check_tenant_id(tenant_id)
    checked = check_domains(domains)
    author = actor.strip()
    if not author:
        raise ConfigInvalid("actor must be a non-empty string")
    repository.register_tenant(checked_id, checked)
    published: list[dict[str, Any]] = []
    if publisher is not None:
        for domain in checked:
            if repository.read_tenant_config(checked_id, domain):
                continue
            publisher.save_draft(checked_id, domain, {})
            result = publisher.publish(checked_id, domain, published_by=author)
            published.append({"domain": domain, "version": result.config_version})
    return {
        "tenant_id": checked_id,
        "domains": checked,
        "published": published,
        "audit": {
            "actor": author,
            "operation": "register_tenant",
            "tenant_id": checked_id,
        },
    }


def delete_tenant_config(client: Any, table: str, tenant_id: str) -> int:
    """Delete the tenant's **config** rows under ``TENANT#{id}`` on one table.

    This is deliberately narrow (B3 #113): it clears the tenant's configuration
    rows (``META``, ``CONFIG#``, ``CADENCE#``, ``COMMS#``, ``PROFILE`` and the
    rest of the ``TENANT#{id}`` partition). It does **not** touch incidents,
    routing rows, S3 objects, or Cognito users, which live under other keys and
    stores. Call it "delete tenant config", not "delete tenant".

    The partition key is the tenant, so this is a query rather than a table
    scan. Query pages are followed until ``LastEvaluatedKey`` is absent.
    """

    checked = check_tenant_id(tenant_id)
    pk = f"TENANT#{checked}"
    start: dict[str, Any] | None = None
    count = 0
    while True:
        request: dict[str, Any] = {
            "TableName": table,
            "KeyConditionExpression": "pk = :pk",
            "ExpressionAttributeValues": {":pk": s(pk)},
        }
        if start is not None:
            request["ExclusiveStartKey"] = start
        response = client.query(**request)
        for item in response.get("Items", []):
            if item.get("pk", {}).get("S") != pk:
                continue
            client.delete_item(TableName=table, Key={"pk": item["pk"], "sk": item["sk"]})
            count += 1
        start = response.get("LastEvaluatedKey")
        if not start:
            return count
