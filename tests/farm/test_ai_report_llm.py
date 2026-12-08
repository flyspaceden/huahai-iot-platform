"""AI 小结和风险提示：程序写句子（条件成立才有），模型只挑选排序，印出的永远是程序原句。"""

import json
import random
import re
from copy import deepcopy
from decimal import Decimal

import pytest

from huahai_iot_farm import ai_report_llm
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
BANNED = ("用药", "投药", "诊断", "确诊", "一定", "必然", "判定日", "None", "nan", "inf", "[", "{",
          "公斤/亩", "kg/亩", "斤/亩")


def pond(key, *, do_min="4.2", below=(), minutes=0, ok=3, judged=3, ph=("7.0", "8.3", 0),
         temp=("19.0", "23.0"), valid=3):
    return {"key": key, "valid_days": valid,
            "do": {"mean": "6.0", "min": do_min, "days_ok": ok, "days_judged": judged,
                   "below3_minutes": minutes, "below3_days": list(below)},
            "temp": {"min": temp[0], "max": temp[1]},
            "ph": {"min": ph[0], "max": ph[1], "days_out": ph[2]}}


def rain(*mm):
    return [None if v is None else {"mm": v, "incomplete": False} for v in mm]


def base():
    """三口塘、气象站、预警都齐，三天数据都完整的快照；名称都是假的。"""
    return {
        "station_name": "某基地",
        "company_name": "某公司",
        "period": {"start": "2026-11-22", "end": "2026-11-24", "data_from": None},
        "units": [{"key": f"u{i}", "alias": f"塘口{c}", "name": f"{c}号测试塘", "completeness": "99.0"}
                  for i, c in zip((1, 2, 3), "ABC", strict=True)],
        "completeness": {"days": DAYS, "overall": "99.0",
                         "rows": [{"key": k, "daily": ["100.0"] * 3, "overall": "99.0"}
                                  for k in ("u1", "u2", "u3", "weather")]},
        "weather": {"days": DAYS, "valid_days": 3, "tmax": ["20.0", "21.0", "22.0"],
                    "tmin": ["10.0", "11.0", "12.0"], "wind_max": ["3.0", "4.0", "5.0"],
                    "rain": rain("0.0", "2.0", "0.0"), "rain_total": "2.0", "rain_days": 1,
                    "temp_mean": "16.0",
                    "tmax_period": {"value": "22.0", "day": "2026-11-24"},
                    "tmin_period": {"value": "10.0", "day": "2026-11-22"},
                    "wind_max_period": {"value": "5.0", "day": "2026-11-24"},
                    "hazards": []},
        "water": {"days": DAYS, "units": [pond("u1"), pond("u2"), pond("u3")]},
        "alerts": {"total": 2, "handled": 2, "items": [{"unit": "A号测试塘"}]},
        "missing": [],
    }


def by_id(payload):
    return {c["id"]: c for c in conclusions(payload)}


def texts(payload):
    return [c["text"] for c in conclusions(payload)]


class Fake:
    def __init__(self, out, usage=None):
        self.out, self.calls, self.users = out, 0, []
        self.usage = {"prompt_tokens": 900, "completion_tokens": 120} if usage is None else usage

    def _chat(self, system_prompt, user):
        self.calls += 1
        self.users.append(user)
        return self.out, self.usage


# ---------- 候选句：条件成立才有，数由程序算 ----------


def test_calm_period_gives_neutral_sentences_only():
    got = by_id(base())
    assert set(got) == {"rain_total", "wind_calm", "no_hazard", "air_temp", "do_all_ok", "ph_ok",
                        "water_temp", "completeness_overall", "alerts"}
    assert got["rain_total"]["text"] == "本期降雨 1 天，总雨量 2.0 mm。"
    assert got["wind_calm"]["text"] == "本期瞬时最大风速 5.0 m/s（11-24），低于 6 级风下限 10.8 m/s。"
    assert got["no_hazard"]["text"] == "本期没有达到灾害性天气标准的日子。"
    assert got["air_temp"]["text"] == "本期气温最高 22.0 ℃（11-24），最低 10.0 ℃（11-22），平均 16.0 ℃。"
    assert got["completeness_overall"]["text"] == (
        "本期整体数据完整率 99.0%，各塘口和气象站整期都不低于 95%。")
    assert got["alerts"]["text"] == "本期预警 2 次，都已处理。"
    assert got["do_all_ok"]["text"] == (
        "各塘溶解氧在数据够判定的每一天都满足一天中 16 小时以上大于 5 mg/L 的要求，"
        "且没有低于 3 mg/L 的读数，依据 GB 11607-89。")
    assert got["ph_ok"]["text"] == "各塘 pH 都在淡水 6.5–8.5 范围内，依据 GB 11607-89。"
    # 2026-12-05 用户定：去掉“暂无需核查的风险事项”，风险区为空时由 PDF 如实写一句
    assert not any(c["kind"] == "risk" for c in got.values())
    assert not any(c["severe"] for c in got.values())
    priorities = [c["priority"] for c in conclusions(base())]
    assert priorities == sorted(priorities)


def test_do_below_floor_with_numbers_and_boundary():
    p = base()
    p["water"]["units"][1] = pond("u2", do_min="2.6", below=["2026-11-24"], minutes=130, ok=2)
    got = by_id(p)
    assert got["do_below_std:u2"]["text"] == (
        "塘口B溶解氧有 1 天出现低于 3 mg/L 的读数（11-24），最低 2.6 mg/L，累计 2 小时 10 分，"
        "不符合 GB 11607-89 中“其余任何时候不得低于 3 mg/L”的规定。")
    assert got["do_below_std_risk:u2"]["text"] == (
        "塘口B本期有溶解氧低于 3 mg/L 的时段，可能出现缺氧，需核查增氧设备运行情况。")
    assert "do_all_ok" not in got
    # 正好 3.0、没有低于 3 的读数：不出这句
    p["water"]["units"][1] = pond("u2", do_min="3.0")
    assert not any(k.startswith("do_below_std") for k in by_id(p))


