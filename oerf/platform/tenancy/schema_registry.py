"""Resolve tenant-config JSON Schemas from packaged domain packs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from oerf.platform.tenancy.config_errors import ConfigInvalid


class DomainSchemaRegistry:
    """Look up a domain's tenant-config schema in its packaged domain pack."""

    def __init__(self, domains_dir: Path) -> None:
        self._domains_dir = domains_dir

    def schema_for(self, domain: str) -> dict[str, Any]:
        """Return the JSON object schema registered for ``domain``."""

        domain_id = domain.strip()
        if not domain_id or domain_id in {".", ".."} or Path(domain_id).name != domain_id:
            raise ConfigInvalid("domain schema lookup requires a valid domain id")

        path = self._domains_dir / domain_id / "schema.json"
        if not path.is_file():
            raise ConfigInvalid(f"domain {domain_id!r} has no schema")
        try:
            schema = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ConfigInvalid(f"schema file {path} is not valid JSON") from exc
        if not isinstance(schema, dict):
            raise ConfigInvalid(f"schema file {path} must contain a JSON object")
        return schema

    def registered_domains(self) -> tuple[str, ...]:
        """Return domain ids whose pack contains a tenant-config schema."""

        if not self._domains_dir.is_dir():
            return ()
        return tuple(
            sorted(
                path.name
                for path in self._domains_dir.iterdir()
                if path.is_dir() and (path / "schema.json").is_file()
            )
        )
