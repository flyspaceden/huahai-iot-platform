import json

import pytest

from huahai_iot_farm.ai_report_llm import (
    PROMPT_VERSION,
    build_from_environment,
    evidence,
    interpret,
    restore_names,
)

PAYLOAD = {"station_name": "华海一号基地", "company_name": "某某水产公司",
           "units": [{"key": "u2", "alias": "塘口B", "name": "老王的塘"}],
           "water": {"units": [{"key": "u2", "valid_days": 30,
                                "do": {"mean": "6.1", "min": "2.6", "days_ok": 27, "days_judged": 30,
                                       "below3_minutes": 130, "below3_days": ["2026-11-24"]},
                                "temp": {"min": "19.4", "max": "23.4"},
                                "ph": {"min": "7.0", "max": "8.3", "days_out": 0}}]},
           "weather": {"rain_total": "50.6", "rain_days": 4,
                       "tmax_period": {"value": "27.4", "day": "2026-11-17"},
                       "hazards": [{"day": "2026-11-23", "label": "大雨", "text": "日雨量 31.8 mm"}]},
           "alerts": {"total": 6, "handled": 6,
                      "items": [{"unit": "老王的塘", "text": "溶解氧偏低 3.8 mg/L"}]}}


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
    out = {"summary": [{"text": "塘口B溶解氧最低 2.6 mg/L。", "evidence_ids": [low]},
                       {"text": "塘口B溶解氧最低 1.9 mg/L。", "evidence_ids": [low]}],
           "risks": [{"text": "塘口B可能再次低于 3 mg/L，需核查增氧机。", "evidence_ids": [low]},
                     {"text": "建议立即用药。", "evidence_ids": [low]}]}
    got = interpret(PAYLOAD, Fake(out))
    assert got["state"] == "READY" and len(got["summary"]) == 1 and len(got["risks"]) == 1
    assert (got["calls"], got["input_tokens"], got["output_tokens"]) == (1, 900, 120)
    assert got["prompt_version"] == PROMPT_VERSION
    assert restore_names(got["summary"][0]["text"], PAYLOAD["units"]).startswith("老王的塘")


@pytest.mark.parametrize("item", [
    {"text": "塘口B溶解氧最低 2.6 mg/L。", "evidence_ids": []},           # 规则 1：至少 1 个
    {"text": "塘口B溶解氧最低 2.6 mg/L。", "evidence_ids": ["nope"]},     # 规则 1：不在输入里
    {"text": "塘口B溶解氧最低 2.6 mg/L。" * 12, "evidence_ids": None},     # 规则 2：超 160 字
    {"text": "塘口B溶解氧低于 3 mg/L。", "evidence_ids": None},             # 规则 3：风险缺“可能/需核查”
    {"text": "塘口B可能缺氧，一定要处理。", "evidence_ids": None},           # 规则 4：禁用词
    {"text": "塘口B可能缺氧，需核查 1234567。", "evidence_ids": None},       # 规则 4：7 位以上数字
])
def test_each_rule_drops_only_the_bad_item(item):
    low = low_id()
    bad = {**item, "evidence_ids": [low] if item["evidence_ids"] is None else item["evidence_ids"]}
    out = {"summary": [{"text": "塘口B溶解氧最低 2.6 mg/L。", "evidence_ids": [low]}], "risks": [bad]}
    got = interpret(PAYLOAD, Fake(out))
    assert got["state"] == "READY" and len(got["summary"]) == 1 and got["risks"] == []
    assert len(interpret(PAYLOAD, Fake({"summary": [], "risks": [{**bad, "evidence_ids": [low] * 9}]}))
               ["risks"]) == 0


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
    env = {"HUAI_FARM_AI_REPORT_LLM_ENABLED": "true",
           "HUAI_FARM_REPORT_EXTERNAL_PROCESSING_APPROVED": "false",
           "HUAI_SENSOR_VISION_API": "bailian",
           "HUAI_SENSOR_VISION_ENDPOINT": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
           "HUAI_SENSOR_VISION_ALLOWED_ORIGIN": "https://dashscope.aliyuncs.com",
           "HUAI_SENSOR_VISION_MODEL": "qwen3.8-flash",
           "HUAI_SENSOR_VISION_KEY_FILE": str(tmp_path / "missing-key")}
    assert build_from_environment(environ=env) is None
    env["HUAI_FARM_REPORT_EXTERNAL_PROCESSING_APPROVED"] = "true"
    assert build_from_environment(environ=env).model == "qwen3.8-flash"


