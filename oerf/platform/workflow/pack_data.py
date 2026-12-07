"""Locate and read a domain pack's data files (K28).

The platform runtime must not name one pack's directory. Cadence policies,
their schema, the message catalog, and the step-handler modules all live in the
pack the incident belongs to. This module resolves those files from the
installed ``domains`` package by domain id, with cold chain as the default so
existing behaviour is unchanged.
"""

from __future__ import annotations

import json
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import Any

from oerf.platform.tenancy.schema_registry import DomainSchemaRegistry

#: The platform's first pack. A caller that does not know a domain gets this.
COLD_CHAIN_DOMAIN = "cold_chain_excursion"


@cache
def _registry() -> DomainSchemaRegistry:
    return DomainSchemaRegistry(Path(str(files("domains"))))


def pack_path(domain: str | None, filename: str) -> Path:
    """The absolute path of ``filename`` inside ``domain``'s pack.

    A missing or blank domain falls back to the cold-chain pack. The registry
    rejects any id or filename that would escape the domains directory.
    """

    resolved = (domain or "").strip() or COLD_CHAIN_DOMAIN
    return _registry().path(resolved, filename)


def read_pack_file(domain: str | None, filename: str) -> str:
    """The text of one pack file. Raises when the pack or file is missing."""

    path = pack_path(domain, filename)
    return path.read_text(encoding="utf-8")


def read_pack_json(domain: str | None, filename: str) -> dict[str, Any]:
    """Parse one pack file as a JSON object."""

    return json.loads(read_pack_file(domain, filename))
