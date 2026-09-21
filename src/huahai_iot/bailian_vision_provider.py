"""Beijing-only Bailian Qwen3-VL draft extraction; no SDK or implicit calls.

Wire reference: https://help.aliyun.com/zh/model-studio/vision
Image provenance, integrity and page limits are shared with the Responses
adapter. Only the wire serialization differs; output is never executable code.
"""

import json
import re
from urllib.parse import urlsplit

from huahai_iot_admin.sensor_documents import (
    MAX_PROVIDER_RESPONSE_BYTES,
    ProviderExtractionResult,
    SensorDocumentError,
)

from .mqtt_payload_adapter import _reject_constant, _unique_object
from .vision_provider import ResponsesVisionProvider, protected_model_key


class BailianVisionProvider(ResponsesVisionProvider):
    provider_code = "BAILIAN_QWEN_VISION_V1"
    endpoint_path = "/compatible-mode/v1/chat/completions"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        parsed = urlsplit(self.endpoint)
        hostname = parsed.hostname or ""
        workspace_host = re.fullmatch(r"[a-z0-9][a-z0-9-]{0,127}\.cn-beijing\.maas\.aliyuncs\.com", hostname)
        if parsed.port is not None or (hostname != "dashscope.aliyuncs.com" and not workspace_host):
            raise ValueError("approved Beijing Bailian endpoint required")
        if self.model not in {"qwen3-vl-plus", "qwen3.8-flash"}:
            raise ValueError("reviewed Bailian vision model required")

    def _perform_request(self, request):
        # Keep trusted instructions in a text part, not an uploaded page. The
        # vendor recommends user messages for the VL non-agent use case.
        content = [{"type": "text", "text": request["instructions"]}]
        for part in request["input"][0]["content"]:
            if part["type"] == "input_text":
                content.append({"type": "text", "text": part["text"]})
            elif part["type"] == "input_image":
                content.append({"type": "image_url", "image_url": {"url": part["image_url"]}})
            else:
                raise SensorDocumentError("AI_PROVIDER_REQUEST_INVALID")
        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": content}],
            "stream": False,
            "enable_thinking": False,
            "response_format": {"type": "json_object"},
        }
        token_limit_field = "max_completion_tokens" if self.model == "qwen3.8-flash" else "max_tokens"
        body[token_limit_field] = self.max_output_tokens
        try:
            token = protected_model_key(self.key_file)
        except SensorDocumentError:
            raise
        except (OSError, UnicodeError) as error:
            raise SensorDocumentError("AI_PROVIDER_TOKEN_UNAVAILABLE") from error
        try:
            raw = self.transport(self.endpoint, token, json.dumps(body, ensure_ascii=False).encode(), 30.0)
        except SensorDocumentError:
            raise
        except Exception as error:
            # A timeout can still be billable; never transparently retry it.
            raise SensorDocumentError("AI_PROVIDER_RESULT_UNCERTAIN") from error
        try:
            if type(raw) is not bytes or len(raw) > MAX_PROVIDER_RESPONSE_BYTES:
                raise SensorDocumentError("AI_PROVIDER_RESPONSE_TOO_LARGE")
            response = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
            if not isinstance(response, dict) or response.get("error"):
                raise SensorDocumentError("AI_PROVIDER_RESPONSE_INVALID")
            choices = response.get("choices")
            if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
                raise SensorDocumentError("AI_PROVIDER_RESPONSE_INVALID")
            choice = choices[0]
            if choice.get("finish_reason") != "stop":
                raise SensorDocumentError("AI_PROVIDER_RESPONSE_INCOMPLETE")
            if type(choice.get("index")) is not int or choice["index"] != 0:
                raise SensorDocumentError("AI_PROVIDER_RESPONSE_INVALID")
            message = choice.get("message")
            if not isinstance(message, dict) or message.get("role") != "assistant":
                raise SensorDocumentError("AI_PROVIDER_RESPONSE_INVALID")
            if message.get("refusal") or message.get("tool_calls") or message.get("function_call"):
                raise SensorDocumentError("AI_PROVIDER_REFUSED")
            text = message.get("content")
            if not isinstance(text, str) or not text.strip():
                raise SensorDocumentError("AI_PROVIDER_RESPONSE_INVALID")
            result = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
            return ProviderExtractionResult.model_validate(result)
        except SensorDocumentError:
            raise
        except Exception as error:
            raise SensorDocumentError("AI_PROVIDER_RESPONSE_INVALID") from error
