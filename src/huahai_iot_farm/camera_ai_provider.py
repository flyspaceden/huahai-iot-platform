"""果园摄像头 AI 看照片：配置、成本和单次模型调用。

请求、解析和错误分类都用知识库识别那一套，这里只换配置来源和错误码前缀。
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from .kb_recognition_provider import (
    LONG_EDGE,
    MAX_OUTPUT_TOKENS,
    MODELS,
    KbProviderError,
    KbRecognitionProvider,
    KbRecognitionSettings,
    Price,
    ProviderReply,
    Usage,
    _flag,
    _parse_prices,
    bailian_connection,
)

DEFAULT_SCREEN_MODEL = "qwen3.8-flash"
DEFAULT_REVIEW_MODEL = "qwen3.8-max-0902"
# 随每条结论存档；要和 KbRecognitionProvider 实际发出的参数一致，改那边时这里一起改。
PARAMS = {
    "temperature": 0,
    "enable_thinking": False,
    "long_edge": LONG_EDGE,
    "max_output_tokens": MAX_OUTPUT_TOKENS,
}
# 与结论表 model_reported 列的约束一致。
_MODEL_NAME = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


@dataclass(frozen=True)
class CameraAiSettings:
    endpoint: str
    allowed_origin: str
    key_file: Path
    screen_model: str
    review_model: str
    prices: Mapping[str, Price]


def settings_from_env(environ: Mapping[str, str] | None = None) -> CameraAiSettings | None:
    """两个开关都为 true 才启用；启用后任一配置不合法即 ValueError（启动即报错）。不读密钥、不联网。"""
    env = os.environ if environ is None else environ
    if not (
        _flag(env, "HUAI_CAMERA_AI_ENABLED")
        and _flag(env, "HUAI_CAMERA_AI_EXTERNAL_PROCESSING_APPROVED")
    ):
        return None
    endpoint, allowed_origin, key_file = bailian_connection(env)
    screen = env.get("HUAI_CAMERA_AI_SCREEN_MODEL", "").strip() or DEFAULT_SCREEN_MODEL
    review = env.get("HUAI_CAMERA_AI_REVIEW_MODEL", "").strip() or DEFAULT_REVIEW_MODEL
    if screen not in MODELS or review not in MODELS:
        raise ValueError("HUAI_CAMERA_AI_SCREEN_MODEL、HUAI_CAMERA_AI_REVIEW_MODEL 须在识别白名单内")
    prices = _parse_prices(env.get("HUAI_CAMERA_AI_PRICES", ""), "HUAI_CAMERA_AI_PRICES")
    if screen not in prices or review not in prices:
        raise ValueError("HUAI_CAMERA_AI_PRICES 缺少初筛或复核模型的单价")
    return CameraAiSettings(endpoint, allowed_origin, key_file, screen, review, prices)


class CameraAiError(Exception):
    """只带安全错误码；attempt_started=True 表示可能已扣费，不得重发。"""

    def __init__(self, code: str, attempt_started: bool, usage: Usage | None = None):
        super().__init__(code)
        self.code = code
        self.attempt_started = attempt_started
        self.usage = usage


class CameraAiProvider:
    """一次 look 至多发出一次请求；构造不读密钥、不联网。"""

    def __init__(self, settings: CameraAiSettings, *, transport):
        self.settings = settings
        self._provider = KbRecognitionProvider(
            KbRecognitionSettings(
                endpoint=settings.endpoint,
                allowed_origin=settings.allowed_origin,
                key_file=settings.key_file,
                model=settings.screen_model,
                fallback_model=None,
                prices=settings.prices,
            ),
            transport=transport,
        )

    def look(
        self, *, model: str, prompt: str, image: bytes, on_attempt_started: Callable[[], None]
    ) -> ProviderReply:
        """image 是缩好的 JPEG。收费拒绝（BillingDenied）和回调抛的错都原样抛出。"""
        if model not in self.settings.prices:
            # 没有单价就估不出成本，不能先把钱花出去。
            raise CameraAiError("CAMERA_AI_MODEL_INVALID", False)
        try:
            reply = self._provider.recognize(
                model=model, prompt=prompt, images=[image], on_attempt_started=on_attempt_started
            )
        except KbProviderError as error:
            code = error.code.replace("KB_RECOGNITION_", "CAMERA_AI_", 1)
            raise CameraAiError(code, error.attempt_started, error.usage) from None
        if reply.model is not None and not _MODEL_NAME.fullmatch(reply.model):
            # 名字写不进库会让整条结论丢掉，钱却已经花了，所以只丢名字。
            reply = replace(reply, model=None)
        return reply


def cost_yuan(price: Price, usage: Usage | None) -> Decimal | None:
    """单价是元/百万 token；用量缺数就不估，返回 None。"""
    if usage is None or usage.input_tokens is None or usage.output_tokens is None:
        return None
    total = usage.input_tokens * price.input + usage.output_tokens * price.output
    return (total / 1_000_000).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
