import hashlib
import io
import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from PIL import Image
from reportlab.pdfgen.canvas import Canvas

from huahai_iot_farm import lab_document_provider as provider
from huahai_iot_farm.lab_document_evidence import EXTRACTOR_VERSION

ENDPOINT = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"


def adapter(**kwargs):
    return provider.LabDocumentVisionProvider(
        endpoint=ENDPOINT, allowed_origin="https://dashscope.aliyuncs.com", model="qwen3-vl-plus",
        key_file="/never-read-real-key", approved=True, **kwargs,
    )


def test_missing_https_roots_blocks_before_key_or_request(prepared, monkeypatch):
    monkeypatch.setattr(provider.ssl, "create_default_context", lambda: SimpleNamespace(
        cert_store_stats=lambda: {"x509_ca": 0},
    ))
    p = adapter(token_loader=lambda _: pytest.fail("缺证书不能读取密钥"),
                transport=lambda *_: pytest.fail("缺证书不能发送"))
    with pytest.raises(provider.LabVisionError, match="可信根证书") as caught:
        p._prepare_transmission(prepared)
    assert caught.value.attempt_started is False and caught.value.retryable is True


@pytest.mark.parametrize("label", ["样品编号", "样本编号"])
def test_table_sample_number_keeps_cell_quote_and_institution_alias(prepared, label):
    cell = field(label, "YS401")
    cell["quote"] = "YS401"
    output = payload(prepared, fields=[field("机构名称", "本地模拟检测机构"), cell])
    p = adapter(token_loader=lambda _: "synthetic", transport=lambda *_: wire(output))
    candidate = p.extract(prepared)["candidates"][0]
    assert candidate["fields"]["sample.sample_number"] == "YS401"
    assert candidate["fields"]["sample.institution"] == "本地模拟检测机构"
    assert candidate["evidence"]["sample.sample_number"][0]["quote"] == "YS401"


def test_other_label_or_multiple_numbers_cannot_become_a_sample_number(prepared):
    for raw, quote in [("YS401", "报告编号：YS401"), ("YS401 YS402", "YS401 YS402")]:
        item = field("样品编号", raw)
        item["quote"] = quote
        output = payload(prepared, fields=[item])
        p = adapter(token_loader=lambda _: "synthetic", transport=lambda *_, response=output: wire(response))
        assert "sample.sample_number" not in p.extract(prepared)["candidates"][0]["fields"]


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    path = tmp_path_factory.mktemp("synthetic-lab-visual") / "original"
    buffer = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(buffer, format="PNG")
    raw = buffer.getvalue()
    path.write_bytes(raw)
    evidence = {
        "extractor_version": EXTRACTOR_VERSION, "state": "VISUAL_REQUIRED", "page_count": 1,
        "source": {
            "sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw), "content_type": "image/png",
        },
        "pages": [{"page_no": 1, "needs_visual_extraction": True}],
    }
    return adapter().prepare(path, evidence)


def field(label, raw):
    return {"label": label, "raw": raw, "quote": label + "：" + raw, "readable": True}


def result(raw="<0.01", **kwargs):
    row = {"name": "合成项目", "result": raw, "unit": "mg/kg", "method": "合成法",
           "lod": "0.001", "loq": "0.003", "analyte_form": None,
           "quote": f"合成项目 {raw} mg/kg 合成法 LOD0.001 LOQ0.003", "readable": True}
    return {**row, **kwargs}


def payload(prepared, fields=None, results=None):
    return {"views": [{"view_ref": prepared.pages[0].view_ref, "samples": [{
        "fields": fields if fields is not None else [field("样品编号", "S01")],
        "results": results if results is not None else [result()],
    }]}]}


def wire(output, **choice):
    return json.dumps({"choices": [{"index": 0, "finish_reason": "stop", "message": {
        "role": "assistant", "content": json.dumps(output, ensure_ascii=False),
    }, **choice}]}).encode()


