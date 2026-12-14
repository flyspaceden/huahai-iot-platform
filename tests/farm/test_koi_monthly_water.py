"""锦鲤月度报告水质部分：按日统计、四档天数、病害风险天数、读出错算失败（纯函数 + 假 tx，不连库）。"""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from huahai_iot_farm import koi_board, koi_manual, koi_monthly_water
from huahai_iot_farm.koi_monthly_water import WaterReadFailed, daily_means, indicator_stats, read, risk_days

LOCAL = ZoneInfo("Asia/Shanghai")
UNIT = "11111111-1111-1111-1111-111111111111"
GATEWAY = "22222222-2222-2222-2222-222222222222"
START = datetime(2026, 11, 1, tzinfo=LOCAL)
END = datetime(2026, 12, 1, tzinfo=LOCAL)
NOW = datetime(2026, 12, 1, 6, 30, tzinfo=LOCAL)


def dt(text):
    return datetime.fromisoformat(text)


class FakeTx:
    org = "00000000-0000-0000-0000-000000000001"

    def __init__(self, alerts=()):
        self.alerts = list(alerts)

    def all(self, sql, params=()):
        if "farm.production_units" in sql:
            return [{"unit_id": UNIT, "name": "1 号池"}]
        if "farm.alerts" in sql:
            return self.alerts
        return []


def _probe(monkeypatch, codes):
    reading = {"value": 1.0, "observed_at": NOW, "gateway_id": GATEWAY, "channel_id": "ch1"}
    probe = {UNIT: {c: [dict(reading)] for c in codes}}
    monkeypatch.setattr(koi_board, "_probe_readings", lambda tx, ids, now, strict=False: probe)


def test_daily_means_group_by_beijing_day():
    days = [date(2026, 11, 1), date(2026, 11, 2)]
    pts = [(dt("2026-10-31T23:30:00+00:00"), 10.0),   # 北京时间 11-01 07:30
           (dt("2026-11-01T02:00:00+00:00"), 20.0),   # 北京时间 11-01 10:00
           (dt("2026-11-01T17:00:00+00:00"), 30.0)]   # 北京时间 11-02 01:00
    assert daily_means(pts, days) == [15.0, 30.0]


def test_indicator_stats_counts_band_days_and_skips_empty():
    assert indicator_stats("temp", [None, None]) is None
    s = indicator_stats("ec", [300.0, None, 320.0])
    assert s["data_days"] == 2 and s["band_days"] is None and s["mean"] == 310.0
    t = indicator_stats("temp", [20.0, 13.0, None])
    assert t["band_days"] == {"GREAT": 1, "OK": 1, "WARN": 0, "DANGER": 0}


def test_read_raises_when_series_query_fails(monkeypatch):
    # 一口池、水温有探头读数；序列查询出错（_telemetry_rows 返回 None）必须算失败，不能当成没有数据
    _probe(monkeypatch, [41201])
    monkeypatch.setattr(koi_board, "_telemetry_rows", lambda *a: None)
    with pytest.raises(WaterReadFailed):
        read(FakeTx(), START, END, NOW)


def test_read_raises_when_latest_readings_query_fails(monkeypatch):
    # 最新读数（overview_iot）出错不能当成“没有探头”
    import psycopg

    class BrokenTx(FakeTx):
        def one(self, sql, params=()):
            raise psycopg.errors.UndefinedFunction("overview_iot broken")

    with pytest.raises(WaterReadFailed):
        read(BrokenTx(), START, END, NOW)


def test_read_raises_when_disease_catalog_unreadable(monkeypatch):
    from huahai_iot_admin import koi_disease_guide

    _probe(monkeypatch, [])

    def broken():
        raise FileNotFoundError("missing")

    monkeypatch.setattr(koi_disease_guide, "catalog", broken)
    with pytest.raises(WaterReadFailed):
        read(FakeTx(), START, END, NOW)


def test_risk_days_counts_watch_days():
    # 规则：某病 temp 在 [15,25]、stressors=["tan"]；3 天里 2 天氨氮日平均落在“注意”
    days = [date(2026, 11, 1), date(2026, 11, 2), date(2026, 11, 3)]
    daily = {"temp": [20.0, 20.0, 20.0], "tan": [0.2, 0.01, 0.2]}
    rules = [{"entry": "e1", "temp": {"min": 15, "max": 25}, "stressors": ["tan"]}]
    assert risk_days(daily, days, rules, {"e1": "示例病"}, "v1") == [{"name": "示例病", "days": 2}]


