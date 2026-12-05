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
