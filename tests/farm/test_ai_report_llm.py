"""AI 小结和风险提示：程序写句子（条件成立才有），模型只挑选排序，印出的永远是程序原句。"""

import json
import re
from copy import deepcopy
from decimal import Decimal

import pytest

from huahai_iot_farm.ai_report_llm import (
    MAX_ITEMS,
    PROMPT_VERSION,
    build_from_environment,
    conclusions,
    interpret,
    model_input,
    restore_names,
)

DAYS = ["2026-11-22", "2026-11-23", "2026-11-24"]


def pond(key, *, do_min="4.2", below=(), minutes=0, ok=3, judged=3, ph=("7.0", "8.3", 0),
         temp=("19.0", "23.0"), valid=3):
    return {"key": key, "valid_days": valid,
            "do": {"mean": "6.0", "min": do_min, "days_ok": ok, "days_judged": judged,
                   "below3_minutes": minutes, "below3_days": list(below)},
            "temp": {"min": temp[0], "max": temp[1]},
            "ph": {"min": ph[0], "max": ph[1], "days_out": ph[2]}}


def base():
    """三口塘、气象站、预警都齐的快照；名称都是假的。"""
    return {
        "station_name": "某基地",
        "company_name": "某公司",
        "period": {"start": "2026-11-22", "end": "2026-11-24", "data_from": None},
        "units": [{"key": f"u{i}", "alias": f"塘口{c}", "name": f"{c}号测试塘", "completeness": "99.0"}
                  for i, c in zip((1, 2, 3), "ABC", strict=True)],
        "completeness": {"days": DAYS, "overall": "99.0",
                         "rows": [{"key": k, "daily": ["100.0"] * 3, "overall": "99.0"}
                                  for k in ("u1", "u2", "u3", "weather")]},
        "weather": {"days": DAYS, "tmax": ["20.0", "21.0", "22.0"], "tmin": ["10.0", "11.0", "12.0"],
                    "wind_max": ["3.0", "4.0", "5.0"],
                    "rain": [None, {"mm": "2.0", "incomplete": False}, None],
                    "rain_total": "2.0", "rain_days": 1, "temp_mean": "16.0",
                    "tmax_period": {"value": "22.0", "day": "2026-11-24"},
                    "tmin_period": {"value": "10.0", "day": "2026-11-22"},
                    "wind_max_period": {"value": "5.0", "day": "2026-11-24"},
                    "hazards": []},
        "water": {"days": DAYS, "units": [pond("u1"), pond("u2"), pond("u3")]},
        "alerts": {"total": 2, "handled": 2, "items": [{"unit": "A号测试塘"}]},
    }


def by_id(payload):
    return {c["id"]: c for c in conclusions(payload)}


class Fake:
    def __init__(self, out):
        self.out, self.calls, self.users = out, 0, []

    def _chat(self, system_prompt, user):
        self.calls += 1
        self.users.append(user)
        return self.out, {"prompt_tokens": 900, "completion_tokens": 120}


# ---------- 候选句：条件成立才有，数由程序算 ----------


def test_calm_period_gives_neutral_sentences_only():
    got = by_id(base())
    assert set(got) == {"rain_total", "wind_calm", "no_hazard", "air_temp", "do_all_ok", "ph_ok",
                        "water_temp", "completeness_overall", "alerts", "no_risk"}
    assert got["rain_total"]["text"] == "本期降雨 1 天，总雨量 2.0 mm。"
    assert got["wind_calm"]["text"] == "本期瞬时最大风速 5.0 m/s（11-24），低于 6 级风下限 10.8 m/s。"
    assert got["air_temp"]["text"] == "本期气温最高 22.0 ℃（11-24），最低 10.0 ℃（11-22），平均 16.0 ℃。"
    assert got["completeness_overall"]["text"] == "本期整体数据完整率 99.0%，各塘口和气象站整期都不低于 95%。"
    assert got["alerts"]["text"] == "本期预警 2 次，都已处理。"
    assert got["do_all_ok"]["text"].startswith("各塘溶解氧在全部判定日都满足“大于 5 mg/L 满 16 小时”")
    assert got["ph_ok"]["text"] == "各塘 pH 都在淡水 6.5–8.5 范围内，依据 GB 11607-89。"
    assert got["no_risk"]["kind"] == "risk" and "需核查" in got["no_risk"]["text"]
    assert [c["priority"] for c in conclusions(base())] == sorted(c["priority"] for c in conclusions(base()))


