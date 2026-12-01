"""Tests for the packaged-domain tenant config schema registry."""

import json
from pathlib import Path

import pytest

from oerf.platform.tenancy.config_resolver import ConfigInvalid, FileConfigRepository
from oerf.platform.tenancy.schema_registry import DomainSchemaRegistry


def test_registry_returns_schema_for_domain(tmp_path: Path) -> None:
    domain_dir = tmp_path / "domains" / "building_fire_alert"
    domain_dir.mkdir(parents=True)
    schema = {"type": "object", "properties": {"domain": {"const": "building_fire_alert"}}}
    (domain_dir / "schema.json").write_text(json.dumps(schema), encoding="utf-8")
    registry = DomainSchemaRegistry(tmp_path / "domains")

    assert registry.schema_for("building_fire_alert") == schema
    assert registry.registered_domains() == ("building_fire_alert",)


def test_file_config_repository_uses_domain_schema_registry() -> None:
    repository = FileConfigRepository()

    assert repository.read_schema("cold_chain_excursion")["properties"]["domain"] == {
        "const": "cold_chain_excursion"
    }
    assert "cold_chain_excursion" in repository.schema_registry.registered_domains()


@pytest.mark.parametrize("domain", ["", "../outside", "nested/domain", ".", ".."])
def test_invalid_domain_id_is_rejected(domain: str, tmp_path: Path) -> None:
    registry = DomainSchemaRegistry(tmp_path)

    with pytest.raises(ConfigInvalid, match="valid domain id"):
        registry.schema_for(domain)


def test_missing_and_non_object_schemas_are_rejected(tmp_path: Path) -> None:
    registry = DomainSchemaRegistry(tmp_path)
    with pytest.raises(ConfigInvalid, match="has no schema"):
        registry.schema_for("missing")

    domain_dir = tmp_path / "invalid"
    domain_dir.mkdir()
    (domain_dir / "schema.json").write_text("[]", encoding="utf-8")
    with pytest.raises(ConfigInvalid, match="must contain a JSON object"):
        registry.schema_for("invalid")
