"""一只探头同时报几路同一指标（几个深度的温度），不能当成换盒前后的两段接成一条。"""

from types import SimpleNamespace

import pytest

from huahai_iot_farm import probe_history


def row(gateway, channel, first, last, physical="probe", unit="℃"):
    return {
        "gateway_id": gateway,
        "channel_id": channel,
        "metric_code": 11001,
        "unit": unit,
        "physical_asset_id": physical,
        "first_observed_at": f"2026-12-01T{first:02}:00:00Z",
        "last_observed_at": f"2026-12-01T{last:02}:00:00Z",
        "source_types": ["DEVICE"],
    }


def merged(rows, outputs):
    """outputs：登记里每路是哪个输出；空的表示读不到登记（大屏幕账号）。"""
    found = [
        {"physical": "probe", "gateway": g, "channel_id": c, "channel_key": k}
        for (g, c), k in outputs.items()
    ]
    return [
        (r["gateway_id"], r["channel_id"])
        for r in probe_history.merge_catalog(SimpleNamespace(all=lambda sql, params: found), rows)
    ]


@pytest.mark.parametrize("known", [True, False])
def test_two_depths_stay_two_lines(known):
    rows = [row("old", "shallow", 1, 9), row("old", "deep", 1, 9)]
    outputs = {("old", "shallow"): "t1", ("old", "deep"): "t2"} if known else {}
    assert merged(rows, outputs) == [("old", "shallow"), ("old", "deep")]


def test_each_depth_keeps_its_own_line_after_a_move():
    rows = [row("old", "a", 1, 5), row("old", "b", 1, 5), row("new", "c", 6, 9), row("new", "d", 6, 9)]
    outputs = {("old", "a"): "t1", ("old", "b"): "t2", ("new", "c"): "t1", ("new", "d"): "t2"}
    assert sorted(merged(rows, outputs)) == [("new", "c"), ("new", "d")]


def test_other_probe_other_unit_and_unregistered_source_are_left_alone():
    rows = [
        row("old", "a", 1, 5),
        row("new", "b", 6, 9, physical="another"),
        row("new", "c", 6, 9, unit="K"),
        row("old", "d", 1, 5, physical=None),
        row("new", "e", 6, 9, physical=None),
    ]
    assert len(merged(rows, {})) == 5
