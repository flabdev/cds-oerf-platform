"""Domain pack lookup rejects escaping ids and reads the pack schema."""

import json
from pathlib import Path

import pytest

from oerf.platform.tenancy.config_errors import ConfigInvalid
from oerf.platform.tenancy.config_resolver import FileConfigRepository
from oerf.platform.tenancy.dynamo_config import DynamoConfigRepository
from oerf.platform.tenancy.schema_registry import DomainSchemaRegistry
from tests.unit.support.fake_dynamo import FakeDynamoClient


def test_schema_comes_from_the_pack_and_domains_are_listed() -> None:
    registry = FileConfigRepository().schema_registry

    schema = registry.schema("cold_chain_excursion")

    assert "trigger" in schema["properties"]
    assert "communication_profile" not in schema["properties"]
    assert registry.registered_domains() == ("building_fire_alert", "cold_chain_excursion")


@pytest.mark.parametrize(
    "domain_id",
    ["", "../outside", "nested/domain", ".", "..", "nested\\domain"],
)
def test_invalid_domain_ids_are_rejected(domain_id: str) -> None:
    registry = FileConfigRepository().schema_registry

    with pytest.raises(ConfigInvalid, match="valid domain id"):
        registry.schema(domain_id)


def test_an_absolute_domain_id_is_rejected() -> None:
    registry = FileConfigRepository().schema_registry

    with pytest.raises(ConfigInvalid, match="valid domain id"):
        registry.schema(str(Path.cwd().anchor or "/"))


def test_a_missing_domain_schema_is_rejected(tmp_path: Path) -> None:
    _pack(tmp_path, "orphan", schema_name="domain_schema.json")
    registry = DomainSchemaRegistry(tmp_path)

    with pytest.raises(ConfigInvalid, match="missing"):
        registry.schema("orphan")


def test_a_non_object_domain_schema_is_rejected(tmp_path: Path) -> None:
    domain = _pack(tmp_path, "sample_alarm", schema_name="domain_schema.json")
    (domain / "domain_schema.json").write_text("[1, 2]\n", encoding="utf-8")
    registry = DomainSchemaRegistry(tmp_path)

    with pytest.raises(ConfigInvalid, match="object"):
        registry.schema("sample_alarm")


def test_parent_files_are_not_readable_through_a_domain_id(tmp_path: Path) -> None:
    (tmp_path / "schema.json").write_text(
        json.dumps({"type": "object", "title": "ESCAPED"}) + "\n",
        encoding="utf-8",
    )
    (tmp_path / "defaults.json").write_text(
        json.dumps({"leaked": True}) + "\n",
        encoding="utf-8",
    )
    (tmp_path / "domains").mkdir()
    repository = FileConfigRepository(tmp_path)

    with pytest.raises(ConfigInvalid, match="valid domain id"):
        repository.read_schema("..")
    with pytest.raises(ConfigInvalid, match="valid domain id"):
        repository.read_defaults("..")


def test_file_and_dynamo_lookups_reject_an_escaping_domain() -> None:
    files = FileConfigRepository()
    dynamo = DynamoConfigRepository(FakeDynamoClient(), "tenant")
    lookups = (
        files.read_defaults,
        files.read_schema,
        files.read_pack,
        files.read_domain_schema,
        dynamo.read_schema,
        dynamo.read_pack,
        dynamo.read_domain_schema,
        dynamo.read_defaults,
    )

    for lookup in lookups:
        with pytest.raises(ConfigInvalid, match="valid domain id"):
            lookup("..")


def test_tenant_seed_lookup_rejects_a_parent_domain(tmp_path: Path) -> None:
    leaked = tmp_path / "sim" / "seed" / "t1" / "outside.json"
    leaked.parent.mkdir(parents=True)
    leaked.write_text('{"leaked": true}\n', encoding="utf-8")
    (tmp_path / "domains").mkdir()
    repository = FileConfigRepository(tmp_path)

    with pytest.raises(ConfigInvalid, match="valid domain id"):
        repository.read_tenant_config("t1", "../outside")


def _pack(root: Path, domain_id: str, *, schema_name: str) -> Path:
    domain = root / domain_id
    domain.mkdir()
    (domain / "pack.json").write_text(
        json.dumps({"id": domain_id, "version": 1, "domain_schema": schema_name}) + "\n",
        encoding="utf-8",
    )
    return domain
