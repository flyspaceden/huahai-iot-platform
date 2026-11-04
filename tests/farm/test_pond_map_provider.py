"""塘图候选边界；仅合成图片/凭据与模拟传输，不外呼或访问数据库。"""

import base64
import hashlib
import io
import json
import ssl
import traceback
from decimal import Decimal
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, ProxyHandler

import pytest
from pydantic import ValidationError

from huahai_iot_farm import pond_map_provider as pm

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGT6DwABCwED3mXKHwAAAABJRU5ErkJggg=="
)
SHA = hashlib.sha256(PNG).hexdigest()
TOKEN = "synthetic-pond-map-token-not-a-real-key"
ENDPOINTS = {
    "responses": "https://api.openai.com/v1/responses",
    "bailian": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
}


def item(**changes):
    return {
        "code_text": "0034",
        "area_text": "24.500亩",
        "area_value": "24.500",
        "area_unit": "亩",
        "bbox": [0.1, 0.2, 0.3, 0.4],
        "readable": True,
        "source_text": "0034 24.500亩",
        "uncertainties": [],
        **changes,
    }


def envelope(api, payload=None):
    default = ({"regions": [{"crop_id": 1, "scan_status": "COMPLETE", "items": [item()],
                             "uncertainties": []}], "uncertainties": []}
               if api == "bailian" else {"items": [item()], "uncertainties": []})
    text = json.dumps(payload if payload is not None else default)
    if api == "responses":
        return {
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": text}],
                }
            ],
        }
    return {
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {
                    "role": "assistant",
                    "content": text,
                },
            }
        ]
    }


def provider(tmp_path, *, api="responses", payload=None, response=None, transport=None, **changes):
    key = tmp_path / "synthetic-key"
    key.write_text(TOKEN)
    key.chmod(0o600)
    calls = []

    def record(endpoint, token, body, timeout):
        calls.append((endpoint, token, json.loads(body), timeout))
        return json.dumps(response if response is not None else envelope(api, payload)).encode()

    endpoint = ENDPOINTS.get(api, ENDPOINTS["responses"])
    options = {
        "api": api,
        "endpoint": endpoint,
        "allowed_origin": endpoint.split("/", 3)[0] + "//" + endpoint.split("/", 3)[2],
        "model": "explicit-test-model" if api == "responses" else "qwen3.8-flash",
        "key_file": key,
        "approved": True,
        "transport": transport or record,
        **changes,
    }
    return pm.PondMapVisionProvider(**options), calls, key


def extract(adapter, marker=lambda: None, **changes):
    return adapter.extract(
        **{
            "content": PNG,
            "content_type": "image/png",
            "sha256": SHA,
            "on_attempt_started": marker,
            **changes,
        }
    )


def error(call, code, started):
    with pytest.raises(pm.PondMapProviderError) as caught:
        call()
    assert (caught.value.code, caught.value.attempt_started) == (code, started)
    assert TOKEN not in str(caught.value) and base64.b64encode(PNG).decode() not in str(caught.value)
    return caught.value


@pytest.mark.parametrize("api", ["responses", "bailian"])
def test_exact_bytes_wire_and_candidate_are_separate_from_database_authority(tmp_path, api):
    events = []
    adapter, calls, _ = provider(tmp_path, api=api)
    original = adapter.transport

    def send(*args):
        events.append("HTTP")
        return original(*args)

    adapter.transport = send
    result = extract(adapter, lambda: events.append("durable-mark"))
    assert events == ["durable-mark", "HTTP"] and len(calls) == 1
    assert result.image_sha256 == SHA and result.processing_version == pm.PROCESSING_VERSION
    row = result.items[0]
    assert row.code_text == "0034" and row.area_text == "24.500亩"
    assert row.area_value == Decimal("24.500") and row.area_value.as_tuple().exponent == -3
    assert row.model_dump(mode="json")["area_value"] == "24.500"
    assert row.bbox == (0.1, 0.2, 0.3, 0.4) and row.uncertainties == ()
    with pytest.raises(ValidationError):
        row.code_text = "35"
    endpoint, token, body, timeout = calls[0]
    assert endpoint == ENDPOINTS[api] and token == TOKEN
    assert timeout == (600.0 if api == "bailian" else 180.0)
    assert TOKEN not in repr(result) and TOKEN not in json.dumps(body)
    assert "tools" not in body
    if api == "responses":
        assert body["store"] is False and body["instructions"] == pm.PROMPT
        assert body["max_output_tokens"] == 32768
        image_url = body["input"][0]["content"][0]["image_url"]
    else:
        assert body["enable_thinking"] is False and body["stream"] is True
        assert body["stream_options"] == {"include_usage": True}
        assert body["temperature"] == 0 and "top_p" not in body
        assert body["max_completion_tokens"] == 32768
        assert body["messages"][0]["role"] == "system" and body["vl_high_resolution_images"] is True
        user = next(message for message in body["messages"] if message["role"] == "user")
        assert pm.PROMPT not in user["content"][0]["text"]
        assert "regions/uncertainties" in user["content"][0]["text"]
        image_url = user["content"][1]["image_url"]["url"]
    assert image_url == "data:image/png;base64," + base64.b64encode(PNG).decode()