def test_do_below_floor_single_reading_without_duration():
    """审查探针：一条 2.96 落在期末最后一小时 → 最低值显示 3.0、时长 0。"""
    p = base()
    p["water"]["units"][0] = pond("u1", do_min="3.0", below=["2026-11-24"], minutes=0)
    got = by_id(p)
    text = got["do_below_std:u1"]["text"]
    assert text == ("塘口A溶解氧有 1 天出现低于 3 mg/L 的读数（11-24），"
                    "不符合 GB 11607-89 中“其余任何时候不得低于 3 mg/L”的规定。")
    assert "最低" not in text and "累计" not in text
    risk = got["do_below_std_risk:u1"]["text"]
    assert "读数" in risk and "时段" not in risk
    # 最低值 2.6 但时长 0（读数后断数）：写最低值，风险句仍说“读数”
    p["water"]["units"][0] = pond("u1", do_min="2.6", below=["2026-11-24"], minutes=0)
    got = by_id(p)
    assert "最低 2.6 mg/L" in got["do_below_std:u1"]["text"]
    assert "时段" not in got["do_below_std_risk:u1"]["text"]


def test_lowest_pond_is_the_true_minimum_among_three():
    p = base()
    for unit, low in zip(p["water"]["units"], ["4.7", "3.4", "4.2"], strict=True):
        unit["do"]["min"] = low
    assert by_id(p)["do_lowest"]["text"] == "各塘溶解氧最低值中，塘口B最低，为 3.4 mg/L。"
    for unit, low in zip(p["water"]["units"], ["10.0", "9.5", "12.1"], strict=True):
        unit["do"]["min"] = low
    assert "塘口B最低，为 9.5" in by_id(p)["do_lowest"]["text"]  # 按数值比，不按字符串
    for unit, low in zip(p["water"]["units"], ["2.6", "2.60", "4.2"], strict=True):
        unit["do"]["min"] = low
    assert by_id(p)["do_lowest"]["text"] == "各塘溶解氧最低值中，塘口A、塘口B并列最低，为 2.6 mg/L。"
    for unit in p["water"]["units"]:
        unit["do"]["min"] = "4.2"
    assert "do_lowest" not in by_id(p)  # 各塘一样：不写
    p["water"]["units"] = [pond("u1")]
    assert "do_lowest" not in by_id(p)  # 只有一口塘有溶解氧：不比较


def test_do_day_rule_wording_matches_what_is_judged():
    p = base()
    p["water"]["units"][2] = pond("u3", ok=24, judged=27)
    got = by_id(p)
    assert got["do_days_short:u3"]["text"] == (
        "塘口C溶解氧在数据够判定的 27 天中，有 3 天未满足 GB 11607-89 一天中 16 小时以上大于 5 mg/L 的要求。")
    assert got["do_days_short_risk:u3"]["text"] == (
        "塘口C有 3 天未满足 GB 11607-89 的溶解氧日判定，"
        "需核查增氧安排。"
    )
    assert "时长不足" not in got["do_days_short_risk:u3"]["text"] and "do_all_ok" not in got
    p["water"]["units"][2] = pond("u3", ok=27, judged=27)
    assert "do_days_short:u3" not in by_id(p)


def test_quotes_hold_only_standard_text():
    p = base()
    p["water"]["units"][0] = pond("u1", do_min="2.0", below=["2026-11-23"], minutes=30, ok=1)
    for text in texts(p):
        for quoted in re.findall("“([^”]*)”", text):
            assert quoted == "其余任何时候不得低于 3 mg/L", text
        assert "判定日" not in text


def test_ph_out_and_rounded_range_not_contradictory():
    p = base()
    p["water"]["units"][0] = pond("u1", ph=("7.3", "8.6", 1))
    got = by_id(p)
    assert got["ph_out:u1"]["text"] == (
        "塘口A pH 有 1 天超出淡水 6.5–8.5 的范围，本期 pH 7.3–8.6，"
        "依据 GB 11607-89。"
    )
    assert "ph_ok" not in got and "ph_out_risk:u1" in got
    p["water"]["units"][0] = pond("u1", ph=("6.5", "8.5", 2))  # 显示值在范围内（实测 8.52）
    assert "本期 pH" not in by_id(p)["ph_out:u1"]["text"]
    p["water"]["units"][0] = pond("u1", ph=("6.5", "8.5", 0))
    assert "ph_out:u1" not in by_id(p) and "ph_ok" in by_id(p)


