"""Shared exceptions for tenant configuration and domain packs."""


class ConfigError(Exception):
    """Base error for configuration resolution."""


class TenantNotFound(ConfigError):
    """The requested tenant has no seed or stored record."""


class DomainNotFound(ConfigError):
    """The domain is unknown, or the tenant is not subscribed to it."""


class ConfigInvalid(ConfigError):
    """The merged configuration does not match the domain schema."""