@pytest.mark.parametrize(
    "changes",
    [
        {"content": "https://uploaded.example/image.png"},
        {"content": b""},
        {"content_type": "application/pdf"},
        {"content_type": "image/jpeg"},
        {"sha256": "0" * 64},
        {"sha256": SHA.upper()},
        {"content": b"\x89PNG\r\n\x1a\n" + b"x" * pm.MAX_IMAGE_BYTES},
        {"on_attempt_started": None},
    ],
)
def test_invalid_image_or_marker_never_reads_key_marks_or_calls(tmp_path, monkeypatch, changes):
    adapter, calls, _ = provider(tmp_path)
    marks = []
    monkeypatch.setattr(pm, "protected_model_key", lambda *_: pytest.fail("key read before image validation"))
    error(lambda: extract(adapter, lambda: marks.append(1), **changes), "POND_MAP_IMAGE_INVALID", False)
    assert calls == marks == []


@pytest.mark.parametrize(
    "changes",
    [
        {"approved": False},
        {"api": "other"},
        {"endpoint": "http://api.openai.com/v1/responses"},
        {"endpoint": "https://evil.example/v1/responses", "allowed_origin": "https://evil.example"},
        {"endpoint": ENDPOINTS["responses"] + "?token=untrusted"},
        {"endpoint": "https://api.openai.com:443/v1/responses"},
        {"endpoint": "https://api.openai.com\n/v1/responses"},
        {"endpoint": "https://user:pass@api.openai.com/v1/responses"},
        {"allowed_origin": "https://api.openai.com/another-path"},
        {"model": ""},
        {"key_file": "relative-key"},
        {"max_output_tokens": True},
        {"max_output_tokens": 1023},
        {"max_output_tokens": 32769},
        {"max_output_tokens": 32768.0},
        {"max_output_tokens": "32768"},
        {"max_output_tokens": 100_000},
    ],
)
def test_configuration_is_explicit_supported_and_network_free(tmp_path, monkeypatch, changes):
    monkeypatch.setattr(pm, "protected_model_key", lambda *_: pytest.fail("constructor must not read key"))
    with pytest.raises(ValueError, match="explicit supported"):
        provider(tmp_path, **changes)


def test_bailian_uses_only_existing_supported_hosts_models_and_token_field(tmp_path):
    endpoint = "https://test-workspace.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/chat/completions"
    adapter, calls, _ = provider(
        tmp_path,
        api="bailian",
        endpoint=endpoint,
        allowed_origin="https://test-workspace.cn-beijing.maas.aliyuncs.com",
        model="qwen3-vl-plus",
    )
    extract(adapter)
    assert calls[0][2]["max_tokens"] == 32768 and "max_completion_tokens" not in calls[0][2]
    with pytest.raises(ValueError):
        provider(tmp_path, api="bailian", model="unreviewed-model")
    with pytest.raises(ValueError):
        provider(
            tmp_path,
            api="bailian",
            endpoint="https://dashscope-intl.aliyuncs.com" + "/compatible-mode/v1/chat/completions",
            allowed_origin="https://dashscope-intl.aliyuncs.com",
        )


@pytest.mark.parametrize("model,field", [
    ("qwen3.8-flash", "max_completion_tokens"),
    ("qwen3-vl-plus", "max_tokens"),
])
@pytest.mark.parametrize("budget", [1024, 8192, 32768])
def test_bailian_budget_boundaries_keep_each_supported_models_wire_field(tmp_path, model, field, budget):
    adapter, calls, _ = provider(tmp_path, api="bailian", model=model, max_output_tokens=budget)
    extract(adapter)
    body = calls[0][2]
    assert body[field] == budget and calls[0][3] == 600.0
    assert len({"max_output_tokens", "max_completion_tokens", "max_tokens"} & body.keys()) == 1


def test_dense_map_result_keeps_all_candidates_within_existing_item_and_response_limits(tmp_path):
    rows = [item(code_text=f"{number:04d}", source_text=f"{number:04d} 24.500亩") for number in range(1, 201)]
    response = envelope("bailian", {"items": rows, "uncertainties": []})
    assert len(json.dumps(response).encode()) < pm.MAX_RESPONSE_BYTES
    adapter, calls, _ = provider(tmp_path, api="bailian", response=response)
    result = extract(adapter)
    assert [row.code_text for row in result.items] == [f"{number:04d}" for number in range(1, 201)]
    assert len(calls) == 1 and calls[0][2]["max_completion_tokens"] == 32768


@pytest.mark.parametrize("api", ["responses", "bailian"])
def test_bare_item_array_is_review_only_and_preserves_evidence(tmp_path, api):
    row = item(uncertainties=["LOCAL_BLUR"], **({"crop_id": 1} if api == "bailian" else {}))
    adapter, calls, _ = provider(tmp_path, api=api, response=envelope(api, [row]))
    result = extract(adapter)
    assert len(calls) == 1
    expected = ("GLOBAL_UNCERTAINTY_REQUIRES_REVIEW", "RESULT_FORMAT_REQUIRES_REVIEW",
                "CROP_COVERAGE_REQUIRES_REVIEW", pm.QUALITY_REVIEW_REQUIRED)
    assert result.uncertainties == (expected if api == "bailian" else ("RESULT_FORMAT_REQUIRES_REVIEW",))
    assert result.items[0].code_text == row["code_text"]
    assert result.items[0].area_value == Decimal(row["area_value"])
    assert result.items[0].source_text == row["source_text"]
    assert result.items[0].uncertainties == ("LOCAL_BLUR",)
    from huahai_iot_farm.pond_map_service import extraction_items

    saved = extraction_items(result)
    assert "RESULT_FORMAT_REQUIRES_REVIEW" in saved[0]["reason_codes"]
    assert "LOCAL_BLUR" in saved[0]["reason_codes"]
    if api == "bailian":
        assert result.scan_report["observations"][0]["local_bbox"] == row["bbox"]
        assert result.scan_report["observations"][0]["code_text"] == row["code_text"]


