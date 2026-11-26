"""锦鲤通道第 7 步：指标详情的纯函数（当天分析、建议范围、非离子氨对齐、日波动、读数行解析）。"""

import math
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from huahai_iot_farm.koi_board import parse_rows
from huahai_iot_farm.koi_derived import unionized_ammonia
from huahai_iot_farm.koi_detail import (
    _bucket,
    band_list,
    daily_swings,
    day_stats,
    nearest,
    nh3_series,
    resample,
)
from huahai_iot_farm.koi_indicators import INDICATORS

LOCAL = ZoneInfo("Asia/Shanghai")


def at(hm, day=26):
    hour, minute = map(int, hm.split(":"))
    return datetime(2026, 11, day, hour, minute, tzinfo=LOCAL)


def iso(hm, day=26):
    return at(hm, day).isoformat()


def test_day_stats():
    pts = [(at("05:10"), 5.8), (at("09:00"), 7.0), (at("15:20"), 8.4), (at("16:00"), 6.8)]
    s = day_stats(pts, at("16:00"), prev_hour=7.0, yesterday=6.5, last_week=None)
    assert s["min"] == {"v": 5.8, "t": iso("05:10")} and s["max"]["v"] == 8.4
    assert s["max"]["t"] == iso("15:20")
    assert s["mean"] == pytest.approx(7.0) and s["spread"] == pytest.approx(2.6)
    assert s["vs_prev_hour"] == pytest.approx(-0.2) and s["vs_yesterday"] == pytest.approx(0.3)
    assert s["vs_last_week"] is None


def test_day_stats_empty():
    assert day_stats([], at("16:00"), None, None, None) is None


def test_day_stats_ignores_points_after_now_and_unsorted_input():
    pts = [(at("09:00"), 7.0), (at("05:10"), 5.8), (at("17:00"), 99.0)]
    s = day_stats(pts, at("16:00"), prev_hour=None, yesterday=None, last_week=8.0)
    # 当前值取 now 之前最后一个点（09:00 的 7.0）
    assert s["max"] == {"v": 7.0, "t": iso("09:00")} and s["vs_last_week"] == pytest.approx(-1.0)
    assert s["vs_prev_hour"] is None and s["vs_yesterday"] is None


def test_nearest_within_window():
    pts = [(at("14:20"), 1.0), (at("14:55"), 2.0), (at("15:40"), 3.0)]
    assert nearest(pts, at("15:00")) == 2.0
    assert nearest(pts, at("16:20")) is None  # 最近的 15:40 差 40 分钟，超出 ±30 分钟
    assert nearest([], at("15:00")) is None
    # 恰好 30 分钟仍算
    assert nearest([(at("15:30"), 4.0)], at("15:00")) == 4.0


def test_band_list_adds_danger_zones():
    assert band_list("do") == [
        {"level": "GREAT", "low": 8, "high": None},
        {"level": "OK", "low": 6, "high": None},
        {"level": "WARN", "low": 5, "high": None},
        {"level": "DANGER", "low": None, "high": 5},
    ]
    temp = band_list("temp")
    assert temp[-2:] == [
        {"level": "DANGER", "low": None, "high": 4}, {"level": "DANGER", "low": 30, "high": None}
    ]
    assert band_list("tan")[-1] == {"level": "DANGER", "low": 0.25, "high": None}
    # 余氯：0 为优秀，检出即危险（不会出现“低于 0 危险”）
    assert band_list("chlorine") == [
        {"level": "GREAT", "low": 0, "high": 0},
        {"level": "DANGER", "low": 0, "high": None},
    ]
    # GH 没有危险档；电导率不评级
    assert all(b["level"] != "DANGER" for b in band_list("gh"))
    assert band_list("ec") == []


def test_nh3_series_aligns_buckets_and_skips_missing():
    since = datetime(2026, 11, 26, 0, 0, tzinfo=UTC)
    until = since + timedelta(hours=4)  # 4 段，每段 1 小时
    tan = [(since + timedelta(minutes=50), 0.5), (since + timedelta(minutes=110), 0.6),
           (since + timedelta(minutes=170), 0.7)]
    ph = [(since + timedelta(minutes=10), 8.0), (since + timedelta(minutes=70), 8.2),
          (since + timedelta(minutes=190), 8.1)]
    temp = [(since + timedelta(minutes=30), 25.0), (since + timedelta(minutes=80), math.nan),
            (since + timedelta(minutes=150), 24.0), (since + timedelta(minutes=200), 23.0)]
    out = nh3_series({"tan": tan, "ph": ph, "temp": temp}, since, until, 4)
    # 第 0 段三路齐全；第 1 段水温是 NaN 跳过；第 2 段缺 pH 跳过；第 3 段缺氨氮跳过
    assert [p[0] for p in out] == [since]
    assert out[0][1] == round(unionized_ammonia(0.5, 8.0, 25.0), 4)  # 与看板一样保留 4 位
    assert nh3_series({"tan": tan, "ph": ph}, since, until, 4) == []


