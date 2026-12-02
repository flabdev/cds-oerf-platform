"""Domain signal registry contract."""

from oerf.platform.ingest.signals import (
    COLD_CHAIN_TEMPERATURE,
    SIGNAL_REGISTRY,
    signal_for_event,
)


def test_cold_chain_temperature_declares_generic_measurement_mapping() -> None:
    assert COLD_CHAIN_TEMPERATURE.metric == "temperature_c"
    assert COLD_CHAIN_TEMPERATURE.value_field == "temperature_c"
    assert COLD_CHAIN_TEMPERATURE.unit == "Cel"
    assert COLD_CHAIN_TEMPERATURE.timestamp_field == "ts"
    assert COLD_CHAIN_TEMPERATURE.location_fields == ("lat", "lon")
    assert COLD_CHAIN_TEMPERATURE.rule_id == "TemperatureReadingRule"


def test_signal_lookup_is_exact_and_rejects_unregistered_identities() -> None:
    assert signal_for_event("sim.reefer", "TemperatureReading") == COLD_CHAIN_TEMPERATURE
    assert signal_for_event("sim.fire", "DetectorAlarm") is None
    assert signal_for_event(None, "TemperatureReading") is None


def test_signal_normalizes_temperature_detail_to_generic_measurement() -> None:
    measurement = COLD_CHAIN_TEMPERATURE.normalize(
        {
            "temperature_c": 4.5,
            "ts": "2026-10-20T10:16:00Z",
            "lat": 17.4,
            "lon": 78.3,
        }
    )
    assert measurement.model_dump(mode="json") == {
        "metric": "temperature_c",
        "value": 4.5,
        "unit": "Cel",
        "location": {"latitude": 17.4, "longitude": 78.3},
        "time": "2026-10-20T10:16:00Z",
    }