COLD = {"units": [], "weather": {"rain_days": 1, "tmin_period": {"value": "2.0", "day": "2026-12-03"},
                                 "hazards": [{"day": "2026-11-23", "label": "大风",
                                              "text": "瞬时最大风速 33.0 m/s，参照 12 级"}]}}


def _kept(text, *ids):
    """只送一句小结，返回是否保留。"""
    got = interpret(COLD, Fake({"summary": [{"text": text, "evidence_ids": list(ids)}], "risks": []}))
    return bool(got["summary"])


def test_signed_and_chinese_numbers_must_match_evidence():
    # 合规写法仍保留：日期里的连字符不是负号，阿拉伯数字照旧核对
    assert _kept("期内最低气温 2.0 ℃，出现在 2026-12-03。", "weather.tmin", "weather.tmin_day")
    assert _kept("降雨天数 1 天。", "weather.rain_days")
    assert _kept("降雨一天。", "weather.rain_days")  # 中文数字换算后与证据一致
    assert _kept("出现参照十二级的大风。", "weather.hazard.1")
    # 负号、零下：事实是 2 ℃，写成 -2 ℃ 或零下 2 ℃ 都丢掉
    assert not _kept("期内最低气温 -2 ℃。", "weather.tmin")
    assert not _kept("期内最低气温 −2.0 ℃。", "weather.tmin")
    assert not _kept("期内最低气温零下 2 ℃。", "weather.tmin")
    assert not _kept("期内最低气温零下两度。", "weather.tmin")
    # 中文数字：事实是 1 天，写成三天、二十天、三四天都丢掉
    assert not _kept("大雨三天。", "weather.rain_days")
    assert not _kept("降雨二十天。", "weather.rain_days")
    assert not _kept("降雨三四天。", "weather.rain_days")
    assert not _kept("出现参照十三级的大风。", "weather.hazard.1")


def test_negative_fact_allows_matching_negative_text():
    cold = {"units": [], "weather": {"tmin_period": {"value": "-2.0", "day": "2026-12-03"}}}
    out = {"summary": [{"text": "期内最低气温零下 2 ℃。", "evidence_ids": ["weather.tmin"]},
                       {"text": "期内最低气温 -2.0 ℃。", "evidence_ids": ["weather.tmin"]},
                       {"text": "期内最低气温 2 ℃。", "evidence_ids": ["weather.tmin"]}], "risks": []}
    got = interpret(cold, Fake(out))
    assert [s["text"] for s in got["summary"]] == ["期内最低气温零下 2 ℃。", "期内最低气温 -2.0 ℃。"]


def test_period_mean_temperature_is_evidence():
    facts = {e["id"]: e for e in evidence({"units": [], "weather": {"temp_mean": "18.9"}})}
    assert facts["weather.temp_mean"] == {"id": "weather.temp_mean", "label": "期内平均气温",
                                          "value": "18.9", "unit": "℃"}


