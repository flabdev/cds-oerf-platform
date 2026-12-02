"""Platform section and pack section validate independently of cold-chain models."""

import json
import shutil
from pathlib import Path

import pytest

from oerf.platform.tenancy.config_resolver import (
    PLATFORM_SCHEMA,
    ConfigInvalid,
    FileConfigRepository,
    PlatformConfig,
    ResolvedDocument,
    as_cold_chain,
    find_repo_root,
    get_config,
    split_config,
    validate_config_sections,
)

_PACK = find_repo_root() / "tests" / "fixtures" / "packs" / "sample_alarm"


def test_second_pack_resolves_through_the_repository(tmp_path: Path) -> None:
    root = _repository_root(tmp_path)
    override = root / "sim" / "seed" / "t9" / "domains"
    override.mkdir(parents=True)
    (override / "sample_alarm.json").write_text(
        json.dumps({"alarm_code": "A2"}),
        encoding="utf-8",
    )

    resolved = get_config(
        "t9",
        "sample_alarm",
        repository=FileConfigRepository(root),
    )

    assert isinstance(resolved, ResolvedDocument)
    assert resolved.domain == "sample_alarm"
    assert resolved.section == {"alarm_code": "A2"}
    assert resolved.communication_profile.tone == "urgent"
    assert "product_profiles" not in resolved.section
    assert "ResolvedConfig" not in get_config.__code__.co_names
    assert "read_schema" not in get_config.__code__.co_names
    with pytest.raises(ConfigInvalid, match="no cold-chain adapter"):
        as_cold_chain(resolved)


def test_second_pack_repository_rejects_a_section_the_schema_forbids(tmp_path: Path) -> None:
    root = _repository_root(tmp_path)
    override = root / "sim" / "seed" / "t9" / "domains"
    override.mkdir(parents=True)
    (override / "sample_alarm.json").write_text(
        json.dumps({"alarm_code": 12}),
        encoding="utf-8",
    )

    with pytest.raises(ConfigInvalid, match="sample_alarm"):
        get_config("t9", "sample_alarm", repository=FileConfigRepository(root))


def test_second_pack_validates_without_cold_chain_models() -> None:
    platform, section = _sample()

    validate_config_sections(
        platform,
        section,
        platform_schema=PLATFORM_SCHEMA,
        domain_schema=_domain_schema(),
        pack_id="sample_alarm",
    )
    resolved = PlatformConfig.model_validate(platform)

    assert resolved.domain == "sample_alarm"
    assert resolved.communication_profile.tone == "urgent"
    assert resolved.communication_profile.locale == "en"
    assert resolved.communication_profile.branding == "Sample Alarm"
    assert "product_profiles" not in PlatformConfig.model_fields
    assert "ProductProfile" not in validate_config_sections.__code__.co_names
    assert "ResolvedConfig" not in validate_config_sections.__code__.co_names


def test_second_pack_rejects_a_domain_section_the_schema_forbids() -> None:
    platform, section = _sample()
    section["alarm_code"] = 12

    with pytest.raises(ConfigInvalid, match="sample_alarm"):
        validate_config_sections(
            platform,
            section,
            platform_schema=PLATFORM_SCHEMA,
            domain_schema=_domain_schema(),
            pack_id="sample_alarm",
        )


def test_platform_section_rejects_a_string_communication_profile() -> None:
    platform, section = _sample()
    platform["communication_profile"] = "cp_default_v1"

    with pytest.raises(ConfigInvalid, match="sample_alarm"):
        validate_config_sections(
            platform,
            section,
            platform_schema=PLATFORM_SCHEMA,
            domain_schema=_domain_schema(),
            pack_id="sample_alarm",
        )


def test_cold_chain_document_splits_platform_keys_out_of_the_domain_section() -> None:
    defaults = json.loads(
        (find_repo_root() / "domains" / "cold_chain_excursion" / "defaults.json").read_text(
            encoding="utf-8"
        )
    )

    platform, section = split_config(defaults)

    assert set(platform) == {
        "domain",
        "version",
        "status",
        "evidence",
        "calendar",
        "communication_profile",
    }
    assert "product_profiles" in section
    assert "communication_profile" not in section
    assert "channels" not in platform["communication_profile"]


def _repository_root(tmp_path: Path) -> Path:
    pack = tmp_path / "domains" / "sample_alarm"
    pack.mkdir(parents=True)
    shutil.copy(_PACK / "pack.json", pack / "pack.json")
    shutil.copy(_PACK / "domain_schema.json", pack / "domain_schema.json")
    platform, section = _sample()
    (pack / "defaults.json").write_text(
        json.dumps({**platform, **section}),
        encoding="utf-8",
    )
    tenant = tmp_path / "sim" / "seed" / "t9"
    tenant.mkdir(parents=True)
    (tenant / "tenant.json").write_text(
        json.dumps({"tenant_id": "t9", "domains": ["sample_alarm"]}),
        encoding="utf-8",
    )
    return tmp_path


def _sample() -> tuple[dict, dict]:
    platform = {
        "domain": "sample_alarm",
        "version": 1,
        "status": "published",
        "calendar": "cal_24x7",
        "evidence": {"min_confidence": 0.5},
        "communication_profile": {
            "tone": "urgent",
            "locale": "en",
            "branding": "Sample Alarm",
        },
    }
    return platform, {"alarm_code": "A1"}


def _domain_schema() -> dict:
    return json.loads((_PACK / "domain_schema.json").read_text(encoding="utf-8"))


def test_sample_pack_manifest_names_its_schema() -> None:
    pack = json.loads((_PACK / "pack.json").read_text(encoding="utf-8"))

    assert pack["id"] == "sample_alarm"
    assert Path(pack["domain_schema"]).name == "domain_schema.json"
