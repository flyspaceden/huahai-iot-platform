import copy
import json
from types import SimpleNamespace

import pytest

from huahai_iot_farm.quality_report_llm import (
    BailianReportAnalysis,
    build_from_environment,
    evidence_input,
    interpret,
    validate_items,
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
    assert result["error_code"] is None and result["stage"] is None


def test_unconfigured_keeps_program_output_explicit():
    result = interpret(FACTS)
    assert result["state"] == "NOT_CONFIGURED" and result["items"] == []
    assert result["input_sha256"] and "程序分析" in result["reason"]


@pytest.mark.parametrize("change", [
    {"evidence_ids": ["other"]},
    {"evidence_ids": ["oxygen9", "oxygen9"]},
    {"evidence_ids": []},
    {"kind": "ASSOCIATION", "text": "低氧与天气存在因果关系。"},
    {"kind": "DIAGNOSIS"},
    {"raw_records": ["private"]},
    {"title": None},
    {"text": []},
])
def test_invalid_selection_or_schema_is_rejected(change):
    item = {**ITEM, **change}
    result = interpret(FACTS, provider({"items": [item]}))
    assert result["state"] == "REJECTED" and result["items"] == []


@pytest.mark.parametrize("wording", [
    "资料不足，不能确诊。", "发现9次低氧预警。", "发现4次低氧预警。",
    "全部合格，确认安全。", "低氧导致死亡。", "病因已经确诊，投药99公斤，保证安全。",
    "请查看https://example.com。", "<script>低氧</script>", "oxygen data", "", "\x00",
    "未采用文字" * 500,
])
def test_discarded_wording_never_changes_program_title_or_facts(wording):
    before = copy.deepcopy(FACTS)
    item = {**ITEM, "title": wording, "text": wording}
    result = interpret(FACTS, provider({"items": [item]}))
    assert result["state"] == "READY"
    assert result["items"] == [{**ITEM, "title": "低氧预警次数", "text": "低氧预警次数：3 次"}]
    assert FACTS == before


def test_negated_diagnosis_does_not_reject_a_supported_missing_data_selection():
    item = {**ITEM, "title": "资料缺项，不能确诊", "text": "资料不足，不能确诊或建议用药。",
            "kind": "MISSING_DATA", "evidence_ids": ["missing"]}
    result = interpret(FACTS, provider({"items": [item]}))
    assert result["state"] == "READY"
    assert result["items"] == [{**item, "title": "连续采样", "text": "连续采样：资料不足"}]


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
    result = interpret(FACTS, provider({"items": [item]}))
    assert result["state"] == "READY"
    assert result["items"][0]["text"] == (
        "低氧预警次数：3 次；连续采样：资料不足。上述资料可能存在关联，需核查；这些资料不能确定原因。"
    )


@pytest.mark.parametrize("fabricated", ["鱼已感染病毒并全部死亡", "昨夜暴雨", "鱼种确定为草鱼",
                                        "低氧导致死亡", "建议投药99公斤", "确认全部合格并保证安全"])
def test_association_cannot_add_uncited_facts_even_with_qualifier(fabricated):
    item = {**ITEM, "kind": "ASSOCIATION", "text": "可能相关，但" + fabricated + "，需核查。",
            "evidence_ids": ["oxygen9", "missing"]}
    result = interpret(FACTS, provider({"items": [item]}))
    assert result["state"] == "READY"
    assert fabricated not in result["items"][0]["text"]
    assert result["items"][0]["text"].startswith("低氧预警次数：3 次；连续采样：资料不足")
    assert "不能确定原因" in result["items"][0]["text"]


def test_rebuilt_items_remain_valid_with_long_frozen_evidence_and_cautious_wording():
    facts = [{"id": "missing", "label": "冻结资料" * 30,
              "value": "资料不足，不能确诊。" + "需要继续核查。" * 220}]
    item = {**ITEM, "kind": "MISSING_DATA", "evidence_ids": ["missing"]}
    rebuilt = validate_items({"items": [item]}, facts)
    assert len(rebuilt[0]["title"]) > 100 and len(rebuilt[0]["text"]) > 1400
    assert rebuilt == [{**item, "title": facts[0]["label"],
                        "text": facts[0]["label"] + "：" + facts[0]["value"]}]
    assert validate_items({"items": rebuilt}, facts) == rebuilt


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


@pytest.mark.parametrize("model", ["qwen3-vl-plus", "qwen3.8-flash"])
def test_wire_discards_benign_negation_without_changing_request_or_formal_text(tmp_path, model):
    item = {**ITEM, "title": "资料不足，不能确诊", "text": "不能确诊、不能用药，也不能保证安全。",
            "kind": "MISSING_DATA", "evidence_ids": ["missing"]}
    calls = []
    def transport(url, key, body, timeout):
        calls.append(json.loads(body))
        return wire(json.dumps({"items": [item]}, ensure_ascii=False))
    p = BailianReportAnalysis(**{**config(tmp_path), "model": model}, transport=transport)
    result = interpret(FACTS, p)
    assert len(calls) == 1 and calls[0]["model"] == model
    assert result["state"] == "READY" and result["prompt_version"] == "FARM_REPORT_INTERPRETATION_1"
    assert result["items"] == [{**item, "title": "连续采样", "text": "连续采样：资料不足"}]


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


@pytest.mark.parametrize("upstream,code,stage,reason", [
    ("POND_MAP_PROVIDER_AUTH_FAILED", "PROVIDER_AUTH_FAILED", "PROVIDER", "认证未通过"),
    ("POND_MAP_PROVIDER_RATE_LIMITED", "PROVIDER_RATE_LIMITED", "PROVIDER", "请求受限"),
    ("POND_MAP_PROVIDER_TIMEOUT", "PROVIDER_TIMEOUT", "PROVIDER", "请求超时"),
    ("POND_MAP_PROVIDER_RESULT_UNKNOWN", "PROVIDER_RESULT_UNKNOWN", "PROVIDER", "尚未确认"),
    ("POND_MAP_RESPONSE_TOO_LARGE", "RESPONSE_TOO_LARGE", "RESPONSE", "大小限制"),
    ("POND_MAP_RESULT_INVALID", "PROVIDER_RESULT_INVALID", "PROVIDER", "请求或响应"),
    ("secret-unrecognized-upstream", "PROVIDER_RESULT_UNKNOWN", "PROVIDER", "尚未确认"),
])
def test_provider_failures_keep_safe_categories_and_one_attempt(tmp_path, capsys, upstream, code, stage, reason):
    from huahai_iot_farm.pond_map_provider import PondMapProviderError

    calls = []
    def transport(*args):
        calls.append(True)
        raise PondMapProviderError(upstream, attempt_started=True)

    result = interpret(FACTS, BailianReportAnalysis(**config(tmp_path), transport=transport))
    assert len(calls) == 1 and result["state"] == "REJECTED"
    assert (result["error_code"], result["stage"]) == (code, stage)
    assert reason in result["reason"] and "证据校验" not in result["reason"]
    assert "secret" not in json.dumps(result) and "test-private-value" not in json.dumps(result)
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("missing,state", [(False, "REJECTED"), (True, "FAILED")])
def test_unavailable_key_is_identified_before_transport(tmp_path, missing, state):
    cfg = config(tmp_path)
    if missing:
        cfg["key_file"].unlink()
    else:
        cfg["key_file"].chmod(0o644)
    p = BailianReportAnalysis(**cfg, transport=lambda *args: pytest.fail("无可用凭据不得外呼"))
    result = interpret(FACTS, p)
    assert result["state"] == state
    assert (result["error_code"], result["stage"]) == ("PROVIDER_TOKEN_UNAVAILABLE", "CREDENTIAL")
    assert "凭据暂不可用" in result["reason"] and "test-private-value" not in json.dumps(result)


@pytest.mark.parametrize("response,code,stage", [
    (b'{"choices":[],"choices":[]}', "RESPONSE_JSON_INVALID", "RESPONSE"),
    (b'private-response-not-json', "RESPONSE_JSON_INVALID", "RESPONSE"),
    (b'{"error":{"message":"private-response-secret"}}', "RESPONSE_SCHEMA_INVALID", "RESPONSE"),
    (wire(finish_reason="length"), "RESPONSE_INCOMPLETE", "RESPONSE"),
    (wire(message={"role": "assistant", "content": "{}", "tool_calls": [{}]}), "RESPONSE_SCHEMA_INVALID", "RESPONSE"),
    (b'x' * 64001, "RESPONSE_TOO_LARGE", "RESPONSE"),
    ("not-bytes-private-response", "RESPONSE_SCHEMA_INVALID", "RESPONSE"),
    (wire('{"items":[],"items":[]}'), "OUTPUT_JSON_INVALID", "OUTPUT"),
    (wire('{"private-response-secret":[]}'), "OUTPUT_SCHEMA_INVALID", "OUTPUT"),
    (wire('{"items":[{}]}'), "OUTPUT_SCHEMA_INVALID", "OUTPUT"),
])
def test_response_categories_do_not_store_response_content(tmp_path, response, code, stage):
    calls = []
    def transport(*args):
        calls.append(True)
        return response
    result = interpret(FACTS, BailianReportAnalysis(**config(tmp_path), transport=transport))
    assert len(calls) == 1 and result["state"] == "REJECTED"
    assert (result["error_code"], result["stage"]) == (code, stage)
    assert "private-response" not in json.dumps(result)


@pytest.mark.parametrize("change,code", [
    ({"kind": []}, "OUTPUT_SCHEMA_INVALID"),
    ({"title": 1}, "OUTPUT_SCHEMA_INVALID"),
    ({"text": None}, "OUTPUT_SCHEMA_INVALID"),
    ({"evidence_ids": ["other"]}, "EVIDENCE_REFERENCE_INVALID"),
    ({"kind": "ASSOCIATION"}, "ASSOCIATION_UNCERTAIN_REQUIRED"),
    ({"kind": "ASSOCIATION", "text": "可能有关联，需核查。"}, "EVIDENCE_REFERENCE_INVALID"),
    ({"kind": "MISSING_DATA", "text": "缺少采样资料。"}, "MISSING_DATA_UNSUPPORTED"),
])
def test_output_and_evidence_rejections_remain_specific(change, code):
    result = interpret(FACTS, provider({"items": [{**ITEM, **change}]}))
    assert result["state"] == "REJECTED" and result["items"] == []
    assert result["error_code"] == code
    assert result["stage"] == ("OUTPUT" if code == "OUTPUT_SCHEMA_INVALID" else "EVIDENCE")


@pytest.mark.parametrize("error,state,code", [
    (TimeoutError("private-exception-secret"), "FAILED", "PROVIDER_TIMEOUT"),
    (RuntimeError("private-exception-secret"), "FAILED", "EXECUTION_FAILED"),
    (ValueError("private-exception-secret"), "REJECTED", "EXECUTION_INVALID"),
])
def test_unclassified_errors_never_expose_exception_text(error, state, code):
    def analyze(_):
        raise error
    result = interpret(FACTS, SimpleNamespace(analyze=analyze))
    assert result["state"] == state and result["error_code"] == code
    assert "private-exception" not in json.dumps(result)


@pytest.mark.parametrize("reason,code", [
    ("NOT_ENTITLED", "AI_NOT_ENTITLED"), ("EXPIRED", "AI_EXPIRED"), ("QUOTA_EXHAUSTED", "AI_QUOTA_EXHAUSTED"),
])
def test_billing_denial_keeps_report_with_specific_reason(reason, code):
    from huahai_billing.meter import BillingDenied

    def analyze(_):
        raise BillingDenied(reason)
    result = interpret(FACTS, SimpleNamespace(analyze=analyze))
    assert result["state"] == "REJECTED" and result["error_code"] == code and result["items"] == []
    assert result["stage"] == "BILLING" and result["reason"].endswith("程序分析已保留")
