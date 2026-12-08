"""Tenant rows that override packaged files when a version has been published.

A missing row is the packaged file. Channel rows name SSM parameters. They
do not store phone numbers or secret values.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from oerf.platform.cadence.policy import CadencePolicy, load_policies
from oerf.platform.storage.dynamo import key, n, s, text
from oerf.platform.tenancy.config_resolver import FileConfigRepository

WHATSAPP_PHONE_PARAM = "/oerf/whatsapp/phone-number-id"
COMMS_PROFILE = "default"


class TenantProfile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str
    country: str = ""
    region: str = ""
    locale: str
    time_zone: str
    source: str


class ChannelAccount(BaseModel):
    """Channel order and sender references for one country."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    country: str = ""
    version: int = 0
    priority: list[str] = Field(min_length=1)
    locale: str
    whatsapp_phone_id_param: str = WHATSAPP_PHONE_PARAM
    whatsapp_account_param: str = ""
    source: str

    def allows(self, channel: str) -> bool:
        return channel.casefold() in {item.casefold() for item in self.priority}


class MessageCatalog(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    domain: str
    version: int = 0
    messages: dict[str, Any]
    templates: dict[str, str] = Field(default_factory=dict)
    source: str


class PlatformSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    dedupe_ttl_days: int = 7
    media_url_ttl_seconds: int = 300
    opt_out_keywords: tuple[str, ...] = ("STOP", "UNSUBSCRIBE")
    sandbox_audience_tenant: str = "t1"
    media_region: str
    source: str


class VersionPins(BaseModel):
    """Versions read while opening an incident. Zero is the packaged file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    config: int | None = None
    channels: int = 0
    comms: int = 0
    cadence: dict[str, int] = Field(default_factory=dict)
    questions: dict[str, int] = Field(default_factory=dict)


class PublishedRows(Protocol):
    def profile(self, tenant_id: str) -> Mapping[str, Any] | None:
        """Return the PROFILE document, or None when the row is absent."""

    def channels(
        self, tenant_id: str, country: str, *, version: int | None = None
    ) -> Mapping[str, Any] | None:
        """Return the active or pinned CHANNELS document for a country."""

    def cadence(
        self, tenant_id: str, policy_id: str, *, version: int | None = None
    ) -> Mapping[str, Any] | None:
        """Return the active or pinned cadence policy."""

    def comms(
        self, tenant_id: str, profile: str, *, version: int | None = None, domain: str | None = None
    ) -> Mapping[str, Any] | None:
        """Return the active or pinned message catalog for a domain and profile."""

    def questions(
        self, tenant_id: str, policy_id: str, *, version: int | None = None
    ) -> Mapping[str, Any] | None:
        """Return the published QUESTION document for one policy."""

    def platform_settings(self) -> Mapping[str, Any] | None:
        """Return PLATFORM#SETTINGS, or None when unset."""


class MemoryRows:
    """In-memory published rows for tests."""

    def __init__(
        self,
        *,
        profiles: dict[str, Mapping[str, Any]] | None = None,
        channels: dict[tuple[str, str], Mapping[str, Any]] | None = None,
        channel_versions: dict[tuple[str, str, int], Mapping[str, Any]] | None = None,
        cadence: dict[tuple[str, str], Mapping[str, Any]] | None = None,
        cadence_versions: dict[tuple[str, str, int], Mapping[str, Any]] | None = None,
        comms: dict[tuple[str, str], Mapping[str, Any]] | None = None,
        comms_versions: dict[tuple[str, str, int], Mapping[str, Any]] | None = None,
        questions: dict[tuple[str, str], Mapping[str, Any]] | None = None,
        question_versions: dict[tuple[str, str, int], Mapping[str, Any]] | None = None,
        settings: Mapping[str, Any] | None = None,
    ) -> None:
        self._profiles = profiles or {}
        self._channels = channels or {}
        self._channel_versions = channel_versions or {}
        self._cadence = cadence or {}
        self._cadence_versions = cadence_versions or {}
        self._comms = comms or {}
        self._comms_versions = comms_versions or {}
        self._questions = questions or {}
        self._question_versions = question_versions or {}
        self._settings = settings

    @staticmethod
    def _lookup(
        active: dict[tuple[str, str], Mapping[str, Any]],
        versions: dict[tuple[str, str, int], Mapping[str, Any]],
        tenant_id: str,
        name: str,
        version: int | None,
    ) -> Mapping[str, Any] | None:
        if version is not None:
            if version <= 0:
                return None
            pinned = versions.get((tenant_id, name, version))
            if pinned is not None:
                return pinned
            row = active.get((tenant_id, name))
            if isinstance(row, Mapping) and row.get("version") == version:
                return row
            return None
        return active.get((tenant_id, name))

    def profile(self, tenant_id: str) -> Mapping[str, Any] | None:
        return self._profiles.get(tenant_id)

    def channels(
        self, tenant_id: str, country: str, *, version: int | None = None
    ) -> Mapping[str, Any] | None:
        return self._lookup(self._channels, self._channel_versions, tenant_id, country, version)

    def cadence(
        self, tenant_id: str, policy_id: str, *, version: int | None = None
    ) -> Mapping[str, Any] | None:
        return self._lookup(self._cadence, self._cadence_versions, tenant_id, policy_id, version)

    def comms(
        self, tenant_id: str, profile: str, *, version: int | None = None, domain: str | None = None
    ) -> Mapping[str, Any] | None:
        return self._lookup(
            self._comms, self._comms_versions, tenant_id, _comms_name(domain, profile), version
        )

    def questions(
        self, tenant_id: str, policy_id: str, *, version: int | None = None
    ) -> Mapping[str, Any] | None:
        return self._lookup(self._questions, self._question_versions, tenant_id, policy_id, version)

    def platform_settings(self) -> Mapping[str, Any] | None:
        return self._settings


class DynamoRows:
    """Published rows on the tenant table, plus optional platform settings."""

    def __init__(self, client: Any, tenant_table: str, platform_table: str | None = None) -> None:
        self._client = client
        self._tenant = tenant_table
        self._platform = platform_table

    def profile(self, tenant_id: str) -> Mapping[str, Any] | None:
        return _document(self._load(self._tenant, f"TENANT#{tenant_id}", "PROFILE"))

    def channels(
        self, tenant_id: str, country: str, *, version: int | None = None
    ) -> Mapping[str, Any] | None:
        return _resolve_versioned(self, tenant_id, f"CHANNELS#{country}", version)

    def cadence(
        self, tenant_id: str, policy_id: str, *, version: int | None = None
    ) -> Mapping[str, Any] | None:
        return _resolve_versioned(self, tenant_id, f"CADENCE#{policy_id}", version)

    def comms(
        self, tenant_id: str, profile: str, *, version: int | None = None, domain: str | None = None
    ) -> Mapping[str, Any] | None:
        return _resolve_versioned(self, tenant_id, f"COMMS#{_comms_name(domain, profile)}", version)

    def questions(
        self, tenant_id: str, policy_id: str, *, version: int | None = None
    ) -> Mapping[str, Any] | None:
        return _resolve_versioned(self, tenant_id, f"QUESTION#{policy_id}", version)

    def platform_settings(self) -> Mapping[str, Any] | None:
        if self._platform is None:
            return None
        return _document(self._load(self._platform, "PLATFORM", "SETTINGS"))

    def _load(self, table: str, pk: str, sk: str) -> dict[str, Any] | None:
        loaded = self._client.get_item(TableName=table, Key=key(pk, sk))
        item = loaded.get("Item")
        return item if item else None


def packaged_profile(tenant_id: str) -> TenantProfile:
    """Profile fields already stored for this tenant, without inventing a country."""

    seed = _seed_tenant(tenant_id)
    defaults = FileConfigRepository().read_defaults("cold_chain_excursion")
    profile = defaults.get("communication_profile")
    locale = profile.get("locale", "en") if isinstance(profile, dict) else "en"
    zone = seed.get("timezone") if isinstance(seed.get("timezone"), str) else "UTC"
    country = seed.get("country") if isinstance(seed.get("country"), str) else ""
    region = seed.get("region") if isinstance(seed.get("region"), str) else ""
    return TenantProfile(
        tenant_id=tenant_id,
        country=country,
        region=region,
        locale=locale if isinstance(locale, str) else "en",
        time_zone=zone,
        source="packaged",
    )


def resolve_profile(tenant_id: str, store: PublishedRows | None = None) -> TenantProfile:
    fallback = packaged_profile(tenant_id)
    row = store.profile(tenant_id) if store is not None else None
    if not isinstance(row, Mapping):
        return fallback
    return TenantProfile(
        tenant_id=tenant_id,
        country=_text(row.get("country"), fallback.country),
        region=_text(row.get("region"), fallback.region),
        locale=_text(row.get("locale"), fallback.locale),
        time_zone=_text(row.get("time_zone"), fallback.time_zone),
        source="dynamo",
    )


def packaged_channels(tenant_id: str) -> ChannelAccount:
    profile = packaged_profile(tenant_id)
    defaults = FileConfigRepository().read_defaults("cold_chain_excursion")
    channels = defaults.get("channels")
    priority = channels.get("priority") if isinstance(channels, dict) else None
    if not isinstance(priority, list) or not priority:
        priority = ["whatsapp", "sms", "email"]
    return ChannelAccount(
        country=profile.country,
        version=0,
        priority=[str(item) for item in priority],
        locale=profile.locale,
        source="packaged",
    )


def resolve_channels(
    tenant_id: str,
    store: PublishedRows | None = None,
    *,
    country: str | None = None,
    version: int | None = None,
) -> ChannelAccount:
    fallback = packaged_channels(tenant_id)
    if version is not None and version <= 0:
        return fallback
    if country is not None:
        selected = country
    elif store is not None:
        selected = resolve_profile(tenant_id, store).country
    else:
        selected = fallback.country
    if store is None:
        row = None
    elif version is None:
        row = store.channels(tenant_id, selected)
    else:
        row = store.channels(tenant_id, selected, version=version)
    if not isinstance(row, Mapping):
        return fallback
    priority = row.get("priority")
    if not isinstance(priority, list) or not priority:
        priority = fallback.priority
    resolved_version = row.get("version", version if version is not None else 1)
    return ChannelAccount(
        country=selected,
        version=resolved_version if isinstance(resolved_version, int) else 1,
        priority=[str(item) for item in priority],
        locale=_text(row.get("locale"), fallback.locale),
        whatsapp_phone_id_param=_text(row.get("whatsapp_phone_id_param"), WHATSAPP_PHONE_PARAM),
        whatsapp_account_param=_text(row.get("whatsapp_account_param"), ""),
        source="dynamo",
    )


def eligible_priority(requested: list[str], account: ChannelAccount) -> list[str]:
    """Keep requested channels that the country row allows, in the requested order."""

    return [channel for channel in requested if account.allows(channel)]


def load_message_catalog(
    tenant_id: str | None = None,
    *,
    store: PublishedRows | None = None,
    domain: str | None = None,
    version: int | None = None,
) -> dict[str, Any]:
    """Return the message catalog. A published COMMS row replaces the file.

    ``domain`` names the pack whose ``messages.json`` is the packaged fallback;
    a missing or blank value keeps the cold-chain pack (K28). A ``version`` pin
    of ``0`` keeps the packaged file; a positive pin reads that immutable
    version instead of ``ACTIVE``.
    """

    document = _packaged_messages(domain)
    if store is None or not tenant_id:
        return document
    if version is not None and version <= 0:
        return document
    row = (
        store.comms(tenant_id, COMMS_PROFILE, domain=domain)
        if version is None
        else store.comms(tenant_id, COMMS_PROFILE, version=version, domain=domain)
    )
    if not isinstance(row, Mapping):
        return document
    messages = row.get("messages")
    if not isinstance(messages, dict):
        return document
    catalog = dict(document)
    catalog["messages"] = messages
    templates = row.get("templates")
    if isinstance(templates, dict):
        catalog["templates"] = {str(name): str(value) for name, value in templates.items()}
    resolved_version = row.get("version")
    if isinstance(resolved_version, int):
        catalog["version"] = resolved_version
    catalog["source"] = "dynamo"
    return catalog


def message_catalog(
    tenant_id: str | None = None,
    *,
    store: PublishedRows | None = None,
    domain: str | None = None,
    version: int | None = None,
) -> MessageCatalog:
    document = load_message_catalog(tenant_id, store=store, domain=domain, version=version)
    templates = document.get("templates")
    return MessageCatalog(
        domain=str(document.get("domain") or "cold_chain_excursion"),
        version=document.get("version") if isinstance(document.get("version"), int) else 0,
        messages=document.get("messages") if isinstance(document.get("messages"), dict) else {},
        templates=templates if isinstance(templates, dict) else {},
        source=str(document.get("source") or "packaged"),
    )


def policies_for(
    tenant_id: str | None = None,
    *,
    store: PublishedRows | None = None,
    domain: str | None = None,
    versions: Mapping[str, int] | None = None,
) -> dict[str, CadencePolicy]:
    """Packaged cadence, with a published CADENCE row replacing that policy.

    When ``versions`` maps a policy id to ``0``, the packaged policy is kept;
    a positive integer reads that pinned version instead of ``ACTIVE``.
    """

    policies = load_policies(domain)
    if store is None or not tenant_id:
        return policies
    resolved = dict(policies)
    for policy_id in policies:
        pinned = _valid_pin(versions.get(policy_id)) if isinstance(versions, Mapping) else None
        if pinned is not None and pinned <= 0:
            continue
        try:
            row = (
                store.cadence(tenant_id, policy_id)
                if pinned is None
                else store.cadence(tenant_id, policy_id, version=pinned)
            )
        except Exception:
            continue
        if not isinstance(row, Mapping):
            continue
        document = row.get("policy", row)
        resolved[policy_id] = CadencePolicy.model_validate(document)
    return resolved


def platform_settings(store: PublishedRows | None = None) -> PlatformSettings:
    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
    fallback = PlatformSettings(media_region=region, source="packaged")
    row = store.platform_settings() if store is not None else None
    if not isinstance(row, Mapping):
        return fallback
    keywords = row.get("opt_out_keywords")
    chosen = (
        tuple(str(item) for item in keywords if str(item).strip())
        if isinstance(keywords, list) and keywords
        else fallback.opt_out_keywords
    )
    days = row.get("dedupe_ttl_days", fallback.dedupe_ttl_days)
    media_ttl = row.get("media_url_ttl_seconds", fallback.media_url_ttl_seconds)
    audience = row.get("sandbox_audience_tenant", fallback.sandbox_audience_tenant)
    return PlatformSettings(
        dedupe_ttl_days=days if isinstance(days, int) else fallback.dedupe_ttl_days,
        media_url_ttl_seconds=media_ttl
        if isinstance(media_ttl, int)
        else fallback.media_url_ttl_seconds,
        opt_out_keywords=chosen,
        sandbox_audience_tenant=audience if isinstance(audience, str) and audience else "t1",
        media_region=region,
        source="dynamo",
    )


def version_pins(
    tenant_id: str,
    *,
    config_version: int | None,
    store: PublishedRows | None = None,
) -> VersionPins:
    """The versions an incident should keep. Packaged files pin as zero."""

    channels = resolve_channels(tenant_id, store)
    comms = message_catalog(tenant_id, store=store)
    cadence: dict[str, int] = {}
    for policy_id in load_policies():
        row = store.cadence(tenant_id, policy_id) if store is not None else None
        version = row.get("version") if isinstance(row, Mapping) else 0
        cadence[policy_id] = version if isinstance(version, int) else 0
    question_versions: dict[str, int] = {}
    for policy_id in ("critical_field", "partner_request"):
        row = store.questions(tenant_id, policy_id) if store is not None else None
        version = row.get("version") if isinstance(row, Mapping) else 0
        question_versions[policy_id] = version if isinstance(version, int) else 0
    return VersionPins(
        config=config_version,
        channels=channels.version,
        comms=comms.version,
        cadence=cadence,
        questions=question_versions,
    )


def opt_out_extra() -> tuple[str, ...]:
    """PLATFORM#SETTINGS keywords beyond STOP and UNSUBSCRIBE. Missing row is empty."""

    try:
        store = published_store_from_env()
        if store is None:
            return ()
        settings = platform_settings(store)
    except Exception:
        return ()
    defaults = {"stop", "unsubscribe"}
    return tuple(word for word in settings.opt_out_keywords if word.casefold() not in defaults)


def catalog_for(
    tenant_id: str | None,
    fallback: dict[str, Any],
    *,
    version: int | None = None,
    domain: str | None = None,
) -> dict[str, Any]:
    """The published catalog when a row exists. Otherwise the catalog already loaded."""

    if version is not None and version <= 0:
        return fallback
    try:
        store = published_store_from_env()
    except Exception:
        return fallback
    if store is None or not tenant_id:
        return fallback
    try:
        loaded = load_message_catalog(tenant_id, store=store, version=version, domain=domain)
    except Exception:
        return fallback
    if loaded.get("source") != "dynamo":
        return fallback
    return loaded


def pinned_channels_version(source: Any) -> int | None:
    """The incident's pinned CHANNELS version, or ``None`` when unpinned."""

    pins = _pins_mapping(source)
    return _valid_pin(pins.get("channels")) if pins is not None else None


def pinned_comms_version(source: Any) -> int | None:
    """The incident's pinned COMMS version, or ``None`` when unpinned."""

    pins = _pins_mapping(source)
    return _valid_pin(pins.get("comms")) if pins is not None else None


def pinned_cadence_versions(source: Any) -> dict[str, int] | None:
    """The incident's pinned CADENCE version map, or ``None`` when unpinned."""

    pins = _pins_mapping(source)
    raw = pins.get("cadence") if pins is not None else None
    if not isinstance(raw, Mapping):
        return None
    cleaned: dict[str, int] = {}
    for policy_id, value in raw.items():
        pinned = _valid_pin(value)
        if isinstance(policy_id, str) and pinned is not None:
            cleaned[policy_id] = pinned
    return cleaned if cleaned else None


def _pins_mapping(source: Any) -> Mapping[str, Any] | None:
    if not isinstance(source, Mapping):
        return None
    direct = source.get("published_versions")
    if isinstance(direct, Mapping):
        return direct
    nested = source.get("workflow")
    if isinstance(nested, Mapping):
        nested_pins = nested.get("published_versions")
        if isinstance(nested_pins, Mapping):
            return nested_pins
    return None


def _valid_pin(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def published_store_from_env() -> DynamoRows | None:
    """The tenant table named by the Lambda environment, or None in tests."""

    table = os.environ.get("TENANT_TABLE_NAME", "").strip()
    if not table:
        return None
    import boto3

    platform = os.environ.get("PLATFORM_TABLE_NAME", "").strip() or None
    return DynamoRows(boto3.client("dynamodb"), table, platform)


def write_versioned(
    client: Any,
    table: str,
    tenant_id: str,
    sort_prefix: str,
    document: Mapping[str, Any],
    *,
    version: int,
) -> None:
    """Write one immutable version and move its ACTIVE pointer."""

    pk = f"TENANT#{tenant_id}"
    client.put_item(
        TableName=table,
        Item={
            **key(pk, f"{sort_prefix}#v{version}"),
            "tenant_id": s(tenant_id),
            "version": n(version),
            "document": s(json.dumps(document)),
        },
    )
    client.put_item(
        TableName=table,
        Item={
            **key(pk, f"{sort_prefix}#ACTIVE"),
            "tenant_id": s(tenant_id),
            "version": n(version),
        },
    )


def _comms_name(domain: str | None, profile: str) -> str:
    """The COMMS row suffix for a domain and profile (B3 #113).

    Two domains of one tenant must not share a message catalog, so the row is
    keyed by domain: ``COMMS#{domain}#{profile}``. A blank domain keeps the
    legacy ``{profile}`` suffix so an older row still resolves.
    """

    cleaned = (domain or "").strip()
    return f"{cleaned}#{profile}" if cleaned else profile


def _resolve_versioned(
    store: DynamoRows, tenant_id: str, prefix: str, version: int | None
) -> Mapping[str, Any] | None:
    if version is not None:
        if version <= 0:
            return None
        return _versioned_at(store, tenant_id, prefix, version)
    return _versioned(store, tenant_id, prefix)


def _versioned(store: DynamoRows, tenant_id: str, prefix: str) -> Mapping[str, Any] | None:
    pk = f"TENANT#{tenant_id}"
    active = store._load(store._tenant, pk, f"{prefix}#ACTIVE")
    if active is None or "version" not in active:
        return None
    version = int(active["version"]["N"])
    return _versioned_at(store, tenant_id, prefix, version)


def _versioned_at(
    store: DynamoRows, tenant_id: str, prefix: str, version: int
) -> Mapping[str, Any] | None:
    pk = f"TENANT#{tenant_id}"
    item = store._load(store._tenant, pk, f"{prefix}#v{version}")
    document = _document(item)
    if document is None:
        return None
    return {**document, "version": version}


def _document(item: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if item is None or "document" not in item:
        return None
    parsed = json.loads(text(item["document"]))
    return parsed if isinstance(parsed, dict) else None


def _packaged_messages(domain: str | None = None) -> dict[str, Any]:
    from oerf.platform.workflow.pack_data import read_pack_json

    document = read_pack_json(domain, "messages.json")
    document["version"] = 0
    document["source"] = "packaged"
    document.setdefault("templates", {})
    return document


def _seed_tenant(tenant_id: str) -> dict[str, Any]:
    repository = FileConfigRepository()
    path = repository.seed_dir / tenant_id / "tenant.json"
    if not path.is_file():
        return {}
    document = json.loads(path.read_text(encoding="utf-8"))
    return document if isinstance(document, dict) else {}


def _text(value: Any, fallback: str) -> str:
    return value if isinstance(value, str) and value else fallback