def test_water_temp_range_and_pond_basis():
    p = base()
    ranges = [("19.0", "23.0"), ("18.7", "22.7"), ("19.7", "23.7")]
    for unit, t in zip(p["water"]["units"], ranges, strict=True):
        unit["temp"] = {"min": t[0], "max": t[1]}
    assert by_id(p)["water_temp"]["text"] == "各塘水温 18.7–23.7 ℃。"
    p["water"]["units"][1]["temp"] = None  # 有一口塘没有水温：逐个写出代称，不写“各塘”
    assert by_id(p)["water_temp"]["text"] == "塘口A、塘口C水温 19.0–23.7 ℃。"
    p["water"]["units"][0]["valid_days"] = 2  # 有效天数不足本期：带说明
    assert by_id(p)["water_temp"]["text"].endswith("，各塘按各自有效天数统计（见水质表）。")
    # “按有效天数”的说明放在“依据”前面
    assert by_id(p)["ph_ok"]["text"].endswith("，各塘按各自有效天数统计（见水质表），依据 GB 11607-89。")
    p["water"]["units"] = [pond(k, valid=2 if k == "u1" else 3) for k in ("u1", "u2", "u3")]
    p["water"]["units"][0]["do"].update(days_ok=2, days_judged=2)
    assert by_id(p)["do_all_ok"]["text"].endswith(
        "，各塘按各自有效天数统计（见水质表），依据 GB 11607-89。"
    )
    p["units"] = p["units"][:1]
    p["water"]["units"] = [pond("u1", valid=2)]
    assert by_id(p)["ph_ok"]["text"].endswith("，按 2 天有效数据，依据 GB 11607-89。")


def test_single_pond_never_says_each_pond():
    p = base()
    p["units"] = p["units"][:1]
    p["water"]["units"] = [pond("u1")]
    p["completeness"]["rows"] = [p["completeness"]["rows"][0], p["completeness"]["rows"][3]]
    for text in texts(p):
        assert "各塘" not in text, text
    assert by_id(p)["completeness_overall"]["text"] == (
        "本期整体数据完整率 99.0%，塘"
        "口A和气象站整期都不低于 95%。"
    )
    # 只有一口塘：“都”不出现
    assert by_id(p)["ph_ok"]["text"] == "塘口A pH 在淡水 6.5–8.5 范围内，依据 GB 11607-89。"
    p["completeness"]["rows"] = p["completeness"]["rows"][:1]
    p.pop("weather")
    assert by_id(p)["completeness_overall"]["text"] == "本期整体数据完整率 99.0%，塘口A整期不低于 95%。"
    p["alerts"] = {"total": 1, "handled": 1}
    assert by_id(p)["alerts"]["text"] == "本期预警 1 次，已处理。"
    p["water"] = None
    assert by_id(p)["no_water_all"]["text"] == "塘口A本期没有合格的水质读数，需核查探头和数据上传情况。"
    for text in texts(p):
        assert "都" not in text, text


def test_heavy_rain_grades_counted_exactly_and_ordered():
    p = base()
    w = p["weather"]
    w["rain"] = rain("31.8", "55.0", "24.9")
    w["rain_total"], w["rain_days"] = "111.7", 3
    got = by_id(p)
    assert got["rain_grade:大雨"]["text"] == (
        "本期日雨量为大雨的有 1 天（11-22，31.8 mm）"
        "，依据 GB/T 28592-2012。"
    )
    assert got["rain_grade:暴雨"]["text"] == (
        "本期日雨量为暴雨的有 1 天（11-23，55.0 mm）"
        "，依据 GB/T 28592-2012。"
    )
    order = [c["id"] for c in conclusions(p) if c["id"].startswith("rain_grade")]
    assert order == ["rain_grade:暴雨", "rain_grade:大雨"]  # 重的在前
    assert "本期有 2 天日雨量达到大雨及以上" in got["rain_heavy_risk"]["text"]
    assert got["rain_total"]["text"] == "本期降雨 3 天，总雨量 111.7 mm。"
    assert "no_hazard" not in got
    w["rain"] = rain("0.0", "0.0", "24.9")  # 24.9 mm 是中雨
    got = by_id(p)
    assert not any(k.startswith("rain_grade") for k in got) and "rain_heavy_risk" not in got
    w["rain"], w["rain_total"], w["rain_days"] = rain("0.0", "0.0", "0.0"), "0.0", 0
    got = by_id(p)
    assert got["rain_none"]["text"] == "本期气象站没有记录到降雨。" and "rain_total" not in got


def test_extreme_rain_values_do_not_crash():
    p = base()
    p["weather"]["rain"] = rain("1e400", "10000000000000000000", "-5")
    conclusions(p)


def test_wind_grades_including_above_twelve_and_boundary():
    p = base()
    w = p["weather"]
    w["wind_max"] = ["10.8", "40.1", "36.9"]
    got = by_id(p)
    assert got["wind_grade:6级"]["text"] == (
        "本期日瞬时最大风速参照 6 级的有 1 天（11-22，10.8 m/s），依据 GB/T 28591-2012。")
    assert got["wind_grade:12级"]["text"].startswith(
        "本期日瞬时最大风速参照 12 级的有 1 天（"
        "11-24，36.9 m/s）"
    )
    assert got["wind_grade:12级以上"]["text"].startswith(
        "本期日瞬时最大风速参照 12 级以上的有 1 天（11-23，40.1 m/s）")
    order = [c["id"] for c in conclusions(p) if c["id"].startswith("wind_grade")]
    assert order == ["wind_grade:12级以上", "wind_grade:12级", "wind_grade:6级"]
    assert "本期有 3 天瞬时最大风速参照 6 级及以上" in got["wind_risk"]["text"]
    assert "wind_calm" not in got
    w["wind_max"] = ["10.7", "1.0", "2.0"]
    got = by_id(p)
    assert "wind_risk" not in got
    assert "10.7 m/s（11-22），低于 6 级风下限 10.8 m/s" in got["wind_calm"]["text"]


def test_hot_days_and_boundary():
    p = base()
    p["weather"]["tmax"] = ["35.0", "34.9", "36.2"]
    got = by_id(p)
    assert got["hot_days"]["text"] == (
        "本期日最高气温达到 35 ℃ 的高温日有 2 天（11-22、11-24），依据 QX/T 595-2021。")
    assert "本期有 2 天高温日" in got["hot_risk"]["text"]
    p["weather"]["tmax"] = ["34.9", "30.0", "20.0"]
    assert "hot_days" not in by_id(p)


