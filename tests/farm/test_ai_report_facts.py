"""Task 10：取数生成快照。用假的 tx 喂固定的行，不连库。"""

import itertools
import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from huahai_iot_farm.ai_report_facts import extract
from huahai_iot_farm.ai_report_stats import LOCAL

POND = "00000000-0000-4000-8000-000000000001"
POND2 = "00000000-0000-4000-8000-000000000002"
STATION = "00000000-0000-4000-8000-0000000000aa"
START, END = date(2026, 11, 17), date(2026, 12, 16)
WINDOW_FROM = datetime.combine(START - timedelta(days=1), time(0), tzinfo=LOCAL)
WINDOW_UNTIL = datetime.combine(END + timedelta(days=1), time(0), tzinfo=LOCAL)
ALL = ["PROFILE", "READINGS", "DEVICES", "ALERTS", "RECORDS", "PHOTOS", "DOCUMENTS", "WEATHER"]


def ms(at):
    return int(at.timestamp() * 1000)


CTX_ALL = {
    "station": {"station_id": STATION, "name": "示例基地", "time_zone": "Asia/Shanghai"},
    "insurer_name": "示例保险公司",
    "company_name": "示例水产公司",
    "company_enabled": True,
    "categories": ALL,
    "units": [{"unit_id": POND, "name": "1号塘", "code": "1"}],
    "weather_versions": [
        {"version": 3, "observed_point_ids": ["p"], "from_ms": ms(WINDOW_FROM), "until_ms": ms(WINDOW_UNTIL)}
    ],
}
JOB = {
    "job_id": "job",
    "lease_token": "token",
    "station_id": STATION,
    "kind": "MONTH",
    "index": 1,
    "period_start": "2026-11-17",
    "period_end": "2026-12-16",
    "data_cutoff_at": datetime(2026, 12, 17, 6, tzinfo=LOCAL),
}


def hours(start=START, end=END, step=60):
    at = datetime.combine(start, time(0), tzinfo=LOCAL)
    last = datetime.combine(end + timedelta(days=1), time(0), tzinfo=LOCAL)
    while at < last:
        yield at
        at += timedelta(minutes=step)


def reading(code, at, value, *, unit=None, test_only=False, point="w1", source="DEVICE"):
    frozen = {
        "metric_code": code,
        "value": str(value),
        "quality": "GOOD",
        "source_type": source,
        "calibration_state": "VERIFIED",
        "test_only": test_only,
        "point_id": point,
    }
    if unit is not None:
        frozen["unit"] = unit
    return {
        "event_id": f"{code}-{point}-{ms(at)}",
        "observed_at_ms": ms(at),
        "received_at": at,
        "frozen": frozen,
        "provenance": {"resolution_state": "RESOLVED"},
        "channel": {"asset_id": "probe-1", "metric_code": code},
    }


def do_rows(low_on=None, start="2026-11-17", test_only=False):
    rows = []
    for at in hours(date.fromisoformat(start)):
        value = Decimal("6.5")
        if low_on and at.date().isoformat() == low_on and 3 <= at.hour <= 5:
            value = Decimal("2.6")
        rows.append(reading(41206, at, value, unit="mg/L", test_only=test_only))
    return rows


def temp_rows():
    return [reading(41201, at, "21.0", unit="℃") for at in hours()]


def ph_rows():
    return [reading(41202, at, "7.6", unit="—") for at in hours()]


def weather_rows(rain_on=None, wind=None, hot_on=None, tmin_on=None):
    """整点气象读数：期初前一天 20 时起到期末次日 0 点。rain_on={气象日: 当日雨量}；
    tmin_on={日期: 当日 5 时的气温}（作物低温用）。"""
    rain_on = {date.fromisoformat(k): Decimal(v) for k, v in (rain_on or {}).items()}
    rows, total = [], Decimal(0)
    at = datetime.combine(START - timedelta(days=1), time(19), tzinfo=LOCAL)
    while at < WINDOW_UNTIL:
        wday = at.date() + timedelta(days=1) if at.hour > 20 or (at.hour == 20 and at.minute) else at.date()
        # 雨量摊在当日 1 时到 6 时这 6 个整点上
        if wday in rain_on and at.date() == wday and 1 <= at.hour <= 6:
            total += rain_on[wday] / 6
        weather = "WEATHER_OBSERVED"
        tmax = "36.4" if hot_on and at.date().isoformat() == hot_on and at.hour == 14 else "22.0"
        if tmin_on and at.hour == 5 and at.date().isoformat() in tmin_on:
            tmax = tmin_on[at.date().isoformat()]
        rows += [
            reading(41101, at, tmax, unit="℃", source=weather),
            reading(41102, at, "70", unit="%", source=weather),
            reading(
                41104,
                at,
                (wind or {}).get(at.date().isoformat(), "2.5") if at.hour == 12 else "2.0",
                unit="m/s",
                source=weather,
            ),
            reading(41115, at, "90", unit="°", source=weather),
            reading(41117, at, total.quantize(Decimal("0.01")), unit="mm", source=weather),
        ]
        at += timedelta(hours=1)
    return rows


ALERT_HANDLED = {
    "event_id": "a1",
    "unit_id": POND,
    "kind": "WATER",
    "metric_code": 41206,
    "severity": "WARNING",
    "condition": "RECOVERED",
    "triggered_at": datetime(2026, 11, 24, 3, 10, tzinfo=LOCAL),
    "recovered_at": datetime(2026, 11, 24, 5, 50, tzinfo=LOCAL),
    "closed_at": None,
    "peak_value": Decimal("2.6"),
    "last_value": Decimal("2.6"),
    "threshold_text": "低于 4 mg/L",
    "handled_at": datetime(2026, 11, 24, 3, 30, tzinfo=LOCAL),
    "measures": ["AERATOR_ON"],
}


