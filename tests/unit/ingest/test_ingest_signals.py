"""Fire-domain signals resolve from the registry and normalize."""

from oerf.platform.ingest.signals import (
    FIRE_HEAT_READING,
    FIRE_SMOKE_DETECTOR,
    SIGNAL_REGISTRY,
    signal_for_event,
)


def test_smoke_detector_declares_its_mapping() -> None:
    assert FIRE_SMOKE_DETECTOR.source == "sim.fire"
    assert FIRE_SMOKE_DETECTOR.detail_type == "SmokeDetector"
    assert FIRE_SMOKE_DETECTOR.metric == "smoke_alarm"
    assert FIRE_SMOKE_DETECTOR.value_field == "value"
    assert FIRE_SMOKE_DETECTOR.unit == "1"
    assert FIRE_SMOKE_DETECTOR.timestamp_field == "ts"
    assert FIRE_SMOKE_DETECTOR.rule_id == "SmokeDetectorRule"
    assert FIRE_SMOKE_DETECTOR.location_fields == ("lat", "lon")


def test_heat_reading_declares_its_mapping() -> None:
    assert FIRE_HEAT_READING.source == "sim.fire"
    assert FIRE_HEAT_READING.detail_type == "HeatReading"
    assert FIRE_HEAT_READING.metric == "heat_c"
    assert FIRE_HEAT_READING.value_field == "heat_c"
    assert FIRE_HEAT_READING.unit == "Cel"
    assert FIRE_HEAT_READING.timestamp_field == "ts"
    assert FIRE_HEAT_READING.rule_id == "HeatReadingRule"
    assert FIRE_HEAT_READING.location_fields == ("lat", "lon")


def test_registry_keeps_the_cold_chain_first_and_the_fire_signals_last() -> None:
    assert SIGNAL_REGISTRY[-2:] == (FIRE_SMOKE_DETECTOR, FIRE_HEAT_READING)
    assert SIGNAL_REGISTRY[0].detail_type == "TemperatureReading"


def test_fire_events_resolve_from_the_registry() -> None:
    assert signal_for_event("sim.fire", "SmokeDetector") == FIRE_SMOKE_DETECTOR
    assert signal_for_event("sim.fire", "HeatReading") == FIRE_HEAT_READING
    assert signal_for_event("sim.fire", "DetectorAlarm") is None


def test_smoke_detector_normalizes_to_a_generic_measurement() -> None:
    measurement = FIRE_SMOKE_DETECTOR.normalize(
        {
            "value": 1,
            "ts": "2026-10-20T10:16:00Z",
            "lat": 17.47,
            "lon": 78.42,
        }
    )

    assert measurement.model_dump(mode="json") == {
        "metric": "smoke_alarm",
        "value": 1.0,
        "unit": "1",
        "location": {"latitude": 17.47, "longitude": 78.42},
        "time": "2026-10-20T10:16:00Z",
    }


def test_heat_reading_normalizes_to_a_generic_measurement() -> None:
    measurement = FIRE_HEAT_READING.normalize(
        {
            "heat_c": 57.5,
            "ts": "2026-10-20T10:16:00Z",
            "lat": 17.47,
            "lon": 78.42,
        }
    )

    assert measurement.metric == "heat_c"
    assert measurement.value == 57.5
    assert measurement.unit == "Cel"
    assert measurement.location == {"latitude": 17.47, "longitude": 78.42}