def test_prepare_is_key_and_network_free_and_deterministic(prepared, monkeypatch):
    assert len(prepared.cache_profile) == len(prepared.input_sha256) == 64
    assert "body=" not in repr(prepared) and "pages=" not in repr(prepared)
    body = json.loads(prepared.body)
    assert body["stream"] is False and body["enable_thinking"] is False
    assert body["model"] == "qwen3-vl-plus"
    assert all("http" not in part.get("image_url", {}).get("url", "")
               for part in body["messages"][0]["content"])
    assert "never-read-real-key" not in prepared.body.decode()


def test_transmission_preflight_reads_key_once_without_transport_or_exposing_secret(prepared):
    calls = []
    def loader(path):
        calls.append("key")
        return "synthetic-secret-not-for-logs"

    p = adapter(token_loader=loader, transport=lambda *_: pytest.fail("前置准备不可发送"))
    ready = p._prepare_transmission(prepared)
    assert calls == ["key"] and ready.prepared is prepared and ready.provider is p
    assert ready.endpoint == ENDPOINT and ready.token == "synthetic-secret-not-for-logs"
    assert "synthetic-secret-not-for-logs" not in repr(ready) and "image/jpeg" not in repr(ready)


def test_transmission_preflight_refuses_changed_request_before_key_or_network(prepared):
    p = adapter(token_loader=lambda *_: pytest.fail("无效请求不得读取密钥"),
                transport=lambda *_: pytest.fail("无效请求不得发送"))
    altered = replace(prepared, body=prepared.body + b" ")
    with pytest.raises(provider.LabVisionError) as caught:
        p._prepare_transmission(altered)
    assert caught.value.attempt_started is False
    with pytest.raises(provider.LabVisionError) as mismatch:
        p._prepare_transmission(prepared, expected_source_sha256="0" * 64)
    assert mismatch.value.attempt_started is False


@pytest.mark.parametrize("loaded", [None, "", "contains space", "bad\nkey"])
def test_transmission_preflight_rejects_invalid_key_without_network(prepared, loaded):
    p = adapter(token_loader=lambda *_: loaded, transport=lambda *_: pytest.fail("无效密钥不得发送"))
    with pytest.raises(provider.LabVisionError) as caught:
        p._prepare_transmission(prepared)
    assert caught.value.attempt_started is False and "bad" not in str(caught.value)


def test_default_off_and_independent_purpose_approval_never_load_key_or_transport():
    calls = []
    env = {"HUAI_SENSOR_VISION_ENABLED": "true", "HUAI_SENSOR_VISION_API": "bailian",
           "HUAI_SENSOR_VISION_ENDPOINT": ENDPOINT, "HUAI_SENSOR_VISION_ALLOWED_ORIGIN": "https://dashscope.aliyuncs.com",
           "HUAI_SENSOR_VISION_MODEL": "qwen3-vl-plus", "HUAI_SENSOR_VISION_KEY_FILE": "/not-read"}
    def loader(*args):
        calls.append("key")

    def transport(*args):
        calls.append("network")

    def build():
        return provider.build_lab_document_provider_from_env(
            environ=env, token_loader=loader, transport=transport,
        )

    assert build() is None
    env["HUAI_FARM_LAB_VISION_ENABLED"] = "true"
    assert build() is None
    env["HUAI_FARM_LAB_EXTERNAL_PROCESSING_APPROVED"] = "true"
    assert build()
    assert calls == []


def test_profile_binds_semantic_configuration_not_key_path():
    a = adapter()
    b = provider.LabDocumentVisionProvider(endpoint=ENDPOINT, allowed_origin="https://dashscope.aliyuncs.com",
        model="qwen3-vl-plus", key_file="/another-protected-key", approved=True)
    c = provider.LabDocumentVisionProvider(endpoint=ENDPOINT, allowed_origin="https://dashscope.aliyuncs.com",
        model="qwen3.8-flash", key_file="/same-key", approved=True)
    assert a.cache_profile == b.cache_profile != c.cache_profile


