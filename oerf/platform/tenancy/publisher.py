"""Draft, validate, and publish an immutable tenant config version."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from oerf.platform.storage.dynamo import is_conditional_failure, iso_z, key, n, s
from oerf.platform.tenancy.config_resolver import (
    ConfigInvalid,
    ResolvedConfig,
    deep_merge,
)
from oerf.platform.tenancy.context import TenantContext
from oerf.platform.tenancy.dynamo_config import DynamoConfigRepository


class ConfigIssue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    message: str


class PublishResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str
    domain: str
    config_version: int
    status: str
    published_at: str
    published_by: str
    previous_version: int | None


class ConfigPublisher:
    """Publish moves the ACTIVE pointer and writes a new version row."""

    def __init__(
        self,
        repository: DynamoConfigRepository,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._repository = repository
        self._clock = clock or (lambda: datetime.now(UTC))

    def save_draft(self, tenant_id: str, domain: str, document: dict[str, Any]) -> None:
        context = TenantContext(tenant_id=tenant_id)
        domain_name = _domain(domain)
        self._repository._client.put_item(
            TableName=self._repository._table,
            Item={
                **key(f"TENANT#{context.tenant_id}", f"CONFIG#{domain_name}#DRAFT"),
                "tenant_id": s(context.tenant_id),
                "document": s(json.dumps(document)),
            },
        )

    def validate_draft(self, tenant_id: str, domain: str) -> list[ConfigIssue]:
        context = TenantContext(tenant_id=tenant_id)
        domain_name = _domain(domain)
        draft = self._draft(context.tenant_id, domain_name)
        merged = deep_merge(self._repository.read_defaults(domain_name), draft)
        return _issues(
            merged,
            self._repository.read_domain_schema(domain_name),
            context.tenant_id,
            domain=domain_name,
            repository=self._repository,
        )

    def publish(self, tenant_id: str, domain: str, *, published_by: str) -> PublishResult:
        context = TenantContext(tenant_id=tenant_id)
        domain_name = _domain(domain)
        author = published_by.strip()
        if not author:
            raise ValueError("published_by must be a non-empty string")
        issues = self.validate_draft(context.tenant_id, domain_name)
        if issues:
            raise ConfigInvalid(
                "; ".join(f"{issue.path}: {issue.message}" for issue in issues)
            )
        draft = self._draft(context.tenant_id, domain_name)
        current = self._active_version(context.tenant_id, domain_name)
        version = current + 1
        published_at = iso_z(self._clock())
        document = {**draft, "domain": domain_name, "version": version, "status": "published"}
        previous = current or None
        version_item = {
            **key(f"TENANT#{context.tenant_id}", f"CONFIG#{domain_name}#v{version}"),
            "tenant_id": s(context.tenant_id),
            "document": s(json.dumps(document)),
            "version": n(version),
            "status": s("published"),
            "published_by": s(author),
            "published_at": s(published_at),
        }
        active_item = {
            **key(f"TENANT#{context.tenant_id}", f"CONFIG#{domain_name}#ACTIVE"),
            "tenant_id": s(context.tenant_id),
            "version": n(version),
            "status": s("published"),
            "published_by": s(author),
            "published_at": s(published_at),
        }
        if previous is not None:
            version_item["previous_version"] = n(previous)
            active_item["previous_version"] = n(previous)
        try:
            self._repository._client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._repository._table,
                            "Item": version_item,
                            "ConditionExpression": "attribute_not_exists(#sk)",
                            "ExpressionAttributeNames": {"#sk": "sk"},
                        }
                    },
                    {"Put": {"TableName": self._repository._table, "Item": active_item}},
                ]
            )
        except Exception as exc:
            if not is_conditional_failure(exc):
                raise
            raise ConfigInvalid(f"config version {version} already exists") from exc
        return PublishResult(
            tenant_id=context.tenant_id,
            domain=domain_name,
            config_version=version,
            status="published",
            published_at=published_at,
            published_by=author,
            previous_version=previous,
        )

    def _draft(self, tenant_id: str, domain: str) -> dict[str, Any]:
        item = self._repository._load(f"TENANT#{tenant_id}", f"CONFIG#{domain}#DRAFT")
        if item is None or "document" not in item:
            return {}
        parsed = json.loads(item["document"]["S"])
        return parsed if isinstance(parsed, dict) else {}

    def _active_version(self, tenant_id: str, domain: str) -> int:
        item = self._repository._load(f"TENANT#{tenant_id}", f"CONFIG#{domain}#ACTIVE")
        if item is not None:
            return int(item["version"]["N"])
        seeded = self._repository.read_version(tenant_id, domain, 1)
        if seeded is None:
            return 0
        version = seeded.get("version", 1)
        return version if isinstance(version, int) else 1


def _domain(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("domain must be a non-empty string")
    return stripped


def _issues(
    document: dict[str, Any],
    schema: dict[str, Any],
    tenant_id: str,
    *,
    domain: str,
    repository: Any = None,
) -> list[ConfigIssue]:
    """Validate a merged draft against the pack's ``domain_schema`` and adapter.

    ``schema`` is the pack's domain-section schema (``read_domain_schema``), not
    the legacy whole-document ``schema.json``. The merged document is split into
    the platform section and the pack section, each validated with JSON Schema.
    The pack's own config adapter then runs the typed checks the schema cannot
    express (a range with ``min < max``, the fire pack's emergency numbers), and
    an adapter that declares a publish hook is asked for publish-time reasons.
    """

    from oerf.platform.tenancy.config_resolver import (
        PLATFORM_SCHEMA,
        PlatformConfig,
        ResolvedDocument,
        split_config,
        validate_config_sections,
    )

    platform_data, section = split_config(document)
    try:
        validate_config_sections(
            platform_data,
            section,
            platform_schema=PLATFORM_SCHEMA,
            domain_schema=schema,
            pack_id=domain,
        )
    except ConfigInvalid as exc:
        return [ConfigIssue(path="$", message=str(exc))]
    try:
        platform = PlatformConfig.model_validate(platform_data)
    except ValidationError as exc:
        return _pydantic_issues(exc)
    resolved = ResolvedDocument(tenant_id=tenant_id, platform=platform, section=dict(section))
    issues: list[ConfigIssue] = []
    typed: Any = None
    adapter = _config_adapter(domain)
    if adapter is not None:
        try:
            typed = adapter(resolved)
        except ConfigInvalid as exc:
            return [ConfigIssue(path="$", message=str(exc))]
        except ValidationError as exc:
            return _pydantic_issues(exc)
    else:
        try:
            ResolvedConfig.model_validate({**document, "tenant_id": tenant_id})
        except ValidationError as exc:
            issues.extend(_pydantic_issues(exc))
    if typed is not None:
        issues.extend(_publish_hook_issues(domain, typed, tenant_id, repository))
    return issues


def _pydantic_issues(exc: ValidationError) -> list[ConfigIssue]:
    return [
        ConfigIssue(path=".".join(str(part) for part in error["loc"]), message=error["msg"])
        for error in exc.errors()
    ]


def _config_adapter(domain: str) -> Any:
    """The pack's config adapter callable, or ``None`` when the pack names none."""

    from importlib import import_module

    from oerf.platform.workflow import config_adapter_for

    path = config_adapter_for(domain)
    if not path:
        return None
    module_name, _, function_name = path.partition(":")
    module = import_module(module_name)
    return getattr(module, function_name)


def _publish_hook_issues(
    domain: str, typed: Any, tenant_id: str, repository: Any
) -> list[ConfigIssue]:
    """Run the pack's optional ``validate_publish`` hook, if it defines one.

    The hook is a function in the pack's config-adapter module that returns a
    list of human-readable reasons the configuration must not be published
    (M2: a fire building with no emergency-number entry). A pack that defines
    no hook publishes unchanged.
    """

    from importlib import import_module

    from oerf.platform.workflow import config_adapter_for

    path = config_adapter_for(domain)
    if not path:
        return []
    module_name, _, _ = path.partition(":")
    module = import_module(module_name)
    hook = getattr(module, "validate_publish", None)
    if not callable(hook):
        return []
    countries: frozenset[str] = frozenset()
    country_lookup_complete = False
    if repository is not None:
        reader = getattr(repository, "shipment_countries", None)
        if callable(reader):
            try:
                countries = frozenset(reader(tenant_id))
                country_lookup_complete = True
            except Exception:  # noqa: BLE001 - runtime falls back to safe wording
                countries = frozenset()
    try:
        reasons = hook(
            typed,
            tenant_id=tenant_id,
            countries=countries,
            country_lookup_complete=country_lookup_complete,
        )
    except Exception as exc:  # noqa: BLE001 - a broken hook must not publish
        return [ConfigIssue(path="$", message=f"publish validation failed: {exc}")]
    return [ConfigIssue(path="$", message=str(reason)) for reason in reasons if str(reason).strip()]