def test_ties_say_first_day_and_count():
    p = base()
    p["weather"]["tmax"] = ["22.0", "21.0", "22.0"]
    p["weather"]["wind_max"] = ["5.0", "5.0", "5.0"]
    got = by_id(p)
    assert "最高 22.0 ℃（11-22 等 2 天）" in got["air_temp"]["text"]
    assert "5.0 m/s（11-22 等 3 天）" in got["wind_calm"]["text"]


def test_partial_weather_series_carry_basis_or_vanish():
    """§6.6：有效天数不足 → 句末带“，按 N 天有效数据”；序列整期没有 → 相关句子不生成。"""
    p = base()
    w = p["weather"]
    w["tmax"], w["tmin"] = ["20.0", None, None], ["10.0", None, None]
    w["wind_max"] = ["3.0", "4.0", None]
    got = by_id(p)
    assert got["air_temp"]["text"].endswith("，按 1 天有效数据。")
    assert got["wind_calm"]["text"].endswith("，按 2 天有效数据。")
    assert got["no_hazard"]["text"] == "本期没有达到灾害性天气标准的日子，按 1 天有效数据。"
    assert got["rain_total"]["text"] == "本期降雨 1 天，总雨量 2.0 mm。"
    # 风、气温整期没有：不写“无灾害”“风小”“气温”
    w["tmax"], w["tmin"], w["wind_max"] = [None] * 3, [None] * 3, [None] * 3
    got = by_id(p)
    assert not {"no_hazard", "wind_calm", "air_temp", "hot_days"} & set(got)
    assert "rain_total" in got
    # 汇总说没雨、逐日却有雨（数据自相矛盾）：不写“没有记录到降雨”
    w["rain"], w["rain_total"], w["rain_days"] = rain("0.0", "60.0", "0.0"), "0.0", 0
    assert "rain_none" not in by_id(p)
    # 雨整期没有：不写降雨句
    w["rain"] = [None] * 3
    assert not {"rain_total", "rain_none"} & set(by_id(p))
    # 雨只有 2 天：没雨也要带天数
    w["rain"], w["rain_total"], w["rain_days"] = rain("0.0", "0.0", None), "0.0", 0
    assert by_id(p)["rain_none"]["text"] == "本期气象站没有记录到降雨，按 2 天有效数据。"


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
    p["completeness"]["overall"] = "95.0"  # 正好 95.0 不算低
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


def test_silent_station_says_so():
    """审查探针：气象站整期无数据时不能说“暂无需核查”。"""
    p = base()
    p["weather"] = None
    p["completeness"]["rows"][3] = {"key": "weather", "daily": [None] * 3, "overall": None}
    p["missing"] = ["气象站 本期无数据"]
    got = by_id(p)
    assert got["no_weather"]["text"] == "气象站本期无数据，需核查设备在线情况。"
    assert "no_risk" not in got
    # 基地没有气象站：不提气象站，但同样不说“暂无需核查”
    p["missing"] = ["本基地无气象站"]
    p["completeness"]["rows"] = p["completeness"]["rows"][:3]
    got = by_id(p)
    assert "no_weather" not in got and "no_risk" not in got


def test_silent_pond_and_missing_water():
    p = base()
    p["water"]["units"][0] = {"key": "u1", "valid_days": 0, "do": None, "temp": None, "ph": None}
    p["completeness"]["rows"][0]["overall"] = None
    got = by_id(p)
    assert got["no_water:u1"]["text"] == "塘口A本期没有合格的水质读数，需核查探头和数据上传情况。"
    assert "整期都不低于" not in got["completeness_overall"]["text"]
    assert got["do_all_ok"]["text"].startswith("塘口B、塘口C溶解氧")
    p["water"] = None
    assert "no_water_all" in by_id(p) and "no_risk" not in by_id(p)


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


def test_soil_and_weather_alert_sentences():
    """四期：地块土壤预警按地块各一句、基地天气预警按灾害各一句；数由程序按快照条目数出，不进严重项。"""
    p = base()
    p["units"].append({"key": "f1", "alias": "地块A", "name": "荔枝测试区", "type": "FIELD"})
    item = {"unit": "荔枝测试区", "key": "f1", "type": "土壤预警", "handled_at": "2026-11-23 08:00"}
    rain_ = {"unit": "全基地", "key": None, "type": "暴雨预警", "handled_at": None}
    p["alerts"] = {"total": 4, "handled": 2, "items": [
        item, dict(item), rain_, {"unit": "A号测试塘", "key": "u1", "type": "水质预警", "handled_at": None}]}
    got = by_id(p)
    assert got["soil_alerts:f1"]["text"] == "本期地块A出现土壤预警 2 次，均已处理。"
    assert got["weather_alerts:RAIN"]["text"] == "本期基地出现暴雨预警 1 次，未处理。"
    assert not got["soil_alerts:f1"]["severe"] and got["weather_alerts:RAIN"]["severe"]
    # 有天气预警时不写“本期没有达到灾害性天气标准的日子”（base 的实测本来会写这句）
    assert "no_hazard" in by_id(base()) and "no_hazard" not in got
    assert "荔枝测试区" not in json.dumps(model_input(conclusions(p)), ensure_ascii=False)
    restored = restore_names(got["soil_alerts:f1"]["text"], p["units"])
    assert restored == "本期荔枝测试区出现土壤预警 2 次，均已处理。"
    p["alerts"]["items"][1]["handled_at"] = None
    assert by_id(p)["soil_alerts:f1"]["text"] == "本期地块A出现土壤预警 2 次，已处理 1 次，未处理 1 次。"
    # 条目指向不认识的地块、或不是这几种标题：不写
    p["alerts"]["items"] = [dict(item, key="f9"), dict(rain_, type="设备离线")]
    assert not any(i.startswith(("soil_alerts", "weather_alerts")) for i in by_id(p))


