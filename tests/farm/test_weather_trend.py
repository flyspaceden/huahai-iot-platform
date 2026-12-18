"""地块画面点气象格子看走势（2026-12-19）：weather_observed.trend / trend_rows。"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from huahai_iot_farm.weather_observed import ROW_CAP, TrendTooLarge, trend, trend_rows

LOCAL = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 5, 15, 0, tzinfo=LOCAL)
UNITS = {41101: "℃", 41102: "%", 41117: "mm"}


def weather_row(code, value, when, *, quality="GOOD"):
    """形状照 farm.station_weather_rows 的一行（同 test_weather_observed.weather_row）。"""
    ms = int(when.timestamp() * 1000)
    return {
        "event_id": f"{code}-{ms}",
        "observed_at_ms": ms,
        "frozen": {
            "metric_code": code, "unit": UNITS[code], "value": value, "quality": quality,
            "calibration_state": "VERIFIED", "source_type": "DEVICE", "point_id": "p1",
        },
        "provenance": {"resolution_state": "RESOLVED"},
    }

START = NOW - timedelta(hours=1)


def at(minutes):
    return START + timedelta(minutes=minutes)


def test_each_segment_keeps_its_last_good_reading_and_empty_segments_have_no_point():
    rows = [
        weather_row(41101, "20.0", at(1)),
        weather_row(41101, "21.0", at(4)),
        weather_row(41101, "99.0", at(5), quality="BAD"),
        weather_row(41101, "22.5", at(40)),
        weather_row(41102, "60", at(2)),  # 别的指标不混进来
    ]
    got = trend(rows, "air_temp", START, NOW, 12)  # 每段 5 分钟
    assert [(p["observed_at"], p["value"]) for p in got] == [
        (at(4).isoformat(), "21"),
        (at(40).isoformat(), "22.5"),
    ]


def test_rain_is_what_fell_in_each_segment_using_the_reading_before_it():
    rows = [
        weather_row(41117, "10.0", START - timedelta(minutes=5)),  # 窗口前一条只当起点
        weather_row(41117, "10.4", at(2)),
        weather_row(41117, "11.0", at(4)),
        weather_row(41117, "11.0", at(31)),
        weather_row(41117, "12.5", at(33)),
    ]
    got = trend(rows, "rain_24h", START, NOW, 12)
    assert [p["value"] for p in got] == ["1", "1.5"]
    assert got[0]["observed_at"] == at(4).isoformat()


def test_rain_single_reading_without_a_start_point_is_skipped():
    got = trend([weather_row(41117, "3.0", at(2))], "rain_24h", START, NOW, 12)
    assert got == []


def test_several_points_use_the_one_with_most_readings():
    rows = [weather_row(41101, "20", at(m)) for m in (1, 6, 11)]
    other = weather_row(41101, "50", at(12))
    other["frozen"]["point_id"] = "p2"
    assert {p["value"] for p in trend([*rows, other], "air_temp", START, NOW, 12)} == {"20"}


class FakeTx:
    def __init__(self, size):
        self.size, self.calls = size, []

    def all(self, sql, params):
        self.calls.append(params)
        return [{}] * self.size


def test_rows_are_read_one_day_at_a_time_and_a_full_day_refuses():
    tx = FakeTx(1)
    assert len(trend_rows(tx, "s", 41101, NOW - timedelta(days=3, hours=1), NOW)) == 4
    assert [c[2] - c[1] for c in tx.calls[:3]] == [86400000] * 3
    with pytest.raises(TrendTooLarge):
        trend_rows(FakeTx(ROW_CAP), "s", 41101, NOW - timedelta(hours=2), NOW)


def test_a_rejected_spike_does_not_become_the_next_segments_start():
    """审查：段末一条跳变值被判错后，下一段不能拿它当起点算出假雨。"""
    rows = [
        weather_row(41117, "20.0", at(1)),
        weather_row(41117, "20.0", at(4)),
        weather_row(41117, "999", at(4) + timedelta(seconds=30)),
        weather_row(41117, "20.0", at(6)),
        weather_row(41117, "20.0", at(8)),
    ]
    assert [p["value"] for p in trend(rows, "rain_24h", START, NOW, 12)] == ["0", "0"]
