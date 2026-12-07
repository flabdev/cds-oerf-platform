"""Domain signal contracts used by ingest and EventBridge infrastructure."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from math import isfinite

from pydantic import BaseModel, ConfigDict, Field, field_validator


class GenericMeasurement(BaseModel):
    """Normalized, domain-neutral representation persisted for each signal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    metric: str = Field(min_length=1)
    value: float
    unit: str = Field(min_length=1)
    location: dict[str, float] | None
    time: datetime

    @field_validator("value")
    @classmethod
    def finite_value(cls, value: float) -> float:
        if not isfinite(value):
            raise ValueError("measurement value must be finite")
        return value


@dataclass(frozen=True, slots=True)
class SignalDefinition:
    """EventBridge identity and generic measurement mapping for one signal."""

    source: str
    detail_type: str
    metric: str
    value_field: str
    unit: str
    timestamp_field: str
    rule_id: str
    location_fields: tuple[str, str] | None = None

    def __post_init__(self) -> None:
        for name in (
            "source", "detail_type", "metric", "value_field", "unit",
            "timestamp_field", "rule_id",
        ):
            if not getattr(self, name).strip():
                raise ValueError(f"{name} must be a non-empty string")
        if self.location_fields is not None and len(self.location_fields) != 2:
            raise ValueError("location_fields must contain latitude and longitude field names")

    def normalize(self, detail: object) -> GenericMeasurement:
        """Map a source-specific detail object onto the generic signal contract."""
        if not isinstance(detail, dict):
            raise ValueError("signal detail must be an object")
        value = detail.get(self.value_field)
        timestamp = detail.get(self.timestamp_field)
        if not isinstance(timestamp, (str, datetime)):
            raise ValueError(f"{self.timestamp_field} must be a timestamp")
        location = None
        if self.location_fields is not None:
            latitude, longitude = (detail.get(field) for field in self.location_fields)
            if latitude is not None and longitude is not None:
                location = {"latitude": latitude, "longitude": longitude}
        return GenericMeasurement(
            metric=self.metric,
            value=value,
            unit=self.unit,
            location=location,
            time=timestamp,
        )


COLD_CHAIN_TEMPERATURE = SignalDefinition(
    source="sim.reefer",
    detail_type="TemperatureReading",
    metric="temperature_c",
    value_field="temperature_c",
    unit="Cel",
    timestamp_field="ts",
    # Keep the deployed logical id stable while constructing rules from registry.
    rule_id="TemperatureReadingRule",
    location_fields=("lat", "lon"),
)

GENERIC_SCALAR_SIGNAL = SignalDefinition(
    source="sim.sensor",
    detail_type="MetricReading",
    metric="generic_metric",
    value_field="value",
    unit="1",
    timestamp_field="ts",
    rule_id="GenericMetricReadingRule",
    location_fields=("lat", "lon"),
)

FIRE_SMOKE_DETECTOR = SignalDefinition(
    source="sim.fire",
    detail_type="SmokeDetector",
    metric="smoke_alarm",
    value_field="value",
    unit="1",
    timestamp_field="ts",
    rule_id="SmokeDetectorRule",
    location_fields=("lat", "lon"),
)

FIRE_HEAT_READING = SignalDefinition(
    source="sim.fire",
    detail_type="HeatReading",
    metric="heat_c",
    value_field="heat_c",
    unit="Cel",
    timestamp_field="ts",
    rule_id="HeatReadingRule",
    location_fields=("lat", "lon"),
)

SIGNAL_REGISTRY = (
    COLD_CHAIN_TEMPERATURE,
    GENERIC_SCALAR_SIGNAL,
    FIRE_SMOKE_DETECTOR,
    FIRE_HEAT_READING,
)
_SIGNAL_BY_EVENT = {
    (definition.source, definition.detail_type): definition for definition in SIGNAL_REGISTRY
}
if len(_SIGNAL_BY_EVENT) != len(SIGNAL_REGISTRY):
    raise ValueError("signal registry contains duplicate source/detail-type pairs")


def signal_for_event(source: object, detail_type: object) -> SignalDefinition | None:
    """Return the registered definition for an EventBridge identity, if any."""
    if not isinstance(source, str) or not isinstance(detail_type, str):
        return None
    return _SIGNAL_BY_EVENT.get((source, detail_type))
