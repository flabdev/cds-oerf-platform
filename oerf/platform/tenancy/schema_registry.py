"""Locate a domain pack's files without leaving the domains directory."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from oerf.platform.tenancy.config_errors import ConfigInvalid


def require_domain_id(domain: str) -> str:
    """Reject a domain id that could escape the domains directory."""

    if (
        not isinstance(domain, str)
        or domain in {"", ".", ".."}
        or "/" in domain
        or "\\" in domain
        or Path(domain).is_absolute()
    ):
        raise ConfigInvalid(f"{domain!r} is not a valid domain id")
    return domain


class DomainSchemaRegistry:
    """Read pack files for one domains directory.

    ``schema`` returns the file named by ``pack.json`` ``domain_schema``.
    ``schema.json`` stays the legacy whole-document schema and is read only
    when a caller asks for that file by name.
    """

    def __init__(self, domains_dir: Path) -> None:
        self._root = domains_dir

    def registered_domains(self) -> tuple[str, ...]:
        """Domain directories that contain a pack manifest."""

        if not self._root.is_dir():
            return ()
        names = [
            path.name
            for path in sorted(self._root.iterdir(), key=lambda item: item.name)
            if path.is_dir() and _valid_directory_name(path.name) and (path / "pack.json").is_file()
        ]
        return tuple(names)

    def schema(self, domain: str) -> dict[str, Any]:
        """Return the domain section schema declared by the pack."""

        pack = self.read(domain, "pack.json", kind="pack")
        name = pack.get("domain_schema")
        if not isinstance(name, str) or not name:
            raise ConfigInvalid(f"pack {domain!r} is missing domain_schema")
        return self.read(domain, name, kind="domain schema")

    def read(self, domain: str, filename: str, *, kind: str) -> dict[str, Any]:
        """Return one JSON object from the domain directory."""

        path = self.path(domain, filename)
        if not path.is_file():
            raise ConfigInvalid(f"domain {domain!r} {kind} is missing")
        return _read_object(path, kind=kind)

    def path(self, domain: str, filename: str) -> Path:
        """Resolve a file inside the domain directory, or reject the lookup."""

        domain_id = require_domain_id(domain)
        relative = _require_filename(filename)
        root = self._root.resolve()
        path = (root / domain_id / relative).resolve()
        if not path.is_relative_to(root):
            raise ConfigInvalid(f"{domain!r} is not a valid domain id")
        return path


def _valid_directory_name(name: str) -> bool:
    try:
        require_domain_id(name)
    except ConfigInvalid:
        return False
    return True


def _require_filename(name: str) -> str:
    if (
        not isinstance(name, str)
        or name in {"", ".", ".."}
        or "/" in name
        or "\\" in name
        or Path(name).is_absolute()
    ):
        raise ConfigInvalid("domain schema path must stay inside the pack")
    return name


def _read_object(path: Path, *, kind: str) -> dict[str, Any]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigInvalid(f"configuration file {path} is not valid JSON") from exc
    if not isinstance(document, dict):
        raise ConfigInvalid(f"{kind} file {path} must contain a JSON object")
    return document
