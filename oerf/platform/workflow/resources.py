"""The resource types a domain pack ranks, and the model it ranks them with.

A pack may declare a ``resources`` block in ``pack.json``::

    "resources": {
      "ranking": "distance",
      "types": [
        {"id": "facility", "label": "Cold store", "roles": ["facility"]},
        {"id": "assembly_point", "label": "Assembly point", "roles": ["security"]}
      ]
    }

The block is optional. A pack without one keeps the platform default: a single
``facility`` type ranked by the cold-chain ``allowance_projection`` model, so
the deployed cold-chain pack is unchanged (ADR-044 section 7). The ranking
model names how a caller orders candidates; it never changes the cold-chain
allowance maths.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import Any

from oerf.platform.tenancy.config_errors import ConfigInvalid
from oerf.platform.tenancy.schema_registry import DomainSchemaRegistry

PACK_FILE = "pack.json"

#: Order candidates by great-circle distance from the incident's origin.
RANKING_DISTANCE = "distance"
#: Order candidates by the cold-chain projection and allowance check.
RANKING_ALLOWANCE_PROJECTION = "allowance_projection"

_RANKING_MODELS = frozenset({RANKING_DISTANCE, RANKING_ALLOWANCE_PROJECTION})

#: The model the platform ships first. Cold chain keeps this.
DEFAULT_RANKING = RANKING_ALLOWANCE_PROJECTION


@dataclass(frozen=True)
class ResourceType:
    """One kind of resource a pack ranks."""

    id: str
    label: str
    roles: tuple[str, ...] = ()


@dataclass(frozen=True)
class DomainResources:
    """A pack's resource types and the ranking model a caller uses."""

    domain: str
    ranking: str
    types: tuple[ResourceType, ...]

    def resource_type(self, type_id: str) -> ResourceType | None:
        for resource_type in self.types:
            if resource_type.id == type_id:
                return resource_type
        return None

    def ids(self) -> tuple[str, ...]:
        return tuple(resource_type.id for resource_type in self.types)


def cold_chain_resources() -> DomainResources:
    """The platform default, used when a pack declares no ``resources`` block."""

    return DomainResources(
        domain="cold_chain_excursion",
        ranking=DEFAULT_RANKING,
        types=(
            ResourceType(id="facility", label="Facility", roles=("facility",)),
        ),
    )


class ResourceRegistry:
    """Read the ``resources`` block from each pack under a domains directory."""

    def __init__(self, domains_dir: Path) -> None:
        self._schema = DomainSchemaRegistry(domains_dir)

    def registered_domains(self) -> tuple[str, ...]:
        return self._schema.registered_domains()

    def load(self, domain: str) -> DomainResources:
        pack = self._schema.read(domain, PACK_FILE, kind="pack")
        return _parse(domain, pack.get("resources"))


@cache
def _default_registry() -> ResourceRegistry:
    return ResourceRegistry(Path(str(files("domains"))))


@cache
def load_resources(domain: str) -> DomainResources:
    """Load a pack's resource types from the installed ``domains`` package.

    A pack without a ``resources`` block resolves to the platform default
    (one ``facility`` type, ``allowance_projection`` ranking). The result is
    cached. Callers that need another root construct ``ResourceRegistry``.
    """

    try:
        return _default_registry().load(domain)
    except ConfigInvalid:
        return cold_chain_resources()


def _parse(domain: str, block: Any) -> DomainResources:
    if block is None:
        return DomainResources(
            domain=domain, ranking=DEFAULT_RANKING, types=cold_chain_resources().types
        )
    if not isinstance(block, dict):
        raise ConfigInvalid("pack resources must be a mapping when present")
    ranking = block.get("ranking", DEFAULT_RANKING)
    if not isinstance(ranking, str) or ranking not in _RANKING_MODELS:
        raise ConfigInvalid(
            f"pack resources ranking must be one of {sorted(_RANKING_MODELS)}"
        )
    raw_types = block.get("types")
    if not isinstance(raw_types, list) or not raw_types:
        raise ConfigInvalid("pack resources types must be a non-empty list")
    types = tuple(_resource_type(item) for item in raw_types)
    if len({resource_type.id for resource_type in types}) != len(types):
        raise ConfigInvalid("pack resources types must have unique ids")
    return DomainResources(domain=domain, ranking=ranking, types=types)


def _resource_type(item: Any) -> ResourceType:
    if not isinstance(item, dict):
        raise ConfigInvalid("a pack resource type must be a mapping")
    type_id = item.get("id")
    if not isinstance(type_id, str) or not type_id.strip():
        raise ConfigInvalid("a pack resource type needs a non-empty id")
    label = item.get("label")
    if label is None:
        label = type_id
    if not isinstance(label, str) or not label.strip():
        raise ConfigInvalid("a pack resource type label must be a non-empty string")
    roles = item.get("roles", [])
    if not isinstance(roles, list) or not all(isinstance(role, str) for role in roles):
        raise ConfigInvalid("a pack resource type roles must be a list of strings")
    return ResourceType(
        id=type_id.strip(),
        label=label.strip(),
        roles=tuple(role.strip() for role in roles if role.strip()),
    )