def test_bailian_self_reported_clear_result_cannot_qualify_for_automatic_creation(tmp_path):
    adapter, calls, _ = provider(tmp_path, api="bailian")
    result = extract(adapter)
    assert len(calls) == 1 and result.items[0].readable is True
    assert result.items[0].uncertainties == ()
    assert result.uncertainties == (pm.QUALITY_REVIEW_REQUIRED,)
    from huahai_iot_farm.pond_map_service import extraction_items

    saved = extraction_items(result)
    assert saved[0]["code_text"] == "0034" and saved[0]["area_value"] == "24.500"
    assert saved[0]["reason_codes"] == [pm.QUALITY_REVIEW_REQUIRED]


@pytest.mark.parametrize("payload", [[], ["not an item"], [item(area_value=24)], [item(extra="data")]])
def test_bare_array_recovery_never_accepts_empty_or_invalid_items(tmp_path, payload):
    adapter, calls, _ = provider(tmp_path, api="bailian", response=envelope("bailian", payload))
    error(lambda: extract(adapter), "POND_MAP_RESULT_INVALID", True)
    assert len(calls) == 1


def test_valid_jpeg_with_trailing_metadata_preserves_original_bytes_and_hash(tmp_path):
    from PIL import Image

    output = io.BytesIO()
    Image.new("RGB", (32, 24), "green").save(output, format="JPEG")
    content = output.getvalue() + bytes(range(24))
    checksum = hashlib.sha256(content).hexdigest()
    adapter, calls, _ = provider(tmp_path, api="bailian")
    marks = []
    result = adapter.extract(content=content, content_type="image/jpeg", sha256=checksum,
                             on_attempt_started=lambda: marks.append(1))
    assert result.image_sha256 == checksum and len(calls) == len(marks) == 1
    message = next(message for message in calls[0][2]["messages"] if message["role"] == "user")
    url = message["content"][1]["image_url"]["url"]
    assert base64.b64decode(url.split(",", 1)[1]) == content


@pytest.mark.parametrize("crop_id,valid", [(2, True), (None, False)])
def test_regional_request_uses_per_call_geometry_and_never_guesses_missing_crop(tmp_path, crop_id, valid):
    from PIL import Image

    image = io.BytesIO()
    Image.new("RGB", (512, 400), "green").save(image, format="PNG")
    source = image.getvalue()
    adapter, calls, _ = provider(tmp_path, api="bailian", payload={
        "items": [item(code_text="0034#", crop_id=crop_id)], "uncertainties": []
    })
    result = adapter.extract(content=source, content_type="image/png",
                             sha256=hashlib.sha256(source).hexdigest(), on_attempt_started=lambda: None)
    assert len(calls) == 1 and result.image_views["image_sha256"] == hashlib.sha256(source).hexdigest()
    assert result.image_views["original_size"] == [512, 400]
    assert result.image_views["views"][1]["bounds"] == [152, 0, 359, 220]
    assert result.image_views["views"][1]["core_bounds"] == [170, 0, 341, 200]
    assert '"content":' not in json.dumps(result.image_views)
    assert "base64" not in json.dumps(result.image_views)
    message = next(message for message in calls[0][2]["messages"] if message["role"] == "user")
    assert sum(part["type"] == "image_url" for part in message["content"]) == 7
    images = [part["image_url"]["url"] for part in message["content"] if part["type"] == "image_url"]
    assert images[0] == "data:image/png;base64," + base64.b64encode(source).decode()
    for url, view in zip(images[1:], result.image_views["views"], strict=True):
        assert url.startswith("data:image/jpeg;base64,")
        assert view["content_type"] == "image/jpeg"
        with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as crop:
            assert crop.format == "JPEG" and list(crop.size) == view["size"]
            x0, y0, x1, y1 = view["bounds"]
            assert crop.size == (x1 - x0, y1 - y0)
    assert "core_local_bbox=" in json.dumps(message, ensure_ascii=False)
    if valid:
        assert result.items[0].bbox == pytest.approx(((152 + .1 * 207) / 512, .2 * 220 / 400,
                                                    (152 + .3 * 207) / 512, .4 * 220 / 400))
        assert not result.items[0].uncertainties
    else:
        assert result.items[0].bbox is None
        assert "CROP_LOCATION_INVALID" in result.items[0].uncertainties
    assert result.items[0].code_text == "0034#"


def test_corrupt_png_is_rejected_before_key_attempt_or_transport(tmp_path, monkeypatch):
    corrupt = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jZQAAAABJRU5ErkJggg=="
    )
    adapter, calls, _ = provider(tmp_path, api="bailian")
    monkeypatch.setattr(pm, "protected_model_key", lambda *_: pytest.fail("corrupt image must not read key"))
    error(lambda: adapter.extract(content=corrupt, content_type="image/png",
                                   sha256=hashlib.sha256(corrupt).hexdigest(),
                                   on_attempt_started=lambda: pytest.fail("must not start attempt")),
          "POND_MAP_IMAGE_INVALID", False)
    assert not calls


def test_even_single_view_missing_crop_stays_uncertain_in_autoapply_input(tmp_path):
    from huahai_iot_farm.pond_map_service import extraction_items

    adapter, calls, _ = provider(tmp_path, api="bailian", payload={"items": [item()], "uncertainties": []})
    result = extract(adapter)
    assert len(calls) == 1 and result.items[0].bbox is None
    assert "CROP_LOCATION_INVALID" in extraction_items(result)[0]["reason_codes"]


