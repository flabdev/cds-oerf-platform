"""Deterministic building fire alert readings.

Events use the EventBridge event field names ingest reads: ``source``,
``detail-type``, and ``detail``. Tenant and building live in ``detail``.
This module prints JSON. It does not call PutEvents.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta

SOURCE = "sim.fire"
SMOKE_DETAIL_TYPE = "SmokeDetector"
HEAT_DETAIL_TYPE = "HeatReading"
SIGNALS = ("smoke", "heat")
SCENARIOS = ("normal", "smoke", "heat")
READING_INTERVAL = timedelta(seconds=30)
SMOKE_CURVE = ((0, 0.0), (2, 0.0), (4, 1.0), (6, 1.0))
HEAT_CURVE = ((0, 22.0), (2, 31.0), (4, 46.0), (6, 57.5), (8, 62.0))


def generate_fire_events(
    *,
    tenant_id: str,
    building_id: str,
    scenario: str,
    signal: str = "smoke",
    device_id: str | None = None,
    start: datetime | None = None,
) -> list[dict[str, object]]:
    """Return a deterministic series for ``normal``, ``smoke``, or ``heat``.

    ``signal`` chooses the smoke detector or the heat reading. The default
    device id follows the signal when the caller does not name one.
    """

    if signal not in SIGNALS:
        raise ValueError(f"unknown signal {signal!r}")
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario!r}")
    origin = start or _default_start(signal, scenario)
    samples = _samples(signal, scenario)
    device = device_id or _default_device(signal)
    events: list[dict[str, object]] = []
    for index, (offset_min, value) in enumerate(samples, start=1):
        moment = origin + timedelta(minutes=offset_min)
        lat = 17.4719
        lon = round(78.4225 + (index - 1) * 0.0002, 6)
        common = {
            "tenant_id": tenant_id,
            "building_id": building_id,
            "device_id": device,
            "moment": moment,
            "seq": index,
            "lat": lat,
            "lon": lon,
        }
        if signal == "smoke":
            events.append(smoke_detector_event(**common, value=value))
        else:
            events.append(heat_event(**common, heat_c=value))
    return events


def main(argv: list[str] | None = None) -> int:
    """Print generated readings as JSON."""

    parser = argparse.ArgumentParser(description="Generate building fire alert readings")
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--building", required=True)
    parser.add_argument("--signal", choices=SIGNALS, default="smoke")
    parser.add_argument("--scenario", choices=SCENARIOS, default="smoke")
    parser.add_argument("--device", default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    events = generate_fire_events(
        tenant_id=args.tenant,
        building_id=args.building,
        scenario=args.scenario,
        signal=args.signal,
        device_id=args.device,
    )
    json.dump(events, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


def smoke_detector_event(
    *,
    tenant_id: str,
    building_id: str,
    device_id: str,
    moment: datetime,
    value: float,
    seq: int,
    lat: float,
    lon: float,
) -> dict[str, object]:
    """One EventBridge ``SmokeDetector`` event. ``detail`` is an object."""

    return {
        "source": SOURCE,
        "detail-type": SMOKE_DETAIL_TYPE,
        "detail": {
            "tenant_id": tenant_id,
            "shipment_id": building_id,
            "device_id": device_id,
            "ts": _iso_z(moment),
            "value": value,
            "lat": lat,
            "lon": lon,
            "seq": seq,
        },
    }


def heat_event(
    *,
    tenant_id: str,
    building_id: str,
    device_id: str,
    moment: datetime,
    heat_c: float,
    seq: int,
    lat: float,
    lon: float,
) -> dict[str, object]:
    """One EventBridge ``HeatReading`` event. ``detail`` is an object."""

    return {
        "source": SOURCE,
        "detail-type": HEAT_DETAIL_TYPE,
        "detail": {
            "tenant_id": tenant_id,
            "shipment_id": building_id,
            "device_id": device_id,
            "ts": _iso_z(moment),
            "heat_c": heat_c,
            "lat": lat,
            "lon": lon,
            "seq": seq,
        },
    }


def _default_device(signal: str) -> str:
    return "SD-3001" if signal == "smoke" else "HD-4001"


def _samples(signal: str, scenario: str) -> list[tuple[float, float]]:
    if signal == "smoke":
        if scenario == "smoke":
            return _curve(SMOKE_CURVE)
        return [(index * 0.5, 0.0) for index in range(8)]
    if scenario == "heat":
        return _curve(HEAT_CURVE)
    return [(index * 0.5, 22.0) for index in range(8)]


def _curve(points: tuple[tuple[float, float], ...]) -> list[tuple[float, float]]:
    samples: list[tuple[float, float]] = []
    end = points[-1][0]
    cursor = 0.0
    while cursor < end + 1e-9:
        samples.append((cursor, _interpolate(points, cursor)))
        cursor += 0.5
    return samples


def _interpolate(points: tuple[tuple[float, float], ...], minute: float) -> float:
    for (left_min, left_c), (right_min, right_c) in zip(points, points[1:], strict=True):
        if left_min <= minute <= right_min:
            span = right_min - left_min
            weight = (minute - left_min) / span
            return left_c + (right_c - left_c) * weight
    return points[-1][1]


def _default_start(signal: str, scenario: str) -> datetime:
    if signal == "heat":
        return datetime(2026, 10, 20, 10, 8, tzinfo=UTC)
    return datetime(2026, 10, 20, 10, 6, tzinfo=UTC)


def _iso_z(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


if __name__ == "__main__":
    raise SystemExit(main())