class Store:
    org = "org"

    def __init__(
        self, context, water=None, weather=None, alerts=(), records=(), photos=(), profiles=(), soil=None,
        labs=None, planting=(),
    ):
        self.context = context
        # 地块的土壤读数与塘口的水质读数走同一个读数函数，按单元编号放在一起
        self.water = {**(water or {}), **(soil or {})}
        self.weather = weather or []
        self.alerts = list(alerts)
        self.records = list(records)
        self.photos = list(photos)
        self.profiles = list(profiles)
        self.labs = labs or {}  # 地块 → 化验样本（lab() 造），三期 Task 8
        self.planting = list(planting)  # 种植记录行（四期 Task 10），带 voided 标记
        self.calls = []

    # 化验单可见性（quality_reports.lab_visibility_sql）用到的成员信息：任务身份看得到全公司
    def membership(self):
        return {"role_code": "OWNER"}

    def is_company_permission_owner(self):
        return True

    def scope_sql(self, kind, alias):
        return "TRUE", []

    def one(self, sql, params=()):
        if "farm.soil_nutrient_entries" in sql:  # 没有直接填写的化验值（真库用例另有）
            return None
        assert "ai_report_context" in sql
        return {"value": self.context}

    def all(self, sql, params=()):
        self.calls.append(sql)
        # 化验单查询带的可见性条件里也有 farm.production_units，要排在前面认
        if "FROM farm.lab_document_samples" in sql:
            if "unit_id=ANY" in sql:  # 没填采样日期的份数
                return [r for u in params[1] for r in self.labs.get(u, []) if r["sampled_on"] is None]
            unit, as_of = params[1], params[-1]
            assert isinstance(as_of, date)  # 只取报告期结束日及以前的
            rows = [r for r in self.labs.get(unit, []) if r["sampled_on"] and r["sampled_on"] <= as_of]
            return sorted(rows, key=lambda r: r["sampled_on"], reverse=True)
        if "ai_report_channel_rows" in sql:
            job, token, unit, since, until = params
            assert (job, token) == ("job", "token")
            # 095 的约束：时间范围在报告窗口内、单次最多 31 天
            assert ms(WINDOW_FROM) <= since < until <= ms(WINDOW_UNTIL)
            assert until - since <= 31 * 86400000
            rows = [r for r in self.water.get(unit, []) if since <= r["observed_at_ms"] < until]
            return sorted(rows, key=lambda r: (r["observed_at_ms"], r["event_id"]))
        if "ai_report_weather_rows" in sql:
            job, token, station, version, since, until = params
            assert station == STATION and version == 3
            assert ms(WINDOW_FROM) <= since < until <= ms(WINDOW_UNTIL)
            assert until - since <= 31 * 86400000
            rows = [r for r in self.weather if since <= r["observed_at_ms"] < until]
            return sorted(rows, key=lambda r: (r["observed_at_ms"], r["event_id"]))
        if "FROM farm.alerts" in sql:
            assert "handled_by" not in sql and "note" not in sql
            # 四期：同时取本基地的天气预警（不挂单元，按基地取）
            assert "kind='WEATHER' AND a.station_id=" in sql and STATION in params
            return [dict(a) for a in self.alerts]
        if "FROM farm.planting_records" in sql:
            assert "voided_at IS NULL" in sql  # 作废的由查询排除
            units = set(params[1])
            return [{k: v for k, v in r.items() if k != "voided"} for r in self.planting
                    if not r.get("voided") and r["unit_id"] in units]
        if "FROM farm.production_units" in sql:
            return [p for p in self.profiles if "area_value" in p]
        if "FROM farm.production_events" in sql:
            return list(self.records)
        if "FROM farm.unit_cycles" in sql:
            return [p for p in self.profiles if "species" in p]
        if "FROM farm.photo_records" in sql:
            return list(self.photos)
        raise AssertionError(sql)


def test_snapshot_from_one_pond_and_a_weather_station():
    tx = Store(
        context=CTX_ALL,
        water={POND: do_rows(low_on="2026-11-24") + temp_rows() + ph_rows()},
        weather=weather_rows(rain_on={"2026-11-23": "31.8"}),
        alerts=[ALERT_HANDLED],
    )
    p = extract(tx, JOB)
    assert p["schema"] == "ai-report-facts-v3" and p["units"][0]["alias"] == "塘口A"
    assert p["water"]["units"][0]["do"]["min"] == "2.6"
    assert p["weather"]["hazards"][0] == {
        "day": "2026-11-23",
        "label": "大雨",
        "text": "日雨量 31.8 mm",
        "standard": "GB/T 28592-2012",
    }
    assert p["alerts"]["items"][0]["measures"] == ["开增氧机"]
    assert "handled_by" not in json.dumps(p) and "note" not in json.dumps(p)


def test_context_read_is_handed_to_caller_once():
    seen = []
    tx = Store(context=CTX_ALL, water={POND: do_rows()}, weather=weather_rows())
    extract(tx, JOB, on_context=seen.append)
    assert seen == [CTX_ALL]


def test_snapshot_details_follow_contract_b():
    tx = Store(
        context=CTX_ALL,
        water={POND: do_rows(low_on="2026-11-24") + temp_rows() + ph_rows()},
        weather=weather_rows(
            rain_on={"2026-11-23": "31.8"}, wind={"2026-12-09": "12.4"}, hot_on="2026-11-30"
        ),
        alerts=[ALERT_HANDLED],
        profiles=[
            {"unit_id": POND, "area_value": Decimal("3.20"), "area_unit": "亩"},
            {"unit_id": POND, "species": "罗非鱼"},
        ],
    )
    beats = []
    p = extract(tx, JOB, heartbeat=lambda: beats.append(1))
    assert beats
    assert p["categories"] == ALL and p["kind"] == "MONTH" and p["index"] == 1
    assert p["period"] == {"start": "2026-11-17", "end": "2026-12-16", "data_from": None}
    assert p["station_name"] == "示例基地"
    unit = p["units"][0]
    assert unit["name"] == "1号塘" and unit["species"] == "罗非鱼" and unit["area"] == "3.2 亩"
    assert unit["devices"] == "水质探头 1、气象站（共用）"
    assert unit["completeness"] == "100.0" and unit["alerts"] == 1
    rows = p["completeness"]["rows"]
    assert [r["key"] for r in rows] == ["u1", "weather"] and len(rows[0]["daily"]) == 30
    assert p["completeness"]["overall"] == "100.0"
    water = p["water"]
    assert water["units"][0]["do"]["below3_days"] == ["2026-11-24"]
    assert water["units"][0]["do"]["below3_minutes"] == 180
    assert water["units"][0]["ph"] == {"min": "7.6", "max": "7.6", "days_out": 0}
    assert water["do_daily_min"]["u1"][7] == "2.6" and len(water["temp_daily_mean"]["u1"]) == 30
    w = p["weather"]
    assert w["valid_days"] == 30 and w["rain_total"] == "31.8" and w["rain_days"] == 1
    assert w["rain"][6] == {"mm": "31.8", "incomplete": False} and w["rain_unassigned"] == "0.0"
    assert w["humidity_mean"] == "70" and w["tmax_period"] == {"value": "36.4", "day": "2026-11-30"}
    # 期内平均气温 = 各气象日日平均的平均：30 天里 1 天有一个 36.4，其余都是 22.0
    assert w["temp_mean"] == "22.0"
    assert w["wind_max_period"] == {"value": "12.4", "day": "2026-12-09"}
    assert len(w["wind_rose"]) == 16 and w["wind_rose"][4] == "1.0000"
    labels = [(h["day"], h["label"]) for h in w["hazards"]]
    assert labels == [("2026-11-23", "大雨"), ("2026-11-30", "高温日"), ("2026-12-09", "大风")]
    assert w["hazards"][2]["text"] == "瞬时最大风速 12.4 m/s，参照 6 级"
    assert p["review"] == [
        "大雨 1 天（11-23，31.8 mm）",
        "瞬时最大风速参照 6 级 1 天（12-09）",
        "高温日 1 天（11-30）",
        "溶解氧低于 3 mg/L 1 天（1号塘，11-24）",
    ]
    item = p["alerts"]["items"][0]
    assert item == {
        "opened_at": "2026-11-24 03:10",
        "unit": "1号塘",
        "key": "u1",
        "type": "水质预警",
        "text": "溶解氧偏低 2.6 mg/L",
        "severity": "预警",
        "handled_at": "2026-11-24 03:30",
        "measures": ["开增氧机"],
    }
    assert p["alerts"]["total"] == 1 and p["alerts"]["handled"] == 1
    codes = [s["code"] for s in p["standards"]]
    assert codes[0] == "GB 11607-89" and "GB/T 28592-2012" in codes and "GB/T 35221-2017" in codes
    assert p["missing"] == [] and p["records"] is None and p["photos"] == []
    assert "ai" not in p


