"""Errors raised while resolving tenant and domain configuration."""


class ConfigError(Exception):
    """Base error for configuration resolution."""


class TenantNotFound(ConfigError):
    """The requested tenant has no seed or stored record."""


class DomainNotFound(ConfigError):
    """The domain is unknown, or the tenant is not subscribed to it."""


class ConfigInvalid(ConfigError):
    """The configuration or its schema is not usable."""
