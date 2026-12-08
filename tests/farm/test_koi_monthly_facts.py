"""锦鲤月度报告拼快照：概况数字、结论句、“本月无数据”判断（纯函数）。"""

import copy
from datetime import date

from huahai_iot_farm.koi_monthly_facts import assemble, is_empty, month_bounds


def _probe(key, name, band_days, data_days=28):
    return {"key": key, "name": name, "unit": "", "source": "PROBE", "mean": 1.0, "min": 1.0, "max": 1.0,
            "data_days": data_days, "band_days": band_days, "daily": []}


WATER = {
    "ponds": [
        {"unit_id": "u1", "name": "1 号池", "data_days": 28, "indicators": [
            _probe("temp", "水温", {"GREAT": 26, "OK": 2, "WARN": 0, "DANGER": 0}),
            _probe("tan", "氨氮", {"GREAT": 20, "OK": 6, "WARN": 1, "DANGER": 1}),
        ]},
        {"unit_id": "u2", "name": "2 号池", "data_days": 28, "indicators": [
            _probe("temp", "水温", {"GREAT": 28, "OK": 0, "WARN": 0, "DANGER": 0}),
        ]},
        {"unit_id": "u3", "name": "3 号池", "data_days": None, "indicators": []},
    ],
    "alerts": {"total": 4, "rows": [
        {"pond": "1 号池", "metric": "氨氮", "count": 3,
         "worst": {"at": "2026-11-12 07:40", "level": "CRITICAL", "value": 1.2}},
        {"pond": "2 号池", "metric": "水温", "count": 1,
         "worst": {"at": "2026-11-13 07:40", "level": "WARNING", "value": 30.0}},
    ]},
    "risks": [],
    "completeness": 0.87,
}
EMPTY_WATER = {
    "ponds": [{"unit_id": "u1", "name": "1 号池", "data_days": 0, "indicators": [
        _probe("temp", "水温", None, data_days=0)]}],
    "alerts": {"total": 0, "rows": []}, "risks": [], "completeness": 0.0,
}
EMPTY_FISH = {
    "stock": {"opening": 0, "created": 0, "sold": 0, "culled": 0, "dead": 0, "restored": 0, "deleted": 0,
              "closing": 0, "changes": [], "moves": []},
    "growth": {"comparable": 0, "mean": None, "by_variety": [], "fastest": [], "slowest": []},
    "scores": {"scored": 0, "bands": {"TOP10": 0, "TOP25": 0, "TOP50": 0, "REST": 0},
               "improved": [], "declined": []},
    "media": {"photos": 0, "fish_with_photos": 0, "videos": 0, "shows": []},
    "appendix": [],
}
FISH = copy.deepcopy(EMPTY_FISH)
FISH["stock"].update(opening=40, created=5, sold=2, culled=1, dead=1, restored=1, closing=42)
FISH["growth"].update(comparable=12, mean=1.8)
FISH["scores"].update(scored=10, bands={"TOP10": 1, "TOP25": 3, "TOP50": 4, "REST": 2})
FISH["media"].update(photos=30, fish_with_photos=14, videos=2)
ONE_MOVE_FISH = copy.deepcopy(EMPTY_FISH)
ONE_MOVE_FISH["stock"]["moves"] = [{
    "code": "K-003", "variety": "大正", "from": "1 号池", "to": "2 号池",
    "recorded_on": "2026-11-10", "effective_on": "2026-11-10", "backfilled": False,
}]


def test_assemble_overview_and_lines():
    p = assemble(date(2026, 11, 1), FISH, WATER)
    assert p["month"] == "2026-11" and len(p["days"]) == 30
    assert p["days"][0] == "2026-11-01" and p["days"][-1] == "2026-11-30"
    assert p["overview"]["keeping"] == FISH["stock"]["closing"] and p["overview"]["alerts"] == 4
    assert p["overview"]["ponds"] == 3 and p["overview"]["completeness"] == 0.87
    assert p["overview"]["lines"] == [
        "本月 3 口池中，1 号池的氨氮有 2 天进入“注意”或“危险”。",
        "本月共 4 次预警，最多的是1 号池的氨氮（3 次）。",
        "月底在养 42 条，本月新建档 5 条、卖出 2 条、淘汰 1 条、死亡 1 条。",
        "本月 12 条鱼有可比体长，平均长了 1.8 厘米。",
        "本月 10 条鱼有评分，其中 1 条在“前 10% 档”。",
    ]
    assert not any("药" in line for line in p["overview"]["lines"])


def test_assemble_calm_month_lines():
    calm = copy.deepcopy(WATER)
    calm["ponds"][0]["indicators"].pop()
    calm["alerts"] = {"total": 0, "rows": []}
    lines = assemble(date(2026, 11, 1), EMPTY_FISH, calm)["overview"]["lines"]
    assert lines == [
        "本月各池水质日均值都在“优秀”或“正常”。",
        "本月没有预警。",
        "月底在养 0 条，本月新建档 0 条、卖出 0 条、淘汰 0 条、死亡 0 条。",
    ]


def test_calm_line_needs_a_graded_indicator_with_data():
    # 只有不评级的电导率有数据、评级指标本月没数据：不写“都在优秀或正常”
    water = copy.deepcopy(EMPTY_WATER)
    water["ponds"][0]["indicators"].append(_probe("ec", "电导率", None))
    lines = assemble(date(2026, 11, 1), EMPTY_FISH, water)["overview"]["lines"]
    assert not any("优秀" in line for line in lines)


def test_is_empty_only_when_nothing_at_all():
    assert is_empty(assemble(date(2026, 11, 1), EMPTY_FISH, EMPTY_WATER)) is True
    assert is_empty(assemble(date(2026, 11, 1), EMPTY_FISH, WATER)) is False       # 有水质
    assert is_empty(assemble(date(2026, 11, 1), ONE_MOVE_FISH, EMPTY_WATER)) is False  # 只有一次换池
    alerts_only = copy.deepcopy(EMPTY_WATER)
    alerts_only["alerts"] = copy.deepcopy(WATER["alerts"])
    assert is_empty(assemble(date(2026, 11, 1), EMPTY_FISH, alerts_only)) is False  # 只有预警


def test_month_bounds_december():
    start, end, days = month_bounds(date(2026, 12, 1))
    assert start.isoformat() == "2026-12-01T00:00:00+08:00"
    assert end.isoformat() == "2027-01-01T00:00:00+08:00" and len(days) == 31


def test_score_line_omits_zero_top10_clause():
    fish = copy.deepcopy(FISH)
    fish["scores"]["bands"] = {"TOP10": 0, "TOP25": 3, "TOP50": 5, "REST": 2}
    lines = assemble(date(2026, 11, 1), fish, WATER)["overview"]["lines"]
    assert lines[-1] == "本月 10 条鱼有评分。"
