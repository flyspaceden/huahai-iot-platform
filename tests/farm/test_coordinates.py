import pytest

from huahai_iot_farm.coordinates import convert_point, gcj_to_wgs, wgs_to_gcj
from huahai_iot_farm.media import location_matches


def test_coordinates_match_existing_frontend_anchor_and_roundtrip():
    assert wgs_to_gcj((116.404, 39.915)) == pytest.approx((116.41024449916938, 39.91640428150164), abs=1e-10)
    original = (111.9, 21.73)
    assert gcj_to_wgs(wgs_to_gcj(original)) == pytest.approx(original, abs=1e-8)
    assert wgs_to_gcj((-71.31, 42.63)) == (-71.31, 42.63)


def test_conversion_does_not_mutate_input_and_exposes_precision_margin():
    original = [116.404, 39.915]
    converted, margin = convert_point(original, "WGS84", "GCJ02")
    assert original == [116.404, 39.915]
    assert margin == 2
    assert converted != original
    assert convert_point(original, "WGS84", "WGS84") == (original, 0)


def test_accuracy_box_crossing_concave_boundary_stays_unassigned_even_with_four_corners_inside():
    polygon = [[0, 0], [4, 0], [4, 4], [2.01, 4], [2.01, 2.05], [1.99, 2.05], [1.99, 4], [0, 4], [0, 0]]
    photo = {"longitude": 2, "latitude": 2, "coordinate_system": "WGS84", "accuracy_m": 10000}
    assert not location_matches(photo, {"coordinate_system": "WGS84", "accuracy_m": 0, "shape": polygon})