def test_daily_swings_one_point_per_local_day_with_coverage():
    def local(day, hour):
        return datetime(2026, 11, day, hour, 0, tzinfo=LOCAL).astimezone(UTC)

    pts = [(local(24, 1), 20.0), (local(24, 14), 23.5), (local(24, 23), 21.0),  # 覆盖 22 小时
           (local(25, 2), 22.0), (local(25, 9), 22.4),  # 只覆盖 7 小时，不给
           (local(26, 0), 19.0), (local(26, 20), 22.0)]
    out = daily_swings(pts)
    assert out == [
        (datetime(2026, 11, 24, tzinfo=LOCAL), pytest.approx(3.5)),
        (datetime(2026, 11, 26, tzinfo=LOCAL), pytest.approx(3.0)),
    ]


def test_parse_rows_with_real_iot_unit_telemetry_payload():
    """照 farm.iot_unit_telemetry（collection_telemetry_item）真实返回的一行 JSON 造数据。"""

    def row(observed_at, value_text, quality="GOOD", **extra):
        return {
            "metric_code": 41206, "unit": "mg/L", "point_name": "1 号塘溶氧", "gateway_name": "1 号盒子",
            "gateway_id": "8c1e7f0a-2b7d-4d1e-9a51-0e4f7b0f1a11", "channel_id": "ch-do", "modbus_address": 3,
            "telemetry_id": "channel-101", "observation_event_id": None, "correction_eligible": False,
            "station_id": "1d0c6a8e-6c11-4f70-8a22-41b0ad5b3f31", "sensor_id": None,
            "observed_at": observed_at, "received_at": "2026-11-26T08:05:03.120391+00:00",
            "original": {"value_text": value_text, "source_type": "DEVICE", "quality": quality,
                         "calibration_state": None, "control_eligible": False},
            "effective_overlay": None, "view_kind": "RAW_OBSERVATION", "corrections_applied": False,
            "effective_corrections": {}, "storage_source": "CHANNEL_DURABLE_PROJECTION",
            "tdengine_queried": False,
            "collection_provenance": {"basis": "EXPLICIT_POINT_BINDING"}, "unit_id": "u", "read_only": True,
            **extra,
        }

    rows = [
        row("2026-11-26T08:10:00.5+00:00", "7.25"),
        row("2026-11-26T08:05:00+00:00", "6.80"),
        row("2026-11-26T08:15:00+00:00", "1.0", quality="BAD"),  # 质量不合格
        row("2026-11-26T08:20:00+00:00", "abc"),  # 解析不了
        row("2026-11-26T08:25:00+00:00", "88"),  # 超出合理范围（溶氧 0–30）
        row(None, "7.0"),  # 没有采样时间
    ]
    points = parse_rows(INDICATORS["do"], rows)
    assert points == [
        (datetime(2026, 11, 26, 8, 5, tzinfo=UTC), 6.8),
        (datetime(2026, 11, 26, 8, 10, 0, 500000, tzinfo=UTC), 7.25),
    ]
    assert parse_rows(INDICATORS["do"], None) == []


def _sql_sample(raw, since, until, buckets):
    """照 farm.iot_unit_telemetry：[since, until] 内按段 DISTINCT ON 取采样时间最新的一行，按时间正序。"""
    chosen = {}
    for row in raw:
        moment = datetime.fromisoformat(row["observed_at"])
        if since <= moment <= until:
            index = _bucket(moment, since, until, buckets)
            if index not in chosen or moment >= datetime.fromisoformat(chosen[index]["observed_at"]):
                chosen[index] = row
    return sorted(chosen.values(), key=lambda r: r["observed_at"])


def test_resample_294_to_48_equals_direct_48_query():
    """1 天曲线由当天分析的 294 段（24.5 小时）重新分成 48 段（24 小时），与直接按 48 段查询结果一致。"""
    import random

    rng = random.Random(7)
    now = datetime(2026, 11, 26, 9, 17, 23, 456000, tzinfo=UTC)
    span = timedelta(hours=24, minutes=30)
    raw = []
    for _ in range(3000):
        moment = now - span * rng.random()
        moment = moment.replace(microsecond=moment.microsecond // 1000 * 1000)
        quality = "GOOD" if rng.random() > 0.1 else "BAD"
        raw.append({"observed_at": moment.isoformat(),
                    "original": {"value_text": f"{rng.uniform(5, 9):.2f}", "quality": quality}})
    recent = _sql_sample(raw, now - span, now, 294)
    since = now - timedelta(days=1)
    direct = _sql_sample(raw, since, now, 48)
    assert resample(recent, since, now, 48) == direct
    # 解析后的曲线也一致（质量不合格的那段整段没有点，与直接查询一样）
    item = INDICATORS["do"]
    assert parse_rows(item, resample(recent, since, now, 48)) == parse_rows(item, direct)