@pytest.mark.parametrize("content", [
    b"\xff\xd8\xffnot-an-image\xff\xd9metadata",
    b"\xff\xd8\xfftruncated-image-with-no-end-marker",
])
def test_invalid_jpeg_trailer_never_reads_key_or_records_attempt(tmp_path, monkeypatch, content):
    adapter, calls, _ = provider(tmp_path, api="bailian")
    monkeypatch.setattr(pm, "protected_model_key", lambda *_: pytest.fail("invalid image must not read key"))
    marks = []
    error(lambda: adapter.extract(content=content, content_type="image/jpeg",
                                   sha256=hashlib.sha256(content).hexdigest(),
                                   on_attempt_started=lambda: marks.append(1)),
          "POND_MAP_IMAGE_INVALID", False)
    assert not calls and not marks


def test_jpeg_trailer_oversize_is_rejected_before_decode_or_key(tmp_path, monkeypatch):
    from PIL import Image

    content = b"\xff\xd8\xff" + b"x" * pm.MAX_IMAGE_BYTES + b"\xff\xd9metadata"
    adapter, calls, _ = provider(tmp_path, api="bailian")
    monkeypatch.setattr(Image, "open", lambda *_a, **_k: pytest.fail("oversize image must not decode"))
    monkeypatch.setattr(pm, "protected_model_key", lambda *_: pytest.fail("oversize image must not read key"))
    error(lambda: adapter.extract(content=content, content_type="image/jpeg",
                                   sha256=hashlib.sha256(content).hexdigest(),
                                   on_attempt_started=lambda: None),
          "POND_MAP_IMAGE_INVALID", False)
    assert not calls


def test_missing_or_unprotected_key_is_not_started_and_does_not_mark(tmp_path):
    adapter, calls, key = provider(tmp_path)
    key.chmod(0o644)
    marks = []
    error(lambda: extract(adapter, lambda: marks.append(1)), "POND_MAP_PROVIDER_NOT_READY", False)
    key.unlink()
    error(lambda: extract(adapter, lambda: marks.append(1)), "POND_MAP_PROVIDER_NOT_READY", False)
    assert marks == calls == []


@pytest.mark.parametrize("raises", [True, False])
def test_persisted_attempt_marker_must_succeed_before_transport(tmp_path, raises):
    adapter, calls, _ = provider(tmp_path)

    def mark():
        if raises:
            raise RuntimeError("synthetic database failure " + TOKEN)
        return False

    failure = error(lambda: extract(adapter, mark), "POND_MAP_ATTEMPT_NOT_RECORDED", False)
    assert calls == [] and TOKEN not in "".join(traceback.format_exception(failure))


@pytest.mark.parametrize("failure_factory,code", [
    (TimeoutError, "POND_MAP_PROVIDER_TIMEOUT"),
    (lambda message: URLError(TimeoutError(message)), "POND_MAP_PROVIDER_TIMEOUT"),
    (URLError, "POND_MAP_PROVIDER_RESULT_UNKNOWN"),
    (OSError, "POND_MAP_PROVIDER_RESULT_UNKNOWN"),
])
@pytest.mark.parametrize("api", ["responses", "bailian"])
def test_transport_failure_is_one_started_attempt_with_no_secret_exception_chaining_or_retry(
    tmp_path, failure_factory, code, api
):
    calls, marks = [], []

    def timeout(*args):
        assert args[3] == (600.0 if api == "bailian" else 180.0)
        calls.append(1)
        raise failure_factory(TOKEN + base64.b64encode(PNG).decode())

    adapter, _, _ = provider(tmp_path, api=api, transport=timeout)
    failure = error(
        lambda: extract(adapter, lambda: marks.append(1)), code, True
    )
    assert len(calls) == len(marks) == 1 and failure.__cause__ is None
    trace = "".join(traceback.format_exception(failure))
    assert TOKEN not in trace and base64.b64encode(PNG).decode() not in trace


def test_transport_cannot_smuggle_an_arbitrary_error_code_into_client_errors(tmp_path):
    def fail(*_args):
        raise pm.PondMapProviderError(TOKEN, attempt_started=False)

    adapter, _, _ = provider(tmp_path, transport=fail)
    error(lambda: extract(adapter), "POND_MAP_PROVIDER_RESULT_UNKNOWN", True)


@pytest.mark.parametrize(
    "changes",
    [
        {"area_value": 24.5},
        {"area_value": 24},
        {"area_value": True},
        {"area_value": "1e2"},
        {"area_value": "024"},
        {"area_value": "24.0001"},
        {"area_value": "1000000000000"},
        {"area_value": "-1"},
        {"area_value": "0"},
        {"area_value": "NaN"},
        {"code_text": 34},
        {"readable": "true"},
        {"area_unit": "guess"},
        {"bbox": [110, 20, 111, 21]},
        {"bbox": [False, 0, 1, 1]},
        {"bbox": [0.5, 0.5, 0.1, 0.1]},
        {"bbox": [0, 0, 1, float("inf")]},
        {"bbox": [0, 0, 1]},
        {"uncertainties": "unknown"},
        {"source_text": "x" * 513},
        {"latitude": 22},
        {"group_id": "invented-group"},
    ],
)
def test_invalid_or_unsafe_candidate_never_becomes_an_extraction(tmp_path, changes):
    adapter, calls, _ = provider(tmp_path, payload={"items": [item(**changes)], "uncertainties": []})
    error(lambda: extract(adapter), "POND_MAP_RESULT_INVALID", True)
    assert len(calls) == 1


