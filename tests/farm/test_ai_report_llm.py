import json

import pytest

from huahai_iot_farm.ai_report_llm import (
    PROMPT_VERSION,
    build_from_environment,
    evidence,
    interpret,
    restore_names,
)

PAYLOAD = {
    "station_name": "华海一号基地",
    "company_name": "某某水产公司",
    "units": [{"key": "u2", "alias": "塘口B", "name": "老王的塘"}],
    "water": {
        "units": [
            {
                "key": "u2",
                "valid_days": 30,
                "do": {
                    "mean": "6.1",
                    "min": "2.6",
                    "days_ok": 27,
                    "days_judged": 30,
                    "below3_minutes": 130,
                    "below3_days": ["2026-11-24"],
                },
                "temp": {"min": "19.4", "max": "23.4"},
                "ph": {"min": "7.0", "max": "8.3", "days_out": 0},
            }
        ]
    },
    "weather": {
        "rain_total": "50.6",
        "rain_days": 4,
        "tmax_period": {"value": "27.4", "day": "2026-11-17"},
        "hazards": [{"day": "2026-11-23", "label": "大雨", "text": "日雨量 31.8 mm"}],
    },
    "alerts": {"total": 6, "handled": 6, "items": [{"unit": "老王的塘", "text": "溶解氧偏低 3.8 mg/L"}]},
}


class Fake:
    def __init__(self, out):
        self.out, self.calls, self.users = out, 0, []

    def _chat(self, system_prompt, user):
        self.calls += 1
        self.users.append(user)
        return self.out, {"prompt_tokens": 900, "completion_tokens": 120}


def low_id():
    return next(e["id"] for e in evidence(PAYLOAD) if "do.min" in e["id"])


def test_evidence_and_request_use_aliases_only():
    text = json.dumps(evidence(PAYLOAD), ensure_ascii=False)
    assert "塘口B" in text and "50.6" in text and "大雨" in text
    fake = Fake({"summary": [], "risks": []})
    interpret(PAYLOAD, fake)
    sent = json.dumps(fake.users, ensure_ascii=False)
    for secret in ["老王", "华海一号", "某某水产"]:
        assert secret not in text and secret not in sent


def test_invalid_sentences_are_dropped_one_by_one():
    low = low_id()
    out = {
        "summary": [
            {"text": f"{{{low}}}，可能与阴雨有关。", "evidence_ids": [low]},
            {"text": "塘口B溶解氧最低 1.9 mg/L。", "evidence_ids": [low]},
        ],
        "risks": [
            {"text": "塘口B可能再次缺氧，需核查增氧机。", "evidence_ids": [low]},
            {"text": "建议立即用药。", "evidence_ids": [low]},
        ],
    }
    got = interpret(PAYLOAD, Fake(out))
    assert got["state"] == "READY" and len(got["summary"]) == 1 and len(got["risks"]) == 1
    assert got["summary"][0]["text"] == "塘口B溶解氧最低值 2.6 mg/L（标准下限 3），可能与阴雨有关。"
    assert (got["calls"], got["input_tokens"], got["output_tokens"]) == (1, 900, 120)
    assert got["prompt_version"] == PROMPT_VERSION == "AI_REPORT_INTERPRETATION_3"
    assert restore_names(got["summary"][0]["text"], PAYLOAD["units"]).startswith("老王的塘")


@pytest.mark.parametrize(
    "item",
    [
        {"text": "塘口B溶解氧偏低。", "evidence_ids": []},  # 规则 1：至少 1 个
        {"text": "塘口B溶解氧偏低。", "evidence_ids": ["nope"]},  # 规则 1：不在输入里
        {"text": "塘口B溶解氧偏低，可能缺氧。" * 12, "evidence_ids": None},  # 规则 2：超 160 字
        {"text": "塘口B溶解氧偏低。", "evidence_ids": None},  # 规则 3：风险缺“可能/需核查”
        {"text": "塘口B可能缺氧，一定要处理。", "evidence_ids": None},  # 规则 4：禁用词
        {"text": "塘口B可能缺氧，需核查 1234567。", "evidence_ids": None},  # 规则 5：写了数
    ],
)
def test_each_rule_drops_only_the_bad_item(item):
    low = low_id()
    bad = {**item, "evidence_ids": [low] if item["evidence_ids"] is None else item["evidence_ids"]}
    out = {"summary": [{"text": f"{{{low}}}。", "evidence_ids": [low]}], "risks": [bad]}
    got = interpret(PAYLOAD, Fake(out))
    assert got["state"] == "READY" and len(got["summary"]) == 1 and got["risks"] == []
    assert (
        len(interpret(PAYLOAD, Fake({"summary": [], "risks": [{**bad, "evidence_ids": [low] * 9}]}))["risks"])
        == 0
    )


