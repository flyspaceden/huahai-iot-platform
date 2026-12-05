"""AI 拍照识别：配置、单价、缩图与百炼调用（假传输，不联网、不读真实密钥）。"""

from __future__ import annotations

import io
import json
from decimal import Decimal

import pytest
from PIL import Image

from huahai_iot_farm import kb_recognition_provider as p
from huahai_iot_farm.pond_map_provider import PondMapProviderError

ENDPOINT = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
ORIGIN = "https://dashscope.aliyuncs.com"
PRICES = '{"qwen3.8-flash":{"input":0.8,"output":2.7}}'


def _env(**overrides):
    env = {
        "HUAI_KB_RECOGNITION_ENABLED": "true",
        "HUAI_KB_RECOGNITION_EXTERNAL_PROCESSING_APPROVED": "TRUE",
        "HUAI_SENSOR_VISION_API": "bailian",
        "HUAI_SENSOR_VISION_ENDPOINT": ENDPOINT,
        "HUAI_SENSOR_VISION_ALLOWED_ORIGIN": ORIGIN,
        "HUAI_SENSOR_VISION_KEY_FILE": "/etc/huahai/kb-test-key",
        "HUAI_KB_RECOGNITION_PRICES": PRICES,
    }
    env.update(overrides)
    return {k: v for k, v in env.items() if v is not None}


def _settings(key_file, **overrides):
    env = _env(HUAI_SENSOR_VISION_KEY_FILE=str(key_file), **overrides)
    return p.settings_from_env(env, require_prices=False)


def _key_file(tmp_path):
    key = tmp_path / "key"
    key.write_text("test-placeholder-token")
    key.chmod(0o600)
    return key


def _reply(content='{"outcome":"NO_MATCH"}', usage=None):
    envelope = {"choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": content}}]}
    if usage is not None:
        envelope["usage"] = usage
    return json.dumps(envelope).encode()


def _call(provider):
    return provider.recognize(model="qwen3.8-flash", prompt="x", images=[b"a"],
                              on_attempt_started=lambda: None)


def test_settings_off_unless_both_switches():
    assert p.settings_from_env({"HUAI_KB_RECOGNITION_ENABLED": "true"}, require_prices=False) is None
    assert p.settings_from_env(_env(HUAI_KB_RECOGNITION_EXTERNAL_PROCESSING_APPROVED="false"),
                               require_prices=False) is None


def test_settings_default_model_and_whitelist():
    settings = p.settings_from_env(_env(HUAI_KB_RECOGNITION_MODEL=""), require_prices=True)
    assert settings.model == "qwen3.8-flash"
    with pytest.raises(ValueError):
        p.settings_from_env(_env(HUAI_KB_RECOGNITION_MODEL="qwen3.7-plus"), require_prices=False)
    with pytest.raises(ValueError):
        p.settings_from_env(_env(HUAI_SENSOR_VISION_ENDPOINT="https://api.openai.com/compatible-mode/v1/chat/completions",
                                 HUAI_SENSOR_VISION_ALLOWED_ORIGIN="https://api.openai.com"),
                            require_prices=False)


@pytest.mark.parametrize("model", [*p.MODELS, "qwen3.7-plus"])
def test_every_whitelisted_model_passes_config(model):
    env = _env(HUAI_KB_RECOGNITION_MODEL=model, HUAI_KB_RECOGNITION_FALLBACK_MODEL="")
    if model == "qwen3.7-plus":
        with pytest.raises(ValueError):
            p.settings_from_env(env, require_prices=False)
    else:
        assert p.settings_from_env(env, require_prices=False).model == model


def test_settings_fallback_model():
    assert p.settings_from_env(_env(), require_prices=False).fallback_model == "qwen4-35b-a3b"
    for blank in ("", "  "):
        assert p.settings_from_env(_env(HUAI_KB_RECOGNITION_FALLBACK_MODEL=blank),
                                   require_prices=False).fallback_model is None
    assert p.settings_from_env(_env(HUAI_KB_RECOGNITION_FALLBACK_MODEL="qwen4-max"),
                               require_prices=False).fallback_model == "qwen4-max"
    for bad in ("qwen3.8-flash", "gpt-4o"):
        with pytest.raises(ValueError):
            p.settings_from_env(_env(HUAI_KB_RECOGNITION_FALLBACK_MODEL=bad), require_prices=False)
    settings = p.settings_from_env(_env(), require_prices=True)
    assert settings.fallback_usable("qwen4-35b-a3b") is False
    assert settings.fallback_usable(None) is False
    assert settings.priced_models() == ["qwen3.8-flash"]


def test_prices_parse_and_required_for_default_model():
    settings = p.settings_from_env(_env(), require_prices=True)
    assert settings.prices["qwen3.8-flash"] == p.Price(Decimal("0.8"), Decimal("2.7"))
    with pytest.raises(ValueError):
        p.settings_from_env(_env(HUAI_KB_RECOGNITION_PRICES='{"qwen4-max":{"input":1,"output":2}}'),
                            require_prices=True)
    with pytest.raises(ValueError):
        p.settings_from_env(_env(HUAI_KB_RECOGNITION_PRICES='{"gpt":{"input":1,"output":2}}'),
                            require_prices=False)