def test_missing_evidence_and_approximate_or_mismatched_area_stay_explicitly_uncertain(tmp_path):
    rows = [
        item(source_text=None),
        item(code_text=None, area_value=None, bbox=None, readable=False),
        item(area_text="约24.500亩"),
        item(area_text="28亩"),
        item(area_text="24.500平方米"),
    ]
    adapter, _, _ = provider(tmp_path, payload={"items": rows, "uncertainties": []})
    result = extract(adapter)
    assert "SOURCE_EVIDENCE_MISSING" in result.items[0].uncertainties
    assert set(result.items[1].uncertainties) >= {
        "CODE_UNREADABLE",
        "AREA_UNREADABLE",
        "IMAGE_LOCATION_UNAVAILABLE",
        "MODEL_REPORTED_UNREADABLE",
    }
    assert all("AREA_TEXT_REQUIRES_REVIEW" in result.items[n].uncertainties for n in [2, 3])
    assert "AREA_UNIT_TEXT_MISMATCH" in result.items[4].uncertainties


def test_duplicate_codes_remain_candidates_for_service_scope_and_conflict_validation(tmp_path):
    adapter, _, _ = provider(
        tmp_path, payload={"items": [item(), item(area_text="28亩", area_value="28")], "uncertainties": []}
    )
    result = extract(adapter)
    assert len(result.items) == 2 and result.items[0].code_text == result.items[1].code_text == "0034"
    assert not hasattr(result, "unit_id") and not hasattr(result, "applied")


@pytest.mark.parametrize(
    "payload",
    [
        {"items": [item()] * (pm.MAX_ITEMS + 1), "uncertainties": []},
        {"items": [], "uncertainties": []},
        {"items": [], "uncertainties": ["x"] * 65},
        {"items": [item()], "uncertainties": [], "execute": "not permitted"},
    ],
)
def test_limits_or_extra_keys_fail_whole_result_instead_of_silent_truncation(tmp_path, payload):
    adapter, _, _ = provider(tmp_path, payload=payload)
    error(lambda: extract(adapter), "POND_MAP_RESULT_INVALID", True)


def test_empty_unreadable_image_can_report_a_reason_without_inventing_ponds(tmp_path):
    adapter, _, _ = provider(tmp_path, payload={"items": [], "uncertainties": ["没有可辨塘号"]})
    result = extract(adapter)
    assert result.items == () and result.uncertainties == ("没有可辨塘号",)


@pytest.mark.parametrize(
    "response",
    [
        {"status": "incomplete", "output": []},
        {"status": "completed", "output": [{"type": "function_call", "arguments": "ignored"}]},
        {
            "status": "completed",
            "output": [
                {"type": "message", "role": "assistant", "content": [{"type": "refusal", "refusal": "no"}]}
            ],
        },
        {"choices": []},
    ],
)
def test_incomplete_refusal_and_unexpected_outputs_fail_safely(tmp_path, response):
    adapter, _, _ = provider(tmp_path, response=response)
    error(lambda: extract(adapter), "POND_MAP_RESULT_INVALID", True)


@pytest.mark.parametrize("kind", ["incomplete", "multiple", "tool-call"])
@pytest.mark.parametrize("model", ["qwen3.8-flash", "qwen3-vl-plus"])
def test_bailian_requires_one_complete_plain_assistant_result_without_repeating_attempt(
    tmp_path, kind, model
):
    response = envelope("bailian")
    if kind == "incomplete":
        response["choices"][0]["finish_reason"] = "length"
    elif kind == "multiple":
        response["choices"].append(dict(response["choices"][0]))
    else:
        response["choices"][0]["message"]["tool_calls"] = [{"name": "not permitted"}]
    adapter, calls, _ = provider(tmp_path, api="bailian", model=model, response=response)
    marks = []
    error(lambda: extract(adapter, lambda: marks.append(1)), "POND_MAP_RESULT_INVALID", True)
    assert len(calls) == len(marks) == 1


@pytest.mark.parametrize("api", ["responses", "bailian"])
def test_duplicate_json_keys_and_oversized_raw_response_are_not_accepted(tmp_path, api):
    text = '{"items":[],"items":[],"uncertainties":["duplicate"]}'
    response = envelope(api)
    if api == "responses":
        response["output"][0]["content"][0]["text"] = text
    else:
        response["choices"][0]["message"]["content"] = text
    adapter, _, _ = provider(tmp_path, api=api, response=response)
    error(lambda: extract(adapter), "POND_MAP_RESULT_INVALID", True)
    adapter.transport = lambda *_: b"x" * (pm.MAX_RESPONSE_BYTES + 1)
    error(lambda: extract(adapter), "POND_MAP_RESULT_INVALID", True)


def test_cache_profile_is_processing_specific_not_credential_specific(tmp_path):
    adapter, _, key = provider(tmp_path)
    original = adapter.cache_profile
    key.write_text("another-synthetic-key")
    assert adapter.cache_profile == original
    adapter.max_output_tokens = 4096
    assert adapter.cache_profile != original


def test_construction_and_cache_profile_do_not_read_even_a_missing_key(tmp_path, monkeypatch):
    monkeypatch.setattr(pm, "protected_model_key", lambda *_: pytest.fail("key read during construction"))
    adapter, calls, _ = provider(tmp_path, key_file=tmp_path / "does-not-exist")
    assert len(adapter.cache_profile) == 64 and calls == []