def test_do_below_floor_with_numbers_and_boundary():
    p = base()
    p["water"]["units"][1] = pond("u2", do_min="2.6", below=["2026-11-24"], minutes=130, ok=2)
    got = by_id(p)
    assert got["do_below_std:u2"]["text"] == (
        "塘口B溶解氧有 1 天出现低于 3 mg/L 的读数（11-24），最低 2.6 mg/L，累计 2 小时 10 分，"
        "未达到 GB 11607-89“任何时候不得低于 3 mg/L”的要求。")
    assert got["do_below_std_risk:u2"]["kind"] == "risk"
    assert "do_all_ok" not in got and "no_risk" not in got
    # 显示值四舍五入成 3.0（实际略低于 3）：照样报“有低于 3 的读数”，但不写“最低 3.0”
    p["water"]["units"][1] = pond("u2", do_min="3.0", below=["2026-11-24"], minutes=0)
    text = by_id(p)["do_below_std:u2"]["text"]
    assert "最低" not in text and "累计" not in text
    # 正好 3.0、没有低于 3 的读数：不出这句
    p["water"]["units"][1] = pond("u2", do_min="3.0")
    assert not any(k.startswith("do_below_std") for k in by_id(p))


def test_lowest_pond_is_the_true_minimum_among_three():
    p = base()
    for unit, low in zip(p["water"]["units"], ["4.7", "3.4", "4.2"], strict=True):
        unit["do"]["min"] = low
    assert by_id(p)["do_lowest"]["text"] == "各塘溶解氧最低值中，塘口B最低，为 3.4 mg/L。"
    # 数值比字符串大小：10.0 不能当成比 9.5 小
    for unit, low in zip(p["water"]["units"], ["10.0", "9.5", "12.1"], strict=True):
        unit["do"]["min"] = low
    assert "塘口B最低，为 9.5" in by_id(p)["do_lowest"]["text"]
    # 并列最低全部写出
    for unit, low in zip(p["water"]["units"], ["2.6", "2.6", "4.2"], strict=True):
        unit["do"]["min"] = low
    assert by_id(p)["do_lowest"]["text"] == "各塘溶解氧最低值中，塘口A、塘口B并列最低，为 2.6 mg/L。"
    # 各塘一样：不写
    for unit in p["water"]["units"]:
        unit["do"]["min"] = "4.2"
    assert "do_lowest" not in by_id(p)
    # 只有一口塘有溶解氧：不比较
    p["water"]["units"] = [pond("u1")]
    assert "do_lowest" not in by_id(p)


def test_do_days_short_counts():
    p = base()
    p["water"]["units"][2] = pond("u3", ok=24, judged=27)
    got = by_id(p)
    assert got["do_days_short:u3"]["text"] == (
        "塘口C溶解氧在 27 个判定日中有 3 天未"
        "满足“大于 5 mg/L 满 16 小时”。"
    )
    assert "塘口C有 3 天" in got["do_days_short_risk:u3"]["text"]
    assert "do_all_ok" not in got
    p["water"]["units"][2] = pond("u3", ok=27, judged=27)
    assert "do_days_short:u3" not in by_id(p)


def test_ph_out_and_rounded_range_not_contradictory():
    p = base()
    p["water"]["units"][0] = pond("u1", ph=("7.3", "8.6", 1))
    got = by_id(p)
    assert got["ph_out:u1"]["text"] == (
        "塘口A pH 有 1 天超出淡水 6.5–8.5 的范围，本期 pH 7.3–8.6，"
        "依据 GB 11607-89。"
    )
    assert "ph_ok" not in got and "ph_out_risk:u1" in got
    # 显示值 8.5（实测 8.52 四舍五入）：说超出但不写一个看起来在范围内的区间
    p["water"]["units"][0] = pond("u1", ph=("7.3", "8.5", 1))
    assert "本期 pH" not in by_id(p)["ph_out:u1"]["text"]
    p["water"]["units"][0] = pond("u1", ph=("6.5", "8.5", 0))
    assert "ph_out:u1" not in by_id(p) and "ph_ok" in by_id(p)


