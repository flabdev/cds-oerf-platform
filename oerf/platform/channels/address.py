"""Party address for one engagement send.

Mocked channels read the contact registry. Live channels read one SSM prefix
for every seeded role. Drivers are ``{prefix}/{tenant}/driver/{contact_id}``.
Other roles are ``{prefix}/{tenant}/{role}``. A guest who joined by text
(``AUD-`` or ``C-SBX-``) is the number stored on that contact, not an SSM
parameter. The value is never logged.

The runtime prefix is ``DEMO_NUMBERS_PREFIX`` when that variable is set, and
``/oerf/demo-numbers`` when it is not. Operator scripts pass the stage prefix
instead, and treat ``DEMO_NUMBERS_PREFIX`` as an explicit override.
"""

from __future__ import annotations

import os
from typing import Protocol

from oerf.platform.channels.registry import PhoneRegistry

DEMO_NUMBERS_PREFIX = "/oerf/demo-numbers"


def demo_numbers_prefix() -> str:
    """SSM prefix for live party numbers. Unset keeps the main-stage path."""

    raw = os.environ.get("DEMO_NUMBERS_PREFIX", DEMO_NUMBERS_PREFIX).strip()
    return raw or DEMO_NUMBERS_PREFIX


def _numbers_root(prefix: str | None) -> str:
    raw = demo_numbers_prefix() if prefix is None else prefix
    root = raw.strip().rstrip("/")
    if not root.startswith("/"):
        raise AddressError("a demo-number prefix must be an absolute SSM path")
    return root


class AddressError(ValueError):
    """The party address cannot be resolved. The message names no number."""


class ParameterReader(Protocol):
    def get(self, name: str) -> str:
        """Return one parameter value. Callers do not log it."""


def channels_are_live(mock_whatsapp: str | None = None) -> bool:
    """True only when WhatsApp mock mode is explicitly off."""

    flag = os.environ.get("USE_MOCK_WHATSAPP", "true") if mock_whatsapp is None else mock_whatsapp
    return flag.strip().lower() == "false"


def demo_number_name(tenant_id: str, role: str, *, prefix: str | None = None) -> str:
    """The SSM name for one tenant role. The value is not part of the name.

    ``prefix`` omitted uses :func:`demo_numbers_prefix`. Drivers use
    :func:`driver_demo_number_name` so the contact id stays in the path.
    """

    tenant = tenant_id.strip()
    party = role.strip()
    if not tenant or not party:
        raise AddressError("a demo-number parameter needs a tenant and a role")
    return f"{_numbers_root(prefix)}/{tenant}/{party}"


def driver_demo_number_name(
    tenant_id: str,
    contact_id: str,
    *,
    prefix: str | None = None,
) -> str:
    """The SSM name for one driver's number. The number itself is not included.

    ``prefix`` omitted uses :func:`demo_numbers_prefix`, the same root as
    every other role. Callers that know the stage pass that stage's prefix.
    """

    tenant = tenant_id.strip()
    contact = contact_id.strip()
    if not tenant or not contact:
        raise AddressError("a driver demo-number parameter needs a tenant and contact")
    return f"{_numbers_root(prefix)}/{tenant}/driver/{contact}"


def party_demo_number_name(
    tenant_id: str,
    role: str,
    contact_id: str,
    *,
    prefix: str | None = None,
) -> str:
    """The SSM name for one non-driver party's own number.

    ``{prefix}/{tenant}/{role}/{contact_id}``. A tenant that sets this gives
    that one contact its own number instead of the shared per-role one.
    """

    tenant = tenant_id.strip()
    party = role.strip()
    contact = contact_id.strip()
    if not tenant or not party or not contact:
        raise AddressError("a party demo-number parameter needs a tenant, role, and contact")
    return f"{_numbers_root(prefix)}/{tenant}/{party}/{contact}"


def resolve_party_address(
    tenant_id: str,
    role: str,
    contact_id: str,
    *,
    registry: PhoneRegistry | None,
    parameters: ParameterReader | None,
    live: bool,
    prefix: str | None = None,
) -> str:
    """The address to send to. Live reads SSM. Mocked reads the registry.

    ``prefix`` omitted uses :func:`demo_numbers_prefix` for every role.

    Live order (K20 fire per-resident numbers):

    * ``driver`` keeps its frozen per-contact path ``{tenant}/driver/{contact}``.
    * every other role prefers its own ``{tenant}/{role}/{contact}`` when the
      tenant sets one, and otherwise uses the shared ``{tenant}/{role}``.

    The shared role number is tried first so an existing role-only deployment
    (cold-chain ``facility``/``ops_manager``) is never re-routed to a stray
    per-contact parameter.

    A guest contact (``AUD-`` or ``C-SBX-``) always uses the registry number
    written when that phone joined. Live mode does not look that number up
    in SSM.
    """

    if _joined_guest(contact_id):
        return _registry_address(tenant_id, contact_id, registry)
    if live:
        if parameters is None:
            raise AddressError("live channels need the demo-numbers parameter")
        root = prefix if prefix is not None else demo_numbers_prefix()
        if role.strip() == "driver":
            value = parameters.get(driver_demo_number_name(tenant_id, contact_id, prefix=root))
            if not value.strip():
                raise AddressError("the demo-numbers parameter is empty")
            return value.strip()
        role_name = demo_number_name(tenant_id, role, prefix=root)
        shared = parameters.get(role_name)
        if isinstance(shared, str) and shared.strip():
            return shared.strip()
        per_contact = parameters.get(
            party_demo_number_name(tenant_id, role, contact_id, prefix=root)
        )
        if not per_contact.strip():
            raise AddressError("the demo-numbers parameter is empty")
        return per_contact.strip()
    return _registry_address(tenant_id, contact_id, registry)


def _joined_guest(contact_id: str) -> bool:
    """True for a phone that registered itself. Seeded contacts stay on SSM."""

    contact = contact_id.strip()
    return contact.startswith("AUD-") or contact.startswith("C-SBX-")


def _registry_address(
    tenant_id: str,
    contact_id: str,
    registry: PhoneRegistry | None,
) -> str:
    if registry is None:
        raise AddressError("the contact registry has no address for this party")
    contact = registry.get_contact(tenant_id, contact_id.strip())
    if contact is None or not contact.e164.strip():
        raise AddressError("the contact registry has no address for this party")
    return contact.e164