def test_read_main_flow(monkeypatch):
    # 水温有探头（两天有数）、氨氮无探头走手工、一条预警
    _probe(monkeypatch, [41201])
    calls = []

    def rows(tx, unit_id, code, since_ms, until_ms, gateway_id, channel_id, buckets):
        calls.append((since_ms, until_ms, buckets))
        if since_ms != koi_board.to_ms(START):
            return []
        at = START + timedelta(hours=10)
        return [{"observed_at": at, "original": {"value_text": "20"}},
                {"observed_at": at + timedelta(days=1), "original": {"value_text": "13"}}]

    monkeypatch.setattr(koi_board, "_telemetry_rows", rows)
    manual = {"tan": [{"value": 0.2, "measured_at": START + timedelta(days=2, hours=9)},
                      {"value": 0.01, "measured_at": START + timedelta(days=2, hours=18)}]}
    monkeypatch.setattr(koi_manual, "points", lambda tx, u, key, a, b: manual.get(key, []))
    alerts = [{"unit_id": UNIT, "metric_code": 41206, "severity": "WARNING", "peak_value": 4.1,
               "opened_at": START + timedelta(days=3)},
              {"unit_id": UNIT, "metric_code": 41206, "severity": "CRITICAL", "peak_value": 3.2,
               "opened_at": START + timedelta(days=5, hours=7, minutes=40)}]

    result = read(FakeTx(alerts), START, END, NOW)

    assert len(calls) == 3 and calls[0][2] == 480  # 30 天分 3 段，每段 10 天 × 48
    pond = result["ponds"][0]
    by_key = {i["key"]: i for i in pond["indicators"]}
    temp = by_key["temp"]
    assert temp["source"] == "PROBE" and temp["data_days"] == 2 and len(temp["daily"]) == 30
    assert temp["band_days"] == {"GREAT": 1, "OK": 1, "WARN": 0, "DANGER": 0}
    tan = by_key["tan"]
    assert tan["source"] == "MANUAL" and tan["data_days"] == 1
    assert tan["band_days"] == {"GREAT": 0, "OK": 0, "WARN": 1, "DANGER": 0}  # 同一天取最差档
    assert [r["date"] for r in tan["readings"]] == ["2026-11-03", "2026-11-03"]
    assert "kh" not in by_key  # 本月没有读数的手工指标不列
    assert "do" not in by_key  # 没有探头读数的探头指标不列
    assert result["alerts"]["total"] == 2
    worst = result["alerts"]["rows"][0]["worst"]
    assert worst == {"at": "2026-11-06 07:40", "level": "CRITICAL", "value": 3.2}
    assert pond["data_days"] == 2 and result["completeness"] == round(2 / 30, 2)
    assert koi_monthly_water.SAMPLES_PER_DAY * koi_monthly_water.CHUNK_DAYS <= 500


def test_manual_stats_use_raw_values_and_low_concentration_keeps_3_places():
    # 先取舍再平均会得到 0.01；用原值算、最后取舍应得 0.013，单条读数也保留 3 位
    readings = [{"date": "2026-11-03", "value": 0.0124, "level": "GREAT"},
                {"date": "2026-11-04", "value": 0.0134, "level": "GREAT"},
                {"date": "2026-11-05", "value": 0.0144, "level": "GREAT"}]
    tan = koi_monthly_water._manual_entry("tan", readings)
    assert (tan["mean"], tan["min"], tan["max"]) == (0.013, 0.012, 0.014)
    assert [r["value"] for r in tan["readings"]] == [0.012, 0.013, 0.014]
    kh = koi_monthly_water._manual_entry("kh", [{"date": "2026-11-03", "value": 90.126, "level": "OK"}])
    assert kh["mean"] == 90.13 and kh["readings"][0]["value"] == 90.13


def test_risk_uses_manual_fallback_when_no_probe(monkeypatch):
    # 水温有探头（11-01 那天 20℃），亚硝酸盐没有探头、只有手工：当天两次取最高 0.2（注意）→ 那天算一天风险
    _probe(monkeypatch, [41201])

    def rows(tx, unit_id, code, since_ms, until_ms, gateway_id, channel_id, buckets):
        if since_ms != koi_board.to_ms(START):
            return []
        return [{"observed_at": START + timedelta(hours=10), "original": {"value_text": "20"}}]

    monkeypatch.setattr(koi_board, "_telemetry_rows", rows)
    manual = {"nitrite": [{"value": 0.02, "measured_at": START + timedelta(hours=8)},
                          {"value": 0.2, "measured_at": START + timedelta(hours=17)},
                          {"value": 0.2, "measured_at": START + timedelta(days=1, hours=9)}]}  # 那天没水温
    monkeypatch.setattr(koi_manual, "points", lambda tx, u, key, a, b: manual.get(key, []))
    rules = [{"entry": "e1", "temp": {"min": 15, "max": 25}, "stressors": ["nitrite"]}]
    from huahai_iot_admin import koi_disease_guide

    monkeypatch.setattr(koi_disease_guide, "catalog", lambda: {"risk_rules": rules, "version": "v1"})
    monkeypatch.setattr(koi_disease_guide, "entry_names", lambda: {"e1": "示例病"})

    result = read(FakeTx(), START, END, NOW)

    assert result["risks"] == [{"pond": "1 号池", "name": "示例病", "days": 1}]
    assert result["ponds"][0]["data_days"] == 1  # 完整度仍只按探头算


def test_alert_value_keeps_indicator_places(monkeypatch):
    # 亚硝酸盐（41208）预警读数保留 3 位，溶解氧（41206）保留 2 位
    _probe(monkeypatch, [])
    monkeypatch.setattr(koi_manual, "points", lambda *a: [])
    alerts = [{"unit_id": UNIT, "metric_code": 41208, "severity": "WARNING", "peak_value": 0.1234,
               "opened_at": START + timedelta(days=1)},
              {"unit_id": UNIT, "metric_code": 41206, "severity": "WARNING", "peak_value": 4.1234,
               "opened_at": START + timedelta(days=2)}]
    rows = read(FakeTx(alerts), START, END, NOW)["alerts"]["rows"]
    assert [r["worst"]["value"] for r in rows] == [4.12, 0.123]


@pytest.mark.parametrize("error", ["SerializationFailure", "DeadlockDetected"])
def test_serialization_failure_is_not_wrapped(error):
    # 并发冲突原样抛出，交给 repository 重试；别的库错误才算 WaterReadFailed
    import psycopg

    class ConflictTx(FakeTx):
        def one(self, sql, params=()):
            raise getattr(psycopg.errors, error)("conflict")

    with pytest.raises(getattr(psycopg.errors, error)):
        read(ConflictTx(), START, END, NOW)