# 复核探针用的事实：最低气温 2 ℃、大雨 1 天、风速 33.0 m/s 参照 12 级以上、雨量 50.6 mm、
# 溶解氧最低 2.6 mg/L、低于 3 mg/L 累计 130 分钟、数据完整率 95 / 90 %
PROBE = {"units": [{"key": "u1", "alias": "塘口A", "name": "甲塘"},
                   {"key": "u2", "alias": "塘口B", "name": "乙塘"}],
         "water": {"units": [{"key": "u1", "do": {"min": "2.6", "below3_minutes": 130}},
                             {"key": "u2", "ph": {"min": "6.5", "max": "8.5"}}]},
         "weather": {"rain_days": 1, "rain_total": "50.6",
                     "tmin_period": {"value": "2.0", "day": "2026-12-03"},
                     "hazards": [{"day": "2026-11-23", "label": "大风",
                                  "text": "瞬时最大风速 33.0 m/s，参照 12 级以上"}]}}
PROBE["units"][0]["completeness"] = 95
PROBE["units"][1]["completeness"] = 90


def _probe(text, *ids):
    got = interpret(PROBE, Fake({"summary": [{"text": text, "evidence_ids": list(ids)}], "risks": []}))
    return bool(got["summary"])


TMIN, RAIN = "weather.tmin", "weather.rain_days"


@pytest.mark.parametrize("text", ["期内最低气温负2℃。", "期内最低气温负两度。", "期内最低气温负 2.0 ℃。"])
def test_probe_1_fu_is_minus(text):
    assert not _probe(text, TMIN)


@pytest.mark.parametrize("text", ["期内最低气温 –2 ℃。", "期内最低气温﹣2 ℃。", "期内最低气温－2 ℃。",
                                  "期内最低气温−2 ℃。", "期内最低气温—2 ℃。"])
def test_probe_2_other_minus_characters(text):
    assert not _probe(text, TMIN)


@pytest.mark.parametrize("text", ["期内最低气温零下约2℃。", "期内最低气温零下大约两度。",
                                  "期内最低气温零下近 2 ℃。", "期内最低气温负约2℃。", "期内气温降至零下。"])
def test_probe_3_word_between_below_and_number(text):
    assert not _probe(text, TMIN)


@pytest.mark.parametrize("text, ids", [
    ("降雨三日。", [RAIN]), ("大雨持续三日。", [RAIN]), ("降雨持续两周。", [RAIN]),
    ("降雨持续三个月。", [RAIN]),
    ("出现三场大雨。", [RAIN]), ("期内最低气温零下两摄氏度。", [TMIN]), ("最低气温二摄氏度。", [RAIN]),
    ("瞬时风速达三十七米每秒。", ["weather.hazard.1"]), ("瞬时风速达 37 m/s。", ["weather.hazard.1"]),
    ("塘口A溶解氧最低二毫克每升。", ["u1.do.min"]), ("塘口A溶解氧最低二 mg/L。", ["u1.do.min"]),
    ("雨量是常年的两倍。", [RAIN]), ("缺氧累计两小时。", ["u1.do.below3_minutes"]),
    ("缺氧累计九十分钟。", ["u1.do.below3_minutes"]), ("影响范围五公里。", [RAIN]),
    ("期内雨量五十毫米。", ["weather.rain_total"]), ("降雨两周。", [RAIN]),
])
def test_probe_4_every_chinese_numeral_is_checked(text, ids):
    assert not _probe(text, *ids)


def test_probe_5_chinese_percentages():
    assert not _probe("塘口A数据完整率百分之九十。", "u1.completeness")
    assert not _probe("塘口A数据完整率九成。", "u1.completeness")
    assert _probe("塘口B数据完整率百分之九十。", "u2.completeness")  # 换算后等于事实 90
    assert _probe("塘口B数据完整率九成。", "u2.completeness")
    assert _probe("塘口A数据完整率百分之九十五。", "u1.completeness")
    assert not _probe("约三分之一的天数降雨。", RAIN)  # 其他分数核对不了


@pytest.mark.parametrize("text", ["降雨十几天。", "降雨二十余天。", "累计雨量百余毫米。", "降雨三十多天。",
                                  "降雨十来天。", "降雨1多天。", "降雨几十天。", "降雨一个多月。"])