def test_closed_categories_leave_no_key_and_missing_data_is_null():
    tx = Store(
        context=dict(CTX_ALL, categories=["PROFILE", "DOCUMENTS", "READINGS", "WEATHER"]),
        water={POND: do_rows()},
        weather=[],
    )
    p = extract(tx, JOB)
    assert "alerts" not in p and "records" not in p and "photos" not in p
    assert p["weather"] is None and p["water"]["units"][0]["ph"] is None
    assert "alerts" not in p["units"][0] and p["units"][0]["devices"] is None
    assert "气象站 本期无数据" in p["missing"]
    assert not any("alerts" in sql or "photo" in sql or "production_events" in sql for sql in tx.calls)


def test_weather_not_granted_leaves_no_weather_trace():
    tx = Store(
        context=dict(CTX_ALL, categories=[c for c in ALL if c != "WEATHER"]),
        water={POND: do_rows() + temp_rows() + ph_rows()},
        weather=weather_rows(rain_on={"2026-11-23": "31.8"}),
    )
    p = extract(tx, JOB)
    text = json.dumps(p, ensure_ascii=False)
    assert "weather" not in p and "气象" not in text and "雨" not in text and "风" not in text
    assert [r["key"] for r in p["completeness"]["rows"]] == ["u1"]
    assert p["units"][0]["devices"] == "水质探头 1"
    assert [s["code"] for s in p["standards"]] == ["GB 11607-89"]
    assert not any("ai_report_weather_rows" in sql for sql in tx.calls)


def test_weather_rows_with_wrong_unit_are_dropped():
    rows = [r for r in weather_rows() if r["frozen"]["metric_code"] != 41101]
    at = datetime(2026, 11, 20, 12, tzinfo=LOCAL)
    rows.append(reading(41101, at, "71.6", unit="℉", source="WEATHER_OBSERVED"))
    tx = Store(context=CTX_ALL, water={}, weather=rows)
    p = extract(tx, JOB)
    assert p["weather"]["tmax_period"] == {"value": None, "day": None}
    assert all(v is None for v in p["weather"]["tmax"])


def test_only_test_or_bad_readings_means_no_report():
    tx = Store(context=CTX_ALL, water={POND: do_rows(test_only=True)}, weather=[])
    assert extract(tx, JOB) is None


def test_late_start_is_stated():
    tx = Store(context=CTX_ALL, water={POND: do_rows(start="2026-11-25")}, weather=[])
    p = extract(tx, JOB)
    assert p["period"]["data_from"] == "2026-11-25"
    # 第一条读数之前的日子不算完整率
    assert p["completeness"]["rows"][0]["daily"][:8] == [None] * 8
    assert p["units"][0]["completeness"] == "100.0"


TWO_PONDS = dict(
    CTX_ALL,
    units=[
        {"unit_id": POND2, "name": "2号塘", "code": "2"},
        {"unit_id": POND, "name": "1号塘", "code": "1"},
    ],
)
DAY = datetime(2026, 12, 12, 9, tzinfo=LOCAL)


def record(rid, event, lines, primary=None, feed="0"):
    return {
        "revision_id": rid,
        "occurred_at": DAY,
        "event_type": event,
        "lines": [{"unit_id": u, "direction": d, "count_value": c} for u, d, c in lines],
        "primary_unit_id": primary,
        "feed_kg": feed,
    }


def test_units_sorted_by_name_records_and_photos():
    records = [
        record("r1", "FEED", [(POND, "OBSERVATION", None)], primary=POND, feed="60.500"),
        record("r2", "MORTALITY", [(POND, "OUT", "12.000"), (POND2, "OBSERVATION", "99.000")]),
        record("r3", "HARVEST", [(POND, "OUT", "500.000"), (POND2, "OBSERVATION", None)]),
        # 多塘共用的投喂：整条记在主塘（2号塘）
        record("r4", "FEED", [(POND, "OBSERVATION", None), (POND2, "OBSERVATION", None)], POND2, "30"),
        record("r5", "TRANSFER", [(POND, "OUT", "100.000"), (POND2, "IN", "100.000")]),
    ]
    photos = [
        {
            "asset_id": f"asset-{i}",
            "unit_id": POND2,
            "effective_capture_at": datetime(2026, 11, 18, 8, tzinfo=LOCAL) + timedelta(days=i),
        }
        for i in range(10)
    ]
    tx = Store(
        context=TWO_PONDS,
        water={POND: do_rows(), POND2: do_rows()},
        weather=[],
        records=records,
        photos=photos,
    )
    p = extract(tx, JOB)
    assert [(u["key"], u["alias"], u["name"]) for u in p["units"]] == [
        ("u1", "塘口A", "1号塘"),
        ("u2", "塘口B", "2号塘"),
    ]
    assert p["records"]["units"][0] == {
        "key": "u1",
        "feed_kg": "60.5",
        "feed_days": 1,
        "dead_count": 12,
        "events": "12-12 捕捞、12-12 转出",
    }
    # 观察行不算死亡、不算捕捞
    assert p["records"]["units"][1] == {
        "key": "u2",
        "feed_kg": "30",
        "feed_days": 1,
        "dead_count": 0,
        "events": "12-12 转入",
    }
    assert p["missing"] == ["气象站 本期无数据"]  # 没有投喂缺数说明
    assert len(p["photos"]) == 6
    assert p["photos"][0] == {"asset_id": "asset-0", "taken_at": "2026-11-18 08:00", "unit": "2号塘"}
    assert p["photos"][-1]["asset_id"] == "asset-9"


def test_shared_feed_without_primary_pond_is_null_not_zero():
    records = [
        record("r1", "FEED", [(POND, "OBSERVATION", None)], primary=POND, feed="10"),
        record("r2", "FEED", [(POND, "OBSERVATION", None), (POND2, "OBSERVATION", None)], None, "30"),
    ]
    tx = Store(context=TWO_PONDS, water={POND: do_rows()}, weather=[], records=records)
    p = extract(tx, JOB)
    for row in p["records"]["units"]:
        assert row["feed_kg"] is None and row["feed_days"] is None
    assert "1号塘、2号塘 有投喂记录找不到主塘，投喂量未计" in p["missing"]


