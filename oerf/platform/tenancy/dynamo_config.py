"""DynamoDB tenant configuration. Schema and defaults stay in packaged JSON.

The client is injected. Active config is `CONFIG#{domain}#ACTIVE`. A missing
pointer falls back to a `v1` row so an existing seed item remains readable.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from oerf.platform.storage.dynamo import key, required_text, s, text
from oerf.platform.tenancy.config_resolver import ConfigInvalid, FileConfigRepository
from oerf.platform.tenancy.context import TenantContext

Item = dict[str, dict[str, str]]
_SKIP = {"pk", "sk", "tenant_id", "published_by", "published_at", "previous_version"}


class DynamoConfigRepository:
    """`ConfigRepository` backed by the tenant table plus packaged domain files."""

    def __init__(
        self,
        client: Any,
        table_name: str,
        *,
        files: FileConfigRepository | None = None,
    ) -> None:
        self._client = client
        self._table = table_name
        self._files = files or FileConfigRepository()

    def register_tenant(self, tenant_id: str, domains: list[str]) -> None:
        context = TenantContext(tenant_id=tenant_id)
        self._client.put_item(
            TableName=self._table,
            Item={
                **key(f"TENANT#{context.tenant_id}", "META"),
                "tenant_id": s(context.tenant_id),
                "domains": s(json.dumps(domains)),
            },
        )

    def list_tenant_ids(self) -> set[str]:
        response = self._client.scan(TableName=self._table)
        return {
            text(item["tenant_id"])
            for item in response.get("Items", [])
            if item.get("sk", {}).get("S") == "META" and "tenant_id" in item
        }

    def domains(self, tenant_id: str) -> tuple[str, ...]:
        """The tenant's ``META.domains`` list, in stored order.

        The attribute is a JSON array string, the same shape as the other
        JSON values on META. A native string list is also accepted. An absent
        row or an absent attribute is an empty subscription, not a cold-chain
        default. Any other shape raises ``ConfigInvalid``.
        """

        context = TenantContext(tenant_id=tenant_id)
        item = self._load(f"TENANT#{context.tenant_id}", "META")
        if item is None or "domains" not in item:
            return ()
        return parse_domains_attribute(item["domains"], tenant_id=context.tenant_id)

    def subscribed_domains(self, tenant_id: str) -> set[str]:
        return set(self.domains(tenant_id))

    def read_defaults(self, domain: str) -> dict[str, Any]:
        return self._files.read_defaults(domain)

    def read_schema(self, domain: str) -> dict[str, Any]:
        return self._files.read_schema(domain)

    def read_pack(self, domain: str) -> dict[str, Any]:
        return self._files.read_pack(domain)

    def read_domain_schema(self, domain: str) -> dict[str, Any]:
        return self._files.read_domain_schema(domain)

    def read_tenant_config(self, tenant_id: str, domain: str) -> dict[str, Any]:
        context = TenantContext(tenant_id=tenant_id)
        domain_name = required_text(domain, "domain")
        pk = f"TENANT#{context.tenant_id}"
        active = self._load(pk, f"CONFIG#{domain_name}#ACTIVE")
        if active is not None:
            version = int(active["version"]["N"])
            stored = self._load(pk, f"CONFIG#{domain_name}#v{version}")
            return _document(stored) if stored else {}
        seeded = self._load(pk, f"CONFIG#{domain_name}#v1")
        return _document(seeded) if seeded else {}

    def read_version(self, tenant_id: str, domain: str, version: int) -> dict[str, Any] | None:
        context = TenantContext(tenant_id=tenant_id)
        item = self._load(
            f"TENANT#{context.tenant_id}",
            f"CONFIG#{required_text(domain, 'domain')}#v{version}",
        )
        if item is None:
            return None
        return _document(item)

    def shipment_countries(self, tenant_id: str) -> set[str]:
        """Every building country and the fallback tenant-profile country.

        FireContext uses the building country first and falls back to PROFILE.
        Validate both at publish time so a country-less building cannot evade
        the emergency-number coverage check (S-a).
        """

        context = TenantContext(tenant_id=tenant_id)
        countries: set[str] = set()
        profile = self._load(f"TENANT#{context.tenant_id}", "PROFILE")
        if profile is not None:
            document = _document(profile)
            if document is not None:
                country = document.get("country")
                if isinstance(country, str) and country.strip():
                    countries.add(country.strip().upper())
        start: dict[str, Any] | None = None
        while True:
            request: dict[str, Any] = {
                "TableName": self._table,
                "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :prefix)",
                "ExpressionAttributeNames": {"#pk": "pk", "#sk": "sk"},
                "ExpressionAttributeValues": {
                    ":pk": s(f"TENANT#{context.tenant_id}"),
                    ":prefix": s("SHIPMENT#"),
                },
            }
            if start is not None:
                request["ExclusiveStartKey"] = start
            response = self._client.query(**request)
            for item in response.get("Items", []):
                for name in ("country", "country_code"):
                    value = item.get(name)
                    raw = value.get("S") if isinstance(value, Mapping) else None
                    if isinstance(raw, str) and raw.strip():
                        countries.add(raw.strip().upper())
            start = response.get("LastEvaluatedKey")
            if not start:
                return countries

    def _load(self, pk: str, sk: str) -> Item | None:
        loaded = self._client.get_item(TableName=self._table, Key=key(pk, sk))
        item = loaded.get("Item")
        return item if item else None


def parse_domains_attribute(attribute: Mapping[str, Any], *, tenant_id: str) -> tuple[str, ...]:
    """Decode ``META.domains``.

    Writers store a JSON array in an ``S`` attribute. A DynamoDB ``L`` of
    ``S`` values is the other accepted shape. A string is never iterated:
    a bare string, a JSON string, or any other type raises ``ConfigInvalid``.
    """

    if "L" in attribute and set(attribute) == {"L"}:
        return _domain_strings(_native_strings(attribute["L"], tenant_id), tenant_id)
    if "S" in attribute and set(attribute) == {"S"}:
        return _domain_strings(_json_strings(attribute["S"], tenant_id), tenant_id)
    raise ConfigInvalid(_domains_invalid(tenant_id))


def _native_strings(entries: Any, tenant_id: str) -> list[Any]:
    if not isinstance(entries, list):
        raise ConfigInvalid(_domains_invalid(tenant_id))
    values: list[Any] = []
    for entry in entries:
        if not isinstance(entry, Mapping) or set(entry) != {"S"}:
            raise ConfigInvalid(_domains_invalid(tenant_id))
        values.append(entry["S"])
    return values


def _json_strings(raw: Any, tenant_id: str) -> list[Any]:
    if not isinstance(raw, str):
        raise ConfigInvalid(_domains_invalid(tenant_id))
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigInvalid(_domains_invalid(tenant_id)) from exc
    if isinstance(parsed, str) or not isinstance(parsed, list):
        raise ConfigInvalid(_domains_invalid(tenant_id))
    return parsed


def _domain_strings(values: list[Any], tenant_id: str) -> tuple[str, ...]:
    domains: list[str] = []
    for value in values:
        if not isinstance(value, str) or not value.strip():
            raise ConfigInvalid(_domains_invalid(tenant_id))
        domains.append(value.strip())
    return tuple(domains)


def _domains_invalid(tenant_id: str) -> str:
    return f"tenant {tenant_id!r} domains must be a JSON array of strings"


def _document(item: Item) -> dict[str, Any]:
    if "document" in item:
        parsed = json.loads(text(item["document"]))
        return parsed if isinstance(parsed, dict) else {}
    document: dict[str, Any] = {}
    for name, attribute in item.items():
        if name in _SKIP:
            continue
        if "N" in attribute:
            raw = attribute["N"]
            document[name] = int(raw) if "." not in raw else float(raw)
            continue
        raw_text = attribute["S"]
        if raw_text.startswith("{") or raw_text.startswith("["):
            document[name] = json.loads(raw_text)
        else:
            document[name] = raw_text
    return document