def test_water_temp_range_spans_ponds():
    p = base()
    ranges = [("19.0", "23.0"), ("18.7", "22.7"), ("19.7", "23.7")]
    for unit, t in zip(p["water"]["units"], ranges, strict=True):
        unit["temp"] = {"min": t[0], "max": t[1]}
    assert by_id(p)["water_temp"]["text"] == "各塘水温 18.7–23.7 ℃。"
    p["water"]["units"][1]["temp"] = None  # 有一口塘没有水温：逐个写出代称，不写“各塘”
    assert by_id(p)["water_temp"]["text"] == "塘口A、塘口C水温 19.0–23.7 ℃。"


def test_heavy_rain_counts_grades_and_boundary():
    p = base()
    w = p["weather"]
    w["rain"] = [{"mm": "31.8", "incomplete": False}, {"mm": "55.0", "incomplete": True},
                 {"mm": "24.9", "incomplete": False}]
    w["rain_total"], w["rain_days"] = "111.7", 3
    w["hazards"] = [{"day": DAYS[0], "label": "大雨"}, {"day": DAYS[1], "label": "暴雨"}]
    got = by_id(p)
    assert got["rain_grade:大雨"]["text"] == (
        "本期日雨量达到大雨等级的有 1 天（11-22，31.8 mm）"
        "，依据 GB/T 28592-2012。"
    )
    assert got["rain_grade:暴雨"]["text"] == (
        "本期日雨量达到暴雨等级的有 1 天（11-23，55.0 mm）"
        "，依据 GB/T 28592-2012。"
    )
    assert "本期有 2 天日雨量达到大雨及以上" in got["rain_heavy_risk"]["text"]
    assert got["rain_total"]["text"] == "本期降雨 3 天，总雨量 111.7 mm。"
    assert "no_hazard" not in got
    # 24.9 mm 是中雨：不算大雨
    w["rain"] = [None, None, {"mm": "24.9", "incomplete": False}]
    w["hazards"] = []
    got = by_id(p)
    assert not any(k.startswith("rain_grade") for k in got) and "rain_heavy_risk" not in got
    # 没有降雨
    w["rain"], w["rain_total"], w["rain_days"] = [None] * 3, "0.0", 0
    got = by_id(p)
    assert got["rain_none"]["text"] == "本期气象站没有记录到降雨。" and "rain_total" not in got


def test_wind_grades_including_above_twelve_and_boundary():
    p = base()
    w = p["weather"]
    w["wind_max"] = ["10.8", "40.1", "36.9"]
    w["wind_max_period"] = {"value": "40.1", "day": DAYS[1]}
    w["hazards"] = [{"day": d, "label": "大风"} for d in DAYS]
    got = by_id(p)
    assert got["wind_grade:6级"]["text"] == (
        "本期日瞬时最大风速参照 6 级的有 1 天（11-22，10.8 m/s）"
        "，依据 GB/T 28591-2012。"
    )
    assert got["wind_grade:12级"]["text"].startswith(
        "本期日瞬时最大风速参照 12 级的有 1 天（"
        "11-24，36.9 m/s）"
    )
    assert got["wind_grade:12级以上"]["text"].startswith(
        "本期日瞬时最大风速参照 12 级以上的有 1 天（"
        "11-23，40.1 m/s）"
    )
    assert "本期有 3 天瞬时最大风速参照 6 级及以上" in got["wind_risk"]["text"]
    assert "wind_calm" not in got
    # 10.7 m/s 不到 6 级
    w["wind_max"], w["hazards"] = ["10.7", "1.0", "2.0"], []
    w["wind_max_period"] = {"value": "10.7", "day": DAYS[0]}
    got = by_id(p)
    assert "wind_risk" not in got and "低于 6 级风下限 10.8 m/s" in got["wind_calm"]["text"]