def test_device_and_critical_alerts_are_formatted():
    # farm.alerts 没有来源或测试标记列：读出的行一律标 ALERT_ENGINE，partition_alerts 不会排除任何一条；
    # 这里只验证设备离线和严重级别的写法
    other = dict(
        ALERT_HANDLED,
        event_id="a2",
        unit_id=POND,
        kind="DEVICE",
        metric_code=None,
        severity="CRITICAL",
        handled_at=None,
        measures=None,
    )
    tx = Store(context=CTX_ALL, water={POND: do_rows()}, weather=[], alerts=[ALERT_HANDLED, other])
    p = extract(tx, JOB)
    assert p["alerts"]["total"] == 2 and p["alerts"]["handled"] == 1
    assert p["alerts"]["items"][1] == {
        "opened_at": "2026-11-24 03:10",
        "unit": "1号塘",
        "key": "u1",
        "type": "设备离线",
        "text": "设备离线",
        "severity": "严重",
        "handled_at": None,
        "measures": [],
    }


def test_period_peak_uses_only_in_period_readings():
    # 预警跨出本期：峰值改用本期内读数的最差值
    early = dict(
        ALERT_HANDLED,
        triggered_at=datetime(2026, 11, 10, 3, tzinfo=LOCAL),
        recovered_at=datetime(2026, 11, 17, 2, 30, tzinfo=LOCAL),
        peak_value=Decimal("1.1"),
    )
    tx = Store(context=CTX_ALL, water={POND: do_rows()}, weather=[], alerts=[early])
    p = extract(tx, JOB)
    assert p["alerts"]["items"][0]["text"] == "溶解氧偏低 6.5 mg/L"


def test_weather_completeness_counts_hours_not_readings():
    # 每 5 分钟一条，但只覆盖 11-20 的 10 点到 12 点：当天只有 2 个小时有数据
    rows = []
    at = datetime(2026, 11, 20, 10, tzinfo=LOCAL)
    while at < datetime(2026, 11, 20, 12, tzinfo=LOCAL):
        rows.append(reading(41101, at, "20.0", unit="℃", source="WEATHER_OBSERVED"))
        at += timedelta(minutes=5)
    tx = Store(context=CTX_ALL, water={POND: do_rows()}, weather=rows)
    p = extract(tx, JOB)
    row = p["completeness"]["rows"][1]
    assert row["key"] == "weather" and row["daily"][3] == "8.3"
    # 整期：自 11-20 起 27 天，只有 2 个小时
    assert row["overall"] == "0.3"


def test_second_rain_point_is_noted_in_missing():
    rows = weather_rows(rain_on={"2026-11-23": "31.8"})
    at = datetime(2026, 11, 21, 8, tzinfo=LOCAL)
    rows += [
        reading(41117, at + timedelta(hours=i), "1.0", unit="mm", source="WEATHER_OBSERVED", point="w2")
        for i in range(3)
    ]
    p = extract(Store(context=CTX_ALL, water={POND: do_rows()}, weather=rows), JOB)
    assert p["weather"]["rain_total"] == "31.8"
    assert "气象站 有多个雨量点位同时有数据，只用了其中读数最多的一个" in p["missing"]


def test_rain_day_is_incomplete_when_station_stops_mid_day():
    """气象站当天中途断线：已算出的日雨量只是下限，要标不完整（后面的日子没有数据）。"""
    cut = ms(datetime(2026, 11, 23, 17, tzinfo=LOCAL))
    rows = [r for r in weather_rows(rain_on={"2026-11-23": "31.8"}) if r["observed_at_ms"] <= cut]
    p = extract(Store(context=CTX_ALL, water={POND: do_rows()}, weather=rows), JOB)
    assert p["weather"]["rain"][6] == {"mm": "31.8", "incomplete": True}
    assert p["weather"]["rain"][7] is None
    assert p["weather"]["rain"][5] == {"mm": "0.0", "incomplete": False}


def test_rain_day_is_incomplete_when_station_starts_mid_day():
    """气象站当天中途才开始报数：当天开头缺测，日雨量标不完整；之前的日子没有数据。"""
    since = ms(datetime(2026, 11, 23, 3, tzinfo=LOCAL))
    rows = [r for r in weather_rows(rain_on={"2026-11-23": "31.8"}) if r["observed_at_ms"] >= since]
    p = extract(Store(context=CTX_ALL, water={POND: do_rows()}, weather=rows), JOB)
    assert p["weather"]["rain"][6]["incomplete"] is True
    assert p["weather"]["rain"][5] is None
    assert p["weather"]["rain"][7] == {"mm": "0.0", "incomplete": False}


def test_rain_version_switch_mid_day_is_not_a_gap():
    """气象来源版本当天中途切换、前后读数接得上：不算缺测；前一版本提前断了才算。"""
    from huahai_iot_farm.ai_report_facts import _rain
    from huahai_iot_farm.ai_report_rain import weather_bounds

    lo, hi = weather_bounds(date(2026, 11, 22), date(2026, 11, 24))
    switch = datetime(2026, 11, 23, 14, tzinfo=LOCAL)
    spans = {1: (lo, switch), 2: (switch, hi)}

    def series(version, point, start, until):
        out, at = [], start
        while at < until:
            out.append((version, point, at, Decimal("0")))
            at += timedelta(minutes=30)
        return out

    joined = series(1, "a", lo, switch) + series(2, "b", switch, hi + timedelta(minutes=1))
    daily = _rain(joined, lo, hi, spans)[0]
    assert {d: v.incomplete for d, v in daily.items()} == {
        date(2026, 11, 22): False,
        date(2026, 11, 23): False,
        date(2026, 11, 24): False,
    }

    tail = series(2, "b", switch, hi + timedelta(minutes=1))
    early = series(1, "a", lo, switch - timedelta(hours=2)) + tail
    daily = _rain(early, lo, hi, spans)[0]
    assert daily[date(2026, 11, 23)].incomplete is True
    assert daily[date(2026, 11, 22)].incomplete is False and daily[date(2026, 11, 24)].incomplete is False


def test_rain_edge_gap_of_exactly_one_hour_is_not_missing():
    """首尾离当天分界正好 1 小时不算缺测，多 1 秒才算（与读数中间断开的口径一致）。"""
    from huahai_iot_farm.ai_report_facts import _edge_gap_days

    lo = datetime(2026, 11, 22, 20, tzinfo=LOCAL)
    hi = datetime(2026, 11, 24, 20, tzinfo=LOCAL)
    hour, sec = timedelta(hours=1), timedelta(seconds=1)
    assert _edge_gap_days(lo + hour, hi - hour, lo, hi) == set()
    both = {date(2026, 11, 23), date(2026, 11, 24)}
    assert _edge_gap_days(lo + hour + sec, hi - hour - sec, lo, hi) == both