def test_late_start_matches_pdf_wording():
    p = base()
    p["period"] = {"start": "2026-11-17", "end": "2026-12-16", "data_from": "2026-12-01"}
    assert by_id(p)["late_start"]["text"] == "本期数据自 12 月 1 日起。"


def test_closed_categories_give_no_sentences():
    p = base()
    for key in ("weather", "water", "alerts", "completeness"):
        p.pop(key)
    assert conclusions(p) == []
    assert interpret(p, Fake({"summary": [], "risks": []}))["state"] == "REJECTED"


# “数 单位（日期），低于 [名称] 数 单位”：取“低于”前一个数和这一小句最后一个数
COMPARE = re.compile(
    r"(\d+(?:\.\d+)?) ?(?:%|mg/L|m/s|℃)?(?:（[^）]*）)?，"
    r"低于 [^，。（]*?(\d+(?:\.\d+)?) ?(?:%|mg/L|m/s)?[，。（]")
ASK = re.compile("可能|(?<!无)需核查")


def test_every_comparison_in_every_sentence_is_true():
    """随机改数后，句中每个“A，低于 B”都按数值成立；风险句都写“可能”或“需核查”（“无需核查”不算）。"""
    rng, checked = random.Random(7), 0
    for _ in range(200):
        p = base()
        for unit in p["water"]["units"]:
            low = Decimal(rng.randint(15, 60)) / 10
            unit["do"]["min"] = str(low)
            unit["do"]["below3_days"] = ["2026-11-23"] if low < 3 else []
        p["weather"]["wind_max"] = [str(Decimal(rng.randint(10, 150)) / 10) for _ in DAYS]
        p["completeness"]["overall"] = str(Decimal(rng.randint(800, 1000)) / 10)
        for c in conclusions(p):
            for a, b in COMPARE.findall(c["text"]):
                checked += 1
                assert Decimal(a) < Decimal(b), c["text"]
            if c["id"] == "do_lowest":
                shown = Decimal(re.search(r"为 ([\d.]+)", c["text"]).group(1))
                assert shown == min(Decimal(u["do"]["min"]) for u in p["water"]["units"])
            if c["kind"] == "risk":
                assert ASK.search(c["text"]), c["text"]
            assert not any(w in c["text"] for w in BANNED), c["text"]
    assert checked > 150  # 比较句确实被检查到了
    assert not ASK.search("暂无需核查的风险事项。")


JUNK = [None, True, 0, -1, 1.5, float("nan"), float("inf"), "", "abc", "NaN", "Infinity", "1e400", [], {},
        [1], {"a": 1}, ["x"], "2026-13-40", 10**30]


def _paths(value, prefix=()):
    if isinstance(value, dict):
        for key, item in value.items():
            yield prefix + (key,)
            yield from _paths(item, prefix + (key,))
    elif isinstance(value, list):
        for index, item in enumerate(value[:3]):
            yield prefix + (index,)
            yield from _paths(item, prefix + (index,))


def test_junk_anywhere_never_crashes_or_prints_junk():
    """审查探针 probe5：快照任一位置换成坏值都不崩，句子里不出现 None/nan/括号等。"""
    import pathlib

    fixture = pathlib.Path(__file__).parent / "fixtures" / "ai_report_payload.json"
    full = json.loads(fixture.read_text(encoding="utf-8"))
    sample = {k: full[k] for k in ("period", "units", "completeness", "weather", "water", "alerts")}
    for path in _paths(sample):
        for junk in JUNK:
            p = deepcopy(sample)
            target = p
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = junk
            out = conclusions(p)
            ids = [c["id"] for c in out]
            assert len(set(ids)) == len(ids)
            for c in out:
                assert not any(w in c["text"].lower() for w in ("none", "nan", "inf", "[", "{")), (path, c)


# ---------- 模型只挑选排序；严重项必列；不用模型时兜底 ----------


def p_low():
    """塘口B低于 3（严重项：小结、风险各一条）+ 2 次预警未处理。"""
    p = base()
    p["water"]["units"][1] = pond("u2", do_min="2.6", below=["2026-11-24"], minutes=130)
    p["alerts"].update(total=3, handled=2)
    return p


def ids_of(result, name):
    texts = {c["text"]: c["id"] for c in conclusions(p_low())}
    return [(texts.get(item["text"]), item["source"]) for item in result[name]]


def test_severe_list_matches_spec():
    spec = {
        "do_below_std", "do_below_std_risk", "rain_grade", "rain_heavy_risk", "wind_grade", "wind_risk",
        "hot_days", "hot_risk", "no_water", "no_water_all", "no_weather",
        # 二期：作物低温（灾害性天气）、地块整期无数据（同塘口）
        "crop_cold", "crop_cold_risk", "crop_frost", "crop_frost_risk", "no_soil", "no_soil_all",
        # 四期：基地天气预警（灾害性天气必列）
        "weather_alerts"}
    assert spec == ai_report_llm.SEVERE
    p = base()
    p["water"]["units"][0] = pond("u1", do_min="2.0", below=["2026-11-23"], minutes=20, ok=1)
    p["water"]["units"][1] = {"key": "u2", "valid_days": 0, "do": None, "temp": None, "ph": None}
    p["weather"].update(rain=rain("30.0", "0.0", "0.0"), rain_total="30.0", wind_max=["11.0", "1.0", "1.0"],
                        tmax=["36.0", "20.0", "20.0"])
    severe = {c["id"] for c in conclusions(p) if c["severe"]}
    assert severe == {"do_below_std:u1", "do_below_std_risk:u1", "rain_grade:大雨", "rain_heavy_risk",
                      "wind_grade:6级", "wind_risk", "hot_days", "hot_risk", "no_water:u2"}
    p["weather"] = None
    assert by_id(p)["no_weather"]["severe"] and not by_id(p)["do_days_short:u1"]["severe"]