def test_hot_days_and_boundary():
    p = base()
    p["weather"]["tmax"] = ["35.0", "34.9", "36.2"]
    p["weather"]["hazards"] = [{"day": DAYS[0], "label": "高温日"}, {"day": DAYS[2], "label": "高温日"}]
    got = by_id(p)
    assert got["hot_days"]["text"] == (
        "本期日最高气温达到 35 ℃ 的高温日有 2 天（11-22、11-24）"
        "，依据 QX/T 595-2021。"
    )
    assert "本期有 2 天高温日" in got["hot_risk"]["text"]
    p["weather"]["tmax"], p["weather"]["hazards"] = ["34.9", "30.0", "20.0"], []
    assert "hot_days" not in by_id(p)


def test_completeness_bands():
    p = base()
    p["completeness"]["overall"] = "88.2"
    p["completeness"]["rows"][1]["overall"] = "90.1"
    p["completeness"]["rows"][0]["daily"] = ["100.0", "87.5", "0.0"]
    got = by_id(p)
    assert got["completeness_overall"]["text"] == "本期整体数据完整率 88.2%，低于 95%。"
    assert got["completeness_low:u2"]["text"].startswith("塘口B本期数据完整率 90.1%，低于 95%")
    assert got["completeness_days:u1"]["text"] == (
        "塘口A有 2 天当日数据完整率低于 95%（11-23、11-24），需核查这些日子的设备在线情况。")
    # 正好 95.0 不算低
    p["completeness"]["overall"] = "95.0"
    p["completeness"]["rows"][1]["overall"] = "95.0"
    p["completeness"]["rows"][0]["daily"] = ["95.0", "100.0", "100.0"]
    got = by_id(p)
    assert got["completeness_overall"]["text"].startswith("本期整体数据完整率 95.0%，各塘口")
    assert not any(k.startswith(("completeness_low", "completeness_days")) for k in got)


def test_weather_row_not_mentioned_when_weather_closed():
    p = base()
    p.pop("weather")
    p["completeness"]["rows"][3]["daily"] = ["0.0", "100.0", "100.0"]
    got = by_id(p)
    assert "completeness_days:weather" not in got
    assert got["completeness_overall"]["text"] == "本期整体数据完整率 99.0%，各塘口整期都不低于 95%。"
    assert not any("气象" in c["text"] or "降雨" in c["text"] for c in got.values())


def test_silent_pond_and_missing_water():
    p = base()
    p["water"]["units"][0] = {"key": "u1", "valid_days": 0, "do": None, "temp": None, "ph": None}
    p["completeness"]["rows"][0]["overall"] = None
    got = by_id(p)
    assert got["no_water:u1"]["text"] == "塘口A本期没有合格的水质读数，需核查探头和数据上传情况。"
    assert "整期都不低于" not in got["completeness_overall"]["text"]
    assert got["do_all_ok"]["text"].startswith("塘口B、塘口C溶解氧")  # 不写“各塘”
    p["water"] = None
    assert "no_water_all" in by_id(p)


def test_alerts_counts():
    p = base()
    p["alerts"].update(total=6, handled=4)
    got = by_id(p)
    assert got["alerts"]["text"] == "本期预警 6 次，已处理 4 次，未处理 2 次。"
    assert got["alerts_unhandled"]["text"] == "本期有 2 次预警未处理，需核查处置情况。"
    p["alerts"].update(total=0, handled=0)
    assert by_id(p)["alerts"]["text"] == "本期没有预警。"
    p["alerts"].update(total=1, handled=2)  # 数据自相矛盾：不写
    assert "alerts" not in by_id(p)


def test_late_start():
    p = base()
    p["period"] = {"start": "2026-11-17", "end": "2026-12-16", "data_from": "2026-12-01"}
    assert by_id(p)["late_start"]["text"] == (
        "本期数据自 12 月 1 日起，期初 14 天没有合格读数，"
        "统计不含这些日子。"
    )


