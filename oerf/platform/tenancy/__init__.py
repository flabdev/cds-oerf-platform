"""Tenant identity and configuration for OERF operations."""

from oerf.platform.tenancy.config_resolver import (
    ConfigInvalid,
    DomainNotFound,
    ResolvedConfig,
    ResolvedDocument,
    TenantNotFound,
    as_cold_chain,
    get_config,
)
from oerf.platform.tenancy.context import TenantContext, get_tenant_context
from oerf.platform.tenancy.registry import (
    DeviceBinding,
    DomainResolutionError,
    TenantDomains,
    resolve_domain,
)

__all__ = [
    "ConfigInvalid",
    "DeviceBinding",
    "DomainNotFound",
    "DomainResolutionError",
    "ResolvedConfig",
    "ResolvedDocument",
    "TenantContext",
    "TenantDomains",
    "TenantNotFound",
    "as_cold_chain",
    "get_config",
    "get_tenant_context",
    "resolve_domain",
]
