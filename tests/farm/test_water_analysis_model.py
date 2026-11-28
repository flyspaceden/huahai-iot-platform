"""AI 水质分析推算模型：用测试1塘真实读数验证。"""

import json
from pathlib import Path
from huahai_iot_farm import water_analysis_model as m

FIX = json.loads((Path(__file__).parent / "fixtures" / "water_analysis_yx_10min.json").read_text())
ALL = ("tan", "no2", "nh3", "tan_limit")

def run(now_ms, keys=ALL):
    def latest(name):
        pts = [p for p in FIX[name] if now_ms - m.FRESH_MS <= p[0] <= now_ms]
        return (pts[-1][1], pts[-1][0]) if pts else None
    cut = lambda name: [tuple(p) for p in FIX[name] if now_ms - m.HISTORY_MS <= p[0] <= now_ms]
    return m.analyse(now_ms, {k: latest(k) for k in ("temp", "ph", "do", "sal")},
                     {k: cut(k) for k in ("do", "temp", "ph")}, keys)

def item(result, key):
    return next(i for i in result["items"] if i["key"] == key)

def test_fraction_and_saturation():
    assert abs(m.nh3_fraction(8.0, 20.0) - 0.0381) < 0.0005
    assert abs(m.do_saturation(20.0, 0.0) - 9.09) < 0.03
    assert m.do_saturation(20.0, 4.3) < m.do_saturation(20.0, 0.0)

def test_stable_afternoon_is_low():           # 11-25 15:00 北京
    r = run(1795590000000)
    assert r["status"] == "OK" and r["level"] == "LOW" and r["method_version"] == 1
    assert 0.10 <= item(r, "tan")["value"] <= 0.25
    assert 0.02 <= item(r, "no2")["value"] <= 0.08
    assert item(r, "tan")["low"] < item(r, "tan")["value"] < item(r, "tan")["high"]
    assert [i["key"] for i in r["items"]] == list(ALL)
    assert r["conclusion"] and r["advice"] and r["limitation"] == m.LIMITATION
    assert "估算" not in json.dumps(r, ensure_ascii=False)

def test_high_ph_afternoon_lowers_limit():    # 11-27 15:00 北京，pH 约 8.58
    r = run(1795762800000)
    assert r["level"] in ("LOW", "MEDIUM")      # 有毒氨约 0.0197，贴着 0.02 的线
    assert 11.0 <= float(r["fraction_text"].rstrip("%")) <= 13.5
    assert 0.14 <= item(r, "tan_limit")["value"] <= 0.19
    assert "pH" in r["conclusion"]
    assert 1 <= len(r["fraction_hours"]) <= 24

def test_probe_out_of_water_is_not_high():    # 11-23 02:00、15:00：前一天探头读 0，被剔除后历史不足
    for now in (1795370400000, 1795417200000):
        r = run(now)
        assert r["status"] == "NO_DATA" and r["reason"] == "NOT_ENOUGH_HISTORY" and r["level"] is None
        assert [set(i) for i in r["items"]] == [{"key", "label", "unit", "grade"}] * 4

def test_stale_input_is_no_data():            # 11-28 04:00：探头 02:39 后无读数
    r = run(1795809600000)
    assert r["status"] == "NO_DATA" and r["reason"] == "INPUT_STALE"

def test_current_do_at_or_below_bad_point_line_is_invalid():   # 同 5.1 坏点：探头出水
    now = 1795590000000
    for bad in (0.0, 0.2):
        current = {"temp": (20.0, now - 60_000), "ph": (8.0, now - 60_000), "do": (bad, now - 60_000)}
        r = m.analyse(now, current, {"do": [], "temp": [], "ph": []}, ALL)
        assert r["status"] == "NO_DATA" and r["reason"] == "INPUT_INVALID"

def test_real_probe_items_are_dropped():
    r = run(1795590000000, keys=("no2", "tan_limit"))
    assert [i["key"] for i in r["items"]] == ["no2", "tan_limit"] and r["level"] == "LOW"

def test_text_rounding():
    r = run(1795590000000)
    assert item(r, "tan")["value_text"] == f'{item(r, "tan")["value"]:.1f}'
    assert len(item(r, "no2")["value_text"].split(".")[1]) == 2
    assert len(item(r, "nh3")["value_text"].split(".")[1]) == 3

def test_present_and_market_view():
    from datetime import UTC, datetime, timedelta
    payload = run(1795590000000)
    now = datetime.fromtimestamp(1795590000, UTC)
    row = {"computed_at": now, "status": "OK", "method_version": 1, "payload": payload}
    assert m.present(row, 1795590000000 + 60_000) == payload
    old = m.present(row, 1795590000000 + m.FRESH_MS + 1)
    assert old["status"] == "NO_DATA" and old["reason"] == "STALE_RESULT" and old["level"] is None
    assert m.present(None, 0) is None
    view = m.market_view(payload)
    assert set(view) == {"status", "analyzed_at", "level", "items"}
    assert [set(i) for i in view["items"]] == [{"key", "label", "unit", "value", "low", "high"}] * 2
    assert all(isinstance(i["value"], str) for i in view["items"])
    assert m.market_view(old) == {"status": "NO_DATA", "items": [
        {"key": "tan", "label": "氨氮", "unit": "mg/L"}, {"key": "no2", "label": "亚硝酸盐", "unit": "mg/L"}]}
    assert m.market_view(None) is None