def test_closed_categories_give_no_sentences():
    p = base()
    for key in ("weather", "water", "alerts", "completeness"):
        p.pop(key)
    assert conclusions(p) == []
    assert interpret(p, Fake({"summary": [], "risks": []}))["state"] == "REJECTED"


# “数 单位（日期），低于 [名称] 数 单位。”：取“低于”前一个数和这一小句最后一个数
COMPARE = re.compile(
    r"(\d+(?:\.\d+)?) ?(?:%|mg/L|m/s|℃)?(?:（[^）]*）)?，"
    r"低于 [^，。]*?(\d+(?:\.\d+)?) ?(?:%|mg/L|m/s)?[，。]")


def test_every_comparison_in_every_sentence_is_true():
    """随机改数后，句中每个“A 低于 B”“A，低于 B”都按数值成立；风险句都只写可能 / 需核查。"""
    import random

    rng, checked = random.Random(7), 0
    for _ in range(200):
        p = base()
        for unit in p["water"]["units"]:
            low = Decimal(rng.randint(15, 60)) / 10
            unit["do"]["min"] = str(low)
            unit["do"]["below3_days"] = ["2026-11-23"] if low < 3 else []
        p["weather"]["wind_max_period"]["value"] = str(Decimal(rng.randint(10, 150)) / 10)
        p["weather"]["wind_max"] = [None, None, p["weather"]["wind_max_period"]["value"]]
        p["completeness"]["overall"] = str(Decimal(rng.randint(800, 1000)) / 10)
        for c in conclusions(p):
            for a, b in COMPARE.findall(c["text"]):
                checked += 1
                assert Decimal(a) < Decimal(b), c["text"]
            if c["id"] == "do_lowest":
                shown = Decimal(re.search(r"为 ([\d.]+)", c["text"]).group(1))
                assert shown == min(Decimal(u["do"]["min"]) for u in p["water"]["units"])
            if c["kind"] == "risk":
                assert "可能" in c["text"] or "需核查" in c["text"]
            assert not any(w in c["text"] for w in ("用药", "投药", "诊断", "确诊", "一定", "必然"))
    assert checked > 200  # 比较句确实被检查到了


def test_names_never_sent_and_restored_on_code_text():
    p = base()
    p["water"]["units"][1] = pond("u2", do_min="2.6", below=["2026-11-24"], minutes=130)
    sent = json.dumps(model_input(conclusions(p)), ensure_ascii=False)
    for secret in ["测试塘", "某基地", "某公司"]:
        assert secret not in sent
    assert set(model_input(conclusions(p))["candidates"][0]) == {"id", "kind", "text"}
    text = by_id(p)["do_below_std:u2"]["text"]
    assert restore_names(text, p["units"]).startswith("B号测试塘溶解氧有 1 天")
    units = [{"alias": "塘口A", "name": "甲"}, {"alias": "塘口AA", "name": "乙"}]
    assert restore_names("塘口AA、塘口A", units) == "乙、甲"


# ---------- 模型只挑选排序 ----------


def p_low():
    p = base()
    p["water"]["units"][1] = pond("u2", do_min="2.6", below=["2026-11-24"], minutes=130)
    p["alerts"].update(total=3, handled=2)
    return p


def test_model_picks_order_and_text_is_code_text():
    p = p_low()
    fake = Fake({"summary": ["alerts", "do_below_std:u2", "do_lowest"],
                 "risks": ["alerts_unhandled", "do_below_std_risk:u2"]})
    got = interpret(p, fake)
    items = by_id(p)
    assert got["state"] == "READY" and got["prompt_version"] == PROMPT_VERSION == "AI_REPORT_INTERPRETATION_4"
    expected = ("alerts", "do_below_std:u2", "do_lowest"), ("alerts_unhandled", "do_below_std_risk:u2")
    assert [s["text"] for s in got["summary"]] == [items[i]["text"] for i in expected[0]]
    assert [r["text"] for r in got["risks"]] == [items[i]["text"] for i in expected[1]]
    assert got["summary"][1]["evidence_ids"] == items["do_below_std:u2"]["evidence_ids"]
    assert (got["calls"], got["input_tokens"], got["output_tokens"]) == (1, 900, 120)
    assert fake.calls == 1 and fake.users[0] == model_input(conclusions(p))


