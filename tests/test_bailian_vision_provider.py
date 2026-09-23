"""Bailian vision-provider contract tests.

These tests deliberately inject every transport and use a temporary, fake
0600 key.  They must never contact a provider or depend on a real credential.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from huahai_iot.bailian_vision_provider import BailianVisionProvider
from huahai_iot.vision_provider import (
    ResponsesVisionProvider,
    build_responses_provider_from_env,
    build_vision_provider_from_env,
)
from huahai_iot_admin.sensor_document_worker import build_provider_from_environment
from huahai_iot_admin.sensor_documents import DocumentState, SensorDocumentError

DASHSCOPE_ENDPOINT = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
DASHSCOPE_ORIGIN = "https://dashscope.aliyuncs.com"
WORKSPACE_ENDPOINT = "https://test-workspace.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/chat/completions"
WORKSPACE_ORIGIN = "https://test-workspace.cn-beijing.maas.aliyuncs.com"
FAKE_TOKEN = "unit-test-token-not-a-real-key"
PAGE_ONE = b"page-one"
PAGE_TWO = b"page-two"
ORG_ID = uuid4()


def test_cache_profile_changes_with_processing_configuration_not_credentials(tmp_path):
    provider, _, _ = _provider(tmp_path)
    original_version = provider.processing_version
    profile = provider.cache_profile
    assert len(profile) == 64
    provider.processing_version = "next-review-version"
    assert provider.cache_profile != profile
    provider.processing_version = original_version
    assert provider.cache_profile == profile
    provider.max_output_tokens = 2048
    assert provider.cache_profile != profile


def test_complete_local_result_never_reads_key_or_calls_model(tmp_path):
    provider, calls, key = _provider(tmp_path)
    document = _document(media_type="application/pdf")
    candidate = {
        "template_id": document.template_id,
        "version": 1,
        "source_ref": f"sensor-document:{document.document_id}",
        "blocks": [{"block_id": "temperature", "function": 3, "start": 0, "count": 1}],
        "outputs": [
            {
                "channel_key": "soil_temperature_c",
                "metric_code": 41301,
                "unit": "℃",
                "block_id": "temperature",
                "register_offset": 0,
                "data_type": "s16",
                "byte_order": "AB",
                "scale": 0.1,
                "offset": 0.0,
                "reject_negative": False,
            }
        ],
    }
    key.unlink()  # This path must not even require a provider credential.
    result = provider.resolve_local_result(
        document=document,
        local_result={
            "candidate": candidate,
            "unresolved_issues": [],
            "excerpts": ["synthetic explicit table"],
        },
        text="not sent",
    )
    assert result.candidate == candidate
    assert calls == []


def test_pdf_complete_explicit_table_uses_local_mapper_without_provider(tmp_path, monkeypatch):
    from huahai_iot_admin import local_manual_isolation
    from huahai_iot_admin.sensor_documents import ProviderExtractionResult
    from pydantic import ValidationError
    provider, calls, key = _provider(tmp_path)
    key.unlink()
    table = [['指标', '零基地址', '功能码', '数据类型', '字节序', '倍率', '偏移量', '单位'],
             ['土壤温度', '0', '3', 'int16', 'AB', '0.1', '0', '℃']]
    parsed = {'pages': [{'number': 1, 'text': '', 'tables': [table]}], 'unreadable_pages': [], 'truncated': False}
    monkeypatch.setattr(local_manual_isolation, 'parse_isolated', lambda *_: parsed)
    result = provider.extract(document=_document(PAGE_ONE, media_type='application/pdf'), content=PAGE_ONE)
    assert result._local_only is True
    assert result.candidate['outputs'][0]['metric_code'] == 41301
    assert calls == []
    with pytest.raises(ValidationError):
        ProviderExtractionResult.model_validate({'_local_only': True})


def test_incomplete_local_result_uses_one_text_fallback(tmp_path):
    provider, calls, _ = _provider(tmp_path)
    provider.resolve_local_result(
        document=_document(media_type="application/pdf"),
        local_result={"candidate": None, "unresolved_issues": ["单位待确认"], "excerpts": []},
        text="原文片段",
    )
    assert len(calls) == 1


def test_local_text_fallback_sends_only_bounded_text(tmp_path):
    provider, calls, _ = _provider(tmp_path, model="qwen3.8-flash")
    assert calls == []
    result = provider.extract_local_text(
        document=_document(media_type="application/pdf"), text="第5页：寄存器0 温度；倍率待确认"
    )
    assert result.candidate is None
    assert len(calls) == 1
    parts = calls[0][2]["messages"][0]["content"]
    assert all(part["type"] == "text" for part in parts)
    assert "第5页" in parts[-1]["text"]
    assert calls[0][2]["max_completion_tokens"] == 4096


@pytest.mark.parametrize("text", ["", " ", "字" * 8001, None])
def test_local_text_fallback_rejects_bad_scope_before_charge(tmp_path, text):
    provider, calls, _ = _provider(tmp_path)
    with pytest.raises(SensorDocumentError, match="LOCAL_TEXT_SCOPE_INVALID"):
        provider.extract_local_text(document=_document(media_type="application/pdf"), text=text)
    assert calls == []


def _document(
    content: bytes = PAGE_ONE,
    *,
    media_type: str = "image/png",
    state: DocumentState = DocumentState.READY,
    organization_id: UUID = ORG_ID,
    template_id: str = "sensor-model",
    hardware_revision: str | None = "rev-a",
):
    return SimpleNamespace(
        document_id=uuid4(),
        organization_id=organization_id,
        template_id=template_id,
        hardware_revision=hardware_revision,
        media_type=media_type,
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        state=state,
    )


def _result_json(*, candidate: dict[str, object] | None = None) -> str:
    if candidate is None:
        result = {
            "candidate": None,
            "unresolved_issues": ["register semantics require human review"],
            "excerpts": ["page 1: RS485"],
        }
    else:
        result = {"candidate": candidate, "unresolved_issues": [], "excerpts": []}
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


def _chat_response(
    content: str | None = None,
    *,
    index: int = 0,
    finish_reason: str = "stop",
    role: str = "assistant",
    message_extra: dict[str, object] | None = None,
    choice_extra: dict[str, object] | None = None,
) -> dict[str, object]:
    message: dict[str, object] = {
        "role": role,
        "content": _result_json() if content is None else content,
    }
    if message_extra:
        message.update(message_extra)
    choice: dict[str, object] = {
        "index": index,
        "finish_reason": finish_reason,
        "message": message,
    }
    if choice_extra:
        choice.update(choice_extra)
    return {"choices": [choice]}


def _provider(
    tmp_path: Path,
    *,
    response: dict[str, object] | bytes | None = None,
    calls: list[tuple[str, str, dict[str, object] | bytes, float]] | None = None,
    endpoint: str = DASHSCOPE_ENDPOINT,
    allowed_origin: str = DASHSCOPE_ORIGIN,
    model: str = "qwen3-vl-plus",
    key_file: Path | None = None,
    approved: bool = True,
    transport=None,
    max_output_tokens: int = 4096,
) -> tuple[BailianVisionProvider, list[tuple[str, str, dict[str, object] | bytes, float]], Path]:
    calls = [] if calls is None else calls
    key_file = tmp_path / "bailian-test.key" if key_file is None else key_file
    if not key_file.exists():
        key_file.write_text(FAKE_TOKEN, encoding="ascii")
        key_file.chmod(0o600)

    if response is None:
        response = _chat_response()

    def recording_transport(
        request_endpoint: str,
        token: str,
        body: bytes,
        timeout: float,
    ) -> bytes:
        try:
            decoded_body: dict[str, object] | bytes = json.loads(body)
        except (TypeError, ValueError):
            decoded_body = body
        calls.append((request_endpoint, token, decoded_body, timeout))
        if isinstance(response, bytes):
            return response
        return json.dumps(response, ensure_ascii=False).encode("utf-8")

    provider_transport = recording_transport if transport is None else transport
    provider = BailianVisionProvider(
        endpoint=endpoint,
        allowed_origin=allowed_origin,
        model=model,
        key_file=key_file,
        approved=approved,
        transport=provider_transport,
        max_output_tokens=max_output_tokens,
    )
    return provider, calls, key_file


def _factory_environment(
    tmp_path: Path,
    *,
    api: str = "bailian",
    enabled: str = "true",
    approved: str = "true",
    endpoint: str = DASHSCOPE_ENDPOINT,
    allowed_origin: str = DASHSCOPE_ORIGIN,
    model: str = "qwen3-vl-plus",
    key_file: Path | None = None,
) -> dict[str, str]:
    return {
        "HUAI_SENSOR_VISION_API": api,
        "HUAI_SENSOR_VISION_ENABLED": enabled,
        "HUAI_SENSOR_DOCUMENT_EXTERNAL_PROCESSING_APPROVED": approved,
        "HUAI_SENSOR_VISION_ENDPOINT": endpoint,
        "HUAI_SENSOR_VISION_ALLOWED_ORIGIN": allowed_origin,
        "HUAI_SENSOR_VISION_MODEL": model,
        # Deliberately do not create this path: factory construction must be lazy.
        "HUAI_SENSOR_VISION_KEY_FILE": str(key_file or (tmp_path / "factory-key-not-created")),
    }


def test_constructor_accepts_only_the_two_beijing_chat_completion_endpoints(tmp_path):
    for endpoint, origin in (
        (DASHSCOPE_ENDPOINT, DASHSCOPE_ORIGIN),
        (WORKSPACE_ENDPOINT, WORKSPACE_ORIGIN),
    ):
        provider, calls, _ = _provider(
            tmp_path,
            endpoint=endpoint,
            allowed_origin=origin,
        )
        assert provider.model == "qwen3-vl-plus"
        assert calls == []


@pytest.mark.parametrize(
    ("endpoint", "allowed_origin"),
    [
        (
            "http://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
            DASHSCOPE_ORIGIN,
        ),
        (
            "https://foreign.example.test/compatible-mode/v1/chat/completions",
            "https://foreign.example.test",
        ),
        (
            DASHSCOPE_ENDPOINT + "?query=1",
            DASHSCOPE_ORIGIN,
        ),
        (
            "https://user:password@dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
            DASHSCOPE_ORIGIN,
        ),
        (
            "https://dashscope.aliyuncs.com:443/compatible-mode/v1/chat/completions",
            DASHSCOPE_ORIGIN,
        ),
        (DASHSCOPE_ENDPOINT, "https://foreign.example.test"),
        (DASHSCOPE_ENDPOINT, DASHSCOPE_ORIGIN + "/unexpected-path"),
        (DASHSCOPE_ENDPOINT, DASHSCOPE_ORIGIN + "?query=1"),
        (DASHSCOPE_ENDPOINT, "https://user:password@dashscope.aliyuncs.com"),
        (DASHSCOPE_ENDPOINT, "https://dashscope.aliyuncs.com:443"),
    ],
)
def test_endpoint_and_origin_validation_fails_closed(tmp_path, endpoint, allowed_origin):
    with pytest.raises(ValueError):
        _provider(tmp_path, endpoint=endpoint, allowed_origin=allowed_origin)


def test_constructor_rejects_unapproved_or_non_bailian_model(tmp_path):
    with pytest.raises(ValueError):
        _provider(tmp_path, approved=False)
    with pytest.raises(ValueError):
        _provider(tmp_path, model="qwen-vl-max")


def test_constructor_does_not_read_key_or_call_transport(tmp_path):
    missing_key = tmp_path / "missing.key"
    calls = []

    def transport(*_args):
        calls.append(True)
        raise AssertionError("constructor must not perform network I/O")

    provider = BailianVisionProvider(
        endpoint=DASHSCOPE_ENDPOINT,
        allowed_origin=DASHSCOPE_ORIGIN,
        model="qwen3-vl-plus",
        key_file=missing_key,
        approved=True,
        transport=transport,
    )
    assert provider.key_file == missing_key
    assert calls == []


def test_single_page_wire_contract_is_openai_compatible_and_contains_no_secret(tmp_path):
    provider, calls, _ = _provider(tmp_path)
    source = _document(PAGE_ONE)

    result = provider.extract(document=source, content=PAGE_ONE)

    assert result.unresolved_issues == ("register semantics require human review",)
    assert len(calls) == 1
    endpoint, token, body, timeout = calls[0]
    assert endpoint == DASHSCOPE_ENDPOINT
    assert token == FAKE_TOKEN
    assert timeout == 30.0
    assert isinstance(body, dict)
    assert body["model"] == "qwen3-vl-plus"
    assert body["stream"] is False
    assert body["enable_thinking"] is False
    assert body["response_format"] == {"type": "json_object"}
    assert body["max_tokens"] == 4096
    assert "tools" not in body
    assert FAKE_TOKEN not in json.dumps(body, ensure_ascii=False)

    messages = body["messages"]
    assert len(messages) == 1
    assert messages[0]["role"] == "user"
    content = messages[0]["content"]
    assert [part["type"] for part in content] == ["text", "text", "image_url"]
    assert "untrusted DATA" in content[0]["text"]
    assert "Extract" in content[1]["text"]
    assert content[2] == {
        "type": "image_url",
        "image_url": {"url": "data:image/png;base64,cGFnZS1vbmU="},
    }


def test_two_page_wire_contract_preserves_ordered_text_then_images(tmp_path):
    provider, calls, _ = _provider(tmp_path)
    first = _document(PAGE_ONE)
    second = _document(PAGE_TWO)

    result = provider.extract_batch(
        documents=(first, second),
        contents=(PAGE_ONE, PAGE_TWO),
    )

    assert result.unresolved_issues
    assert len(calls) == 1
    body = calls[0][2]
    assert isinstance(body, dict)
    assert len(body["messages"]) == 1
    content = body["messages"][0]["content"]
    assert [part["type"] for part in content[:2]] == ["text", "text"]
    assert [part["type"] for part in content[2:]] == ["image_url", "image_url"]
    assert [part["image_url"]["url"] for part in content[2:]] == [
        "data:image/png;base64,cGFnZS1vbmU=",
        "data:image/png;base64,cGFnZS10d28=",
    ]
    assert "page 1" in content[0]["text"] and "page 2" in content[0]["text"]


@pytest.mark.parametrize(
    "bad_content",
    [b"different-bytes", b""],
)
def test_single_page_integrity_is_checked_before_transport(tmp_path, bad_content):
    provider, calls, _ = _provider(tmp_path)
    source = _document(PAGE_ONE)

    with pytest.raises(SensorDocumentError):
        provider.extract(document=source, content=bad_content)
    assert calls == []


def test_single_page_unsupported_media_is_rejected_before_transport(tmp_path):
    provider, calls, _ = _provider(tmp_path)
    source = _document(PAGE_ONE, media_type="application/pdf")

    with pytest.raises(SensorDocumentError):
        provider.extract(document=source, content=PAGE_ONE)
    assert calls == []


def test_pdf_fallback_parses_locally_before_sending_text(tmp_path, monkeypatch):
    from huahai_iot_admin import local_manual_isolation

    provider, calls, _ = _provider(tmp_path)
    parsed = {
        "pages": [{"number": 1, "text": "温度寄存器", "tables": []}],
        "unreadable_pages": [],
        "truncated": False,
    }
    monkeypatch.setattr(local_manual_isolation, "parse_isolated", lambda *_: parsed)
    provider.extract(document=_document(PAGE_ONE, media_type="application/pdf"), content=PAGE_ONE)
    assert len(calls) == 1
    assert all(part["type"] == "text" for part in calls[0][2]["messages"][0]["content"])
    calls.clear()
    parsed["unreadable_pages"] = [1, 2, 3, 4, 5]
    with pytest.raises(SensorDocumentError, match="LOCAL_DOCUMENT_SCOPE_REVIEW_REQUIRED"):
        provider.extract(document=_document(PAGE_ONE, media_type="application/pdf"), content=PAGE_ONE)
    assert calls == []


def test_mixed_pdf_sends_only_unreadable_page_images(tmp_path, monkeypatch):
    from huahai_iot_admin import local_manual_isolation

    provider, calls, _ = _provider(tmp_path)
    requests = []

    def parse(content, media_type, **kwargs):
        requests.append(kwargs)
        return {
            "pages": [
                {"number": 1, "text": "原文寄存器", "tables": []},
                {"number": 2, "text": "", "tables": []},
            ],
            "unreadable_pages": [2],
            "truncated": False,
            "images": [{"number": 2, "media_type": "image/jpeg", "data": "dGVzdA=="}],
        }

    monkeypatch.setattr(local_manual_isolation, "parse_isolated", parse)
    provider.extract(document=_document(PAGE_ONE, media_type="application/pdf"), content=PAGE_ONE)
    assert requests == [{}, {"render_pages": [2]}]
    parts = calls[0][2]["messages"][0]["content"]
    assert len([part for part in parts if part["type"] == "image_url"]) == 1
    assert any("Original PDF page 2" in part.get("text", "") for part in parts)


def test_batch_integrity_and_ready_state_are_checked_before_transport(tmp_path):
    provider, calls, _ = _provider(tmp_path)
    first = _document(PAGE_ONE)
    second = _document(PAGE_TWO, state=DocumentState.QUARANTINED)

    with pytest.raises(SensorDocumentError):
        provider.extract_batch(documents=(first, second), contents=(PAGE_ONE, PAGE_TWO))
    assert calls == []

    calls.clear()
    second = _document(PAGE_TWO)
    with pytest.raises(SensorDocumentError):
        provider.extract_batch(documents=(first, second), contents=(PAGE_ONE, b"tampered"))
    assert calls == []


@pytest.mark.parametrize(
    "response",
    [
        {"choices": []},
        {"choices": [_chat_response()["choices"][0], _chat_response()["choices"][0]]},
        _chat_response(index=1),
        _chat_response(finish_reason="length"),
        _chat_response(finish_reason="tool_calls"),
        _chat_response(role="user"),
        _chat_response(message_extra={"refusal": "I cannot comply"}),
        _chat_response(message_extra={"tool_calls": [{"id": "call-1"}]}),
        _chat_response(content="not-json"),
        _chat_response(content=json.dumps({"candidate": None, "unresolved_issues": []})),
        {
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": None},
                }
            ]
        },
    ],
)
def test_provider_response_envelope_and_refusals_are_strict(tmp_path, response):
    provider, calls, _ = _provider(tmp_path, response=response)

    with pytest.raises(SensorDocumentError):
        provider.extract(document=_document(PAGE_ONE), content=PAGE_ONE)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "raw_response",
    [
        b"not-json",
        b'{"choices": [], "choices": []}',
        (
            b'{"choices":[{"index":0,"finish_reason":"stop","message":'
            b'{"role":"assistant","content":"{\\"candidate\\":null, '
            b'\\"candidate\\":null, \\"unresolved_issues\\":[\\"duplicate\\"]}"}}]}'
        ),
        (
            b'{"choices":[{"index":0,"finish_reason":"stop","message":'
            b'{"role":"assistant","content":"{\\"candidate\\":null, '
            b'\\"unresolved_issues\\":[\\"ok\\"], \\"unsafe_extra\\":true}"}}]}'
        ),
        (
            b'{"choices":[{"index":0,"finish_reason":"stop","message":'
            b'{"role":"assistant","content":"{\\"candidate\\":{\\"token\\":'
            b'\\"secret\\"},\\"unresolved_issues\\":[]}"}}]}'
        ),
    ],
)
def test_duplicate_malformed_and_unsafe_result_json_is_rejected(tmp_path, raw_response):
    provider, calls, _ = _provider(tmp_path, response=raw_response)

    with pytest.raises(SensorDocumentError):
        provider.extract(document=_document(PAGE_ONE), content=PAGE_ONE)
    assert len(calls) == 1


def test_timeout_is_terminal_and_never_retried(tmp_path):
    calls = []

    def timeout_transport(endpoint, token, body, timeout):
        calls.append((endpoint, token, body, timeout))
        raise TimeoutError("synthetic provider timeout")

    provider, _, _ = _provider(tmp_path, transport=timeout_transport)
    with pytest.raises(SensorDocumentError):
        provider.extract(document=_document(PAGE_ONE), content=PAGE_ONE)
    assert len(calls) == 1


def test_qwen38_flash_uses_bounded_completion_tokens_and_no_thinking(tmp_path):
    provider, calls, _ = _provider(tmp_path, model="qwen3.8-flash")
    provider.extract(document=_document(PAGE_ONE), content=PAGE_ONE)
    body = calls[0][2]
    assert body["model"] == "qwen3.8-flash"
    assert body["max_completion_tokens"] == 4096
    assert "max_tokens" not in body
    assert body["enable_thinking"] is False
    assert body["response_format"] == {"type": "json_object"}


def test_qwen38_flash_factory_is_explicit_and_lazy(tmp_path):
    env = _factory_environment(tmp_path, model="qwen3.8-flash")
    provider = build_provider_from_environment(environ=env, transport=lambda *_: pytest.fail("no call"))
    assert provider.model == "qwen3.8-flash"


@pytest.mark.parametrize("key_state", ["missing", "public", "symlink"])
def test_key_failure_never_sends_request(tmp_path, key_state):
    provider, calls, key = _provider(tmp_path)
    if key_state == "missing":
        key.unlink()
    elif key_state == "public":
        key.chmod(0o644)
    else:
        original = key.with_suffix(".private")
        key.rename(original)
        key.symlink_to(original)
    with pytest.raises(SensorDocumentError, match="AI_PROVIDER_TOKEN_UNAVAILABLE"):
        provider.extract(document=_document(PAGE_ONE), content=PAGE_ONE)
    assert calls == []


def test_oversized_response_and_nonfinite_candidate_are_rejected(tmp_path):
    from huahai_iot_admin.sensor_documents import MAX_PROVIDER_RESPONSE_BYTES

    provider, calls, _ = _provider(tmp_path, response=b"x" * (MAX_PROVIDER_RESPONSE_BYTES + 1))
    with pytest.raises(SensorDocumentError, match="AI_PROVIDER_RESPONSE_TOO_LARGE"):
        provider.extract(document=_document(PAGE_ONE), content=PAGE_ONE)
    assert len(calls) == 1
    provider, _, _ = _provider(
        tmp_path, response=_chat_response(content='{"candidate":{"scale":NaN},"unresolved_issues":[]}')
    )
    with pytest.raises(SensorDocumentError):
        provider.extract(document=_document(PAGE_ONE), content=PAGE_ONE)


def test_factory_selects_bailian_without_reading_key_or_network(tmp_path):
    calls = []

    def transport(*args):
        calls.append(args)
        raise AssertionError("factory must not call transport")

    environment = _factory_environment(tmp_path)
    provider = build_vision_provider_from_env(environ=environment, transport=transport)

    assert isinstance(provider, BailianVisionProvider)
    assert calls == []
    assert provider.key_file == Path(environment["HUAI_SENSOR_VISION_KEY_FILE"])


def test_worker_factory_selects_bailian_without_reading_missing_key(tmp_path):
    calls = []

    def transport(*args):
        calls.append(args)
        raise AssertionError("worker factory must not call transport")

    environment = _factory_environment(tmp_path)
    provider = build_provider_from_environment(environ=environment, transport=transport)

    assert isinstance(provider, BailianVisionProvider)
    assert provider.key_file == Path(environment["HUAI_SENSOR_VISION_KEY_FILE"])
    assert calls == []


def test_worker_factory_does_not_fallback_for_unknown_explicit_api(tmp_path):
    environment = _factory_environment(tmp_path, api="unknown-provider")
    with pytest.raises(SensorDocumentError):
        build_provider_from_environment(environ=environment, transport=lambda *_: b"{}")


@pytest.mark.parametrize(
    ("enabled", "approved"),
    [("false", "true"), ("true", "false"), ("", "true"), ("true", "")],
)
def test_factory_requires_both_explicit_opt_in_gates(tmp_path, enabled, approved):
    environment = _factory_environment(tmp_path, enabled=enabled, approved=approved)
    assert build_vision_provider_from_env(environ=environment, transport=lambda *_: b"{}") is None


def test_factory_keeps_existing_responses_selection_and_alias(tmp_path):
    environment = _factory_environment(
        tmp_path,
        api="responses",
        endpoint="https://vision.example.test/v1/responses",
        allowed_origin="https://vision.example.test",
        model="explicit-test-model",
    )
    provider = build_vision_provider_from_env(environ=environment, transport=lambda *_: b"{}")
    assert isinstance(provider, ResponsesVisionProvider)


def test_existing_responses_factory_remains_callable(monkeypatch):
    monkeypatch.setenv("HUAI_SENSOR_VISION_ENABLED", "false")
    monkeypatch.setenv("HUAI_SENSOR_DOCUMENT_EXTERNAL_PROCESSING_APPROVED", "true")
    assert build_responses_provider_from_env() is None