@pytest.mark.parametrize("changes", [
    {"endpoint": "http://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"},
    {"allowed_origin": "https://another.example"}, {"model": "unapproved-model"}, {"approved": False},
])
def test_invalid_configuration_has_safe_chinese_error_without_loading_key(changes):
    settings = {"endpoint": ENDPOINT, "allowed_origin": "https://dashscope.aliyuncs.com",
                "model": "qwen3-vl-plus", "key_file": "/not-read", "approved": True,
                "token_loader": lambda _: pytest.fail("must not read key")}
    with pytest.raises(provider.LabVisionError, match="配置无效") as caught:
        provider.LabDocumentVisionProvider(**{**settings, **changes})
    assert caught.value.attempt_started is False


def test_single_call_preserves_literal_results_physical_page_and_visual_evidence(prepared):
    calls = []
    output = payload(prepared, results=[result(), result("ND"), result("0")])
    before = deepcopy(output)
    p = adapter(token_loader=lambda path: "synthetic-not-a-key",
                transport=lambda *args: calls.append(args) or wire(output))
    got = p.extract(prepared)
    assert len(calls) == 1 and calls[0][0] == ENDPOINT and calls[0][2] == prepared.body
    candidate = got["candidates"][0]
    assert candidate["fields"]["sample.sample_number"] == "S01"
    assert [(row["qualifier"], row["value"]) for row in candidate["fields"]["results"]] == [
        ("LT", "0.01"), ("NOT_DETECTED", None), ("VALUE", "0"),
    ]
    assert all(ref["basis"] == "VISUAL" and ref["bbox"] is None and ref["page_no"] == 1
               for refs in candidate["evidence"].values() for ref in refs)
    assert output == before and not any("unit_id" in key for key in candidate["fields"])


@pytest.mark.parametrize("bad", [
    "missing", "foreign_view", "page_no", "bbox", "inferred_scope", "quote", "type",
])
def test_model_page_coordinates_and_unproven_values_are_not_accepted(prepared, bad):
    output = payload(prepared)
    if bad == "missing":
        output["views"] = []
    elif bad == "foreign_view":
        output["views"][0]["view_ref"] = "view:wrong"
    elif bad in {"page_no", "bbox"}:
        output["views"][0][bad] = 9
    elif bad == "inferred_scope":
        output["views"][0]["samples"][0]["fields"].append(field("塘编号", "A1"))
    elif bad == "quote":
        output["views"][0]["samples"][0]["results"][0]["quote"] = "standard limit only"
    else:
        output["views"][0]["samples"][0]["results"][0]["result"] = 0
    calls = []
    p = adapter(token_loader=lambda _: "synthetic", transport=lambda *args: calls.append(1) or wire(output))
    with pytest.raises(provider.LabVisionError) as caught:
        p.extract(prepared)
    assert caught.value.attempt_started is True and len(calls) == 1


@pytest.mark.parametrize("raw", [b"not-json", b"{}", b'{"choices":[],"choices":[]}', b'{"error":"x"}'])
def test_malformed_response_is_unknown_and_never_internally_retried(prepared, raw):
    calls = []
    p = adapter(token_loader=lambda _: "synthetic", transport=lambda *args: calls.append(1) or raw)
    with pytest.raises(provider.LabVisionError) as caught:
        p.extract(prepared)
    assert caught.value.attempt_started and calls == [1]


def test_transport_timeout_occurs_only_once_and_never_exposes_vendor_message(prepared):
    calls = []

    def timeout(*args):
        calls.append(1)
        raise TimeoutError("synthetic sensitive provider details")

    p = adapter(token_loader=lambda _: "synthetic", transport=timeout)
    with pytest.raises(provider.LabVisionError, match="不会自动重发") as caught:
        p.extract(prepared)
    assert caught.value.attempt_started and "sensitive" not in str(caught.value) and calls == [1]


