"""农事计量装配：用量读取（普通 JSON / 百炼流式）、只包一层、包过的默认 transport 仍拿到 response_sink。
不联网、不读真实密钥。"""

import json

from test_pond_map_provider import envelope, extract
from test_pond_map_provider import provider as pond_provider

from huahai_billing.client import Usage
from huahai_iot_farm import pond_map_provider
from huahai_iot_farm.billing_meter import farm_transport, farm_usage
from huahai_iot_farm.runtime import provider_options


def sse(*events):
    frames = b"".join(b"data: " + json.dumps(event).encode() + b"\n\n" for event in events)
    return frames + b"data: [DONE]\n\n"


SSE_SAMPLE = sse(
    {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "{}"}, "finish_reason": "stop"}]},
    {"choices": [], "usage": {"prompt_tokens": 1748, "completion_tokens": 97,
                              "prompt_tokens_details": {"image_tokens": 696}}},
)


def test_farm_usage_reads_plain_json_and_stream_envelope():
    plain = json.dumps({"usage": {"prompt_tokens": 7, "completion_tokens": 3}}).encode()
    assert farm_usage(plain) == Usage(input_tokens=7, output_tokens=3)
    assert farm_usage(SSE_SAMPLE) == Usage(input_tokens=1748, image_tokens=696, output_tokens=97)
    assert farm_usage(b"garbage") is None


def test_farm_transport_wraps_the_raw_bounded_https_exactly_once():
    transport = farm_transport()
    assert transport.__wrapped__ is pond_map_provider.bounded_https
    assert not hasattr(pond_map_provider.bounded_https, "__wrapped__")


def test_provider_options_give_every_farm_provider_one_metered_layer(monkeypatch, tmp_path):
    key = tmp_path / "bailian.key"
    key.write_text("placeholder-not-a-key\n")
    key.chmod(0o600)
    for name, value in {
        "HUAI_SENSOR_VISION_ENABLED": "true",
        "HUAI_POND_MAP_EXTERNAL_PROCESSING_APPROVED": "true",
        "HUAI_KB_RECOGNITION_ENABLED": "true",
        "HUAI_KB_RECOGNITION_EXTERNAL_PROCESSING_APPROVED": "true",
        "HUAI_KB_RECOGNITION_PRICES": '{"qwen3.8-flash":{"input":0.8,"output":2.7}}',
        "HUAI_KB_RECOGNITION_FALLBACK_MODEL": "",
        "HUAI_FARM_REPORT_LLM_ENABLED": "true",
        "HUAI_FARM_AI_REPORT_LLM_ENABLED": "true",
        "HUAI_FARM_KOI_SUMMARY_LLM_ENABLED": "true",
        "HUAI_FARM_REPORT_EXTERNAL_PROCESSING_APPROVED": "true",
        "HUAI_SENSOR_VISION_API": "bailian",
        "HUAI_SENSOR_VISION_ENDPOINT": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        "HUAI_SENSOR_VISION_ALLOWED_ORIGIN": "https://dashscope.aliyuncs.com",
        "HUAI_SENSOR_VISION_MODEL": "qwen3.8-flash",
        "HUAI_SENSOR_VISION_KEY_FILE": str(key),
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("HUAI_KB_RECOGNITION_MODEL", raising=False)
    providers = [
        provider_options(task="pond-map")["pond_map_provider"],
        provider_options(task="kb-recognition")["kb_recognition_provider"],
        provider_options(task="quality-reports")["quality_report_provider"],
        provider_options(task="ai-reports")["ai_report_provider"],
        provider_options(task="koi-routine")["koi_summary_provider"],
    ]
    for item in providers:
        assert item.transport.__wrapped__ is pond_map_provider.bounded_https, type(item).__name__


class Sink:
    def __init__(self):
        self.events = []

    def prepare(self, body):
        self.events.append("prepare")

    def started(self):
        self.events.append("started")

    def write(self, raw):
        self.events.append("write")

    def transport_complete(self):
        self.events.append("complete")

    def validated(self):
        self.events.append("validated")

    def failed(self, phase, diagnostic):
        self.events.append("failed")


def test_wrapped_default_transport_still_receives_response_sink(monkeypatch, tmp_path):
    seen = []

    def fake_bounded_https(endpoint, token, body, timeout, *, response_sink=None):
        seen.append(response_sink)
        raw = json.dumps(envelope("bailian")).encode()
        if response_sink is not None:
            response_sink.write(raw)
        return raw

    monkeypatch.setattr(pond_map_provider, "bounded_https", fake_bounded_https)
    adapter, _, _ = pond_provider(tmp_path, api="bailian", transport=farm_transport())
    sink = Sink()
    extract(adapter, response_sink=sink)
    assert seen == [sink]
    assert sink.events == ["prepare", "started", "write", "complete", "validated"]