def test_gust_above_level_12_reads_twelve_and_above():
    tx = Store(
        context=CTX_ALL,
        water={POND: do_rows()},
        weather=weather_rows(wind={"2026-11-20": "36.9", "2026-12-09": "40.1", "2026-12-10": "45"}),
    )
    p = extract(tx, JOB)
    texts = [h["text"] for h in p["weather"]["hazards"] if h["label"] == "大风"]
    assert texts == [
        "瞬时最大风速 36.9 m/s，参照 12 级",
        "瞬时最大风速 40.1 m/s，参照 12 级以上",
        "瞬时最大风速 45.0 m/s，参照 12 级以上",
    ]
    assert "瞬时最大风速参照 12 级 1 天（11-20）" in p["review"]
    assert "瞬时最大风速参照 12 级以上 2 天（12-09、12-10）" in p["review"]
    assert p["review"].index("瞬时最大风速参照 12 级 1 天（11-20）") < p["review"].index(
        "瞬时最大风速参照 12 级以上 2 天（12-09、12-10）"
    )


def test_pond_completeness_counts_from_period_start_not_own_first_day():
    # 2号塘整期在线；1号塘前 10 天（11-17 到 11-26）没数据：完整率 20/30，缺数据里写出这 10 天
    other = [reading(41206, at, "6.5", unit="mg/L") for at in hours()]
    tx = Store(
        context=TWO_PONDS,
        water={POND: do_rows(start="2026-11-27"), POND2: other},
        weather=weather_rows(),
    )
    p = extract(tx, JOB)
    assert p["period"]["data_from"] is None
    late = next(u for u in p["units"] if u["name"] == "1号塘")
    assert late["completeness"] == "66.7"
    row = next(r for r in p["completeness"]["rows"] if r["label"] == "1号塘")
    assert row["daily"][:10] == ["0.0"] * 10 and row["daily"][10] == "100.0"
    assert "1号塘 11-17、11-18、11-19、11-20、11-21 等 10 天 无数据" in p["missing"]
    # 整体：两塘 + 气象站，共 90 天里有 80 天
    assert p["completeness"]["overall"] == "88.9"


def _two_ponds_report(silent_rows):
    """2号塘整期在线、气象站整期在线；1号塘给 silent_rows。"""
    full = [reading(41206, at, "6.5", unit="mg/L") for at in hours()]
    tx = Store(context=TWO_PONDS, water={POND: silent_rows, POND2: full}, weather=weather_rows())
    return extract(tx, JOB)


def _pond_one(p):
    unit = next(u for u in p["units"] if u["name"] == "1号塘")
    row = next(r for r in p["completeness"]["rows"] if r["label"] == "1号塘")
    return unit, row


def test_silent_pond_with_probe_counts_as_zero_in_overall():
    # 1号塘有探头在报数，但整期没有一条合格读数（全是测试数据）：
    # 本行和图 1 写“无数据”，整体按 0 计入——两塘 + 气象站共 90 天里有 60 天
    p = _two_ponds_report(do_rows(test_only=True))
    unit, row = _pond_one(p)
    assert unit["completeness"] is None and row["overall"] is None
    assert row["daily"] == [None] * 30
    assert p["completeness"]["overall"] == "66.7"
    assert "1号塘 整期无数据" in p["missing"]
    assert not any(m.startswith("1号塘 ") and m != "1号塘 整期无数据" for m in p["missing"])
    assert p["period"]["data_from"] is None


def test_pond_without_any_reading_is_also_counted():
    # 取数上下文认不出塘口有没有绑探头（设备一栏只能从合格读数看出来），
    # 所以一条读数都没有的塘同样按 0 计入整体，缺数据里写“整期无数据”
    p = _two_ponds_report([])
    unit, row = _pond_one(p)
    assert "水质探头" not in unit["devices"] and unit["completeness"] is None and row["overall"] is None
    assert p["completeness"]["overall"] == "66.7"
    assert "1号塘 整期无数据" in p["missing"]


def test_pond_with_one_hour_of_data_counts_and_lists_empty_days():
    at = datetime(2026, 11, 20, 9, tzinfo=LOCAL)
    p = _two_ponds_report([reading(41206, at, "6.5", unit="mg/L")])
    unit, row = _pond_one(p)
    assert unit["completeness"] == "0.1" and row["overall"] == "0.1"
    assert row["daily"][3] == "4.2" and row["daily"][0] == "0.0"
    # 1441 / 2160 小时
    assert p["completeness"]["overall"] == "66.7"
    assert "1号塘 11-17、11-18、11-19、11-21、11-22 等 29 天 无数据" in p["missing"]
    assert "1号塘 11-20 完整率低于 95%" in p["missing"]


def test_silent_pond_agrees_across_tile_table_chart_and_ai_facts(tmp_path):
    from huahai_iot_farm.ai_report_llm import conclusions
    from huahai_iot_farm.ai_report_pdf import render

    p = _two_ponds_report([])
    found = {c["id"]: c["text"] for c in conclusions(p)}
    silent = next(u["key"] for u in p["units"] if u["name"] == "1号塘")
    online = next(u["key"] for u in p["units"] if u["name"] == "2号塘")
    # 整期无数据的塘：AI 候选句说“没有合格的水质读数”，不拿它的完整率说事
    assert f"no_water:{silent}" in found and f"no_water:{online}" not in found
    assert not any(k.endswith(":" + silent) and k.startswith("completeness") for k in found)
    assert found["completeness_overall"] == "本期整体数据完整率 66.7%，低于 95%。"
    out = tmp_path / "r.pdf"
    render(
        p,
        out,
        variant="INSURER",
        party="示例保险公司",
        report_no="AIR-M01-20261117-3FA9C1",
        version=1,
        generated_at=datetime(2026, 12, 17, 6, tzinfo=LOCAL),
        regenerated=False,
        photo_root=None,
    )
    import pdfplumber

    with pdfplumber.open(str(out)) as pdf:
        lines = "".join(page.extract_text() or "" for page in pdf.pages).splitlines()
    assert "2 口 66.7% 0 次 0 天" in lines  # 第一节数据完整率格子
    assert "1号塘 无数据 无数据 气象站（共用） 无数据 0 次" in lines  # 塘口一览
    assert "1号塘 无数据" in lines  # 图 1 右侧
    assert any("1号塘 整期无数据" in line for line in lines)  # 第八节缺数据情况


def test_weather_station_starting_late_is_counted_from_period_start():
    late = [r for r in weather_rows() if r["observed_at_ms"] >= ms(datetime(2026, 11, 22, tzinfo=LOCAL))]
    tx = Store(context=CTX_ALL, water={POND: do_rows()}, weather=late)
    p = extract(tx, JOB)
    row = next(r for r in p["completeness"]["rows"] if r["key"] == "weather")
    assert row["daily"][:5] == ["0.0"] * 5 and row["overall"] == "83.3"
    assert "气象站 11-17、11-18、11-19、11-20、11-21 无数据" in p["missing"]


