"""Resolve the one domain an incident belongs to (ADR-044 §4).

A tenant subscribes to one or more domains. A device may name the domain of
the subject it observes. The incident domain is the device's domain when that
is set, otherwise the tenant's only subscription. A domain the tenant does not
subscribe to is rejected. There is no silent cold-chain default.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import NoReturn

from oerf.platform.observability.logging import get_logger, log

logger = get_logger(__name__)
logger.setLevel(logging.INFO)


class DomainResolutionError(Exception):
    """The tenant and device do not name exactly one subscribed domain."""


@dataclass(frozen=True)
class TenantDomains:
    """``TENANT#{tid}`` / ``META`` ``domains``, in stored order."""

    tenant_id: str
    domains: tuple[str, ...]


@dataclass(frozen=True)
class DeviceBinding:
    """The trusted device row: tenant, optional domain, and subject."""

    tenant_id: str
    domain: str | None = None
    subject_type: str | None = None
    subject_id: str | None = None
    shipment_id: str | None = None


def resolve_domain(tenant: TenantDomains, device: DeviceBinding) -> str:
    """Choose the incident domain from the tenant subscription and the device.

    The device's ``domain`` wins when it is set. Otherwise a tenant with
    exactly one subscription uses that domain. Any other shape raises
    :class:`DomainResolutionError`, including a device registered to a
    different tenant and a domain the tenant does not subscribe to.
    """

    subscribed = _unique(tenant.domains)
    device_tenant = device.tenant_id.strip()
    if not device_tenant or device_tenant != tenant.tenant_id:
        return _reject(
            tenant,
            (
                f"device is registered to tenant {device_tenant!r}, "
                f"not {tenant.tenant_id!r}"
            ),
        )

    chosen = _clean(device.domain)
    source = "device"
    if chosen is None:
        if len(subscribed) != 1:
            return _reject(
                tenant,
                (
                    f"tenant {tenant.tenant_id!r} subscribes to {len(subscribed)} domains "
                    "and the device has no domain"
                ),
            )
        chosen = subscribed[0]
        source = "subscription"
    elif chosen not in subscribed:
        return _reject(
            tenant,
            f"tenant {tenant.tenant_id!r} is not subscribed to domain {chosen!r}",
        )

    log(
        logger,
        logging.INFO,
        f"domain resolved tenant={tenant.tenant_id} domain={chosen} source={source}",
        tenant_id=tenant.tenant_id,
        outcome="resolved",
    )
    return chosen


def _reject(tenant: TenantDomains, message: str) -> NoReturn:
    log(
        logger,
        logging.INFO,
        message,
        tenant_id=tenant.tenant_id,
        outcome="ignored",
    )
    raise DomainResolutionError(message)


def _unique(domains: tuple[str, ...]) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for item in domains:
        cleaned = item.strip()
        if cleaned and cleaned not in seen:
            seen[cleaned] = None
    return tuple(seen)


def _clean(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None
