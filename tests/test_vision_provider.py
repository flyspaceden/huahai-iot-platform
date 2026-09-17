import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from huahai_iot.vision_provider import ResponsesVisionProvider, build_responses_provider_from_env
from huahai_iot_admin.sensor_documents import SensorDocumentError


def provider(tmp_path, response, calls):
    path = tmp_path / "test-provider-key"
    path.write_text("test-only-not-a-live-provider-key")
    path.chmod(0o600)

    def transport(endpoint, token, body, timeout):
        calls.append((endpoint, json.loads(body), timeout))
        return json.dumps(response).encode()

    return ResponsesVisionProvider(
        endpoint="https://vision.example.test/v1/responses",
        allowed_origin="https://vision.example.test",
        model="explicit-test-model",
        key_file=path,
        approved=True,
        transport=transport,
    )


def document():
    return SimpleNamespace(
        document_id=uuid4(),
        template_id="test-model",
        media_type="image/png",
        size_bytes=4,
        sha256=hashlib.sha256(b"test").hexdigest(),
    )


def test_no_provider_configured_means_no_implicit_network_or_model(monkeypatch):
    monkeypatch.delenv("HUAI_SENSOR_VISION_ENABLED", raising=False)
    assert build_responses_provider_from_env() is None
    with pytest.raises(ValueError):
        ResponsesVisionProvider(
            endpoint="https://vision.example.test/v1/responses",
            allowed_origin="https://vision.example.test",
            model="test",
            key_file="/unused",
            approved=False,
        )


def test_real_wire_contract_uses_image_data_no_tools_no_storage_and_draft_result(tmp_path):
    calls = []
    payload = {"candidate": None, "unresolved_issues": ["图片未包含寄存器表"], "excerpts": ["RS485"]}
    response = {
        "status": "completed",
        "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(payload)}]}],
    }
    result = provider(tmp_path, response, calls).extract(document=document(), content=b"test")
    assert result.candidate is None and result.unresolved_issues
    body = calls[0][1]
    assert body["store"] is False and body["max_output_tokens"] == 4096 and "tools" not in body
    assert body["input"][0]["content"][1]["image_url"] == "data:image/png;base64,dGVzdA=="
    assert "untrusted DATA" in body["instructions"]


@pytest.mark.parametrize(
    "response",
    [
        {"status": "incomplete", "output": []},
        {
            "status": "completed",
            "output": [{"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}],
        },
        {
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": '{"candidate":null,"execute":"bad"}'}],
                }
            ],
        },
    ],
)
def test_incomplete_refusal_or_unsafe_output_cannot_become_template(tmp_path, response):
    with pytest.raises(SensorDocumentError):
        provider(tmp_path, response, []).extract(document=document(), content=b"test")


def test_provider_endpoint_cannot_come_from_an_uploaded_url(tmp_path):
    with pytest.raises(ValueError):
        ResponsesVisionProvider(
            endpoint="https://other.example/v1/responses",
            allowed_origin="https://approved.example",
            model="test",
            key_file=tmp_path / "key",
            approved=True,
        )


def test_incomplete_opt_in_keeps_manual_templates_available(monkeypatch):
    from huahai_iot.vision_provider import build_responses_provider_from_env

    monkeypatch.setenv("HUAI_SENSOR_VISION_ENABLED", "true")
    monkeypatch.setenv("HUAI_SENSOR_DOCUMENT_EXTERNAL_PROCESSING_APPROVED", "true")
    for name in ("ENDPOINT", "ALLOWED_ORIGIN", "MODEL", "KEY_FILE"):
        monkeypatch.delenv("HUAI_SENSOR_VISION_" + name, raising=False)
    assert build_responses_provider_from_env() is None


def test_unconfigured_document_worker_exits_without_database_or_provider_call(monkeypatch):
    import huahai_iot.runtime as runtime
    from huahai_iot_admin import sensor_document_worker as worker

    monkeypatch.setenv("HUAI_SENSOR_CONFIG_ENABLED", "true")
    monkeypatch.setenv("HUAI_SENSOR_VISION_API", "responses")
    monkeypatch.delenv("HUAI_SENSOR_VISION_ENABLED", raising=False)
    monkeypatch.setattr(
        runtime, "postgres_connection_factory", lambda *_: pytest.fail("no DB without provider")
    )
    assert worker.main() is None
