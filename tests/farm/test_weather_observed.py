"""基地气象站实测七项和近 24 小时雨量（二期 Task 4）：纯函数 + 假事务。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from huahai_iot_farm.repository import FarmError
from huahai_iot_farm.weather_observed import ROW_CAP, direction_text, observed, read, summarize

LOCAL = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 5, 15, 0, tzinfo=LOCAL)
UNITS = {41101: "℃", 41102: "%", 41103: "hPa", 41104: "m/s", 41105: "lux", 41115: "°", 41117: "mm"}
UNITS[41107] = "ppm"  # 二氧化碳：只给公司自己看


def weather_row(code, value, at, *, quality="GOOD", source_type="DEVICE"):
    """形状照 farm.station_weather_rows 的一行：frozen 里 metric_code 是整数。"""
    ms = int(at.timestamp() * 1000)
    return {
        "event_id": f"{code}-{ms}",
        "observed_at_ms": ms,
        "received_at": at,
        "frozen": {
            "metric_code": code,
            "unit": UNITS[code],
            "value": value,
            "quality": quality,
            "calibration_state": "VERIFIED",
            "source_type": source_type,
            "point_id": "p1",
        },
        "provenance": {"resolution_state": "RESOLVED"},
        "source_context": {"source_version": 1},
    }


def row(code, value, minutes_ago):
    return weather_row(code, value, NOW - timedelta(minutes=minutes_ago))


def test_seven_items_in_fixed_order_with_states():
    rows = [
        row(41101, "23.4", 1),
        row(41104, "2.1", 90),
        row(41115, "47", 1),
        row(41117, "3.0", 600),
        row(41117, "9.3", 300),
        row(41117, "15.6", 1),
    ]
    items = summarize(rows, now=NOW)
    assert [i["code"] for i in items] == [
        "air_temp",
        "humidity",
        "pressure",
        "wind_speed",
        "wind_dir",
        "rain_24h",
        "light",
    ]
    by = {i["code"]: i for i in items}
    assert (by["air_temp"]["value_text"], by["air_temp"]["state"]) == ("23.4", "AVAILABLE")
    assert by["wind_speed"]["state"] == "STALE" and by["humidity"]["state"] == "NO_DATA"
    assert by["wind_dir"]["value_text"] == "东北"
    assert (by["rain_24h"]["label"], by["rain_24h"]["value_text"], by["rain_24h"]["incomplete"]) == (
        "近 24 小时雨量",
        "12.6",
        True,
    )


def test_counter_reset_is_never_negative_and_one_reading_is_no_data():
    rows = [row(41117, "8.4", 50), row(41117, "0.0", 40), row(41117, "0.6", 1)]
    assert {i["code"]: i for i in summarize(rows, now=NOW)}["rain_24h"]["value_text"] == "0.6"
    assert {i["code"]: i for i in summarize([row(41117, "8.4", 5)], now=NOW)}["rain_24h"][
        "state"
    ] == "NO_DATA"


def test_bad_or_test_readings_are_ignored():
    rows = [
        weather_row(41101, "99", NOW, quality="BAD"),
        weather_row(41101, "88", NOW, source_type="TEST_GENERATOR"),
    ]
    assert {i["code"]: i for i in summarize(rows, now=NOW)}["air_temp"]["state"] == "NO_DATA"


def test_direction_text():
    assert [direction_text(Decimal(d)) for d in ("0", "22.5", "349", "180")] == ["北", "北东北", "北", "南"]


def test_full_24_hours_of_rain_is_complete():
    rows = [row(41117, str(Decimal("0.1") * n), 1440 - 10 - 30 * n) for n in range(48)]
    rain = {i["code"]: i for i in summarize(rows, now=NOW)}["rain_24h"]
    assert (rain["value_text"], rain["state"], rain["incomplete"]) == ("4.7", "AVAILABLE", False)


def test_row_cap_marks_rain_incomplete():
    """函数只给最新的 12000 行：正好 12000 行时可能被截掉了较早的雨量，不能当作完整的小数。"""
    filler = [row(41101, "20", 600 - n * 0.04) for n in range(ROW_CAP - 48)]
    rain = [row(41117, str(Decimal("0.1") * n), 1440 - 10 - 30 * n) for n in range(48)]
    rows = sorted(filler + rain, key=lambda r: r["observed_at_ms"])
    assert len(rows) == ROW_CAP
    item = {i["code"]: i for i in summarize(rows, now=NOW)}["rain_24h"]
    assert item["incomplete"] is True


class FakeTx:
    """假事务：按 SQL 认出基地（weather.target）、气象来源和两次取数；rows 按第 4 参数的指标分给两次调用。"""

    org = "o1"

    def __init__(self, *, points, rows, permissions=("iot.weather.read",)):
        self.points, self.rows, self.perms, self.calls = points, rows, set(permissions), []

    def require(self, code):
        if code not in self.perms:
            raise FarmError("PERMISSION_DENIED", "无权限", 403)

    def scope_sql(self, kind, alias):
        return "TRUE", []

    def one(self, sql, params=()):
        if "farm.alert_weather_sources" in sql:
            return {"observed_point_ids": self.points} if self.points is not None else None
        assert "iot.stations" in sql and "s.status='ACTIVE'" in sql
        return {"station_id": params[-1], "name": "东平基地", "latitude": None, "longitude": None}

    def all(self, sql, params=()):
        self.calls.append(params)
        assert "farm.station_weather_rows" in sql
        codes = params[3]
        return [r for r in self.rows if r["frozen"]["metric_code"] in codes]


def test_read_not_configured_and_configured():
    tx = FakeTx(points=None, rows=[])
    assert read(tx, "s1", now=NOW) == {"configured": False, "station_name": "东平基地", "items": []}
    assert tx.calls == []
    tx = FakeTx(points=["p1"], rows=[row(41101, "23.4", 1), row(41117, "1.0", 120), row(41117, "1.5", 1)])
    result = read(tx, "s1", now=NOW)
    assert result["configured"] is True and result["station_name"] == "东平基地"
    by = {i["code"]: i for i in result["items"]}
    assert by["air_temp"]["value_text"] == "23.4" and by["rain_24h"]["value_text"] == "0.5"
    # 两次取数：雨量单独 24 小时，其余六项 6 小时
    (_, rain_since, rain_until, rain_codes), (_, since, until, codes) = tx.calls
    now_ms = int(NOW.astimezone(UTC).timestamp() * 1000)
    assert rain_codes == [41117] and rain_until - rain_since == 24 * 3600 * 1000 and rain_until >= now_ms
    assert sorted(codes) == [41101, 41102, 41103, 41104, 41105, 41115] and until - since == 6 * 3600 * 1000


def test_read_only_the_rain_call_decides_truncation():
    """其余六项那次取满 12000 行不影响雨量；雨量那次取满才标不完整。"""
    rain = [row(41117, str(Decimal("0.1") * n), 1440 - 10 - 30 * n) for n in range(48)]
    others = [row(41101, "20", 300 - n * 0.02) for n in range(ROW_CAP)]
    item = {i["code"]: i for i in read(FakeTx(points=["p1"], rows=rain + others), "s1", now=NOW)["items"]}
    assert item["rain_24h"]["incomplete"] is False
    padded = rain + [row(41117, "4.7", 9 - n * 0.0001) for n in range(ROW_CAP - 48)]
    item = {i["code"]: i for i in read(FakeTx(points=["p1"], rows=padded), "s1", now=NOW)["items"]}
    assert item["rain_24h"]["incomplete"] is True


def test_read_needs_weather_permission():
    with pytest.raises(FarmError):
        read(FakeTx(points=["p1"], rows=[], permissions=()), "s1", now=NOW)


def test_co2_only_for_the_company_and_only_when_reported():
    """二氧化碳只给公司自己看（extras=True）：气象站带这一路才多出一格；保险侧仍是固定七项。"""

    def screen(rows):
        tx = FakeTx(points=["p1"], rows=rows)
        return observed(tx, "s1", now=NOW, station_name="东平基地", extras=True)["items"], tx

    air = row(41101, "23.4", 1)
    items, tx = screen([air, row(41107, "757", 1)])
    assert len(items) == 8 and items[-1] == {
        "code": "co2",
        "label": "二氧化碳",
        "value_text": "757",
        "unit": "ppm",
        "observed_at": (NOW - timedelta(minutes=1)).isoformat(),
        "state": "AVAILABLE",
    }
    # 和其余六项一次取回，不多查一次
    assert len(tx.calls) == 2 and 41107 in tx.calls[1][3]
    assert screen([air, row(41107, "757", 90)])[0][-1]["state"] == "STALE"
    # 没有这一路、太久没读数或读数不合格：不留“无数据”的空格子
    for rows in ([air], [air, row(41107, "757", 400)], [air, weather_row(41107, "757", NOW, quality="BAD")]):
        assert [i["code"] for i in screen(rows)[0]] == [i["code"] for i in summarize([air], now=NOW)]
    # 保险侧的 read 不传 extras：不取也不给；公司侧传了才有
    tx = FakeTx(points=["p1"], rows=[air, row(41107, "757", 1)])
    assert len(read(tx, "s1", now=NOW)["items"]) == 7
    assert all(41107 not in call[3] for call in tx.calls)
    assert len(read(tx, "s1", now=NOW, extras=True)["items"]) == 8