def test_model_picks_follow_severe_and_keep_model_order():
    p = p_low()
    fake = Fake({"summary": ["alerts", "do_lowest"], "risks": ["alerts_unhandled"]})
    got = interpret(p, fake)
    assert got["state"] == "READY" and got["prompt_version"] == PROMPT_VERSION == "AI_REPORT_INTERPRETATION_7"
    assert ids_of(got, "summary") == [("do_below_std:u2", "SYSTEM"), ("alerts", "AI"), ("do_lowest", "AI")]
    assert ids_of(got, "risks") == [("do_below_std_risk:u2", "SYSTEM"), ("alerts_unhandled", "AI")]
    items = by_id(p)
    alerts = items["alerts"]
    assert got["summary"][1] == {"text": alerts["text"], "evidence_ids": alerts["evidence_ids"],
                                 "source": "AI", "severe": False}
    assert (got["calls"], got["input_tokens"], got["output_tokens"]) == (1, 900, 120)
    assert fake.calls == 1 and fake.users[0] == model_input(conclusions(p))
    assert any(c["severe"] for c in fake.users[0]["candidates"])


def test_model_picking_a_severe_item_is_not_duplicated():
    got = interpret(p_low(), Fake({"summary": ["do_below_std:u2", "alerts", "do_below_std:u2"],
                                   "risks": ["do_below_std_risk:u2"]}))
    assert ids_of(got, "summary") == [("do_below_std:u2", "SYSTEM"), ("alerts", "AI")]
    # 风险区模型只挑了严重项：去掉严重项后没有可用的挑选，空出的名额按 priority 补（系统生成）
    assert ids_of(got, "risks") == [("do_below_std_risk:u2", "SYSTEM"), ("alerts_unhandled", "SYSTEM")]


def test_model_picking_only_severe_items_falls_back_to_priority():
    """模型两类都只挑了严重项：状态仍是 READY，名额按 priority 补满，全部系统生成。"""
    p = p_low()
    got = interpret(p, Fake({"summary": ["do_below_std:u2"], "risks": ["do_below_std_risk:u2"]}))
    fallback = ai_report_llm.without_model(p, "OFF")
    assert got["state"] == "READY" and got["calls"] == 1
    for name in ("summary", "risks"):
        assert got[name] == fallback[name]
        assert {i["source"] for i in got[name]} == {"SYSTEM"}
    assert len(got["summary"]) == ai_report_llm.MAX_ITEMS


def test_unknown_duplicate_wrong_kind_and_prose_are_ignored():
    out = {"summary": ["nope", "alerts", "alerts", "alerts_unhandled", {"id": "do_lowest"}, 3, None,
                       "塘口B溶解氧最低 1.0 mg/L。", "ALERTS", "alerts ", "do_lowest"],
           "risks": ["do_lowest", "alerts_unhandled", "alerts_unhandled"]}
    got = interpret(p_low(), Fake(out))
    assert ids_of(got, "summary") == [("do_below_std:u2", "SYSTEM"), ("alerts", "AI"), ("do_lowest", "AI")]
    assert ids_of(got, "risks") == [("do_below_std_risk:u2", "SYSTEM"), ("alerts_unhandled", "AI")]
    assert "1.0 mg/L" not in json.dumps(got, ensure_ascii=False)


def test_model_picks_fill_only_remaining_room():
    p = p_low()
    p["water"]["units"][2] = pond("u3", ok=1, judged=3, ph=("7.0", "8.7", 1))
    p["completeness"]["rows"][0]["overall"] = "90.0"
    summary = [c["id"] for c in conclusions(p) if c["kind"] == "summary" and not c["severe"]]
    risks = [c["id"] for c in conclusions(p) if c["kind"] == "risk" and not c["severe"]]
    got = interpret(p, Fake({"summary": summary, "risks": risks}))
    assert len(got["summary"]) == MAX_ITEMS == 4 and len(got["risks"]) == MAX_ITEMS
    assert [i["source"] for i in got["summary"]] == ["SYSTEM", "AI", "AI", "AI"]


def everything_severe():
    """三口塘都低于 3 + 大雨 + 6 级风 + 高温：小结严重项 6 条，超出上限 4。"""
    p = base()
    p["water"]["units"] = [
        pond(k, do_min="2.0", below=["2026-11-23"], minutes=20) for k in ("u1", "u2", "u3")
    ]
    p["weather"].update(rain=rain("30.0", "0.0", "0.0"), rain_total="30.0", wind_max=["11.0", "1.0", "1.0"],
                        tmax=["36.0", "20.0", "20.0"])
    return p


def test_severe_items_all_listed_even_past_the_cap():
    p = everything_severe()
    severe = [c["id"] for c in conclusions(p) if c["kind"] == "summary" and c["severe"]]
    assert len(severe) == 6
    got = interpret(p, Fake({"summary": ["alerts", "water_temp"], "risks": []}))
    assert got["state"] == "READY" and len(got["summary"]) == 6
    assert all(i["source"] == "SYSTEM" and i["severe"] for i in got["summary"])
    texts = {c["text"]: c["id"] for c in conclusions(p)}
    assert [texts[i["text"]] for i in got["summary"]] == severe  # 按 priority
    assert len(got["risks"]) == 6  # 3 口塘 + 雨 + 风 + 高温