def test_period_mean_temperature_is_mean_of_daily_means():
    # 前 15 个气象日每小时 20.0，后 15 天只在每天 20 时前的 3 个小时有 30.0：
    # 按读数平均会偏向读数多的日子（约 21.1），按日平均的平均是 25.0
    rows = []
    for r in weather_rows():
        if r["frozen"]["metric_code"] != 41101:
            rows.append(r)
            continue
        at = datetime.fromtimestamp(r["observed_at_ms"] / 1000, LOCAL)
        wday = (
            at.date() + timedelta(days=1) if at.hour >= 20 and (at.hour, at.minute) != (20, 0) else at.date()
        )
        if wday <= date(2026, 12, 1):
            rows.append(reading(41101, at, "20.0", unit="℃", source="WEATHER_OBSERVED"))
        elif at.hour in (17, 18, 19):
            rows.append(reading(41101, at, "30.0", unit="℃", source="WEATHER_OBSERVED"))
    p = extract(Store(context=CTX_ALL, water={POND: do_rows()}, weather=rows), JOB)
    assert p["weather"]["temp_mean"] == "25.0"


def test_water_rows_with_wrong_unit_are_dropped():
    # 水温写成 ℉、溶解氧写成 %：与平台指标登记不一致，整条不收；单位对的 pH 照常统计
    wrong = [reading(41201, at, "69.8", unit="℉") for at in hours()]
    wrong += [reading(41206, at, "80", unit="%") for at in hours()]
    tx = Store(context=CTX_ALL, water={POND: wrong + ph_rows()}, weather=weather_rows())
    p = extract(tx, JOB)
    unit = p["water"]["units"][0]
    assert unit["temp"] is None and unit["do"] is None and unit["ph"]["min"] == "7.6"
    # 单位缺失也不收
    bare = [reading(41206, at, "6.5") for at in hours()]
    assert extract(Store(context=CTX_ALL, water={POND: bare}, weather=[]), JOB) is None


def test_base_without_weather_station_says_so_and_is_not_counted_missing():
    no_station = dict(CTX_ALL, weather_versions=[])
    tx = Store(context=no_station, water={POND: do_rows()}, weather=[])
    p = extract(tx, JOB)
    assert p["weather"] is None
    assert [r["key"] for r in p["completeness"]["rows"]] == ["u1"]
    assert p["completeness"]["overall"] == "100.0"
    assert "本基地无气象站" in p["missing"] and not any("气象站 本期无数据" in m for m in p["missing"])
    assert not any("气象站 " in m for m in p["missing"])
    # 测点清空的版本也算没有气象站
    emptied = dict(CTX_ALL, weather_versions=[dict(CTX_ALL["weather_versions"][0], observed_point_ids=[])])
    p = extract(Store(context=emptied, water={POND: do_rows()}, weather=[]), JOB)
    assert "本基地无气象站" in p["missing"] and [r["key"] for r in p["completeness"]["rows"]] == ["u1"]
    # 没开读数和曲线时同样说明
    only_weather = dict(no_station, categories=["PROFILE", "DOCUMENTS", "WEATHER", "ALERTS"])
    assert extract(Store(context=only_weather, water={}, weather=[]), JOB) is None


# ---------- 审查探针 probe4：真实取数生成的快照上，AI 候选句与表格一致 ----------


def _candidates(p):
    from huahai_iot_farm.ai_report_llm import conclusions

    return {c["id"]: c["text"] for c in conclusions(p)}


def test_single_low_do_reading_in_last_hour_reads_as_reading_not_period():
    rows = [reading(41206, at, "6.5", unit="mg/L") for at in hours()]
    last = datetime.combine(END, time(23), tzinfo=LOCAL)
    rows = [r for r in rows if r["observed_at_ms"] != ms(last)] + [reading(41206, last, "2.96", unit="mg/L")]
    p = extract(Store(CTX_ALL, water={POND: rows}, weather=weather_rows()), JOB)
    do = p["water"]["units"][0]["do"]
    assert (do["min"], do["below3_minutes"], do["below3_days"]) == ("3.0", 0, ["2026-12-16"])
    found = _candidates(p)
    assert "最低" not in found["do_below_std:u1"] and "（12-16）" in found["do_below_std:u1"]
    assert "读数" in found["do_below_std_risk:u1"] and "时段" not in found["do_below_std_risk:u1"]


def test_do_day_rule_sentence_on_real_check():
    rows = [reading(41206, at, "4.9" if at.minute == 0 else "7.0", unit="mg/L") for at in hours(step=10)]
    p = extract(Store(CTX_ALL, water={POND: rows}, weather=weather_rows()), JOB)
    found = _candidates(p)
    assert found["do_days_short_risk:u1"] == (
        "塘口A有 30 天未满足 GB 11607-89 的溶解氧日判定，"
        "需核查增氧安排。"
    )


def test_silent_station_gives_risk_and_no_all_clear():
    rows = [reading(41206, at, "6.5", unit="mg/L") for at in hours()]
    p = extract(Store(CTX_ALL, water={POND: rows}, weather=[]), JOB)
    found = _candidates(p)
    assert found["no_weather"] == "气象站本期无数据，需核查设备在线情况。" and "no_risk" not in found


def test_late_start_sentence_matches_data_from():
    since = ms(datetime(2026, 11, 19, 21, tzinfo=LOCAL))
    weather = [r for r in weather_rows() if r["observed_at_ms"] >= since]
    p = extract(Store(CTX_ALL, water={POND: []}, weather=weather), JOB)
    assert p["period"]["data_from"] == "2026-11-20"
    assert _candidates(p)["late_start"] == "本期数据自 11 月 20 日起。"


# ---------- 地块（二期 Task 10） ----------

POND_UNIT = {"unit_id": POND, "name": "1号塘", "code": "1", "unit_type": "POND", "crop_code": None,
             "crop_name": None, "soil_texture": None, "field_capacity_pct": None}
CROP_NAMES = {"lychee": "荔枝", "longan": "龙眼", "cherry_tomato": "圣女果", "agarwood": "沉香"}


def field_unit(unit_id, *, crop, texture, capacity):
    return {"unit_id": unit_id, "name": f"{CROP_NAMES[crop]}一区", "code": unit_id, "unit_type": "FIELD",
            "crop_code": crop, "crop_name": CROP_NAMES[crop], "soil_texture": texture,
            "field_capacity_pct": capacity}


def soil_rows(vwc="17.0"):
    rows = []
    for at in hours(step=120):
        rows += [
            reading(41302, at, vwc, unit="%VWC", point="s1"),
            reading(41301, at, "19.5", unit="℃", point="s1"),
            reading(41303, at, "0.42", unit="mS/cm", point="s1"),
            reading(41304, at, "5.8", unit="—", point="s1"),
            reading(41307, at, "88", unit="mg/kg", point="s1"),  # 探头换算的氮：不取
        ]
    return rows