def test_default_transport_disables_proxies_redirects_and_enforces_tls_timeout(monkeypatch):
    captured = []

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.close()

    class Opener:
        def open(self, request, timeout):
            captured.append((request, timeout))
            return Response(b"{}")

    def build(*handlers):
        assert any(isinstance(h, ProxyHandler) and h.proxies == {} for h in handlers)
        tls = next(h for h in handlers if isinstance(h, HTTPSHandler))._context
        assert tls.verify_mode == ssl.CERT_REQUIRED and tls.check_hostname
        redirect = next(h for h in handlers if isinstance(h, pm._NoRedirect))
        assert redirect.redirect_request(None, None, 302, "", {}, "https://evil.example") is None
        return Opener()

    monkeypatch.setattr(pm, "build_opener", build)
    assert pm.bounded_https(ENDPOINTS["responses"], TOKEN, b"{}", pm.TIMEOUT_SECONDS) == b"{}"
    assert captured[0][1] == 180.0 and captured[0][0].method == "POST"


@pytest.mark.parametrize("failure_factory,code", [
    (TimeoutError, "POND_MAP_PROVIDER_TIMEOUT"),
    (lambda message: URLError(TimeoutError(message)), "POND_MAP_PROVIDER_TIMEOUT"),
    (URLError, "POND_MAP_PROVIDER_RESULT_UNKNOWN"),
    (OSError, "POND_MAP_PROVIDER_RESULT_UNKNOWN"),
])
def test_default_transport_classifies_only_typed_timeouts_without_leaking_or_retrying(
    monkeypatch, failure_factory, code
):
    calls = []

    class Opener:
        def open(self, *_args, **_kwargs):
            calls.append(1)
            raise failure_factory("timed out " + TOKEN)

    monkeypatch.setattr(pm, "build_opener", lambda *_: Opener())
    failure = error(
        lambda: pm.bounded_https(ENDPOINTS["responses"], TOKEN, b"{}", pm.TIMEOUT_SECONDS), code, True
    )
    assert calls == [1] and failure.__cause__ is None
    assert TOKEN not in "".join(traceback.format_exception(failure))


@pytest.mark.parametrize(
    "status,code",
    [
        (401, "POND_MAP_PROVIDER_AUTH_FAILED"),
        (403, "POND_MAP_PROVIDER_AUTH_FAILED"),
        (429, "POND_MAP_PROVIDER_RATE_LIMITED"),
        (503, "POND_MAP_PROVIDER_RESULT_UNKNOWN"),
    ],
)
def test_default_transport_http_failure_discards_upstream_body_and_url(monkeypatch, status, code):
    class Opener:
        def open(self, *_args, **_kwargs):
            raise HTTPError("https://api.openai.com/" + TOKEN, status, TOKEN, {}, io.BytesIO(TOKEN.encode()))

    monkeypatch.setattr(pm, "build_opener", lambda *_: Opener())
    failure = error(lambda: pm.bounded_https(ENDPOINTS["responses"], TOKEN, b"{}", 30.0), code, True)
    assert TOKEN not in "".join(traceback.format_exception(failure))


def test_default_transport_reads_only_response_limit_and_refuses_oversize(monkeypatch):
    class Response(io.BytesIO):
        def read(self, size):
            assert size == pm.MAX_RESPONSE_BYTES + 1
            return super().read(size)

    class Opener:
        def open(self, *_args, **_kwargs):
            return Response(b"x" * (pm.MAX_RESPONSE_BYTES + 1))

    monkeypatch.setattr(pm, "build_opener", lambda *_: Opener())
    error(
        lambda: pm.bounded_https(ENDPOINTS["responses"], TOKEN, b"{}", 30.0),
        "POND_MAP_RESPONSE_TOO_LARGE",
        True,
    )


def scan(crop_id=1, *, status="COMPLETE", rows=None, issues=None):
    return {"crop_id": crop_id, "scan_status": status,
            "items": [item()] if rows is None else rows,
            "uncertainties": [] if issues is None else issues}


@pytest.mark.parametrize("payload", [
    {"regions": [scan(), "uncertainties"]},
    {"regions": [scan(), "uncertainties"], "uncertainties": []},
    {"regions": [scan()]},
])
def test_complete_json_with_bad_region_member_or_missing_global_issues_is_never_repaired(tmp_path, payload):
    adapter, calls, _ = provider(tmp_path, api="bailian", payload=payload)
    error(lambda: extract(adapter), "POND_MAP_RESULT_INVALID", True)
    assert len(calls) == 1


def test_region_contract_records_observations_and_never_claims_accuracy(tmp_path):
    row = item(code_text="0034#", source_text="0034# 24.500亩", uncertainties=["局部疑点"])
    adapter, calls, _ = provider(tmp_path, api="bailian", payload={
        "regions": [scan(rows=[row], issues=["本区文字较淡"])], "uncertainties": ["原图较淡"]})
    result = extract(adapter)
    assert len(calls) == 1
    assert result.uncertainties == ("GLOBAL_UNCERTAINTY_REQUIRES_REVIEW", pm.QUALITY_REVIEW_REQUIRED)
    report = result.scan_report
    assert report["all_regions_returned"] is report["all_scans_complete"] is True
    assert report["expected_crop_ids"] == report["returned_crop_ids"] == [1]
    assert report["observations"] == [{"position": 0, "crop_id": 1,
            "local_bbox": row["bbox"], "projected_bbox": row["bbox"],
            "code_text": row["code_text"], "area_text": row["area_text"], "source_text": row["source_text"]}]
    assert report["global_uncertainties"] == ["原图较淡"]
    assert report["scans"][0]["uncertainties"] == ["本区文字较淡"]
    assert result.items[0].uncertainties == ("局部疑点", "REGION_UNCERTAINTY_REQUIRES_REVIEW")
    assert "coverage_verified" not in report and TOKEN not in json.dumps(report)
    assert "base64" not in json.dumps(report)