@pytest.mark.parametrize("out, state", [
    ({"summary": [], "risks": []}, "REJECTED"),
    ({}, "REJECTED"),
    ({"summary": ["nope"], "risks": ["alerts"]}, "REJECTED"),
    ({"summary": "alerts", "risks": []}, "REJECTED"),
    (["alerts"], "FAILED"),
    ("本期一切正常", "FAILED"),
    (None, "FAILED"),
])
def test_rejected_or_failed_output_falls_back_to_priority(out, state):
    got = interpret(p_low(), Fake(out))
    assert got["state"] == state
    assert (got["calls"], got["input_tokens"], got["output_tokens"]) == (1, 900, 120)  # 用量照记
    expected = [c for c in conclusions(p_low()) if c["kind"] == "summary"][:MAX_ITEMS]
    assert [i["text"] for i in got["summary"]] == [c["text"] for c in expected]
    assert all(i["source"] == "SYSTEM" for i in got["summary"] + got["risks"])
    assert ids_of(got, "risks")[0] == ("do_below_std_risk:u2", "SYSTEM")


def test_off_falls_back_without_calling():
    got = interpret(p_low(), None)
    assert got["state"] == "OFF" and (got["calls"], got["input_tokens"]) == (0, 0)
    assert ids_of(got, "summary")[0] == ("do_below_std:u2", "SYSTEM") and len(got["summary"]) == MAX_ITEMS
    assert all(i["source"] == "SYSTEM" for i in got["summary"] + got["risks"])
    assert got == ai_report_llm.without_model(p_low(), "OFF")
    # 风险候选一条都没有：风险区为空（PDF 如实写一句），不出“暂无需核查”
    assert interpret(base(), None)["risks"] == []


def test_call_failure_falls_back():
    class Broken:
        def _chat(self, system_prompt, user):
            raise TimeoutError("network")

    got = interpret(p_low(), Broken())
    assert got["state"] == "FAILED" and got["calls"] == 1
    assert ids_of(got, "summary")[0] == ("do_below_std:u2", "SYSTEM") and got["summary"]


@pytest.mark.parametrize("risks", [None, "alerts_unhandled", {"id": "x"}, 3])
def test_one_bad_list_falls_back_only_itself(risks):
    got = interpret(p_low(), Fake({"summary": ["alerts"], "risks": risks}))
    assert got["state"] == "READY"
    assert ids_of(got, "summary") == [("do_below_std:u2", "SYSTEM"), ("alerts", "AI")]
    assert ids_of(got, "risks") == [("do_below_std_risk:u2", "SYSTEM"), ("alerts_unhandled", "SYSTEM")]


def test_conclusion_error_gives_failed_with_nothing_listed(monkeypatch):
    def boom(payload):
        raise ZeroDivisionError

    monkeypatch.setattr(ai_report_llm, "conclusions", boom)
    fake = Fake({"summary": ["alerts"]})
    for got in (interpret(base(), fake), interpret(base(), None), ai_report_llm.without_model(base(), "OFF")):
        assert got["state"] == "FAILED" and got["summary"] == [] and got["risks"] == [] and got["calls"] == 0
        assert got["conclusions_error"] is True  # PDF 据此写“未能生成”，与“一条候选都没有”区分
    assert fake.calls == 0


def test_no_candidates_no_call():
    p = base()
    for key in ("weather", "water", "alerts", "completeness"):
        p.pop(key)
    fake = Fake({"summary": []})
    got = interpret(p, fake)
    assert got["state"] == "REJECTED" and got["summary"] == got["risks"] == [] and fake.calls == 0
    assert "conclusions_error" not in got


def test_bad_usage_is_ignored():
    usage = {"prompt_tokens": -1, "completion_tokens": True}
    got = interpret(p_low(), Fake({"summary": ["alerts"]}, usage=usage))
    assert (got["input_tokens"], got["output_tokens"]) == (0, 0)


def test_names_never_sent_and_restored_on_code_text():
    p = p_low()
    sent = json.dumps(model_input(conclusions(p)), ensure_ascii=False)
    for secret in ["测试塘", "某基地", "某公司"]:
        assert secret not in sent
    assert set(model_input(conclusions(p))["candidates"][0]) == {"id", "kind", "severe", "text"}
    text = by_id(p)["do_below_std:u2"]["text"]
    assert restore_names(text, p["units"]).startswith("B号测试塘溶解氧有 1 天")
    units = [{"alias": "塘口A", "name": "甲"}, {"alias": "塘口AA", "name": "乙"}]
    assert restore_names("塘口AA、塘口A", units) == "乙、甲"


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


# ---------- 地块（二期 Task 10） ----------