def test_off_rejected_and_failed():
    assert interpret(PAYLOAD, None)["state"] == "OFF"
    assert interpret(PAYLOAD, Fake({"summary": [], "risks": []}))["state"] == "REJECTED"

    class Broken:
        def _chat(self, system_prompt, user):
            raise TimeoutError("network")

    got = interpret(PAYLOAD, Broken())
    assert got["state"] == "FAILED" and got["calls"] == 1
    assert interpret(PAYLOAD, Fake(["not", "an", "object"]))["state"] == "FAILED"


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


# 复核探针用的事实：最低气温 2 ℃、降雨 1 天、雨量 50.6 mm、风速 33.0 m/s 参照 12 级以上、
# 塘口A溶解氧最低 2.6 mg/L、低于 3 mg/L 累计 130 分钟、完整率 95 %；
# 塘口B pH 6.5–8.5、溶解氧最低 4.8、完整率 90 %
PROBE = {
    "units": [
        {"key": "u1", "alias": "塘口A", "name": "甲塘", "completeness": 95},
        {"key": "u2", "alias": "塘口B", "name": "乙塘", "completeness": 90},
    ],
    "water": {
        "units": [
            {"key": "u1", "do": {"min": "2.6", "below3_minutes": 130}},
            {"key": "u2", "do": {"min": "4.8"}, "ph": {"min": "6.5", "max": "8.5"}},
        ]
    },
    "weather": {
        "rain_days": 1,
        "rain_total": "50.6",
        "tmin_period": {"value": "2.0", "day": "2026-12-03"},
        "hazards": [{"day": "2026-11-23", "label": "大风", "text": "瞬时最大风速 33.0 m/s，参照 12 级以上"}],
    },
}
TMIN, RAIN, WIND = "weather.tmin", "weather.rain_days", "weather.hazard.1"


def _render(text, *ids, risk=False):
    """只送一句，返回保留下来的成句（丢掉则 None）。"""
    item = {"text": text, "evidence_ids": list(ids)}
    out = {"summary": [], "risks": [item]} if risk else {"summary": [item], "risks": []}
    got = interpret(PROBE, Fake(out))
    kept = got["risks" if risk else "summary"]
    return kept[0]["text"] if kept else None


