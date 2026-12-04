"""The domain-pack resource types and ranking model (K14).

Cold chain declares one ``facility`` type with the ``allowance_projection``
model, so its candidates and order are unchanged. A synthetic second pack can
declare a distance-ranked type and resolve its own ranking without any change
to core code.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from oerf.platform.tenancy.config_errors import ConfigInvalid
from oerf.platform.workflow import (
    RANKING_ALLOWANCE_PROJECTION,
    RANKING_DISTANCE,
    ResourceRegistry,
    cold_chain_resources,
    load_resources,
)


def _write_pack(root: Path, domain: str, resources: object) -> None:
    pack = root / domain
    pack.mkdir(parents=True)
    document: dict = {"id": domain, "version": 1, "domain_schema": "domain_schema.json"}
    if resources is not None:
        document["resources"] = resources
    (pack / "pack.json").write_text(json.dumps(document), encoding="utf-8")
    (pack / "domain_schema.json").write_text(
        json.dumps({"type": "object"}), encoding="utf-8"
    )


def test_cold_chain_declares_the_facility_type_and_projection_ranking() -> None:
    resources = load_resources("cold_chain_excursion")

    assert resources.ranking == RANKING_ALLOWANCE_PROJECTION
    assert resources.ids() == ("facility",)
    facility = resources.resource_type("facility")
    assert facility is not None
    assert facility.label == "Cold store"
    assert facility.roles == ("facility",)


def test_a_pack_without_a_resources_block_gets_the_platform_default(tmp_path: Path) -> None:
    _write_pack(tmp_path, "plain", resources=None)

    resources = ResourceRegistry(tmp_path).load("plain")

    assert resources.ranking == RANKING_ALLOWANCE_PROJECTION
    assert resources.ids() == ("facility",)


def test_a_second_pack_resolves_its_own_types_and_ranking(tmp_path: Path) -> None:
    _write_pack(
        tmp_path,
        "building_fire_alert",
        resources={
            "ranking": "distance",
            "types": [
                {"id": "assembly_point", "label": "Assembly point", "roles": ["security"]},
                {"id": "responder", "label": "Fire station"},
            ],
        },
    )

    resources = ResourceRegistry(tmp_path).load("building_fire_alert")

    assert resources.ranking == RANKING_DISTANCE
    assert resources.ids() == ("assembly_point", "responder")
    responder = resources.resource_type("responder")
    assert responder is not None
    assert responder.label == "Fire station"
    assert responder.roles == ()


def test_an_unknown_ranking_model_is_rejected(tmp_path: Path) -> None:
    _write_pack(
        tmp_path,
        "bad_ranking",
        resources={"ranking": "magic", "types": [{"id": "facility"}]},
    )

    with pytest.raises(ConfigInvalid, match="ranking"):
        ResourceRegistry(tmp_path).load("bad_ranking")


def test_an_empty_type_list_is_rejected(tmp_path: Path) -> None:
    _write_pack(tmp_path, "empty_types", resources={"ranking": "distance", "types": []})

    with pytest.raises(ConfigInvalid, match="non-empty"):
        ResourceRegistry(tmp_path).load("empty_types")


def test_duplicate_type_ids_are_rejected(tmp_path: Path) -> None:
    _write_pack(
        tmp_path,
        "dupes",
        resources={"types": [{"id": "facility"}, {"id": "facility"}]},
    )

    with pytest.raises(ConfigInvalid, match="unique"):
        ResourceRegistry(tmp_path).load("dupes")


def test_load_resources_falls_back_to_the_default_for_an_unknown_domain() -> None:
    assert load_resources("does_not_exist") == cold_chain_resources()