def test_field_candidates_use_field_aliases_and_crop_cold_is_severe():
    """地块候选句：干旱按档天数、pH 档位、四项范围、作物低温（严重）、整期无数据（严重）；
    送给模型的只有代称“地块A…”，不出现地块名和作物以外的名称；坏值不崩。"""
    import pathlib

    fixture = pathlib.Path(__file__).parent / "fixtures" / "ai_report_payload.json"
    p = json.loads(fixture.read_text(encoding="utf-8"))
    p.pop("ai")
    p["weather"]["tmin"][25] = "4.6"
    p["weather"]["hazards"].append({"day": "2026-12-12", "label": "达到荔枝寒害临界温度",
                                    "text": "日最低气温 4.6 ℃", "standard": "QX/T 258-2015"})
    # 4.6 ℃ 不是霜冻：与日最低气温对不上，不写
    p["weather"]["hazards"].append({"day": "2026-12-12", "label": "圣女果轻霜冻",
                                    "text": "日最低气温 4.6 ℃", "standard": "QX/T 88-2008"})
    got = {c["id"]: c for c in conclusions(p)}
    assert got["drought:f1"]["text"] == "地块A按土壤相对湿度逐日判定，本期有轻旱 3 天，参照 GB/T 32136-2015。"
    assert got["drought:f1"]["severe"] is False and "drought:f2" not in got  # 地块B 没填质地：不判
    assert got["soil_ph:f2"]["text"] == "地块B土壤 pH 本期平均 5.2，参照 HJ 964-2018 属于“轻度酸化”。"
    assert "soil_ph_risk:f2" in got and "soil_ph_risk:f1" not in got
    assert got["soil_range:f1"]["text"] == (
        "地块A本期土壤温度平均 21.4 ℃、范围 16.9–25.6 ℃，土壤湿度（体积含水率）平均 24.2%、范围 17.6–31.4%，"
        "电导率平均 0.42 mS/cm、范围 0.33–0.58 mS/cm，土壤 pH 平均 5.8、范围 5.5–6.1。")
    assert got["completeness_overall"]["text"] == (
        "本期整体数据完整率 99.1%，各塘口、各地块和气象站整期都不低于 95%。")
    cold = got["crop_cold:lychee"]
    assert cold["severe"] and cold["text"] == (
        "本期日最低气温达到荔枝寒害临界温度（5.0 ℃）的有 1 天（12-12），"
        "按 29 天有效数据，依据 QX/T 258-2015。")
    assert got["crop_cold_risk:lychee"]["severe"] and "crop_frost" not in got and "no_hazard" not in got
    sent = json.dumps(model_input(conclusions(p)), ensure_ascii=False)
    assert "地块A" in sent and "荔枝一区" not in sent and "圣女果二区" not in sent and "超标" not in sent
    assert restore_names(got["drought:f1"]["text"], p["units"]).startswith("荔枝一区按土壤相对湿度")
    p["soil"]["units"][1] = {"key": "f2", "valid_days": 0, "temp": None, "humidity": None, "ec": None,
                             "ph": None, "drought": None}
    assert {c["id"] for c in conclusions(p) if c["severe"]} >= {"no_soil:f2", "crop_cold:lychee"}
    p["soil"] = None
    assert "no_soil_all" in {c["id"] for c in conclusions(p)}
    sample = {k: json.loads(fixture.read_text(encoding="utf-8"))[k] for k in ("units", "soil")}
    for path in _paths(sample):
        for junk in JUNK:
            q = deepcopy(sample)
            target = q
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = junk
            for c in conclusions(q):
                assert not any(w in c["text"].lower() for w in ("none", "nan", "inf", "[", "{")), (path, c)


def test_field_lab_values_give_ordinary_candidates_with_grades_only():
    """氮磷钾化验值（三期 Task 8）：数值和分级、四级及以下的风险提示；不是严重项，不写用量、不写“国家标准”；
    快照里的级别和数值对不上的不写。"""
    import pathlib

    fixture = pathlib.Path(__file__).parent / "fixtures" / "ai_report_payload.json"
    p = json.loads(fixture.read_text(encoding="utf-8"))
    got = {c["id"]: c for c in conclusions(p)}
    assert got["npk:f1"]["text"] == (
        "地块A土壤化验（2026-11-20 采样）：碱解氮 85 mg/kg，四级偏低；有效磷 22.5 mg/kg，二级较丰富，"
        "分级依据全国第二次土壤普查养分分级。")
    assert got["npk_low_risk:f1"]["text"] == "地块A碱解氮四级偏低，可能影响作物长势，需核查地块养分管理情况。"
    assert not got["npk:f1"]["severe"] and not got["npk_low_risk:f1"]["severe"]
    assert "npk:f2" not in got
    for c in got.values():
        assert "国家标准" not in c["text"] and not any(w in c["text"] for w in BANNED), c["text"]
    p["soil"]["units"][0]["nutrients"]["stale"] = True
    p["soil"]["units"][0]["nutrients"]["items"][0]["grade"] = 3  # 85 不是三级：这一项不写
    got = {c["id"]: c for c in conclusions(p)}
    assert "采样已超过一年" in got["npk:f1"]["text"] and "碱解氮" not in got["npk:f1"]["text"]
    assert "npk_low_risk:f1" not in got


def test_severe_rain_alert_is_listed_even_without_weather_category():
    """只开“预警”、没开“天气”：一条严重暴雨预警进必列项（系统生成、排最前），也没有 no_hazard。"""
    p = base()
    p.pop("weather")
    p["categories"] = ["PROFILE", "READINGS", "ALERTS"]
    p["alerts"] = {"total": 1, "handled": 0, "items": [
        {"unit": "全基地", "key": None, "type": "暴雨预警", "severity": "严重", "handled_at": None,
         "text": "暴雨：近 24 小时雨量 ≥ 100 mm（大暴雨）"}]}
    ids = [c["id"] for c in conclusions(p)]
    assert "weather_alerts:RAIN" in ids and "no_hazard" not in ids
    ai = interpret(p, None)
    first = ai["summary"][0]
    assert first["text"] == "本期基地出现暴雨预警 1 次，未处理。"
    assert first["severe"] is True and first["source"] == "SYSTEM"