@pytest.mark.parametrize(
    "text, ids, expected",
    [
        ("降雨 {weather.rain_days}。", [RAIN], "降雨 降雨天数 1 天。"),
        (
            "本期{weather.rain_days}，{weather.rain_total}。",
            [RAIN, "weather.rain_total"],
            "本期降雨天数 1 天，期内总雨量 50.6 mm。",
        ),
        (
            "{weather.tmin}，出现在{weather.tmin_day}。",
            [TMIN, "weather.tmin_day"],
            "期内最低气温 2.0 ℃，出现在期内最低气温日期 2026-12-03。",
        ),
        (
            "{u1.do.min}，较{u2.do.min}偏低。",
            ["u1.do.min", "u2.do.min"],
            "塘口A溶解氧最低值 2.6 mg/L（标准下限 3），较塘口B溶解氧最低值 4.8 mg/L（标准下限 3）偏低。",
        ),
        (
            "{u2.ph.range}，{u1.completeness}。",
            ["u2.ph.range", "u1.completeness"],
            "塘口BpH范围 6.5–8.5，塘口A数据完整率 95%。",
        ),
        (
            "出现{weather.hazard.1}的大风天气。",
            [WIND],
            "出现灾害性天气：大风 2026-11-23 瞬时最大风速 33.0 m/s，参照 12 级以上的大风天气。",
        ),
        (
            "对照 GB 11607-89，{u1.do.min}。",
            ["u1.do.min"],
            "对照 GB 11607-89，塘口A溶解氧最低值 2.6 mg/L（标准下限 3）。",
        ),
        (
            "降雨等级按 GB/T 28592-2012，高温按 QX/T 595-2021，{weather.rain_days}。",
            [RAIN],
            "降雨等级按 GB/T 28592-2012，高温按 QX/T 595-2021，降雨天数 1 天。",
        ),
        (
            "一些时段一直少雨，第一次大风十分明显，各塘基本一致。",
            [RAIN],
            "一些时段一直少雨，第一次大风十分明显，各塘基本一致。",
        ),
        ("塘口A负责人需核查增氧机负荷。", ["u1.do.min"], "塘口A负责人需核查增氧机负荷。"),
    ],
)
def test_placeholders_render_evidence_text(text, ids, expected):
    assert _render(text, *ids) == expected


def test_pond_names_restored_after_rendering():
    text = _render("{u1.do.min}，需核查。", "u1.do.min")
    assert restore_names(text, PROBE["units"]) == "甲塘溶解氧最低值 2.6 mg/L（标准下限 3），需核查。"


def test_uncited_or_unknown_placeholder_is_dropped():
    assert _render("{u2.do.min}偏低。", "u1.do.min") is None  # 未在本句 evidence_ids 里
    assert _render("{u9.do.min}偏低。", "u1.do.min") is None  # 不存在的证据
    assert _render("{u1.do.min 偏低。", "u1.do.min") is None  # 残缺的占位符
    assert _render("{weather.rain_days}。", RAIN) == "降雨天数 1 天。"


# 复核员的探针：模型自己写的数一律丢（数值、负号、单位、约数、塘口错配都不可能再写进 PDF）
@pytest.mark.parametrize(
    "text",
    [
        # C1 / I5 / I6：标准线、日期里的数、别的塘口的数
        "塘口A溶解氧最低 3 mg/L。",
        "降雨天数为 3。",
        "塘口B溶解氧最低 2.6 mg/L。",
        # round 1：负号、零下、中文数字、单位、百分数、约数
        "最低气温负2℃。",
        "最低气温负两度。",
        "最低气温 –2 ℃。",
        "最低气温﹣2℃。",
        "最低气温－2℃。",
        "最低气温−2℃。",
        "最低气温零下约2℃。",
        "最低气温零下大约两度。",
        "降雨三日。",
        "持续三日。",
        "出现三场大雨。",
        "风速三十七米每秒。",
        "零下两摄氏度。",
        "溶解氧二毫克每升。",
        "溶解氧二 mg/L。",
        "完整率百分之九十。",
        "完整率九成。",
        "降雨十几天。",
        "降雨二十余天。",
        "雨量百余毫米。",
        "降雨三十多天。",
        "降雨一周。",
        "降雨一个月。",
        "降雨 1 小时。",
        # I1：各种负号、正负号
        "最低气温\u20102 ℃。",
        "最低气温\u20112 ℃。",
        "最低气温\u20122 ℃。",
        "最低气温\u20152 ℃。",
        "最低气温⁻2 ℃。",
        "最低气温➖2 ℃。",
        "最低气温˗2 ℃。",
        "最低气温±2 ℃。",
        "最低气温₋{weather.tmin}。",
        "最低气温∓{weather.tmin}。",
        # I2：零下/负 加任意词
        "最低气温零下接近{weather.tmin}。",
        "最低气温低至零下。",
        "最低气温负{weather.tmin}。",
        "最低气温负约{weather.tmin}。",
        # I3：单位绕过
        "降雨一年。",
        "降雨 1 年。",
        "降雨一整周。",
        "降雨一礼拜。",
        "降雨一旬。",
        "降雨一季。",
        "降雨一夜。",
        "降雨一刻钟。",
        "降雨 1 h。",
        "降雨 1 d。",
        "降雨 1 min。",
        "风速 33 km/h。",
        "风速 33 米/秒。",
        "最低气温 2 ℉。",
        "最低气温 2 °c。",
        # I4：单位后的约数、占位符后的约数
        "降雨一天多。",
        "降雨 1 天余。",
        "降雨一天半。",
        "缺氧累计 130 分钟多。",
        "{weather.rain_days}多。",
        "{weather.rain_days}余。",
        "{weather.rain_days}半。",
        "{weather.rain_days}来。",
        "{weather.rain_days}左右。",
        "{weather.rain_days} 以上。",
        "{weather.rain_days}天。",
        "{weather.rain_days}%。",
        # I7：廿卅叁仨俩、半/几/数 + 量词
        "降雨廿天。",
        "降雨卅天。",
        "降雨叁天。",
        "降雨仨天。",
        "降雨俩天。",
        "降雨半个月。",
        "降雨半天。",
        "降雨数天。",
        "降雨几次。",
        "降雨半成。",
        # 全角、其他书写系统的数字，百分号
        "降雨２天。",
        "降雨𝟐天。",
        "降雨٢天。",
        "降雨②天。",
        "降雨Ⅱ天。",
        "完整率较高%。",
        "完整率较高％。",
        # 日期、区间、未引用的标准编号也不许模型自己写
        "最低气温出现在 2026-12-03。",
        "最低气温出现在十二月三日。",
        "pH 6.5–8.5。",
        "对照 GB 3838-2002。",
        "对照 GB 11607-1989。",
    ],
)
def test_reviewer_probes_are_rejected(text):
    ids = [RAIN, TMIN, "weather.tmin_day", "weather.rain_total", WIND, "u1.do.min", "u1.do.below3_minutes"]
    assert _render(text, *ids) is None


