"""Resolve a tenant's effective domain configuration from files.

Domain numbers live in JSON. This module merges tenant overrides onto domain
defaults and validates the result. It does not snapshot the config onto an
incident, and it does not call AWS.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from importlib.resources import files
from math import isfinite
from pathlib import Path
from typing import Any, Protocol

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from oerf.platform.tenancy.config_errors import (
    ConfigError,
    ConfigInvalid,
    DomainNotFound,
    TenantNotFound,
)
from oerf.platform.tenancy.context import TenantContext
from oerf.platform.tenancy.decision_model import DecisionModel
from oerf.platform.tenancy.schema_registry import DomainSchemaRegistry, require_domain_id


class ProductProfile(BaseModel):
    """Temperature range and excursion allowance for one product."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    name: str
    range_c: list[float]
    excursion_allowance_min: float
    allowance_mode: str

    @field_validator("range_c")
    @classmethod
    def range_must_be_ordered(cls, value: list[float]) -> list[float]:
        if len(value) != 2 or value[0] >= value[1]:
            raise ValueError("range_c must be [min, max] with min < max")
        return value


class TriggerConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    metric: str
    condition: str
    debounce_readings: int


#: A pack-style reason code (``SMOKE_DETECTED``, ``HEAT_ALARM``). B7: uppercase
#: letters, digits and underscores, starting with a letter. A hyphenated audit
#: id such as ``HC-014`` does not match and is rejected.
_REASON_CODE = re.compile(r"^[A-Z][A-Z0-9_]+$")


class GenericTriggerConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    metric: str
    operator: str
    threshold: float | list[float]
    debounce_readings: int
    reason_code: str
    window_seconds: int = 600

    @field_validator("reason_code")
    @classmethod
    def supported_reason_code(cls, value: str) -> str:
        # The reason code is opaque routing data the pack supplies; the platform
        # does not enumerate a domain's codes. B7: require a pack-style code
        # (``SMOKE_DETECTED``) rather than free text or a hyphenated audit row id
        # (``HC-014``, which the pattern rejects).
        if not isinstance(value, str) or not _REASON_CODE.fullmatch(value.strip()):
            raise ValueError("reason_code must match ^[A-Z][A-Z0-9_]+$")
        return value.strip()

    @field_validator("threshold")
    @classmethod
    def valid_threshold(cls, value: float | list[float]) -> float | list[float]:
        if isinstance(value, list):
            if len(value) != 2:
                raise ValueError("range threshold must be finite [min, max] with min < max")
            if not all(isfinite(float(item)) for item in value):
                raise ValueError("range threshold must be finite [min, max] with min < max")
            if value[0] >= value[1]:
                raise ValueError("range threshold must be finite [min, max] with min < max")
        elif not isfinite(float(value)):
            raise ValueError("threshold must be finite")
        return value

    @field_validator("metric")
    @classmethod
    def non_empty_metric(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("metric must be non-empty")
        return value.strip()

    @field_validator("operator")
    @classmethod
    def supported_operator(cls, value: str) -> str:
        supported = {
            "above",
            "below",
            "at_or_above",
            "at_or_below",
            "equals",
            "not_equals",
            "outside_range",
        }
        if value not in supported:
            raise ValueError("unsupported generic trigger operator")
        return value

    @field_validator("window_seconds")
    @classmethod
    def positive_window(cls, value: int) -> int:
        if value < 1:
            raise ValueError("window_seconds must be at least 1")
        return value


class AssessmentConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    search_radius_km: float
    max_candidates: int
    unload_min: float
    rise_rate_c_per_min: float
    stopped_rise_rate_c_per_min: float | None = None
    cooldown_rate_c_per_min: float
    min_spare_allowance_min: float
    include_continue_option: bool


class PreApprovedLimits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    facility_must_be_approved: bool
    max_spend: float
    currency: str


class ApprovalConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    required_for: list[str]
    approver_role: str
    auto_proceed_if_within_limits: bool
    pre_approved: PreApprovedLimits
    escalation_chain: list[str]


class VerificationConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    stable_in_range: str
    poll_interval: str
    reopen_on_rise: bool
    max_attempts: int = 20

    @field_validator("max_attempts")
    @classmethod
    def attempts_must_be_positive(cls, value: int) -> int:
        if value < 1:
            raise ValueError("max_attempts must be at least 1")
        return value


class ClosureConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    closer_role: str
    dispositions: list[str]


class CallbackConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    wait: str


class ChannelConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    priority: list[str]
    rcs_for_roles: list[str]


class EvidenceConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    min_confidence: float


class MessagingConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    brand_name: str
    default_language: str


class CommunicationProfile(BaseModel):
    """Tone, locale, and branding. Channel order and credentials stay out of this object."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tone: str
    locale: str
    branding: str


PLATFORM_KEYS = frozenset(
    {
        "domain",
        "version",
        "status",
        "evidence",
        "calendar",
        "communication_profile",
        "decision_model",
    }
)
_REQUIRED_PLATFORM_KEYS = PLATFORM_KEYS - {"decision_model"}

PLATFORM_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": sorted(_REQUIRED_PLATFORM_KEYS),
    "properties": {
        "domain": {"type": "string", "minLength": 1},
        "version": {"type": "integer", "minimum": 1},
        "status": {"enum": ["draft", "published"]},
        "calendar": {"type": "string", "minLength": 1},
        "evidence": {
            "type": "object",
            "additionalProperties": False,
            "required": ["min_confidence"],
            "properties": {"min_confidence": {"type": "number", "minimum": 0, "maximum": 1}},
        },
        "communication_profile": {
            "type": "object",
            "additionalProperties": False,
            "required": ["tone", "locale", "branding"],
            "properties": {
                "tone": {"type": "string", "minLength": 1},
                "locale": {"type": "string", "minLength": 1},
                "branding": {"type": "string", "minLength": 1},
            },
        },
        "decision_model": {
            "type": "object",
            "additionalProperties": False,
            "required": ["min_confidence", "data_egress_consent"],
            "properties": {
                "min_confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "data_egress_consent": {"type": "boolean"},
                "questions": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "critical_field": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "providers": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "properties": {
                                        "jev": {"type": "boolean"},
                                        "agentcore": {"type": "boolean"},
                                    },
                                },
                                "proposer_order": {
                                    "type": "array",
                                    "items": {"enum": ["jev", "agentcore"]},
                                },
                            },
                        }
                    },
                },
            },
        },
    },
}


class PlatformConfig(BaseModel):
    """Platform section shared by every domain pack."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    domain: str
    version: int
    status: str
    evidence: EvidenceConfig
    calendar: str
    communication_profile: CommunicationProfile
    decision_model: DecisionModel | None = None


class ResolvedDocument(BaseModel):
    """Configuration returned by ``get_config``.

    ``platform`` is the shared section. ``section`` is the pack's domain
    section after JSON Schema validation. It is not a cold-chain model.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str
    platform: PlatformConfig
    section: dict[str, Any]

    @property
    def domain(self) -> str:
        return self.platform.domain

    @property
    def version(self) -> int:
        return self.platform.version

    @property
    def status(self) -> str:
        return self.platform.status

    @property
    def evidence(self) -> EvidenceConfig:
        return self.platform.evidence

    @property
    def calendar(self) -> str:
        return self.platform.calendar

    @property
    def communication_profile(self) -> CommunicationProfile:
        return self.platform.communication_profile


class ResolvedConfig(BaseModel):
    """Effective domain configuration for one tenant."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str
    domain: str
    version: int
    status: str
    trigger: TriggerConfig
    generic_triggers: list[GenericTriggerConfig] = Field(default_factory=list)
    product_profiles: list[ProductProfile]
    assessment: AssessmentConfig
    approval: ApprovalConfig
    verification: VerificationConfig
    closure: ClosureConfig
    cadence: dict[str, str]
    callback_roles: dict[str, str]
    callback: CallbackConfig
    communication_profile: CommunicationProfile
    calendar: str
    channels: ChannelConfig
    evidence: EvidenceConfig
    messaging: MessagingConfig
    decision_model: DecisionModel | None = None

    @model_validator(mode="before")
    @classmethod
    def _coerce_legacy_communication_profile(cls, data: Any) -> Any:
        """Accept legacy string profiles (e.g. ``cp_default_v1``) on in-flight snapshots (B10)."""

        if not isinstance(data, Mapping):
            return data
        raw = data.get("communication_profile")
        if isinstance(raw, str) and raw.strip():
            messaging = data.get("messaging") if isinstance(data.get("messaging"), Mapping) else {}
            locale = messaging.get("default_language")
            branding = messaging.get("brand_name")
            updated = dict(data)
            updated["communication_profile"] = {
                "tone": "direct",
                "locale": locale.strip() if isinstance(locale, str) and locale.strip() else "en",
                "branding": (
                    branding.strip() if isinstance(branding, str) and branding.strip() else "OERF"
                ),
            }
            return updated
        return data

    def product_profile(self, profile_id: str) -> ProductProfile:
        for profile in self.product_profiles:
            if profile.id == profile_id:
                return profile
        raise ConfigInvalid(f"product profile {profile_id!r} is not in the resolved configuration")


class ConfigRepository(Protocol):
    """Storage behind configuration resolution.

    The file repository is the current implementation. A later DynamoDB
    adapter can satisfy the same methods.
    """

    def list_tenant_ids(self) -> set[str]:
        """Return the tenants this store knows about."""

    def subscribed_domains(self, tenant_id: str) -> set[str]:
        """Return the domains a tenant is subscribed to."""

    def read_defaults(self, domain: str) -> dict[str, Any]:
        """Return the domain template defaults."""

    def read_schema(self, domain: str) -> dict[str, Any]:
        """Return the JSON Schema for a domain configuration."""

    def read_tenant_config(self, tenant_id: str, domain: str) -> dict[str, Any]:
        """Return tenant overrides. Missing overrides are an empty mapping."""


class FileConfigRepository:
    """Read domain templates and tenant overrides shipped with the package.

    Pass ``root`` only in tests that use a temporary checkout layout
    (``root/domains`` and ``root/sim/seed``). The default reads the installed
    ``domains`` and ``sim`` packages.
    """

    def __init__(self, root: Path | None = None) -> None:
        if root is None:
            self.domains_dir = _package_path("domains")
            self.seed_dir = _package_path("sim") / "seed"
        else:
            self.domains_dir = root / "domains"
            self.seed_dir = root / "sim" / "seed"
        self.schema_registry = DomainSchemaRegistry(self.domains_dir)

    def list_tenant_ids(self) -> set[str]:
        if not self.seed_dir.is_dir():
            return set()
        return {path.name for path in self.seed_dir.iterdir() if (path / "tenant.json").is_file()}

    def domains(self, tenant_id: str) -> tuple[str, ...]:
        """The tenant's ``META.domains`` list, in stored order.

        This is the authoritative subscription. An absent list is empty. It is
        not a cold-chain default.
        """

        document = _read_json(self.seed_dir / tenant_id / "tenant.json")
        domains = document.get("domains", [])
        if not isinstance(domains, list):
            raise ConfigInvalid(f"tenant {tenant_id!r} has an invalid domains list")
        return tuple(str(domain) for domain in domains)

    def subscribed_domains(self, tenant_id: str) -> set[str]:
        return set(self.domains(tenant_id))

    def read_defaults(self, domain: str) -> dict[str, Any]:
        path = self.schema_registry.path(domain, "defaults.json")
        if not path.is_file():
            raise DomainNotFound(f"domain {domain!r} does not exist")
        return self.schema_registry.read(domain, "defaults.json", kind="defaults")

    def read_schema(self, domain: str) -> dict[str, Any]:
        """Return the legacy whole-document schema.

        Resolution uses :meth:`read_domain_schema`, which follows the file
        named by the pack. This method remains for publishers that still
        check the combined document.
        """

        path = self.schema_registry.path(domain, "schema.json")
        if not path.is_file():
            raise ConfigInvalid(f"domain {domain!r} has no schema")
        return self.schema_registry.read(domain, "schema.json", kind="schema")

    def read_pack(self, domain: str) -> dict[str, Any]:
        path = self.schema_registry.path(domain, "pack.json")
        if not path.is_file():
            raise ConfigInvalid(f"domain {domain!r} has no pack.json")
        pack = self.schema_registry.read(domain, "pack.json", kind="pack")
        if pack.get("id") != domain:
            raise ConfigInvalid(f"pack {domain!r} id does not match its directory")
        if not isinstance(pack.get("domain_schema"), str) or not pack["domain_schema"]:
            raise ConfigInvalid(f"pack {domain!r} is missing domain_schema")
        return pack

    def read_domain_schema(self, domain: str) -> dict[str, Any]:
        self.read_pack(domain)
        return self.schema_registry.schema(domain)

    def read_tenant_config(self, tenant_id: str, domain: str) -> dict[str, Any]:
        domain_name = require_domain_id(domain)
        path = self.seed_dir / tenant_id / "domains" / f"{domain_name}.json"
        if not path.is_file():
            return {}
        document = _read_object(path, kind="tenant config")
        for key in ("tenant_id", "PK", "SK"):
            document.pop(key, None)
        return document


def get_config(
    tenant_id: str,
    domain: str,
    *,
    repository: ConfigRepository | None = None,
) -> ResolvedDocument:
    """Return the platform section and the pack's domain section.

    Tenant overrides replace domain defaults. Nested objects merge; lists and
    scalars from the tenant replace the default value. The merged document is
    split and validated against the platform schema and the pack's domain
    schema. This does not validate ``schema.json`` and does not build a
    cold-chain model. Call :func:`as_cold_chain` for that adapter.
    """

    context = TenantContext(tenant_id=tenant_id)
    domain_name = domain.strip()
    if not domain_name:
        raise DomainNotFound("domain must be a non-empty string")

    store = repository or FileConfigRepository()
    if context.tenant_id not in store.list_tenant_ids():
        raise TenantNotFound(f"tenant {context.tenant_id!r} does not exist")
    if domain_name not in store.subscribed_domains(context.tenant_id):
        raise DomainNotFound(
            f"tenant {context.tenant_id!r} is not subscribed to domain {domain_name!r}"
        )

    defaults = store.read_defaults(domain_name)
    override = dict(store.read_tenant_config(context.tenant_id, domain_name))
    # B10: legacy CONFIG# rows stored before config v2 may still hold a string
    # communication_profile (e.g. "cp_default_v1"); fall back to pack defaults.
    if (
        isinstance(override.get("communication_profile"), str)
        and override["communication_profile"].strip()
        and isinstance(defaults.get("communication_profile"), dict)
    ):
        override.pop("communication_profile", None)
    merged = deep_merge(defaults, override)
    platform_data, section = split_config(merged)
    pack = _read_pack(store, domain_name)
    validate_config_sections(
        platform_data,
        section,
        platform_schema=PLATFORM_SCHEMA,
        domain_schema=_read_domain_schema(store, domain_name),
        pack_id=str(pack["id"]),
    )
    try:
        platform = PlatformConfig.model_validate(platform_data)
    except ValidationError as exc:
        raise ConfigInvalid(str(exc)) from exc
    return ResolvedDocument(
        tenant_id=context.tenant_id,
        platform=platform,
        section=dict(section),
    )


def as_cold_chain(document: ResolvedDocument) -> ResolvedConfig:
    """Adapt a resolved cold-chain pack into the typed cold-chain model."""

    if document.domain != "cold_chain_excursion":
        raise ConfigInvalid(f"domain {document.domain!r} has no cold-chain adapter")
    try:
        return ResolvedConfig.model_validate(
            {
                **document.platform.model_dump(),
                **document.section,
                "tenant_id": document.tenant_id,
            }
        )
    except ValidationError as exc:
        raise ConfigInvalid(str(exc)) from exc


def deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """Merge mappings. Nested mappings combine; other values are replaced."""

    merged: dict[str, Any] = dict(base)
    for key, value in override.items():
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = deep_merge(current, value)
        else:
            merged[key] = value
    return merged


def _package_path(package: str) -> Path:
    """Return the installed directory for a data package."""

    return Path(str(files(package)))


def find_repo_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    raise ConfigError("repository root not found")


def split_config(document: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split a merged document into the platform section and the pack section."""

    platform = {key: document[key] for key in PLATFORM_KEYS if key in document}
    section = {key: value for key, value in document.items() if key not in PLATFORM_KEYS}
    return platform, section


def validate_config_sections(
    platform: Mapping[str, Any],
    section: Mapping[str, Any],
    *,
    platform_schema: Mapping[str, Any],
    domain_schema: Mapping[str, Any],
    pack_id: str,
) -> None:
    """Validate the two sections with JSON Schema only.

    This does not construct a cold-chain model. A pack whose section is not a
    cold-chain document can pass here.
    """

    _validate_schema(platform, platform_schema, pack_id)
    _validate_schema(section, domain_schema, pack_id)


def _read_pack(store: Any, domain: str) -> dict[str, Any]:
    read_pack = getattr(store, "read_pack", None)
    if read_pack is None:
        raise ConfigInvalid(f"domain {domain!r} repository cannot read a pack")
    pack = read_pack(domain)
    pack_id = pack.get("id") if isinstance(pack, Mapping) else None
    if not isinstance(pack_id, str) or not pack_id:
        raise ConfigInvalid(f"pack {domain!r} is missing id")
    return dict(pack)


def _read_domain_schema(store: Any, domain: str) -> dict[str, Any]:
    read_domain_schema = getattr(store, "read_domain_schema", None)
    if read_domain_schema is None:
        raise ConfigInvalid(f"domain {domain!r} repository cannot read a pack schema")
    schema = read_domain_schema(domain)
    if not isinstance(schema, Mapping):
        raise ConfigInvalid(f"domain {domain!r} pack schema must be an object")
    return dict(schema)


def _validate_schema(document: Mapping[str, Any], schema: Mapping[str, Any], domain: str) -> None:
    try:
        validator = Draft202012Validator(schema)
    except SchemaError as exc:
        raise ConfigInvalid(f"domain {domain!r} schema is invalid: {exc.message}") from exc
    errors = sorted(validator.iter_errors(document), key=lambda error: list(error.path))
    if errors:
        details = "; ".join(error.message for error in errors)
        raise ConfigInvalid(f"domain {domain!r} configuration is invalid: {details}")


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigInvalid(f"missing configuration file {path}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigInvalid(f"configuration file {path} is not valid JSON") from exc


def _read_object(path: Path, *, kind: str) -> dict[str, Any]:
    document = _read_json(path)
    if not isinstance(document, dict):
        raise ConfigInvalid(f"{kind} file {path} must contain a JSON object")
    return document