def test_unknown_duplicate_wrong_kind_and_prose_are_ignored():
    p = p_low()
    out = {"summary": ["nope", "alerts", "alerts", "alerts_unhandled", {"id": "do_lowest"}, 3, None,
                       "塘口B溶解氧最低 1.0 mg/L。", "do_lowest"],
           "risks": ["do_lowest", "alerts_unhandled", "alerts_unhandled"]}
    got = interpret(p, Fake(out))
    items = by_id(p)
    assert [s["text"] for s in got["summary"]] == [items["alerts"]["text"], items["do_lowest"]["text"]]
    assert [r["text"] for r in got["risks"]] == [items["alerts_unhandled"]["text"]]
    assert "1.0" not in json.dumps(got, ensure_ascii=False)


def test_caps_at_max_items():
    p = p_low()
    p["water"]["units"][2] = pond("u3", ok=1, judged=3, ph=("7.0", "8.7", 1))
    p["completeness"]["rows"][0]["overall"] = "90.0"
    summary = [c["id"] for c in conclusions(p) if c["kind"] == "summary"]
    risks = [c["id"] for c in conclusions(p) if c["kind"] == "risk"]
    assert len(summary) > MAX_ITEMS and len(risks) > MAX_ITEMS
    got = interpret(p, Fake({"summary": summary, "risks": risks}))
    assert len(got["summary"]) == MAX_ITEMS == 4 and len(got["risks"]) == MAX_ITEMS


@pytest.mark.parametrize("out, state", [
    ({"summary": [], "risks": []}, "REJECTED"),
    ({}, "REJECTED"),
    ({"summary": ["nope"], "risks": ["alerts"]}, "REJECTED"),
    ({"summary": "本期一切正常。", "risks": []}, "FAILED"),
    (["alerts"], "FAILED"),
    ("本期一切正常", "FAILED"),
])
def test_empty_or_invalid_output_prints_no_ai(out, state):
    got = interpret(p_low(), Fake(out))
    assert got["state"] == state and got["summary"] == [] and got["risks"] == []


def test_off_and_failed():
    assert interpret(base(), None) == {
        "state": "OFF", "summary": [], "risks": [], "prompt_version": PROMPT_VERSION,
        "calls": 0, "input_tokens": 0, "output_tokens": 0,
    }

    class Broken:
        def _chat(self, system_prompt, user):
            raise TimeoutError("network")

    got = interpret(base(), Broken())
    assert got["state"] == "FAILED" and got["calls"] == 1


def test_odd_payload_values_do_not_crash():
    p = deepcopy(base())
    p["water"]["units"][0]["do"] = {"min": True, "below3_days": "x", "days_ok": "3", "days_judged": None}
    p["weather"]["tmax_period"] = {"value": "abc", "day": "bad"}
    p["weather"]["rain"] = ["x", {"mm": None}, 5]
    p["alerts"] = {"total": "6", "handled": 6}
    p["completeness"]["overall"] = "NaN"
    got = by_id(p)
    assert "air_temp" not in got and "alerts" not in got and "completeness_overall" not in got


def test_needs_both_switches(tmp_path):
    env = {
        "HUAI_FARM_AI_REPORT_LLM_ENABLED": "true",
        "HUAI_FARM_REPORT_EXTERNAL_PROCESSING_APPROVED": "false",
        "HUAI_SENSOR_VISION_API": "bailian",
        "HUAI_SENSOR_VISION_ENDPOINT": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        "HUAI_SENSOR_VISION_ALLOWED_ORIGIN": "https://dashscope.aliyuncs.com",
        "HUAI_SENSOR_VISION_MODEL": "qwen3.8-flash",
        "HUAI_SENSOR_VISION_KEY_FILE": str(tmp_path / "missing-key"),
    }
    assert build_from_environment(environ=env) is None
    env["HUAI_FARM_REPORT_EXTERNAL_PROCESSING_APPROVED"] = "true"
    assert build_from_environment(environ=env).model == "qwen3.8-flash"