@pytest.mark.parametrize("scans", [
    [scan(1), scan(1, rows=[item(area_value="25", area_text="25亩")])],
    [scan(2)], [scan(1, status="PARTIAL")], [scan(1, status="UNREADABLE", rows=[])],
])
def test_missing_duplicate_unknown_or_unfinished_scan_stays_review_only(tmp_path, scans):
    adapter, calls, _ = provider(tmp_path, api="bailian", payload={"regions": scans, "uncertainties": []})
    result = extract(adapter)
    assert len(calls) == 1 and "CROP_COVERAGE_REQUIRES_REVIEW" in result.uncertainties
    assert pm.QUALITY_REVIEW_REQUIRED in result.uncertainties
    assert result.scan_report["all_scans_complete"] is False
    assert len(result.items) == sum(len(row["items"]) for row in scans)
    assert [x["position"] for x in result.scan_report["observations"]] == list(range(len(result.items)))
    if scans[0]["crop_id"] == 2:
        assert result.items[0].bbox is None and "CROP_LOCATION_INVALID" in result.items[0].uncertainties


@pytest.mark.parametrize("changes", [
    {"crop_id": True}, {"crop_id": "1"}, {"scan_status": "SCANNED"},
    {"items": "not observations"}, {"uncertainties": "not issues"}, {"execute": "forbidden"},
])
def test_region_schema_is_strict_and_does_not_repair_untrusted_structure(tmp_path, changes):
    adapter, calls, _ = provider(tmp_path, api="bailian", payload={
        "regions": [{**scan(), **changes}], "uncertainties": []})
    error(lambda: extract(adapter), "POND_MAP_RESULT_INVALID", True)
    assert len(calls) == 1


def test_total_region_observation_limit_is_checked_before_flattening(tmp_path):
    adapter, calls, _ = provider(tmp_path, api="bailian", payload={
        "regions": [scan(1, rows=[item()] * 251), scan(2, rows=[item()] * 250)], "uncertainties": []})
    error(lambda: extract(adapter), "POND_MAP_RESULT_INVALID", True)
    assert len(calls) == 1


def test_empty_complete_region_without_explanation_is_not_success(tmp_path):
    adapter, calls, _ = provider(tmp_path, api="bailian", payload={
        "regions": [scan(1, rows=[])], "uncertainties": []})
    error(lambda: extract(adapter), "POND_MAP_RESULT_INVALID", True)
    assert len(calls) == 1


def test_legacy_flat_result_with_invalid_global_issue_type_is_not_coerced(tmp_path):
    adapter, calls, _ = provider(tmp_path, api="bailian", payload={
        "items": [item(crop_id=1)], "uncertainties": "bad"})
    error(lambda: extract(adapter), "POND_MAP_RESULT_INVALID", True)
    assert len(calls) == 1


def test_one_unexplained_empty_region_is_not_completed_when_other_region_has_rows(tmp_path):
    from PIL import Image
    output = io.BytesIO()
    Image.new("RGB", (512, 400), "green").save(output, "PNG")
    content = output.getvalue()
    adapter, calls, _ = provider(tmp_path, api="bailian", payload={
        "regions": [scan(i, rows=[] if i == 2 else None) for i in range(1, 7)], "uncertainties": []})
    result = adapter.extract(content=content, content_type="image/png",
                             sha256=hashlib.sha256(content).hexdigest(),
                             on_attempt_started=lambda: None)
    assert len(calls) == 1 and len(result.items) == 5
    assert result.scan_report["all_regions_returned"] is True
    assert result.scan_report["all_scans_complete"] is False
    assert "CROP_COVERAGE_REQUIRES_REVIEW" in result.uncertainties


def test_derived_risks_do_not_consume_valid_raw_issue_budgets_or_copy_scope_text_per_row(tmp_path):
    local = [f"local-{i}" for i in range(32)]
    regional = [f"region-{i}" for i in range(32)]
    global_issues = [f"global-{i}" for i in range(64)]
    payload = {"regions": [scan(1, rows=[item(uncertainties=local)], issues=regional), scan(1)],
               "uncertainties": global_issues}
    before = json.dumps(payload)
    adapter, calls, _ = provider(tmp_path, api="bailian", payload=payload)
    result = extract(adapter)
    assert len(calls) == 1 and json.dumps(payload) == before
    assert set(local) <= set(result.items[0].uncertainties)
    assert "REGION_UNCERTAINTY_REQUIRES_REVIEW" in result.items[0].uncertainties
    assert not set(regional) & set(result.items[0].uncertainties)
    assert result.scan_report["global_uncertainties"] == global_issues
    assert result.scan_report["scans"][0]["uncertainties"] == regional
    assert "CROP_COVERAGE_REQUIRES_REVIEW" in result.uncertainties


def test_legacy_derived_risks_preserve_64_global_and_32_item_issues(tmp_path):
    source = [f"local-{i}" for i in range(32)]
    global_issues = [f"global-{i}" for i in range(64)]
    adapter, calls, _ = provider(tmp_path, api="bailian", payload={
        "items": [item(crop_id=None, uncertainties=source)], "uncertainties": global_issues})
    result = extract(adapter)
    assert len(calls) == 1 and set(source) <= set(result.items[0].uncertainties)
    assert "CROP_LOCATION_INVALID" in result.items[0].uncertainties
    assert result.scan_report["global_uncertainties"] == global_issues


