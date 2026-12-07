"""公司大屏地块快照的纯逻辑（第 5 期 Task 1）：读数新旧口径、预警合并顺序。
真库用例见 test_screen_fields_postgres.py。"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from huahai_iot_admin import screen_fields as f

NOW = datetime(2026, 12, 10, 7, 0, tzinfo=UTC)


def ago(**delta):
    return (NOW - timedelta(**delta)).isoformat()


def test_readings_fixed_order_and_freshness(monkeypatch):
    rows = [
        {"metric_code": 41301, "value_text": "22.4", "observed_at": ago(minutes=10)},
        {"metric_code": 41301, "value_text": "21.0", "observed_at": ago(minutes=50)},
        {"metric_code": 41302, "value_text": "31.5", "observed_at": (NOW - timedelta(hours=2)).isoformat()},
        {"metric_code": 41303, "value_text": "0.4", "observed_at": (NOW - timedelta(hours=7)).isoformat()},
        {"metric_code": 41307, "value_text": "88", "observed_at": NOW.isoformat()},  # 探头换算的氮不出
    ]
    monkeypatch.setattr(f.insurer_monitor, "reading_rows", lambda tx, unit: rows)
    got = f._readings(object(), "u", NOW, True)
    assert [r["code"] for r in got] == [41301, 41302, 41303, 41304]
    assert [r["state"] for r in got] == ["AVAILABLE", "STALE", "NO_DATA", "NO_DATA"]
    assert got[0]["value_text"] == "22.4" and got[0]["observed_at"] == "2026-12-10T14:50:00+08:00"
    assert got[2]["value_text"] is None and got[2]["observed_at"] is None
    assert got[3]["unit"] is None  # pH 的单位登记为“—”，不显示
    # 没有读数权限：四项都是无数据，不去读
    def refuse(tx, unit):
        raise AssertionError("没有读数权限时不该去读")

    monkeypatch.setattr(f.insurer_monitor, "reading_rows", refuse)
    assert all(r["state"] == "NO_DATA" for r in f._readings(object(), "u", NOW, False))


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
