from datetime import UTC, datetime, timedelta

from huahai_iot_farm import koi_disease_risk
from huahai_iot_farm.koi_disease_risk import NOTE, evaluate, for_items

NOW = datetime(2026, 11, 28, 8, 0, tzinfo=UTC)
NAMES = {"khv": "锦鲤疱疹病毒病", "columnaris": "柱状病", "ich": "小瓜虫"}
RULES = [
    {"id": "khv-temp", "entry": "khv", "temp": {"min": 16, "max": 29}, "stressors": ["do", "nh3"],
     "basis": ["x"], "locator": "内部定位"},
    {"id": "columnaris-temp", "entry": "columnaris", "temp": {"min": 20}, "stressors": ["nitrite"],
     "basis": ["x"]},
    {"id": "ich-temp", "entry": "ich", "temp": {"min": 15, "max": 25}, "stressors": [], "basis": ["x"]},
]
NAME_UNIT = {"temp": ("水温", "℃"), "do": ("溶解氧", "mg/L"), "nh3": ("非离子氨", "mg/L"),
             "nitrite": ("亚硝酸盐", "mg/L")}


def item(key, value, level=None, state="OK", source="PROBE", observed_at=NOW):
    name, unit = NAME_UNIT[key]
    return {"key": key, "name": name, "unit": unit, "state": state, "level": level, "value": value,
            "value_text": None if value is None else f"{value:g}", "source": source,
            "observed_at": observed_at}


def run(items, rules=RULES):
    return evaluate(items, rules, NAMES, "v1", NOW)


def test_temp_in_window_with_stressor_is_watch():
    result = run([item("temp", 20, "OK"), item("do", 5.2, "WARN"), item("nh3", 0.05, "DANGER")])
    khv = result["watch"][0]
    assert khv["entry"] == "khv" and khv["name"] == "锦鲤疱疹病毒病"
    assert khv["text"] == "水温 20℃ 处于高发温度段，同时溶解氧（注意）、非离子氨（危险）"
    assert khv["reasons"][0] == {
        "key": "do", "name": "溶解氧", "value_text": "5.2", "unit": "mg/L", "level": "WARN"}
    assert result["temp_text"] == "20" and result["version"] == "v1" and result["note"] == NOTE
    assert "locator" not in str(result)


def test_temp_in_window_without_stressor_is_season():
    result = run([item("temp", 16, "OK"), item("do", 7, "OK")])
    assert result["watch"] == []
    assert result["season"] == [
        {"entry": "khv", "name": "锦鲤疱疹病毒病"}, {"entry": "ich", "name": "小瓜虫"}]


def test_temp_outside_window_gives_nothing():
    result = run([item("temp", 10, "WARN"), item("do", 3, "DANGER")])
    assert result["watch"] == [] and result["season"] == [] and result["temp_text"] == "10"


def test_stale_or_abnormal_temp_gives_nothing():
    for state in ("STALE", "ABNORMAL", "NOT_CONNECTED"):
        temp = item("temp", None if state == "NOT_CONNECTED" else 20, state=state)
        result = run([temp, item("do", 3, "DANGER")])
        assert result["watch"] == [] and result["season"] == [] and result["temp_text"] is None
    assert run([item("do", 3, "DANGER")])["temp_text"] is None


def test_old_manual_reading_does_not_count():
    rules = [RULES[1]]
    old = item("nitrite", 0.3, "WARN", source="MANUAL", observed_at=NOW - timedelta(hours=25))
    result = run([item("temp", 22, "OK"), old], rules)
    assert result["watch"] == [] and result["season"] == [{"entry": "columnaris", "name": "柱状病"}]
    fresh = item("nitrite", 0.3, "WARN", source="MANUAL", observed_at=(NOW - timedelta(hours=23)).isoformat())
    result = run([item("temp", 22, "OK"), fresh], rules)
    assert [w["entry"] for w in result["watch"]] == ["columnaris"] and result["season"] == []


def test_same_entry_two_rules_takes_higher_tier():
    rules = [
        {"id": "a", "entry": "khv", "temp": {"min": 16, "max": 29}, "stressors": [], "basis": ["x"]},
        {"id": "b", "entry": "khv", "temp": {"min": 18}, "stressors": ["do"], "basis": ["x"]},
        {"id": "c", "entry": "khv", "temp": {"max": 25}, "stressors": ["do", "nh3"], "basis": ["x"]},
    ]
    result = run([item("temp", 20, "OK"), item("do", 5.2, "WARN"), item("nh3", 0.05, "DANGER")], rules)
    assert result["season"] == [] and len(result["watch"]) == 1
    assert [r["key"] for r in result["watch"][0]["reasons"]] == ["do", "nh3"]


def test_order_follows_catalog_and_wording_is_not_diagnostic():
    items = [item("temp", 22, "OK"), item("do", 5.2, "WARN"), item("nitrite", 0.3, "DANGER")]
    result = run(items, list(reversed(RULES)))  # 规则顺序打乱，输出按条目顺序
    assert [w["entry"] for w in result["watch"]] == ["khv", "columnaris"]
    assert [s["entry"] for s in result["season"]] == ["ich"]
    for watch in result["watch"]:
        for word in ("已感染", "发病", "确诊", "概率"):
            assert word not in watch["text"]
    assert result["note"] == NOTE


def test_broken_catalog_returns_none(monkeypatch):
    from huahai_iot_admin import koi_disease_guide

    def broken():
        raise ValueError("坏了")

    monkeypatch.setattr(koi_disease_guide, "catalog", broken)
    assert for_items([item("temp", 20, "OK")], NOW) is None


def test_real_catalog_loads():
    result = koi_disease_risk.for_items([item("temp", 20, "OK")], NOW)
    assert set(result) == {"version", "watch", "season", "temp_text", "note"}
    assert any(s["entry"] == "khv" for s in result["season"])
