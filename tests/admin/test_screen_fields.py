"""公司大屏地块快照的纯逻辑（第 5 期 Task 1）：读数新旧口径、预警合并顺序。
真库用例见 test_screen_fields_postgres.py。"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from huahai_iot_admin import screen_fields as f

NOW = datetime(2026, 12, 10, 7, 0, tzinfo=UTC)
CONFIG = {"modules": ["metrics", "alerts"], "metric_codes": [], "channel_refs": []}


def ago(**delta):
    return (NOW - timedelta(**delta)).isoformat()


def test_readings_fixed_order_and_freshness(monkeypatch):
    rows = [
        {"metric_code": 41301, "value_text": "22.4", "observed_at": ago(minutes=10)},
        {"metric_code": 41301, "value_text": "21.0", "observed_at": ago(minutes=50)},
        {"metric_code": 41302, "value_text": "31.5", "observed_at": (NOW - timedelta(hours=2)).isoformat()},
        {"metric_code": 41303, "value_text": "0.4", "observed_at": (NOW - timedelta(hours=7)).isoformat()},
    ]
    monkeypatch.setattr(f.insurer_monitor, "reading_rows", lambda tx, unit: rows)
    got = f._readings(object(), "u", NOW, True, CONFIG)
    assert [r["code"] for r in got] == [41301, 41302, 41303, 41304]
    assert [r["state"] for r in got] == ["AVAILABLE", "STALE", "NO_DATA", "NO_DATA"]
    assert got[0]["value_text"] == "22.4" and got[0]["observed_at"] == "2026-12-10T14:50:00+08:00"
    assert got[2]["value_text"] is None and got[2]["observed_at"] is None
    assert got[3]["unit"] is None  # pH 的单位登记为“—”，不显示
    # 没有读数权限：四项都是无数据，不去读
    def refuse(tx, unit):
        raise AssertionError("没有读数权限时不该去读")

    monkeypatch.setattr(f.insurer_monitor, "reading_rows", refuse)
    assert all(r["state"] == "NO_DATA" for r in f._readings(object(), "u", NOW, False, CONFIG))


def test_probe_npk_shown_only_as_reference(monkeypatch):
    rows = [
        {"metric_code": 41301, "value_text": "22.4", "observed_at": ago(minutes=1), "channel_key": "g~c1"},
        {"metric_code": 41309, "value_text": "25", "observed_at": ago(hours=2), "channel_key": "g~c7"},
        {"metric_code": 41307, "value_text": "6", "observed_at": ago(minutes=1), "channel_key": "g~c5"},
        {"metric_code": 41308, "value_text": "0", "observed_at": ago(minutes=1), "channel_key": "g~c6"},
    ]
    monkeypatch.setattr(f.insurer_monitor, "reading_rows", lambda tx, unit: rows)
    got = f._readings(object(), "u", NOW, True, CONFIG)
    assert [(r["code"], r["label"], r["value_text"], r["unit"], r["state"]) for r in got[4:]] == [
        (41307, "氮（参考值）", "6", "mg/kg", "AVAILABLE"),
        (41308, "磷（参考值）", None, "mg/kg", "NO_DATA"),  # 0 = 电导率太低、探头没有输出
        (41309, "钾（参考值）", "25", "mg/kg", "STALE"),
    ]
    # 土壤四项本身为 0 时照常显示 0；探头没采集氮磷钾的地块仍只有四项
    humidity = {"metric_code": 41302, "value_text": "0", "observed_at": ago(minutes=1), "channel_key": "g~c2"}
    monkeypatch.setattr(f.insurer_monitor, "reading_rows", lambda tx, unit: [humidity])
    got = f._readings(object(), "u", NOW, True, CONFIG)
    assert len(got) == 4 and got[1]["value_text"] == "0" and got[1]["state"] == "AVAILABLE"
    # 大屏指标白名单没选它：标 NOT_PUBLISHED，不给数值
    monkeypatch.setattr(f.insurer_monitor, "reading_rows", lambda tx, unit: rows)
    got = f._readings(object(), "u", NOW, True, WATER_ONLY)
    assert [(r["state"], r["value_text"]) for r in got[4:]] == [("NOT_PUBLISHED", None)] * 3


def test_alerts_merge_field_and_base_weather(monkeypatch):
    def item(alert_id, severity, minutes):
        return {"alert_id": alert_id, "severity": severity, "triggered_at": NOW - timedelta(minutes=minutes)}

    page = {"items": [item("a1", "WARNING", 5), item("a2", "CRITICAL", 30)], "has_more": False,
            "location_context": {"single_base": True}}
    seen = {}
    monkeypatch.setattr(f, "_alert_page", lambda tx, **kw: seen.update(kw) or page)
    monkeypatch.setattr(f, "_weather_alerts", lambda tx, station, show: [item("w1", "WARNING", 1)])
    station = SimpleNamespace(station_id="s1")
    config = {"modules": ["alerts"]}
    got = f._alerts(object(), station, "field", config, {"iot.alerts.read"})
    assert [r["alert_id"] for r in got["items"]] == ["a2", "w1", "a1"]
    assert got["module_status"] == "OK" and got["has_more"] is False
    assert seen == {"unit_id": "field", "station_id": "s1"}
    assert f._alerts(object(), station, "field", config, set())["module_status"] == "FORBIDDEN"
    assert f._alerts(object(), station, "field", {"modules": []}, {"iot.alerts.read"})["items"] == []


WATER_ONLY = {"modules": ["metrics", "alerts"], "metric_codes": [41201, 41206], "channel_refs": []}


class WeatherTx:
    org = "org"

    def one(self, sql, params):
        assert "alert_weather_sources" in sql
        return {"observed_point_ids": ["p1"]}


def test_whitelist_excludes_soil_and_weather(monkeypatch):
    rows = [{"metric_code": 41301, "value_text": "22.4", "observed_at": ago(minutes=5),
             "channel_key": "g~c1"}]
    monkeypatch.setattr(f.insurer_monitor, "reading_rows", lambda tx, unit: rows)
    # 白名单只有水质指标：地块四项全部 NOT_PUBLISHED
    got = f._readings(object(), "u", NOW, True, WATER_ONLY)
    assert [r["state"] for r in got] == ["NOT_PUBLISHED"] * 4 and got[0]["value_text"] is None
    # 指定了通道、这路不在里面：这一项 NOT_PUBLISHED，其余没有读数的照旧 NO_DATA
    refs = {"modules": ["metrics"], "metric_codes": [],
            "channel_refs": [{"gateway_id": "g", "channel_id": "c2"}]}
    assert [r["state"] for r in f._readings(SimpleNamespace(all=lambda *_: []), "u", NOW, True, refs)] == [
        "NOT_PUBLISHED", "NO_DATA", "NO_DATA", "NO_DATA"]
    # 气象：指定了通道整块不出；关掉 metrics 模块为 DISABLED；没有读数权限为 FORBIDDEN
    monkeypatch.setattr(f.weather_observed, "observed", lambda *a, **k: pytest.fail("不该读气象"))
    weather, status = f._weather(WeatherTx(), "s1", NOW, "东平", refs, True)
    assert (weather, status) == ({"configured": True, "station_name": "东平", "items": []}, "NOT_PUBLISHED")
    off = {"modules": ["alerts"], "metric_codes": [], "channel_refs": []}
    assert f._weather(WeatherTx(), "s1", NOW, "东平", off, False)[1] == "DISABLED"
    forbidden = {**off, "modules": ["metrics"]}
    assert f._weather(WeatherTx(), "s1", NOW, "东平", forbidden, False)[1] == "FORBIDDEN"


def test_weather_items_follow_metric_whitelist(monkeypatch):
    items = [{"code": name} for name, _ in f.weather_observed.ITEMS]
    monkeypatch.setattr(f.weather_observed, "observed",
                        lambda *a, **k: {"configured": True, "station_name": "东平", "items": items})
    config = {"modules": ["metrics"], "metric_codes": [41101, 41117], "channel_refs": []}
    weather, status = f._weather(WeatherTx(), "s1", NOW, "东平", config, True)
    assert [i["code"] for i in weather["items"]] == ["air_temp", "rain_24h"] and status == "OK"
    assert f._weather(WeatherTx(), "s1", NOW, "东平", WATER_ONLY, True)[1] == "NOT_PUBLISHED"


def test_weather_co2_is_asked_for_and_follows_the_whitelist(monkeypatch):
    asked = []

    def observed(*args, **kwargs):
        asked.append(kwargs.get("extras"))
        return {"configured": True, "station_name": "东平", "items": [{"code": "air_temp"}, {"code": "co2"}]}

    monkeypatch.setattr(f.weather_observed, "observed", observed)

    def codes(metric_codes):
        config = {"modules": ["metrics"], "metric_codes": metric_codes, "channel_refs": []}
        return [i["code"] for i in f._weather(WeatherTx(), "s1", NOW, "东平", config, True)[0]["items"]]

    assert codes([]) == ["air_temp", "co2"] and asked == [True]
    assert codes([41107]) == ["co2"] and codes([41101]) == ["air_temp"]


def test_location_label_field_has_no_pond_word():
    from huahai_iot_farm.alert_presentation import location_label

    pond = {"pond_code": "3", "pond_name": "三号", "base_name": "东平基地"}
    assert location_label(pond, True) == "东平基地 · 3号塘"  # 塘口逐字不变
    assert location_label({**pond, "unit_type": "POND"}, False) == "3号塘"
    assert location_label({"pond_code": None, "pond_name": None}, False) == "未编号塘"
    field = {"unit_type": "FIELD", "pond_code": "D1", "pond_name": "荔枝一区", "base_name": "东平基地"}
    assert location_label(field, True) == "东平基地 · D1 荔枝一区"
    assert location_label({**field, "pond_code": None}, False) == "荔枝一区"


class WeatherAlertTx:
    org = "org"

    def __init__(self, rows):
        self.rows = rows

    def all(self, sql, params):
        assert "a.kind='WEATHER'" in sql
        return self.rows


def test_weather_alert_title_follows_hazard():
    """地块画面的天气预警标题按灾害取：暴雨不是“雨量预警”，高温和低温不都是“空气温度预警”。"""

    def row(alert_id, hazard, metric_code, severity="WARNING"):
        return {
            "alert_id": alert_id, "organization_id": "org", "unit_id": None, "station_id": "s1",
            "base_name": "东平基地", "pond_code": None, "pond_name": None, "unit_type": None,
            "kind": "WEATHER", "hazard": hazard, "metric_code": metric_code, "severity": severity,
            "condition": "ACTIVE", "handling": "NONE", "last_value": 1, "threshold_text": "x",
            "opened_at": NOW, "recovered_at": None,
        }

    rows = [row("w1", "RAIN", 41117), row("w2", "HEAT", 41101), row("w3", "COLD", 41101),
            row("w4", "RAIN", 41117, "CRITICAL")]
    titles = [item["title"] for item in f._weather_alerts(WeatherAlertTx(rows), "s1", False)]
    assert titles == ["暴雨预警", "高温预警", "低温预警", "暴雨严重预警"]
    assert titles[1] != titles[2]


# 地块画面点气象格子看走势（2026-12-19）
def _weather_series(monkeypatch, *, modules=("metrics", "trends"), permissions=("iot.telemetry.read",),
                    metric_codes=(), channel_refs=(), rows=None):
    unit = {"unit_id": "u1", "unit_type": "FIELD", "station_id": "s1"}
    seen = {}

    def context(tx, user, station, revision_id, unit_id, unit_types):
        seen["unit_types"] = unit_types
        return {"scope_checked_at": NOW}, [], unit, set(permissions)

    monkeypatch.setattr(f, "_context", context)
    monkeypatch.setattr(f, "_actor", lambda service, user, station: {})
    monkeypatch.setattr(f.weather_observed, "trend_rows", lambda tx, station_id, code, start, end: rows or [])
    service = SimpleNamespace(run=lambda actor, org, get: get(object()))
    config = {"modules": list(modules), "metric_codes": list(metric_codes), "channel_refs": list(channel_refs)}
    station = SimpleNamespace(station_id="s1", organization_id="o1")
    result = f.weather_series(service, None, station, "r1", config, "u1", item="air_temp",
                              start=NOW - timedelta(hours=1), end=NOW)
    return result, seen


def test_weather_series_only_for_plots_and_gated_like_the_plot_weather_block(monkeypatch):
    got, seen = _weather_series(monkeypatch)
    assert seen["unit_types"] == ("FIELD",)
    assert got["module_status"] == "NO_DATA" and got["unit"] == "℃" and got["items"] == []
    assert _weather_series(monkeypatch, modules=("metrics",))[0]["module_status"] == "DISABLED"
    assert _weather_series(monkeypatch, modules=("trends",))[0]["module_status"] == "DISABLED"
    assert _weather_series(monkeypatch, permissions=())[0]["module_status"] == "FORBIDDEN"
    assert _weather_series(monkeypatch, channel_refs=(["g", "c"],))[0]["module_status"] == "NOT_PUBLISHED"
    assert _weather_series(monkeypatch, metric_codes=(41102,))[0]["module_status"] == "NOT_PUBLISHED"
    assert _weather_series(monkeypatch, metric_codes=(41101,))[0]["module_status"] == "NO_DATA"


def test_weather_series_rejects_unknown_items_and_long_windows():
    station = SimpleNamespace(station_id="s1", organization_id="o1")
    config = {"modules": ["metrics", "trends"], "metric_codes": [], "channel_refs": []}
    with pytest.raises(f.FarmError):
        f.weather_series(None, None, station, "r", config, "u", item="soil", start=NOW - timedelta(hours=1), end=NOW)
    with pytest.raises(f.FarmError):
        f.weather_series(None, None, station, "r", config, "u", item="air_temp", start=NOW - timedelta(days=8), end=NOW)


def test_pond_history_routes_also_accept_plots(monkeypatch):
    """地块画面的探头走势走塘口的历史来源和历史趋势接口（2026-12-19 放行地块）。"""
    from huahai_iot_admin import screen_ponds as p

    seen = []

    class Stop(Exception):
        pass

    def context(tx, user, station, revision_id, unit_id=None, unit_types=("POND",)):
        seen.append(unit_types)
        raise Stop()

    monkeypatch.setattr(p, "_context", context)
    monkeypatch.setattr(p, "_actor", lambda service, user, station: {"user_id": "a", "iam_stations": []})
    repo = SimpleNamespace(run=lambda actor, org, read, **options: read(SimpleNamespace()))
    service = SimpleNamespace(repository=repo)
    station = SimpleNamespace(station_id="s1", organization_id="o1")
    config = {"modules": ["trends"], "metric_codes": [], "channel_refs": [], "trend_hours": 6}
    with pytest.raises(Stop):
        p.history_channels(service, SimpleNamespace(user_id="a"), station, "r", config, "u1")
    with pytest.raises(Stop):
        p.series(service, SimpleNamespace(user_id="a"), station, "r", config, "u1",
                 start=NOW - timedelta(hours=1), end=NOW, gateway="g", channel="c", point="pt", metric=41301, buckets=48)
    assert seen == [("POND", "FIELD"), ("POND", "FIELD")]