def test_snapshot_includes_fields_and_skips_drought_without_soil_profile():
    ctx = dict(CTX_ALL, units=[POND_UNIT, field_unit("f-a", crop="lychee", texture="LOAM", capacity="32.0"),
                               field_unit("f-b", crop="longan", texture=None, capacity=None)])
    p = extract(Store(context=ctx, water={POND: do_rows()},
                      soil={"f-a": soil_rows(vwc="17.0"), "f-b": soil_rows(vwc="17.0")},
                      weather=weather_rows(tmin_on={"2026-12-11": "4.6"})), JOB)
    assert p["schema"] == "ai-report-facts-v3"
    assert [u["type"] for u in p["units"]] == ["POND", "FIELD", "FIELD"]
    a, b = p["soil"]["units"]
    assert a["drought"]["days"]["轻旱"] > 0 and b["drought"] is None
    assert {h["label"] for h in p["weather"]["hazards"]} >= {"达到荔枝寒害临界温度", "达到龙眼寒害临界温度"}
    assert "field_notes" not in p
    # 地块：代称地块A/B、品种放作物名、土壤四项（换算氮磷钾不进）、pH 档位、灰底降雨日、预警格照实写次数
    assert [u["alias"] for u in p["units"]] == ["塘口A", "地块A", "地块B"]
    assert p["units"][1]["species"] == "荔枝" and p["units"][1]["devices"] == "土壤探头 1、气象站（共用）"
    assert p["units"][1]["alerts"] == 0 and p["units"][0]["alerts"] == 0
    assert a["ph"] == {"mean": "5.8", "min": "5.8", "max": "5.8", "band": "无酸化或碱化"}
    assert a["ec"]["mean"] == "0.42"
    assert (a["drought"]["texture"], a["drought"]["capacity"]) == ("壤土", "32.0")
    assert "41307" not in json.dumps(p) and p["soil"]["rain_days"] == [False] * 30
    hazard = next(h for h in p["weather"]["hazards"] if h["label"] == "达到荔枝寒害临界温度")
    assert hazard == {"day": "2026-12-11", "label": "达到荔枝寒害临界温度", "text": "日最低气温 4.6 ℃",
                      "standard": "QX/T 258-2015"}
    assert [r["key"] for r in p["completeness"]["rows"]] == ["u1", "f1", "f2", "weather"]


# ---------- 氮磷钾化验值（土壤氮磷钾三期 Task 8） ----------

CTX_TWO_FIELDS = dict(CTX_ALL, units=[field_unit("f-a", crop="lychee", texture="LOAM", capacity="32.0"),
                                      field_unit("f-b", crop="longan", texture=None, capacity=None)])
SOIL_ROWS = {"f-a": soil_rows(), "f-b": soil_rows()}


_LAB_SERIAL = itertools.count(1)


def lab(sampled_on, **values):
    names = {"N": "碱解氮", "P": "有效磷", "K": "速效钾"}
    day = date.fromisoformat(sampled_on) if sampled_on else None
    serial = next(_LAB_SERIAL)
    return {"document_id": f"doc-{serial}", "sample_id": f"s-{serial}", "asset_id": "asset",
            "sampled_on": day, "institution": "示例检测中心", "updated_at": None,
            "results": [{"name": names.get(k, k), "value": v, "unit": "mg/kg", "qualifier": "VALUE"}
                        for k, v in values.items()]}


def test_snapshot_takes_the_latest_lab_values_up_to_period_end():
    labs = {"f-a": [lab("2026-11-20", N="85", P="22.5"), lab("2026-12-20", N="140")], "f-b": []}
    p = extract(Store(context=CTX_TWO_FIELDS, soil=SOIL_ROWS, labs=labs), JOB)  # 报告期到 2026-12-16
    a, b = p["soil"]["units"]
    assert a["nutrients"]["sampled_on"] == "2026-11-20"
    assert [(i["code"], i["value"], i["grade"]) for i in a["nutrients"]["items"]] == [
        ("N", "85", 4), ("P", "22.5", 2), ("K", None, None)]
    assert b["nutrients"] is None
    # 已超过一年按报告期结束日算；没填采样日期的只计份数；依据只写普查分级的名称
    labs = {"f-a": [lab("2025-12-15", N="85")], "f-b": [lab(None, K="120"), lab(None, pH="5")]}
    p = extract(Store(context=CTX_TWO_FIELDS, soil=SOIL_ROWS, labs=labs), JOB)
    assert p["soil"]["units"][0]["nutrients"]["stale"] is True and p["soil"]["undated_lab_count"] == 1
    assert {"code": "", "name": "全国第二次土壤普查养分分级", "use": "氮磷钾分级"} in p["standards"]
    # 没开“报告和检测资料”：不读化验单，快照里不留痕迹
    ctx = dict(CTX_TWO_FIELDS, categories=[c for c in ALL if c != "DOCUMENTS"])
    p = extract(Store(context=ctx, soil=SOIL_ROWS, labs=labs), JOB)
    assert "nutrients" not in p["soil"]["units"][0] and "undated_lab_count" not in p["soil"]


def test_documents_without_readings_still_reports_lab_values_and_no_probe_gaps():
    """授权只开“报告和检测资料”、没开读数：地块照样列化验值和没填日期的份数，不读探头、不说“没有土壤读数”。"""
    from huahai_iot_farm.ai_report_llm import conclusions

    labs = {"f-a": [lab("2026-11-20", N="85", P="22.5")], "f-b": [lab(None, K="120")]}
    ctx = dict(CTX_TWO_FIELDS, categories=["PROFILE", "DOCUMENTS", "WEATHER"])
    tx = Store(context=ctx, soil=SOIL_ROWS, labs=labs, weather=weather_rows())
    p = extract(tx, JOB)
    assert not any("ai_report_channel_rows" in sql for sql in tx.calls)  # 没开读数：不读探头
    a, b = p["soil"]["units"]
    found = [(i["code"], i["value"]) for i in a["nutrients"]["items"]]
    assert found == [("N", "85"), ("P", "22.5"), ("K", None)]
    assert b["nutrients"] is None and p["soil"]["undated_lab_count"] == 1
    for item in (a, b):
        assert all(item[k] is None for k in ("valid_days", "temp", "humidity", "ec", "ph", "drought"))
    assert p["soil"]["humidity_daily_mean"] == {} and p["soil"]["rain_days"] is None
    assert {"code": "", "name": "全国第二次土壤普查养分分级", "use": "氮磷钾分级"} in p["standards"]
    ids = [c["id"] for c in conclusions(p)]
    assert "npk:f1" in ids and "npk_low_risk:f1" in ids
    assert not any(i.startswith(("no_soil", "soil_range", "drought")) for i in ids)
    # 没有任何化验值：土壤一节仍在（每个地块写“还没有化验数据”），也不说“没有土壤读数”
    p = extract(Store(context=ctx, soil=SOIL_ROWS, labs={}, weather=weather_rows()), JOB)
    assert [u["nutrients"] for u in p["soil"]["units"]] == [None, None]
    assert not any(c["id"].startswith("no_soil") for c in conclusions(p))