def test_downscale_rotates_flattens_and_bounds_size():
    buffer = io.BytesIO()
    exif = Image.Exif()
    exif[0x0112] = 6
    Image.new("RGB", (6000, 4000), (10, 120, 30)).save(buffer, "JPEG", exif=exif)
    original = buffer.getvalue()
    snapshot = bytes(original)
    result = p.downscale(original)
    with Image.open(io.BytesIO(result)) as image:
        assert (image.size, image.mode, image.format) == ((1067, 1600), "RGB", "JPEG")
    assert original == snapshot

    buffer = io.BytesIO()
    Image.new("RGBA", (300, 200), (0, 0, 0, 0)).save(buffer, "PNG")
    with Image.open(io.BytesIO(p.downscale(buffer.getvalue()))) as image:
        assert (image.mode, image.format) == ("RGB", "JPEG")
        assert image.getpixel((5, 5))[0] > 240


@pytest.mark.parametrize("model", p.MODELS)
def test_request_body_and_started_order(tmp_path, model):
    key = _key_file(tmp_path)
    events, bodies = [], []

    def transport(endpoint, token, body, timeout):
        events.append("transport")
        assert (endpoint, token, timeout) == (ENDPOINT, "test-placeholder-token", p.TIMEOUT_SECONDS)
        bodies.append(body)
        return _reply()

    provider = p.KbRecognitionProvider(_settings(key), transport=transport)
    reply = provider.recognize(model=model, prompt="请识别", images=[b"a", b"b", b"c"],
                               on_attempt_started=lambda: events.append("started"))
    assert events == ["started", "transport"]
    assert reply.content == '{"outcome":"NO_MATCH"}'
    assert str(key).encode() not in bodies[0]
    body = json.loads(bodies[0])
    assert body["model"] == model
    assert body["enable_thinking"] is False and body["stream"] is True and body["temperature"] == 0
    assert body["stream_options"] == {"include_usage": True}
    assert body["response_format"] == {"type": "json_object"}
    limit = "max_completion_tokens" if model == "qwen3.8-flash" else "max_tokens"
    other = "max_tokens" if model == "qwen3.8-flash" else "max_completion_tokens"
    assert body[limit] == p.MAX_OUTPUT_TOKENS and other not in body
    [message] = body["messages"]
    assert message["role"] == "user"
    assert message["content"][0] == {"type": "text", "text": "请识别"}
    urls = [part["image_url"]["url"] for part in message["content"][1:]]
    assert len(urls) == 3 and all(url.startswith("data:image/jpeg;base64,") for url in urls)


def test_error_mapping(tmp_path):
    key = _key_file(tmp_path)
    cases = {
        "POND_MAP_PROVIDER_TIMEOUT": ("KB_RECOGNITION_PROVIDER_TIMEOUT", "UNKNOWN"),
        "POND_MAP_PROVIDER_AUTH_FAILED": ("KB_RECOGNITION_PROVIDER_FAILED", "FAILED"),
        "POND_MAP_PROVIDER_RATE_LIMITED": ("KB_RECOGNITION_PROVIDER_FAILED", "FAILED"),
        "POND_MAP_RESULT_INVALID": ("KB_RECOGNITION_PROVIDER_RESULT_UNKNOWN", "UNKNOWN"),
    }
    for source, (code, outcome) in cases.items():
        def transport(*_args, source=source):
            raise PondMapProviderError(source, attempt_started=True)

        provider = p.KbRecognitionProvider(_settings(key), transport=transport)
        with pytest.raises(p.KbProviderError) as caught:
            _call(provider)
        error = caught.value
        assert (error.code, error.attempt_started, error.usage_outcome) == (code, True, outcome)

    started = []
    provider = p.KbRecognitionProvider(_settings(tmp_path / "missing"),
                                       transport=lambda *_a: pytest.fail("不应发出请求"))
    with pytest.raises(p.KbProviderError) as caught:
        provider.recognize(model="qwen3.8-flash", prompt="x", images=[b"a"],
                           on_attempt_started=lambda: started.append(1))
    assert caught.value.code == "KB_RECOGNITION_PROVIDER_NOT_CONFIGURED"
    assert caught.value.attempt_started is False and started == []

    usage = {"prompt_tokens": 10, "completion_tokens": 1024}
    envelope = {"choices": [{"index": 0, "finish_reason": "length",
                             "message": {"role": "assistant", "content": "{"}}], "usage": usage}
    provider = p.KbRecognitionProvider(_settings(key), transport=lambda *_a: json.dumps(envelope).encode())
    with pytest.raises(p.KbProviderError) as caught:
        _call(provider)
    assert caught.value.code == "KB_RECOGNITION_PROVIDER_RESULT_UNKNOWN"
    assert caught.value.usage == p.Usage(10, None, 1024)


def test_usage_parsed_from_stream_envelope(tmp_path):
    key = _key_file(tmp_path)
    usage = {"prompt_tokens": 1000, "completion_tokens": 200, "prompt_tokens_details": {"image_tokens": 600}}
    provider = p.KbRecognitionProvider(_settings(key), transport=lambda *_a: _reply(usage=usage))
    reply = _call(provider)
    assert reply.usage == p.Usage(1000, 600, 200)

    provider = p.KbRecognitionProvider(_settings(key), transport=lambda *_a: _reply())
    reply = _call(provider)
    assert reply.usage is None