def test_odd_text_does_not_crash_and_errors_drop_only_that_sentence(monkeypatch):
    from huahai_iot_farm import ai_report_llm

    for text in ["°c", "°C°c", "M/S", "", "   ", "\x00", "{", "}{"]:
        assert _render(text, RAIN) in (None, text.strip())
    real = ai_report_llm._clean

    def boom(text, letters):
        if "爆" in text:
            raise RuntimeError("boom")
        return real(text, letters)

    monkeypatch.setattr(ai_report_llm, "_clean", boom)
    out = {
        "summary": [
            {"text": "爆{weather.rain_days}。", "evidence_ids": [RAIN]},
            {"text": "{weather.rain_days}。", "evidence_ids": [RAIN]},
        ],
        "risks": [],
    }
    got = interpret(PROBE, Fake(out))
    assert got["state"] == "READY" and [s["text"] for s in got["summary"]] == ["降雨天数 1 天。"]


def test_risk_sentence_with_placeholder():
    assert _render(
        "{u1.do.below3_minutes}，可能再次缺氧，需核查增氧机。", "u1.do.below3_minutes", risk=True
    ) == ("塘口A溶解氧低于 3 mg/L 累计时长 130 分钟，可能再次缺氧，需核查增氧机。")
    assert _render("{u1.do.below3_minutes}。", "u1.do.below3_minutes", risk=True) is None


def test_period_mean_temperature_is_evidence():
    facts = {e["id"]: e for e in evidence({"units": [], "weather": {"temp_mean": "18.9"}})}
    assert facts["weather.temp_mean"] == {
        "id": "weather.temp_mean",
        "label": "期内平均气温",
        "value": "18.9",
        "unit": "℃",
    }


# 第三轮：默认拒、白名单放行
ALL_IDS = [
    RAIN,
    TMIN,
    "weather.tmin_day",
    "weather.rain_total",
    WIND,
    "u1.do.min",
    "u2.do.min",
    "u1.completeness",
]
RT, DM = "{weather.rain_total}", "{u1.do.min}"