def test_key_failure_is_preflight_and_never_calls_transport(prepared):
    def unavailable(_):
        raise OSError("synthetic private path must not escape")

    p = adapter(token_loader=unavailable, transport=lambda *a: pytest.fail("no request"))
    with pytest.raises(provider.LabVisionError, match="密钥暂不可用") as caught:
        p.extract(prepared)
    assert caught.value.attempt_started is False and "private" not in str(caught.value)


def test_multiple_server_views_are_one_request_and_all_response_slots_are_required(tmp_path):
    buffer = io.BytesIO()
    canvas = Canvas(buffer, pagesize=(100, 100))
    for number in range(3):
        canvas.drawString(10, 10, str(number))
        canvas.showPage()
    canvas.save()
    raw = buffer.getvalue()
    path = tmp_path / "synthetic-three-pages"
    path.write_bytes(raw)
    evidence = {
        "extractor_version": EXTRACTOR_VERSION, "state": "VISUAL_REQUIRED", "page_count": 3,
        "source": {"sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw),
                   "content_type": "application/pdf"},
        "pages": [{"page_no": n, "needs_visual_extraction": n != 2} for n in range(1, 4)],
    }
    multi = adapter().prepare(path, evidence)
    view_ref = multi.pages[1].view_ref
    output = payload(multi)
    output["views"].append({"view_ref": view_ref, "samples": [{
        "fields": [field("样品编号", "S03")], "results": [result("ND")],
    }]})
    calls = []
    p = adapter(token_loader=lambda _: "synthetic", transport=lambda *a: calls.append(1) or wire(output))
    got = p.extract(multi)
    assert calls == [1]
    assert [row["fields"]["results"][0]["page"] for row in got["candidates"]] == [1, 3]
    content = json.loads(multi.body)["messages"][0]["content"]
    assert sum(part["type"] == "image_url" for part in content) == 2
    assert path.read_bytes() == raw


@pytest.mark.parametrize("mutation", ["body", "page", "profile"])
def test_prepared_body_and_server_mapping_cannot_change_after_durable_mark(prepared, mutation):
    if mutation == "body":
        altered = replace(prepared, body=prepared.body + b" ")
    elif mutation == "page":
        altered = replace(prepared, pages=(replace(prepared.pages[0], page_no=3),))
    else:
        altered = replace(prepared, cache_profile="different")
    p = adapter(token_loader=lambda _: pytest.fail("must reject before key"),
                transport=lambda *a: pytest.fail("must reject before network"))
    with pytest.raises(provider.LabVisionError) as caught:
        p.extract(altered)
    assert caught.value.attempt_started is False


def test_unknown_values_and_multi_sample_fields_stay_separate(prepared):
    output = payload(prepared, fields=[field("采样日期", "2026-10-29 to 31")], results=[result("<LOD")])
    output["views"][0]["samples"].append({"fields": [field("样品编号", "S02")], "results": [result("ND")]})
    got = adapter(token_loader=lambda _: "synthetic", transport=lambda *a: wire(output)).extract(prepared)
    assert len(got["candidates"]) == 2
    assert "sample.sample_date" not in got["candidates"][0]["fields"]
    assert got["candidates"][0]["fields"]["results"][0]["value"] is None
    assert "sample.sample_number" not in got["candidates"][0]["fields"]
    assert got["candidates"][1]["fields"]["sample.sample_number"] == "S02"


def test_unreadable_page_keeps_explicit_issue_not_fabricated_zero(prepared):
    output = {"views": [{"view_ref": prepared.pages[0].view_ref, "samples": []}]}
    got = adapter(token_loader=lambda _: "synthetic", transport=lambda *a: wire(output)).extract(prepared)
    assert got["candidates"] == [] and "无法可靠读取" in got["issues"][0]


