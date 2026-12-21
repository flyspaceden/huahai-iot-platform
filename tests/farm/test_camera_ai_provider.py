"""AI 看照片：配置、错误码、回报的模型名和成本（假传输，不联网、不读真实密钥）。"""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from huahai_iot_farm import camera_ai_provider as p
from huahai_iot_farm.kb_recognition_provider import Price, Usage
from huahai_iot_farm.pond_map_provider import PondMapProviderError

PRICES = '{"qwen3.8-flash":{"input":0.8,"output":2.7},"qwen3.8-max-0902":{"input":12,"output":36}}'


def _env(**overrides):
    return {
        "HUAI_CAMERA_AI_ENABLED": "true",
        "HUAI_CAMERA_AI_EXTERNAL_PROCESSING_APPROVED": "true",
        "HUAI_CAMERA_AI_SCREEN_MODEL": "qwen3.8-flash",
        "HUAI_CAMERA_AI_REVIEW_MODEL": "qwen3.8-max-0902",
        "HUAI_CAMERA_AI_PRICES": PRICES,
        "HUAI_SENSOR_VISION_API": "bailian",
        "HUAI_SENSOR_VISION_ENDPOINT": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        "HUAI_SENSOR_VISION_ALLOWED_ORIGIN": "https://dashscope.aliyuncs.com",
        "HUAI_SENSOR_VISION_KEY_FILE": "/etc/huahai/camera-test-key",
        **overrides,
    }


def _provider(tmp_path, transport, *, with_key=True):
    key = tmp_path / "key"
    if with_key:
        key.write_text("test-placeholder-token")
        key.chmod(0o600)
    settings = p.settings_from_env(_env(HUAI_SENSOR_VISION_KEY_FILE=str(key)))
    return p.CameraAiProvider(settings, transport=transport)


def _look(provider, started=None):
    return provider.look(model="qwen3.8-flash", prompt="x", image=b"a",
                         on_attempt_started=lambda: started.append(1) if started is not None else None)


def _stream(model=None):
    """请求固定走流式，所以模型名必须用 SSE 回应测。"""
    metadata = {} if model is None else {"model": model}
    events = [
        {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "{}"}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {"content": ""}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 1000, "completion_tokens": 200}},
    ]
    lines = [json.dumps(event | metadata) for event in events] + ["[DONE]"]
    return "".join(f"data: {line}\n\n" for line in lines).encode()


def test_off_unless_both_switches():
    assert p.settings_from_env({}) is None
    assert p.settings_from_env(_env(HUAI_CAMERA_AI_ENABLED="false")) is None
    assert p.settings_from_env(_env(HUAI_CAMERA_AI_EXTERNAL_PROCESSING_APPROVED="false")) is None
    settings = p.settings_from_env(_env())
    assert (settings.screen_model, settings.review_model) == ("qwen3.8-flash", "qwen3.8-max-0902")


def test_both_models_need_price():
    with pytest.raises(ValueError):
        p.settings_from_env(_env(HUAI_CAMERA_AI_PRICES='{"qwen3.8-flash":{"input":0.8,"output":2.7}}'))


def test_model_must_be_listed():
    for name in ("HUAI_CAMERA_AI_SCREEN_MODEL", "HUAI_CAMERA_AI_REVIEW_MODEL"):
        with pytest.raises(ValueError):
            p.settings_from_env(_env(**{name: "gpt-4o"}))


def test_unpriced_model_is_never_sent(tmp_path):
    """白名单里有、但没配单价的模型：先花钱再算不出成本，所以不许发出去。"""
    started, sent = [], []
    provider = _provider(tmp_path, lambda *a: sent.append(a))
    with pytest.raises(p.CameraAiError) as caught:
        provider.look(model="qwen4-max", prompt="x", image=b"a", on_attempt_started=lambda: started.append(1))
    assert (caught.value.code, caught.value.attempt_started) == ("CAMERA_AI_MODEL_INVALID", False)
    assert started == [] and sent == []


def test_error_code_prefix(tmp_path):
    def timeout(*_args):
        raise PondMapProviderError("POND_MAP_PROVIDER_TIMEOUT", attempt_started=True)

    started = []
    with pytest.raises(p.CameraAiError) as caught:
        _look(_provider(tmp_path / "missing", timeout, with_key=False), started)
    assert caught.value.code == "CAMERA_AI_PROVIDER_NOT_CONFIGURED"
    assert caught.value.attempt_started is False and started == []

    with pytest.raises(p.CameraAiError) as caught:
        _look(_provider(tmp_path, timeout), started)
    assert caught.value.code == "CAMERA_AI_PROVIDER_TIMEOUT"
    assert caught.value.attempt_started is True and started == [1]


@pytest.mark.parametrize("sent,expected", [
    ("qwen3.8-flash-2026-09-01", "qwen3.8-flash-2026-09-01"), (None, None), ("bad name", None),
])
def test_reports_provider_model_name(tmp_path, sent, expected):
    reply = _look(_provider(tmp_path, lambda *_a: _stream(sent)))
    assert reply.model == expected
    assert (reply.content, reply.usage) == ("{}", Usage(1000, None, 200))


def test_cost():
    price = Price(Decimal(12), Decimal(36))
    assert str(p.cost_yuan(price, Usage(1000, 600, 200))) == "0.019200"
    assert p.cost_yuan(price, None) is None
