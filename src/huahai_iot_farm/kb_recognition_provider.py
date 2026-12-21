"""病虫害知识库 AI 拍照识别：配置、单价、缩图与百炼调用。

构造配置与适配器都不读密钥、不联网；密钥只在每次调用前经 protected_model_key 读取。
一次 recognize 至多发出一次请求，绝不自动重发（换后备模型由后台进程按任务行决定）。
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from huahai_billing.meter import BillingDenied
from huahai_iot.vision_provider import protected_model_key

from .pond_map_provider import PondMapProviderError, bounded_https

log = logging.getLogger(__name__)

# 识别白名单：只此五个；新常量，不改塘图/传感器文档/质量报告的白名单。
MODELS = ("qwen3.8-flash", "qwen3-vl-plus", "qwen4-35b-a3b", "qwen4-max", "qwen3.8-max-0902")
DEFAULT_MODEL = "qwen3.8-flash"
DEFAULT_FALLBACK_MODEL = "qwen4-35b-a3b"
TIMEOUT_SECONDS = 60.0
MAX_OUTPUT_TOKENS = 1024
LONG_EDGE = 1600
JPEG_QUALITY = 85
MAX_PRICE = Decimal("1000")
MAX_STREAM_BYTES = 8 * 1024 * 1024
MAX_RESPONSE_BYTES = 1024 * 1024
_BAILIAN_PATH = "/compatible-mode/v1/chat/completions"


@dataclass(frozen=True)
class Price:
    """元/百万 token。"""

    input: Decimal
    output: Decimal


@dataclass(frozen=True)
class KbRecognitionSettings:
    endpoint: str
    allowed_origin: str
    key_file: Path
    model: str
    fallback_model: str | None
    prices: Mapping[str, Price]

    def fallback_usable(self, job_fallback: str | None) -> bool:
        """任务冻结的后备模型非空、等于本进程自己配置的后备模型、且本进程有它的单价，才允许自动换。
        本进程后备留空 = 一律不换（即使任务冻结了代码默认后备、单价表里恰好有它的价）。"""
        return bool(job_fallback) and job_fallback == self.fallback_model and job_fallback in self.prices

    def switchable_fallbacks(self) -> list[str]:
        """传给认领函数（清扫时判断能否换后备）的模型清单：只有本进程配置且有单价的那一个后备，否则为空。"""
        return [self.fallback_model] if self.fallback_usable(self.fallback_model) else []


def _flag(env: Mapping[str, str], key: str) -> bool:
    return env.get(key, "").strip().casefold() == "true"


def _valid_endpoint(endpoint: str, allowed_origin: str) -> bool:
    """与 PondMapVisionProvider 的百炼校验一致：只允许北京百炼 HTTPS endpoint。"""
    try:
        parsed, origin = urlsplit(endpoint), urlsplit(allowed_origin)
        host = parsed.hostname or ""
        return (
            (
                host == "dashscope.aliyuncs.com"
                or bool(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,127}\.cn-beijing\.maas\.aliyuncs\.com", host))
            )
            and not any(ord(char) < 33 for char in endpoint + allowed_origin)
            and parsed.scheme == origin.scheme == "https"
            and parsed.netloc == origin.netloc
            and parsed.port is None
            and parsed.path == _BAILIAN_PATH
            and origin.path in ("", "/")
            and not any(
                [
                    parsed.query,
                    parsed.fragment,
                    parsed.username,
                    parsed.password,
                    origin.query,
                    origin.fragment,
                    origin.username,
                    origin.password,
                ]
            )
        )
    except (TypeError, ValueError):
        return False


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_):
    raise ValueError("nonfinite JSON number")


def _price_value(value) -> Decimal:
    if type(value) is bool or type(value) not in (int, Decimal):
        raise ValueError("price must be a number")
    amount = Decimal(value)
    if not amount.is_finite() or not Decimal(0) <= amount <= MAX_PRICE:
        raise ValueError("price out of range")
    return amount


def _parse_prices(raw: str, name: str = "HUAI_KB_RECOGNITION_PRICES") -> dict[str, Price]:
    if not raw.strip():
        return {}
    try:
        value = json.loads(raw, object_pairs_hook=_unique_object, parse_float=Decimal,
                           parse_constant=_reject_constant)
    except (ValueError, InvalidOperation):
        raise ValueError(f"{name} 不是合法 JSON") from None
    if type(value) is not dict:
        raise ValueError(f"{name} 必须是对象")
    prices = {}
    for model, price in value.items():
        if model not in MODELS or type(price) is not dict or set(price) != {"input", "output"}:
            raise ValueError(f"{name} 含不支持的模型或格式")
        try:
            prices[model] = Price(_price_value(price["input"]), _price_value(price["output"]))
        except (ValueError, InvalidOperation):
            raise ValueError(f"{name} 单价须在 0～1000") from None
    return prices


def bailian_connection(env: Mapping[str, str]) -> tuple[str, str, Path]:
    """读百炼地址、允许的来源和密钥路径，不合格即 ValueError；不读密钥。"""
    if env.get("HUAI_SENSOR_VISION_API", "").strip().casefold() != "bailian":
        raise ValueError("AI 识别要求 HUAI_SENSOR_VISION_API=bailian")
    endpoint = env.get("HUAI_SENSOR_VISION_ENDPOINT", "").strip()
    allowed_origin = env.get("HUAI_SENSOR_VISION_ALLOWED_ORIGIN", "").strip()
    key_file = env.get("HUAI_SENSOR_VISION_KEY_FILE", "").strip()
    if not (endpoint and allowed_origin and key_file):
        raise ValueError("AI 识别要求配置百炼 endpoint、allowed origin 与密钥文件路径")
    if not _valid_endpoint(endpoint, allowed_origin):
        raise ValueError("AI 识别只支持北京百炼 endpoint")
    if not Path(key_file).is_absolute():
        raise ValueError("HUAI_SENSOR_VISION_KEY_FILE 必须是绝对路径")
    return endpoint, allowed_origin, Path(key_file)


def settings_from_env(
    environ: Mapping[str, str] | None = None, *, require_prices: bool
) -> KbRecognitionSettings | None:
    """两个开关都为 true 才启用；启用后任一配置不合法即 ValueError（启动即报错）。

    不读密钥、不联网；只校验密钥文件是绝对路径。
    """
    env = os.environ if environ is None else environ
    if not (
        _flag(env, "HUAI_KB_RECOGNITION_ENABLED")
        and _flag(env, "HUAI_KB_RECOGNITION_EXTERNAL_PROCESSING_APPROVED")
    ):
        return None
    endpoint, allowed_origin, key_file = bailian_connection(env)
    model = env.get("HUAI_KB_RECOGNITION_MODEL", "").strip() or DEFAULT_MODEL
    if model not in MODELS:
        raise ValueError("HUAI_KB_RECOGNITION_MODEL 不在识别白名单内")
    if "HUAI_KB_RECOGNITION_FALLBACK_MODEL" not in env:
        fallback: str | None = DEFAULT_FALLBACK_MODEL
    else:
        fallback = env["HUAI_KB_RECOGNITION_FALLBACK_MODEL"].strip() or None
    if fallback is not None and (fallback not in MODELS or fallback == model):
        raise ValueError("HUAI_KB_RECOGNITION_FALLBACK_MODEL 须在白名单内且不同于主模型")
    prices = _parse_prices(env.get("HUAI_KB_RECOGNITION_PRICES", ""))
    if require_prices:
        if model not in prices:
            raise ValueError("HUAI_KB_RECOGNITION_PRICES 缺少主模型单价")
        if fallback is not None and fallback not in prices:
            # 后备没价不报错，只是不自动换；日志不含密钥或路径。
            log.warning("kb recognition fallback model %s has no price; automatic fallback disabled",
                        fallback)
    return KbRecognitionSettings(
        endpoint=endpoint,
        allowed_origin=allowed_origin,
        key_file=key_file,
        model=model,
        fallback_model=fallback,
        prices=prices,
    )


def downscale(content: bytes, *, long_edge: int = LONG_EDGE) -> bytes:
    """只在内存里生成缩小副本：转正方向 → RGB（透明铺白底）→ 长边 ≤long_edge → JPEG q85。"""
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(content)) as source:
        image = ImageOps.exif_transpose(source)
        if image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info):
            rgba = image.convert("RGBA")
            flattened = Image.new("RGB", rgba.size, (255, 255, 255))
            flattened.paste(rgba, mask=rgba.getchannel("A"))
            image = flattened
        elif image.mode != "RGB":
            image = image.convert("RGB")
        image.thumbnail((long_edge, long_edge))
        output = io.BytesIO()
        image.save(output, "JPEG", quality=JPEG_QUALITY)
    return output.getvalue()


@dataclass(frozen=True)
class Usage:
    input_tokens: int | None
    image_tokens: int | None
    output_tokens: int | None


def _count(value) -> int | None:
    return value if type(value) is int and value >= 0 else None


def parse_usage(value: object) -> Usage | None:
    """读 prompt_tokens / completion_tokens / prompt_tokens_details.image_tokens；不合法的数当 None。"""
    if type(value) is not dict:
        return None
    details = value.get("prompt_tokens_details")
    image = details.get("image_tokens") if type(details) is dict else None
    return Usage(_count(value.get("prompt_tokens")), _count(image), _count(value.get("completion_tokens")))


class KbProviderError(Exception):
    """只带安全错误码；attempt_started=True 表示已可能扣费，不得自动重发同一模型。"""

    def __init__(
        self,
        code: str,
        attempt_started: bool,
        usage_outcome: Literal["FAILED", "UNKNOWN"] = "UNKNOWN",
        *,
        usage: Usage | None = None,
    ):
        super().__init__(code)
        self.code = code
        self.attempt_started = attempt_started
        self.usage_outcome = usage_outcome
        self.usage = usage


@dataclass(frozen=True)
class ProviderReply:
    content: str
    usage: Usage | None
    model: str | None = None  # 供应商回报的模型名，没报就是 None


def _decode(raw) -> dict:
    if type(raw) is not bytes or not 1 <= len(raw) <= MAX_STREAM_BYTES:
        raise ValueError("invalid response size")
    if raw.lstrip().startswith(b"{"):
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("invalid response size")
        value = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    else:
        from .pond_map_stream import decode_bailian_sse_with_model

        value, model = decode_bailian_sse_with_model(raw)
        if model is not None:
            value["model"] = model
    if type(value) is not dict:
        raise ValueError("invalid provider response")
    return value


class KbRecognitionProvider:
    """百炼兼容模式单次调用；构造不读密钥、不联网。"""

    def __init__(
        self, settings: KbRecognitionSettings, *, transport=bounded_https,
        max_output_tokens: int = MAX_OUTPUT_TOKENS, timeout: float = TIMEOUT_SECONDS,
    ):
        if not isinstance(settings, KbRecognitionSettings) or not callable(transport):
            raise ValueError("explicit kb recognition provider configuration required")
        self.settings, self.transport = settings, transport
        self.max_output_tokens, self.timeout = max_output_tokens, timeout

    def _request(self, model: str, prompt: str, images: Sequence[bytes]) -> bytes:
        limit = "max_completion_tokens" if model == "qwen3.8-flash" else "max_tokens"
        content = [{"type": "text", "text": prompt}]
        content.extend(
            {"type": "image_url",
             "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")}}
            for image in images
        )
        body = {
            "model": model,
            "stream": True,
            "stream_options": {"include_usage": True},
            "enable_thinking": False,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            limit: self.max_output_tokens,
            "messages": [{"role": "user", "content": content}],
        }
        return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()

    def recognize(
        self,
        *,
        model: str,
        prompt: str,
        images: Sequence[bytes],
        on_attempt_started: Callable[[], None],
    ) -> ProviderReply:
        """读密钥 → on_attempt_started() → 发出一次请求。回调抛错时不发请求、原样抛出。"""
        if (
            model not in MODELS
            or type(prompt) is not str
            or not 1 <= len(images) <= 3
            or any(type(image) is not bytes or not image for image in images)
            or not callable(on_attempt_started)
        ):
            raise KbProviderError("KB_RECOGNITION_MODEL_INVALID" if model not in MODELS
                                  else "KB_RECOGNITION_INPUT_INVALID", False, "FAILED")
        body = self._request(model, prompt, images)
        try:
            token = protected_model_key(self.settings.key_file)
        except Exception:
            raise KbProviderError("KB_RECOGNITION_PROVIDER_NOT_CONFIGURED", False, "FAILED") from None
        on_attempt_started()
        try:
            raw = self.transport(self.settings.endpoint, token, body, self.timeout)
        except BillingDenied:
            raise  # 收费服务拒绝：请求没发出，原样交给识别进程按“被拒绝”收尾（不当成结果未知、不换后备）
        except PondMapProviderError as error:
            if error.code.endswith(("_AUTH_FAILED", "_RATE_LIMITED")):
                raise KbProviderError("KB_RECOGNITION_PROVIDER_FAILED", True, "FAILED") from None
            if error.code.endswith("_TIMEOUT"):
                raise KbProviderError("KB_RECOGNITION_PROVIDER_TIMEOUT", True, "UNKNOWN") from None
            raise KbProviderError("KB_RECOGNITION_PROVIDER_RESULT_UNKNOWN", True, "UNKNOWN") from None
        except TimeoutError:
            raise KbProviderError("KB_RECOGNITION_PROVIDER_TIMEOUT", True, "UNKNOWN") from None
        except Exception:
            raise KbProviderError("KB_RECOGNITION_PROVIDER_RESULT_UNKNOWN", True, "UNKNOWN") from None
        try:
            response = _decode(raw)
        except Exception:
            raise KbProviderError("KB_RECOGNITION_PROVIDER_RESULT_UNKNOWN", True, "UNKNOWN") from None
        usage = parse_usage(response.get("usage"))
        choices = response.get("choices")
        choice = choices[0] if type(choices) is list and len(choices) == 1 else None
        message = choice.get("message") if type(choice) is dict else None
        if (
            response.get("error")
            or type(choice) is not dict
            or choice.get("finish_reason") != "stop"
            or type(message) is not dict
            or type(message.get("content")) is not str
        ):
            raise KbProviderError("KB_RECOGNITION_PROVIDER_RESULT_UNKNOWN", True, "UNKNOWN", usage=usage)
        reported = response.get("model")
        return ProviderReply(message["content"], usage, reported if type(reported) is str else None)
