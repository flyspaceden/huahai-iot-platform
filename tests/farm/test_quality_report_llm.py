import copy
import json
from types import SimpleNamespace

import pytest

from huahai_iot_farm.quality_report_llm import (
    BailianReportAnalysis,
    build_from_environment,
    evidence_input,
    interpret,
)

FACTS = [{"id": "oxygen9", "label": "低氧预警次数", "value": "3", "unit": "次"},
         {"id": "missing", "label": "连续采样", "value": "资料不足"}]
ITEM = {"title": "低氧预警", "text": "记录到3次低氧预警，需结合采样覆盖核查。",
        "kind": "OBSERVATION", "evidence_ids": ["oxygen9"]}


def provider(output=None):
    return SimpleNamespace(provider_code="LOCAL_TEST", model="synthetic", analyze=lambda _: {
        "items": [copy.deepcopy(ITEM)]} if output is None else output)


def test_success_binds_facts_and_does_not_mutate_them():
    before = copy.deepcopy(FACTS)
    result = interpret(FACTS, provider())
    assert result["state"] == "READY" and result["items"] == [
        {**ITEM, "title": "低氧预警次数", "text": "低氧预警次数：3 次"}]
    assert result["input_sha256"] == evidence_input(FACTS)[1]
    assert before == FACTS


def test_unconfigured_keeps_program_output_explicit():
    result = interpret(FACTS)
    assert result["state"] == "NOT_CONFIGURED" and result["items"] == []
    assert result["input_sha256"] and "程序分析" in result["reason"]


@pytest.mark.parametrize("change", [
    {"text": "发现9次低氧预警。"},  # 不能从证据ID提取数字冒充数值。
    {"text": "发现4次低氧预警。"},
    {"evidence_ids": ["other"]},
    {"evidence_ids": ["oxygen9", "oxygen9"]},
    {"evidence_ids": []},
    {"text": "全部合格，确认安全。"},
    {"text": "低氧导致死亡。"},
    {"text": "请查看https://example.com。"},
    {"text": "<script>低氧</script>"},
    {"text": "oxygen data"},
    {"kind": "ASSOCIATION", "text": "低氧与天气存在因果关系。"},
    {"kind": "DIAGNOSIS"},
    {"raw_records": ["private"]},
])
def test_unproven_or_unsafe_statements_rejected(change):
    item = {**ITEM, **change}
    result = interpret(FACTS, provider({"items": [item]}))
    assert result["state"] == "REJECTED" and result["items"] == []


def test_qualified_association_requires_citations():
    item = {**ITEM, "kind": "ASSOCIATION", "text": "异常可能集中于相同时段，需核查。"}
    assert interpret(FACTS, provider({"items": [item]}))["state"] == "REJECTED"
    item["evidence_ids"] = ["oxygen9", "missing"]
    assert interpret(FACTS, provider({"items": [item]}))["state"] == "READY"


def test_observation_uses_actual_fact_even_if_model_paraphrase_negates_it():
    item = {**ITEM, "text": "未出现低氧预警。"}
    result = interpret(FACTS, provider({"items": [item]}))
    assert result["state"] == "READY"
    assert result["items"][0]["text"] == "低氧预警次数：3 次"


def test_missing_data_must_reference_real_missing_fact():
    item = {**ITEM, "kind": "MISSING_DATA", "text": "缺少采样资料。"}
    assert interpret(FACTS, provider({"items": [item]}))["state"] == "REJECTED"
    item["evidence_ids"] = ["missing"]
    result = interpret(FACTS, provider({"items": [item]}))
    assert result["items"][0]["text"] == "连续采样：资料不足"


def test_association_cannot_issue_compliance_conclusion():
    item = {**ITEM, "kind": "ASSOCIATION", "text": "产品可能全部合格，需核查。",
            "evidence_ids": ["oxygen9", "missing"]}
    assert interpret(FACTS, provider({"items": [item]}))["state"] == "REJECTED"


@pytest.mark.parametrize("fabricated", ["鱼已感染病毒并全部死亡", "昨夜暴雨", "鱼种确定为草鱼"])
def test_association_cannot_add_uncited_facts_even_with_qualifier(fabricated):
    item = {**ITEM, "kind": "ASSOCIATION", "text": "可能相关，但" + fabricated + "，需核查。",
            "evidence_ids": ["oxygen9", "missing"]}
    result = interpret(FACTS, provider({"items": [item]}))
    assert result["state"] == "READY"
    assert fabricated not in result["items"][0]["text"]
    assert result["items"][0]["text"].startswith("低氧预警次数：3 次；连续采样：资料不足")
    assert "不能确定原因" in result["items"][0]["text"]


