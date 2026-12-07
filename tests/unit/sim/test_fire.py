"""Tests for the building fire alert simulator."""

import json
from datetime import UTC, datetime

import pytest

from sim.fire import (
    generate_fire_events,
    heat_event,
    main,
    smoke_detector_event,
)

MOMENT = datetime(2026, 10, 20, 10, 8, tzinfo=UTC)


def test_smoke_detector_event_uses_the_registered_identity() -> None:
    event = smoke_detector_event(
        tenant_id="t3",
        building_id="BLD-01",
        device_id="SD-3001",
        moment=MOMENT,
        value=1.0,
        seq=1,
        lat=17.47,
        lon=78.42,
    )

    assert event["source"] == "sim.fire"
    assert event["detail-type"] == "SmokeDetector"
    assert event["detail"]["tenant_id"] == "t3"
    assert event["detail"]["shipment_id"] == "BLD-01"
    assert event["detail"]["device_id"] == "SD-3001"
    assert event["detail"]["ts"] == "2026-10-20T10:08:00Z"
    assert event["detail"]["value"] == 1.0
    assert event["detail"]["lat"] == 17.47
    assert event["detail"]["lon"] == 78.42


def test_heat_event_uses_the_registered_identity() -> None:
    event = heat_event(
        tenant_id="t3",
        building_id="BLD-01",
        device_id="HD-4001",
        moment=MOMENT,
        heat_c=57.5,
        seq=3,
        lat=17.47,
        lon=78.42,
    )

    assert event["source"] == "sim.fire"
    assert event["detail-type"] == "HeatReading"
    assert event["detail"]["heat_c"] == 57.5
    assert event["detail"]["ts"] == "2026-10-20T10:08:00Z"


def test_smoke_scenario_raises_the_alarm() -> None:
    events = generate_fire_events(
        tenant_id="t3", building_id="BLD-01", scenario="smoke", signal="smoke"
    )
    values = [event["detail"]["value"] for event in events]

    assert max(values) == 1.0
    assert values[0] == 0.0
    assert events[0]["detail-type"] == "SmokeDetector"


def test_heat_scenario_crosses_the_alarm_threshold() -> None:
    events = generate_fire_events(
        tenant_id="t3", building_id="BLD-01", scenario="heat", signal="heat"
    )
    temperatures = [event["detail"]["heat_c"] for event in events]

    assert max(temperatures) > 57
    assert temperatures[0] == 22.0
    assert events[0]["detail-type"] == "HeatReading"


def test_generation_is_deterministic() -> None:
    kwargs = {"tenant_id": "t3", "building_id": "BLD-01", "scenario": "smoke", "signal": "smoke"}

    assert generate_fire_events(**kwargs) == generate_fire_events(**kwargs)


def test_unknown_signal_or_scenario_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown signal"):
        generate_fire_events(
            tenant_id="t3", building_id="BLD-01", scenario="smoke", signal="gas"
        )
    with pytest.raises(ValueError, match="unknown scenario"):
        generate_fire_events(
            tenant_id="t3", building_id="BLD-01", scenario="meltdown", signal="smoke"
        )


def test_cli_prints_eventbridge_json(capsys) -> None:
    exit_code = main(
        [
            "--tenant",
            "t3",
            "--building",
            "BLD-01",
            "--signal",
            "smoke",
            "--scenario",
            "smoke",
        ]
    )

    printed = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert printed[0]["source"] == "sim.fire"
    assert printed[0]["detail-type"] == "SmokeDetector"
    assert printed[0]["detail"]["shipment_id"] == "BLD-01"