@pytest.mark.parametrize(
    "text",
    [
        # N1：不可见字符、各种空白不能把“紧挨”拆开
        "十分​钟内溶解氧骤降。",
        "第一​天溶解氧偏低。",
        "一下​午溶解氧偏低。",
        "几​天溶解氧偏低。",
        "{weather.rain_days}⁠左右。",
        "{weather.rain_days}\xad多。",
        "{weather.rain_days}﻿多。",
        "{weather.rain_days}‍以上。",
        "第一 天溶解氧偏低。",
        "第一　天溶解氧偏低。",
        "十分　钟内骤降。",
        "{weather.rain_days}\xa0多。",
        "{weather.rain_days} 天。",
    ],
)
def test_round3_n1_invisible_and_whitespace(text):
    assert _render(text, *ALL_IDS) is None


@pytest.mark.parametrize(
    "text",
    [
        # N2：白名单词不能借后面的字组成数量
        "仅十分之一时段缺数。",
        "第一旬降雨偏多。",
        "第一小时溶解氧骤降。",
        "第一夜溶解氧偏低。",
        "第一场雨后溶解氧偏低。",
        "第一个月偏低。",
        "一些天溶解氧偏低。",
        "同一天降雨。",
        "一段日溶解氧偏低。",
    ],
)
def test_round3_n2_whitelist_cannot_leak_numbers(text):
    assert _render(text, *ALL_IDS) is None


@pytest.mark.parametrize(
    "text",
    [
        # N3：繁体、异体、表情、字母、罗马数字
        "降雨Ⅲ天。",
        "降雨ⅲ天。",
        "降雨iii天。",
        "降雨①天。",
        "降雨²天。",
        "降雨3️⃣天。",
        "降雨🔟天。",
        "完整率💯。",
        "降雨皕天。",
        "降雨倆天。",
        "降雨弐天。",
        "降雨壱天。",
        "降雨廾天。",
        "降雨㈢天。",
        "降雨〸天。",
        "降雨雙日。",
        "幾天溶解氧偏低。",
        "數天溶解氧偏低。",
        "半個月溶解氧偏低。",
        "气温為負。",
        "負{weather.tmin}。",
        "降雨参天。",
        "降雨 two days。",
        "水质属III类。",
        "水质属IV类。",
        "溶解氧 x2。",
        "温度∞。",
        "降雨Ｘ天。",
        "降雨ⅹ天。",
        "AI 判断溶解氧偏低。",
    ],
)
def test_round3_n3_variants_emoji_letters(text):
    assert _render(text, *ALL_IDS) is None


@pytest.mark.parametrize(
    "text",
    [
        # N4：占位符前的约数、比较；占位符后隔连接词的约数
        f"本期雨量超过{RT}。",
        f"本期雨量不足{RT}。",
        f"雨量约{RT}。",
        f"雨量约为{RT}。",
        f"雨量近{RT}。",
        f"日均{RT}。",
        f"每天{RT}。",
        f"比上期多{RT}。",
        f"较上期增加{RT}。",
        f"最高达{DM}。",
        f"逾{RT}。",
        f"将近{RT}。",
        f"不到{{{RAIN}}}。",
        f"第{{{RAIN}}}。",
        f"塘口B{DM}。",
        f"塘口B溶解氧也低至{DM}。",
        f"{DM}，高于标准。",
        f"溶解氧低于{DM}。",
        f"{DM}及以上。",
        f"{DM}或更多。",
        f"{RT}的半数。",
        f"{RT}的倍数。",
        f"{DM}，左右波动。",
    ],
)
def test_round3_n4_framing_around_placeholders(text):
    assert _render(text, *ALL_IDS) is None


@pytest.mark.parametrize(
    "text",
    [
        # M1：相对数量词、日期位置词
        f"本期{RT}，较上期翻倍。",
        f"本期{RT}，较上期减半。",
        f"过半塘口{DM}。",
        "大半时段溶解氧偏低，需核查。",
        "双塘溶解氧偏低。",
        f"{RT}，较往年成倍增加。",
        "若干天溶解氧偏低。",
        f"首日出现{{{TMIN}}}。",
        f"月初出现{{{TMIN}}}。",
        f"上旬出现{{{TMIN}}}。",
        f"下旬出现{{{TMIN}}}。",
        f"期初出现{{{TMIN}}}。",
        f"次日出现{{{TMIN}}}。",
        "半数塘口偏低。",
        "多日溶解氧偏低。",
        "多次预警。",
        "连日降雨。",
        "许多天溶解氧偏低。",
        "整月溶解氧偏低。",
        "全天溶解氧偏低。",
        "双倍雨量。",
        "加倍降雨。",
        "持续半月。",
        "最低气温冰点以下。",
    ],
)
def test_round3_m1_relative_and_date_position_words(text):
    assert _render(text, *ALL_IDS) is None