def test_probe_6_approximate_amounts_are_rejected(text):
    facts = {"units": [], "weather": {"rain_days": 1}}
    for value in (1, 10, 20, 30, 100):  # 即使数本身在事实里也丢
        facts["weather"]["rain_days"] = value
        got = interpret(facts, Fake({"summary": [{"text": text, "evidence_ids": [RAIN]}], "risks": []}))
        assert got["summary"] == []


@pytest.mark.parametrize("text, ids", [
    ("期内最低气温 2.0 ℃，出现在 2026-12-03。", [TMIN, "weather.tmin_day"]),
    ("期内最低气温二度，出现在二〇二六年十二月三日。", [TMIN, "weather.tmin_day"]),
    ("塘口B pH 在 6.5–8.5 之间。", ["u2.ph.range"]),
    ("塘口B pH 在 6.5-8.5 之间。", ["u2.ph.range"]),
    ("对照 GB 11607-89，塘口A溶解氧最低 2.6 mg/L，需进一步核查。", ["u1.do.min"]),
    ("降雨等级按 GB/T 28592-2012，风力按 GB/T 28591-2012，高温按 QX/T 595-2021。", [RAIN]),
    ("一些时段降雨一直偏少，一般情况下第一场大风十分明显。", [RAIN]),
    ("降雨一天。", [RAIN]),
    ("出现参照十二级以上的大风。", ["weather.hazard.1"]),
    ("瞬时最大风速 33.0 m/s，参照 12 级以上。", ["weather.hazard.1"]),
    ("塘口A溶解氧低于 3 mg/L 累计一百三十分钟。", ["u1.do.below3_minutes"]),
    ("各塘口情况基本一致，统一按同一口径统计，零星降雨一天。", [RAIN]),
])
def test_valid_sentences_still_pass(text, ids):
    assert _probe(text, *ids)


def test_unknown_standard_code_numbers_are_checked():
    # 只豁免本报告引用的标准；编造的编号按普通数核对
    assert not _probe("对照 GB 3838-2002，降雨一天。", RAIN)
    # 标准原文里的“16 小时”不在事实里，按普通数丢掉（宁丢不错）
    assert not _probe("GB 11607-89 要求一天中 16 小时以上溶解氧大于 5 mg/L。", "u1.do.min")


@pytest.mark.parametrize("text", ["降雨一周。", "降雨一个月。", "降雨 1 小时。", "降雨1周。",
                                  "降雨一个星期。", "降雨 1 次。", "降雨 1 mm。"])
def test_unit_must_match_evidence_dimension(text):
    # 事实是“降雨 1 天”：数值相同但量纲不同，不换算，直接丢
    assert not _probe(text, RAIN)


@pytest.mark.parametrize("text, ids", [
    ("降雨一天。", [RAIN]), ("大雨 1 天。", [RAIN]), ("降雨1日。", [RAIN]), ("最低气温 2 ℃。", [TMIN]),
    ("最低气温两摄氏度。", [TMIN]), ("出现参照十二级的大风。", ["weather.hazard.1"]),
    ("塘口A溶解氧最低 2.6 mg/L，低于 3 毫克每升。", ["u1.do.min"]),
    ("塘口B数据完整率 90%。", ["u2.completeness"]), ("最低气温出现在12月3日。", [TMIN, "weather.tmin_day"]),
    ("塘口B pH 在 6.5–8.5 之间。", ["u2.ph.range"]),
])
def test_same_dimension_still_passes(text, ids):
    assert _probe(text, *ids)


def test_unit_mismatch_across_facts():
    assert not _probe("最低气温 2 天。", TMIN)                         # ℃ 写成天
    assert not _probe("瞬时风速 33.0 mm。", "weather.hazard.1")        # m/s 写成 mm
    assert not _probe("塘口A低于 3 mg/L 累计 130 小时。", "u1.do.below3_minutes")  # 分钟写成小时
    assert _probe("塘口A低于 3 mg/L 累计 130 分钟。", "u1.do.below3_minutes")
