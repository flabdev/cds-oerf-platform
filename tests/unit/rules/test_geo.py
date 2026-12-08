"""Geo ranking by great-circle distance (K14)."""

import pytest

from oerf.platform.rules.geo import GeoPoint, haversine_km, rank_by_distance


def _point(resource_id: str, lat: float, lon: float, resource_type: str = "assembly_point") -> dict:
    return {
        "resource_id": resource_id,
        "type": resource_type,
        "lat": lat,
        "lon": lon,
    }


def test_haversine_is_zero_for_the_same_point() -> None:
    origin = GeoPoint(lat=17.47, lon=78.42)

    assert haversine_km(origin, 17.47, 78.42) == pytest.approx(0.0, abs=1e-9)


def test_haversine_matches_a_known_distance() -> None:
    # Hyderabad (17.385, 78.4867) to Bengaluru (12.9716, 77.5946) is ~499 km.
    distance = haversine_km(GeoPoint(lat=17.385, lon=78.4867), 12.9716, 77.5946)

    assert distance == pytest.approx(499.0, abs=5.0)


def test_resources_are_ranked_nearest_first() -> None:
    origin = GeoPoint(lat=17.45, lon=78.41)
    resources = [
        _point("FAR", 17.40, 78.40),
        _point("NEAR", 17.46, 78.41),
        _point("MID", 17.43, 78.405),
    ]

    ranked = rank_by_distance(origin, resources)

    assert [item.resource_id for item in ranked] == ["NEAR", "MID", "FAR"]
    assert [item.rank for item in ranked] == [1, 2, 3]


def test_radius_drops_resources_that_are_too_far() -> None:
    origin = GeoPoint(lat=17.45, lon=78.41)
    resources = [_point("NEAR", 17.46, 78.41), _point("FAR", 12.9716, 77.5946)]

    ranked = rank_by_distance(origin, resources, radius_km=25)

    assert [item.resource_id for item in ranked] == ["NEAR"]


def test_limit_keeps_the_nearest_n() -> None:
    origin = GeoPoint(lat=17.45, lon=78.41)
    resources = [
        _point("A", 17.451, 78.41),
        _point("B", 17.455, 78.41),
        _point("C", 17.40, 78.41),
    ]

    ranked = rank_by_distance(origin, resources, limit=2)

    assert [item.resource_id for item in ranked] == ["A", "B"]


def test_type_filter_restricts_the_set() -> None:
    origin = GeoPoint(lat=17.45, lon=78.41)
    resources = [
        _point("AP", 17.46, 78.41, resource_type="assembly_point"),
        _point("FAC", 17.44, 78.41, resource_type="facility"),
    ]

    ranked = rank_by_distance(origin, resources, resource_type="assembly_point")

    assert [item.resource_id for item in ranked] == ["AP"]


def test_a_resource_without_a_location_is_dropped() -> None:
    origin = GeoPoint(lat=17.45, lon=78.41)
    resources = [_point("HAS_LOC", 17.46, 78.41), {"resource_id": "NO_LOC", "type": "facility"}]

    ranked = rank_by_distance(origin, resources)

    assert [item.resource_id for item in ranked] == ["HAS_LOC"]


def test_ties_break_on_the_resource_id() -> None:
    origin = GeoPoint(lat=17.45, lon=78.41)
    resources = [_point("B", 17.46, 78.41), _point("A", 17.46, 78.41)]

    ranked = rank_by_distance(origin, resources)

    assert [item.resource_id for item in ranked] == ["A", "B"]


def test_nan_and_out_of_range_coordinates_are_dropped() -> None:
    """B3 #119: a non-finite or out-of-globe coordinate cannot be ranked."""

    origin = GeoPoint(lat=17.45, lon=78.41)
    resources = [
        _point("GOOD", 17.46, 78.41),
        _point("NAN", float("nan"), 78.41),
        _point("INF", float("inf"), 78.41),
        _point("LAT_HIGH", 120.0, 78.41),
        _point("LON_HIGH", 17.46, 200.0),
    ]

    ranked = rank_by_distance(origin, resources)

    assert [item.resource_id for item in ranked] == ["GOOD"]