@pytest.mark.parametrize("raw,unit,quote", [
    ("8", "mg/kg", "合成项目 18 mg/kg"),
    ("8", "g/kg", "合成项目 8 mg/kg"),
    ("0.01", "mg/kg", "合成项目 <0.01 mg/kg"),
])
def test_quote_numeric_qualifier_and_unit_tokens_cannot_be_partial_substrings(prepared, raw, unit, quote):
    output = payload(prepared, results=[result(raw, unit=unit, lod=None, loq=None, method=None, quote=quote)])
    got = adapter(token_loader=lambda _: "synthetic", transport=lambda *a: wire(output)).extract(prepared)
    assert "results" not in got["candidates"][0]["fields"]
    assert any("原文" in message for message in got["issues"])


def test_both_date_precisions_never_return_a_domain_invalid_candidate_or_drop_valid_results(prepared):
    output = payload(prepared, fields=[field("样品编号", "S01"), field("采样日期", "2026-10-29"),
                                      field("采样时间", "2026-10-29T08:30:00+08:00")])
    got = adapter(token_loader=lambda _: "synthetic", transport=lambda *a: wire(output)).extract(prepared)
    fields = got["candidates"][0]["fields"]
    assert "sample.sampled_at" not in fields and "sample.sample_date" not in fields
    assert fields["results"][0]["qualifier"] == "LT" and fields["results"][0]["value"] == "0.01"
    assert any("日期精度" in message for message in got["issues"])


@pytest.mark.parametrize("raw,unit,qualifier", [
    ("0", "mg/kg", "VALUE"), ("ND", "mg/kg", "NOT_DETECTED"),
    ("<0.01", "mg/kg", "LT"), ("≤ 0.01", "µg/kg", "LE"),
])
def test_complete_measurement_tokens_preserve_literal_qualifier_and_unit(prepared, raw, unit, qualifier):
    output = payload(prepared, results=[result(raw, unit=unit, method=None, lod=None, loq=None,
                                              quote=f"合成项目 {raw}{unit}")])
    got = adapter(token_loader=lambda _: "synthetic", transport=lambda *a: wire(output)).extract(prepared)
    row = got["candidates"][0]["fields"]["results"][0]
    assert row["qualifier"] == qualifier and row["unit"] == unit and row["raw_result"] == raw


def test_multiple_measurements_in_one_quote_are_not_used_to_guess_the_result(prepared):
    output = payload(prepared, results=[result("8", method=None, lod=None, loq=None,
                                              quote="合成项目 18 mg/kg；标准 8 mg/kg")])
    got = adapter(token_loader=lambda _: "synthetic", transport=lambda *a: wire(output)).extract(prepared)
    assert "results" not in got["candidates"][0]["fields"] and got["issues"]


def test_partial_sample_number_and_method_words_are_not_substring_evidence(prepared):
    source_field = field("样品编号", "S1")
    source_field["quote"] = "样品编号：S12"
    output = payload(prepared, fields=[source_field], results=[result(
        "8", method="合成法", lod=None, loq=None, quote="合成项目 8 mg/kg 合成法新版",
    )])
    got = adapter(token_loader=lambda _: "synthetic", transport=lambda *a: wire(output)).extract(prepared)
    assert got["candidates"] == [] and got["issues"]


def test_complete_single_field_quote_does_not_require_inventing_a_colon(prepared):
    item = field("样品编号", "S12")
    item["quote"] = "样品编号 S12"
    output = payload(prepared, fields=[item])
    got = adapter(token_loader=lambda _: "synthetic", transport=lambda *a: wire(output)).extract(prepared)
    assert got["candidates"][0]["fields"]["sample.sample_number"] == "S12"


def test_new_profile_cannot_reuse_old_prepared_or_normalized_result_cache(prepared, monkeypatch):
    current = adapter().cache_profile
    monkeypatch.setattr(provider, "PROCESSING_VERSION", "LAB_VISUAL_FIELDS_V1")
    old = adapter(token_loader=lambda _: pytest.fail("old profile must not send"))
    assert old.cache_profile != current
    with pytest.raises(provider.LabVisionError) as caught:
        old.extract(prepared)
    assert caught.value.attempt_started is False


