"""Platform section and pack section validate independently of cold-chain models."""

import json
from pathlib import Path

import pytest

from oerf.platform.tenancy.config_resolver import (
    PLATFORM_SCHEMA,
    ConfigInvalid,
    PlatformConfig,
    find_repo_root,
    split_config,
    validate_config_sections,
)

_PACK = find_repo_root() / "tests" / "fixtures" / "packs" / "sample_alarm"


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
