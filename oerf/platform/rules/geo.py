"""Rank resources by distance from an origin (K14).

Distance is great-circle (haversine) in kilometres, computed from the lat/lon
on the resource rows. This module does not know about cold chain: a pack that
chooses the ``distance`` ranking model gets a deterministic nearest-first
order, and a pack that keeps the ``allowance_projection`` model never calls
here. Amazon Location travel time is optional and not used yet; when it is, it
replaces the distance key without changing this ordering contract.
"""

from __future__ import annotations

from math import asin, cos, isfinite, radians, sin, sqrt
from typing import Any

from pydantic import BaseModel, ConfigDict

#: Mean Earth radius in kilometres, the standard haversine constant.
EARTH_RADIUS_KM = 6371.0088


class GeoPoint(BaseModel):
    """A latitude/longitude the caller supplies."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lat: float
    lon: float


class RankedResource(BaseModel):
    """One resource with its distance from the origin."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    resource_id: str
    type: str
    distance_km: float
    rank: int
    resource: dict[str, Any]


def haversine_km(origin: GeoPoint, lat: float, lon: float) -> float:
    """Great-circle distance in kilometres between ``origin`` and a point."""

    lat1, lon1, lat2, lon2 = map(radians, (origin.lat, origin.lon, lat, lon))
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_KM * asin(sqrt(min(1.0, a)))


def rank_by_distance(
    origin: GeoPoint,
    resources: list[dict[str, Any]],
    *,
    radius_km: float | None = None,
    limit: int | None = None,
    resource_type: str | None = None,
) -> list[RankedResource]:
    """Order resources nearest-first from ``origin``.

    A resource without a location cannot be ranked and is dropped. When
    ``radius_km`` is set, resources beyond it are dropped too. ``limit`` keeps
    the nearest N after filtering. Ties break on the resource id so the order
    is deterministic. ``resource_type`` restricts the set when the caller asks
    for one type.
    """

    ranked: list[RankedResource] = []
    for row in resources:
        if resource_type is not None and row.get("type") != resource_type:
            continue
        lat = _finite(row.get("lat"))
        lon = _finite(row.get("lon"))
        resource_id = row.get("resource_id") or row.get("facility_id") or row.get("id")
        if lat is None or lon is None or not resource_id:
            continue
        # B3 #119: a coordinate outside the globe is not rankable.
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            continue
        distance = haversine_km(origin, lat, lon)
        if radius_km is not None and distance > radius_km:
            continue
        ranked.append(
            RankedResource(
                resource_id=str(resource_id),
                type=str(row.get("type") or ""),
                distance_km=distance,
                rank=0,
                resource=dict(row),
            )
        )
    ranked.sort(key=lambda item: (item.distance_km, item.resource_id))
    if limit is not None:
        ranked = ranked[:limit]
    return [
        item.model_copy(update={"rank": index})
        for index, item in enumerate(ranked, start=1)
    ]


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    coerced = float(value)
    if not isfinite(coerced):
        return None
    return coerced