def local_profile_change(prepared, monkeypatch):
    from pathlib import Path

    monkeypatch.setattr(provider, "render_visual_pages", lambda *_: prepared.pages)
    original = adapter()
    evidence = {"source": {"sha256": prepared.source_sha256}}
    first = original.prepare(Path("/synthetic-not-read"), evidence)
    monkeypatch.setattr(provider, "PROCESSING_VERSION", "LOCAL_NORMALIZER_ONLY_CHANGED")
    current = adapter()
    second = current.prepare(Path("/synthetic-not-read"), evidence)
    return original, first, current, second


def test_local_normalizer_upgrade_does_not_repeat_same_wire_unknown_attempt(prepared, monkeypatch):
    from uuid import UUID

    from test_lab_documents_v2 import MemoryTx, create, editable, request
    from test_lab_extraction_jobs import claimed

    from huahai_iot_farm import lab_documents as documents

    first_provider, first, second_provider, second = local_profile_change(prepared, monkeypatch)
    assert first.body == second.body and first_provider.cache_profile != second_provider.cache_profile
    tx = MemoryTx()
    saved, version, asset = create(tx)
    job, token = claimed(tx, saved)
    first_marker = getattr(first_provider, "request_profile", first_provider.cache_profile)
    second_marker = getattr(second_provider, "request_profile", second_provider.cache_profile)
    assert documents.mark_model_attempt(
        tx, job, token, first.input_sha256, first_marker,
    )["decision"] == "CALL"
    next_save = documents.save_v2(tx, request(asset, editable(version), 1), UUID(saved["document_id"]),
                                  extractor_profile="NEW_LOCAL_SOURCE_PROFILE")
    next_job, next_token = claimed(tx, next_save)
    decision = documents.mark_model_attempt(tx, next_job, next_token, second.input_sha256, second_marker)
    assert decision["decision"] == "UNKNOWN_STOP"
    assert sum(row["model_attempted_at"] is not None for row in tx.jobs.values()) == 1


def test_success_cache_keeps_raw_and_current_normalizer_ignores_old_candidates(prepared, monkeypatch):
    calls = []
    original, first, current, second = local_profile_change(prepared, monkeypatch)
    original.token_loader = lambda _: "synthetic"
    original.transport = lambda *a: calls.append(1) or wire(payload(first))
    saved = original.extract(first)
    assert "transcription" in saved
    saved["candidates"][0]["fields"]["results"][0]["value"] = "999"
    current.token_loader = lambda _: pytest.fail("cached read cannot load a key")
    current.transport = lambda *a: pytest.fail("cached read cannot send")
    got = current.read_cached(second, saved)
    assert got["candidates"][0]["fields"]["results"][0]["value"] == "0.01"
    assert set(got) == {"candidates", "issues"} and calls == [1]


@pytest.mark.parametrize("mutation", ["missing_raw", "foreign_request", "foreign_input", "oversized"])
def test_unusable_cache_is_rejected_without_sending_or_loading_a_key(prepared, mutation):
    p = adapter(token_loader=lambda _: "synthetic", transport=lambda *a: wire(payload(prepared)))
    cached = p.extract(prepared)
    if mutation == "missing_raw":
        cached.pop("transcription")
    elif mutation == "foreign_request":
        cached["transcription"]["request_profile"] = "foreign-endpoint"
    elif mutation == "foreign_input":
        cached["transcription"]["input_sha256"] = "0" * 64
    else:
        cached["transcription"]["content"] = "x" * (provider.MAX_RESPONSE_BYTES + 1)
    p.token_loader = lambda _: pytest.fail("cache failure must not read key")
    p.transport = lambda *a: pytest.fail("cache failure must not send")
    with pytest.raises(provider.LabVisionError, match="不会重复发送") as caught:
        p.read_cached(prepared, cached)
    assert caught.value.attempt_started is False