@pytest.mark.parametrize("facts", [[], FACTS + [FACTS[0]], [{**FACTS[0], "private_token": "secret"}],
                                   [{**FACTS[0], "value": 3}], [FACTS[0]] * 513,
                                   [{"id": str(i), "label": "资料", "value": "字" * 2000}
                                    for i in range(100)]])
def test_bad_input_stops_before_provider(facts):
    def forbidden(_):
        pytest.fail("无效资料不得调用外部模型")
    result = interpret(facts, SimpleNamespace(analyze=forbidden))
    assert result["state"] == "REJECTED"


def test_error_is_sanitized_and_not_retried():
    calls = []
    def broken(_):
        calls.append(True)
        raise TimeoutError("secret-token-private-upstream")
    result = interpret(FACTS, SimpleNamespace(analyze=broken))
    assert len(calls) == 1 and result["state"] == "FAILED"
    assert "secret" not in json.dumps(result)


def config(tmp_path):
    path = tmp_path / "key"
    path.write_text("test-private-value")
    path.chmod(0o600)
    return dict(endpoint="https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
                allowed_origin="https://dashscope.aliyuncs.com", model="qwen3-vl-plus", key_file=path)


def wire(content=None, **choice_values):
    choice = {"index": 0, "finish_reason": "stop", "message": {
        "role": "assistant", "content": content or json.dumps({"items": [ITEM]}, ensure_ascii=False)}}
    choice.update(choice_values)
    return json.dumps({"choices": [choice]}, ensure_ascii=False).encode()


def test_wire_uses_json_and_only_summary_and_one_request(tmp_path):
    calls = []
    def transport(url, key, body, timeout):
        calls.append((url, key, json.loads(body), timeout))
        return wire()
    result = interpret(FACTS, BailianReportAnalysis(**config(tmp_path), transport=transport))
    assert result["state"] == "READY" and len(calls) == 1
    url, key, body, timeout = calls[0]
    assert key == "test-private-value" and timeout == 30
    assert body["response_format"] == {"type": "json_object"}
    assert body["enable_thinking"] is False and body["stream"] is False
    assert json.loads(body["messages"][1]["content"]) == {"evidence": FACTS}
    assert "JSON" in body["messages"][0]["content"]
    assert key not in json.dumps(result)


@pytest.mark.parametrize("response", [wire(finish_reason="length"), b'{"choices":[],"choices":[]}',
                                      wire('{"items":[],"items":[]}'), b"x" * 64001,
                                      b'{"error":{"message":"secret"}}'])
def test_wire_rejects_incomplete_duplicate_and_large_responses(tmp_path, response):
    p = BailianReportAnalysis(**config(tmp_path), transport=lambda *args: response)
    assert interpret(FACTS, p)["state"] == "REJECTED"


@pytest.mark.parametrize("endpoint", ["http://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
    "https://evil.example/compatible-mode/v1/chat/completions",
    "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions?key=bad",
    "https://user:pass@dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
    "https://dashscope.aliyuncs.com:443/compatible-mode/v1/chat/completions",
    "https://dashscope.aliyuncs.com:bad/compatible-mode/v1/chat/completions",
    "https://[broken/compatible-mode/v1/chat/completions"])
def test_provider_rejects_other_destinations(tmp_path, endpoint):
    cfg = {**config(tmp_path), "endpoint": endpoint}
    with pytest.raises(ValueError, match="报告综合解读配置不正确"):
        BailianReportAnalysis(**cfg)


def test_configuration_is_purpose_specific_and_does_not_read_key(tmp_path):
    cfg = config(tmp_path)
    env = {"HUAI_SENSOR_VISION_API": "bailian", **{
        "HUAI_SENSOR_VISION_" + key: str(cfg[name]) for name, key in [
            ("endpoint", "ENDPOINT"), ("allowed_origin", "ALLOWED_ORIGIN"),
            ("model", "MODEL"), ("key_file", "KEY_FILE")]}}
    assert build_from_environment(environ=env) is None
    env["HUAI_FARM_REPORT_LLM_ENABLED"] = "true"
    assert build_from_environment(environ=env) is None
    env["HUAI_FARM_REPORT_EXTERNAL_PROCESSING_APPROVED"] = "true"
    cfg["key_file"].unlink()
    assert build_from_environment(environ=env).model == "qwen3-vl-plus"