# ---------- 地块土壤预警、基地天气预警、种植记录（四期 Task 10） ----------

FIELD_A = "00000000-0000-4000-8000-0000000000f1"
CTX_POND_FIELD = dict(CTX_ALL, units=[POND_UNIT, field_unit(FIELD_A, crop="lychee", texture="LOAM",
                                                             capacity="32.0")])
SOIL_ALERT = dict(ALERT_HANDLED, event_id="s1", unit_id=FIELD_A, metric_code=41302,
                  peak_value=Decimal("14.2"), last_value=Decimal("15.0"),
                  threshold_text="低于 16 %VWC（中旱，参照 GB/T 32136-2015）", measures=["IRRIGATE"])
RAIN_ALERT = dict(ALERT_HANDLED, event_id="w1", unit_id=None, kind="WEATHER", hazard="RAIN",
                  metric_code=41117, peak_value=Decimal("63.5"), last_value=Decimal("63.5"),
                  threshold_text="近 24 小时雨量 ≥ 50 mm（暴雨，参照 GB/T 28592-2012）",
                  handled_at=None, measures=None)
WIND_ALERT = dict(RAIN_ALERT, event_id="w2", hazard="WIND", metric_code=41104, severity="CRITICAL",
                  threshold_text="瞬时风速 ≥ 24.5 m/s（参照 10 级，GB/T 28591-2012）")


def planting(day, kind, *, note=None, name=None, amount=None, voided=False, unit=FIELD_A):
    return {"unit_id": unit, "record_type": kind, "occurred_at": datetime.fromisoformat(day + "T08:30+08:00"),
            "note": note, "material_name": name, "material_amount": amount, "voided": voided}


def report_scene(categories):
    ctx = dict(CTX_POND_FIELD, categories=sorted(categories))
    return Store(context=ctx, water={POND: do_rows()}, soil={FIELD_A: soil_rows()},
                 weather=weather_rows(), alerts=[ALERT_HANDLED, SOIL_ALERT, RAIN_ALERT, WIND_ALERT],
                 planting=[planting("2026-12-03", "FERTILIZE", note="树盘施肥", name="复合肥",
                                    amount="25 公斤"),
                           planting("2026-11-20", "IRRIGATE"),
                           planting("2026-12-05", "PATROL", note="记错了", voided=True)])


def test_facts_include_field_and_weather_alerts_and_planting():
    p = extract(report_scene({"ALERTS", "RECORDS", "READINGS", "WEATHER"}), JOB)
    assert p["schema"] == "ai-report-facts-v3"
    items = p["alerts"]["items"]
    texts = [i["text"] for i in items]
    assert any("暴雨" in t for t in texts) and any(i["unit"] == "全基地" for i in items)
    assert "field_notes" not in p
    soil = next(i for i in items if i["key"] == "f1")
    assert soil["type"] == "土壤预警" and soil["text"] == "土壤湿度偏低 14.2 %VWC"
    assert soil["measures"] == ["灌溉"]
    rain = next(i for i in items if i["type"] == "暴雨预警")
    # 天气预警：写“全基地”、不挂单元，说明去掉标准号；从不写成设备离线
    assert rain == {"opened_at": "2026-11-24 03:10", "unit": "全基地", "key": None, "type": "暴雨预警",
                    "text": "暴雨：近 24 小时雨量 ≥ 50 mm", "severity": "预警", "handled_at": None,
                    "measures": []}
    wind = next(i for i in items if i["type"] == "大风预警")
    assert wind["text"] == "大风：瞬时风速 ≥ 24.5 m/s（参照 10 级）" and wind["severity"] == "严重"
    assert not any("设备" in i["text"] for i in items if i["key"] != "u1")
    assert p["alerts"]["total"] == 4
    # 一览表：地块的本期预警数照实写（天气预警不计入任何单元）
    assert [u["alerts"] for u in p["units"]] == [1, 1]
    assert p["planting"]["counts"] == {"施肥": 1, "灌溉": 1}
    assert all(i["type"] != "巡园" for i in p["planting"]["items"])  # 作废的巡园不进报告
    assert p["planting"]["items"][0] == {"day": "2026-12-03", "unit": "f1", "type": "施肥",
                                         "note": "树盘施肥", "material": "复合肥 25 公斤"}
    assert p["planting"]["items"][1]["material"] is None and p["planting"]["omitted"] == 0
    text = json.dumps(p["alerts"], ensure_ascii=False)
    assert "WEATHER" not in text and "RAIN" not in text and "hazard" not in text


def test_no_alerts_category_no_weather_alerts_and_no_records_no_planting():
    tx = report_scene({"RECORDS", "READINGS", "WEATHER"})
    p = extract(tx, JOB)
    assert "alerts" not in p and not any("farm.alerts" in sql for sql in tx.calls)
    assert "planting" in p
    tx = report_scene({"ALERTS", "READINGS", "WEATHER"})
    p = extract(tx, JOB)
    assert "planting" not in p and not any("planting_records" in sql for sql in tx.calls)
    # 基地没有地块：不出种植记录
    p = extract(Store(context=CTX_ALL, water={POND: do_rows()}, weather=weather_rows()), JOB)
    assert "planting" not in p


def test_planting_items_capped_at_30_newest_first():
    rows = [planting((START + timedelta(days=i % 30)).isoformat(), "IRRIGATE") for i in range(32)]
    tx = report_scene({"RECORDS", "READINGS"})
    tx.planting = sorted(rows, key=lambda r: r["occurred_at"], reverse=True)  # 查询已按时间新的在前
    p = extract(tx, JOB)
    assert len(p["planting"]["items"]) == 30 and p["planting"]["omitted"] == 2
    assert p["planting"]["counts"] == {"灌溉": 32} and p["planting"]["items"][0]["day"] == "2026-12-16"


def test_weather_alert_text_names_the_hazard_once():
    from decimal import Decimal as D

    from huahai_iot_farm.ai_report_facts import _alert_text
    from huahai_iot_farm.weather_alert_rules import hazard_text

    def text(hazard, severity="WARNING", lines=None):
        row = {"kind": "WEATHER", "hazard": hazard, "threshold_text": hazard_text(hazard, severity, lines)}
        return _alert_text(row, {})

    assert text("RAIN") == "暴雨：近 24 小时雨量 ≥ 50 mm"
    assert text("RAIN", "CRITICAL") == "暴雨：近 24 小时雨量 ≥ 100 mm（大暴雨）"
    assert text("HEAT") == "高温：气温 ≥ 35 ℃"
    lines = {"lychee": D("5.0"), "longan": D("5.0")}
    assert text("COLD", lines=lines) == "低温：气温 ≤ 5.0 ℃，达到荔枝、龙眼寒害临界温度"
    assert text("COLD", "CRITICAL") == "低温：气温低于 0.0 ℃，圣女果中霜冻"