@pytest.mark.parametrize("payload", [
    {"regions": [scan(rows=[item(uncertainties=["x"] * 33)])], "uncertainties": []},
    {"regions": [scan()], "uncertainties": ["x"] * 65},
    {"regions": [scan(rows=[item(crop_id=1)])], "uncertainties": []},
])
def test_external_issue_limits_and_item_extra_fields_are_still_strict(tmp_path, payload):
    adapter, calls, _ = provider(tmp_path, api="bailian", payload=payload)
    error(lambda: extract(adapter), "POND_MAP_RESULT_INVALID", True)
    assert len(calls) == 1


def test_invalid_regional_coordinates_keep_literal_evidence_for_review(tmp_path):
    raw = item(bbox=[-.01, 0, .1, .2], code_text="0034#", source_text="0034# 24.500亩")
    adapter, calls, _ = provider(tmp_path, api="bailian", payload={
        "regions": [scan(rows=[raw])], "uncertainties": []})
    result = extract(adapter)
    assert len(calls) == 1 and result.items[0].bbox is None
    assert result.items[0].code_text == raw["code_text"] and result.items[0].source_text == raw["source_text"]
    assert "CROP_LOCATION_INVALID" in result.items[0].uncertainties
    assert result.scan_report["observations"][0]["local_bbox"] == raw["bbox"]


def test_large_region_issue_list_is_stored_once_not_fanned_out_into_every_item(tmp_path):
    from huahai_iot_farm.pond_map_service import extraction_items
    region_issues = [str(i).zfill(3) + "x" * 253 for i in range(32)]
    adapter, calls, _ = provider(tmp_path, api="bailian", payload={
        "regions": [scan(rows=[item()] * 500, issues=region_issues)], "uncertainties": []})
    result = extract(adapter)
    payload = {"items": extraction_items(result), "uncertainties": result.uncertainties,
               "image_views": result.image_views, "scan_report": result.scan_report}
    assert len(calls) == 1 and len(result.items) == 500
    assert len(json.dumps(payload).encode()) < 1_000_000
    assert result.scan_report["scans"][0]["uncertainties"] == region_issues


def streamed_response(*, done=True, finish="stop"):
    content = envelope("bailian")["choices"][0]["message"]["content"]
    chunks = [
        {"choices": [{"index": 0, "delta": {"role": "assistant", "content": content[:17]},
                      "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {"content": content[17:]}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
        {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30}},
    ]
    raw = b"".join(b"data: " + json.dumps(c, ensure_ascii=False).encode() + b"\n\n" for c in chunks)
    return raw + (b"data: [DONE]\n\n" if done else b"")


def test_streamed_transport_uses_one_attempt_and_existing_region_and_quality_validation(tmp_path):
    calls, markers = [], []

    def transport(*args):
        calls.append(args)
        return streamed_response()

    adapter, _, _ = provider(tmp_path, api="bailian", transport=transport)
    result = extract(adapter, lambda: markers.append(1))
    assert len(calls) == len(markers) == 1
    assert json.loads(calls[0][2])["stream"] is True
    assert result.items[0].code_text == "0034" and result.items[0].area_value == Decimal("24.500")
    assert result.scan_report["all_regions_returned"] is True
    assert result.uncertainties == (pm.QUALITY_REVIEW_REQUIRED,)


@pytest.mark.parametrize("options", [{"done": False}, {"finish": "length"}])
def test_incomplete_stream_never_becomes_a_result_or_second_request(tmp_path, options):
    calls, markers = [], []

    def transport(*args):
        calls.append(1)
        return streamed_response(**options)

    adapter, _, _ = provider(tmp_path, api="bailian", transport=transport)
    error(lambda: extract(adapter, lambda: markers.append(1)), "POND_MAP_RESULT_INVALID", True)
    assert len(calls) == len(markers) == 1


@pytest.mark.parametrize("complete", [True, False])
def test_native_stream_reader_uses_one_connection_with_bounded_idle_and_no_read_all(monkeypatch, complete):
    raw = streamed_response(done=complete)
    calls = []

    class Response(io.BytesIO):
        headers = {"Content-Type": "text/event-stream; charset=utf-8"}

        def read(self, *_):
            pytest.fail("stream path must not wait for whole-response EOF")

    class Opener:
        def open(self, request, timeout):
            calls.append((request, timeout))
            return Response(raw)

    monkeypatch.setattr(pm, "build_opener", lambda *_: Opener())
    if complete:
        assert pm.bounded_https(ENDPOINTS["bailian"], TOKEN, b'{"stream":true}', 600) == raw
    else:
        error(lambda: pm.bounded_https(ENDPOINTS["bailian"], TOKEN, b'{"stream":true}', 600),
              "POND_MAP_RESULT_INVALID", True)
    assert len(calls) == 1 and calls[0][1] == 120.0


def test_header_wait_consumes_stream_total_budget_without_resetting_deadline(monkeypatch):
    times = iter([0.0, 601.0])

    class Response(io.BytesIO):
        headers = {"Content-Type": "text/event-stream"}

        def readline(self, *_):
            pytest.fail("expired total budget must not start reading stream")

    class Opener:
        def open(self, *_args, **_kwargs):
            return Response(b"")

    monkeypatch.setattr(pm, "time", SimpleNamespace(monotonic=lambda: next(times)))
    monkeypatch.setattr(pm, "build_opener", lambda *_: Opener())
    error(lambda: pm.bounded_https(ENDPOINTS["bailian"], TOKEN, b'{"stream":true}', 600),
          "POND_MAP_PROVIDER_TIMEOUT", True)