@pytest.mark.parametrize(
    "text",
    [
        # M2：占位符后紧跟任何单位（含隔一个括号）
        "{weather.rain_days}日。",
        "{weather.rain_days}星期。",
        "{weather.rain_days}礼拜。",
        "{weather.rain_total}毫升。",
        "{weather.tmin}摄氏度。",
        "{weather.tmin}（度）。",
        "{weather.rain_total}mm。",
        "{weather.rain_days}个月。",
        "{u1.completeness}成。",
    ],
)
def test_round3_m2_unit_after_placeholder(text):
    assert _render(text, *ALL_IDS) is None


def test_round3_m4_length_and_repeats():
    assert _render("{weather.hazard.1}" * 8 + "。", WIND) is None  # 同一占位符重复
    assert _render(f"{DM}，{DM}。", "u1.do.min") is None
    assert _render(f"{DM}{{u2.do.min}}偏低。", "u1.do.min", "u2.do.min") is None  # 两个占位符紧挨

    from huahai_iot_farm import ai_report_llm

    long_label = {
        "units": [],
        "weather": {"hazards": [{"day": "2026-11-23", "label": "大风", "text": "说明" * 200}]},
    }
    got = interpret(long_label, Fake({"summary": [{"text": "{weather.hazard.1}。", "evidence_ids": [WIND]}]}))
    assert got["summary"] == [] and ai_report_llm.MAX_RENDERED == 400


@pytest.mark.parametrize(
    "text, ids, expected",
    [
        (
            "本期{weather.rain_days}，{weather.rain_total}，需核查排水情况。",
            [RAIN, "weather.rain_total"],
            "本期降雨天数 1 天，期内总雨量 50.6 mm，需核查排水情况。",
        ),
        (
            "{u1.do.min}，较{u2.do.min}偏低。",
            ["u1.do.min", "u2.do.min"],
            "塘口A溶解氧最低值 2.6 mg/L（标准下限 3），较塘口B溶解氧最低值 4.8 mg/L（标准下限 3）偏低。",
        ),
        (
            "{u1.do.min}低于{u2.do.min}，需核查增氧。",
            ["u1.do.min", "u2.do.min"],
            "塘口A溶解氧最低值 2.6 mg/L（标准下限 3）"
            "低于塘口B溶解氧最低值 4.8 mg/L（标准下限 3），需核查增氧。",
        ),
        (
            "参照 GB 11607-89 核查，{u1.do.min}，溶解氧数据几乎全部偏低。",
            ["u1.do.min"],
            "参照 GB 11607-89 核查，塘口A溶解氧最低值 2.6 mg/L（标准下限 3），溶解氧数据几乎全部偏低。",
        ),
        (
            "一些时段一直少雨，一段时间溶解氧偏低，负责人需进一步核查。",
            [RAIN],
            "一些时段一直少雨，一段时间溶解氧偏低，负责人需进一步核查。",
        ),
        (
            "出现{weather.hazard.1}的天气，第一时间需核查塘口A增氧设备。",
            [WIND],
            "出现灾害性天气：大风 2026-11-23 瞬时最大风速 33.0 m/s，参照 12 级以上的天气，"
            "第一时间需核查塘口A增氧设备。",
        ),
        ("{u2.ph.range}，pH 稳定。", ["u2.ph.range"], "塘口BpH范围 6.5–8.5，pH 稳定。"),
    ],
)
def test_round3_valid_sentences_still_pass(text, ids, expected):
    assert _render(text, *ids) == expected
