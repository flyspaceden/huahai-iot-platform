"""百炼单次HTTP响应的有界SSE读取；不联网、不重连，不接受未完整结束的文本。"""

from __future__ import annotations

import io
import json
import math
import time

MAX_WIRE_BYTES = 8 * 1024 * 1024
MAX_LINE_BYTES = 256 * 1024
MAX_EVENT_BYTES = 1024 * 1024
MAX_CONTENT_BYTES = 1024 * 1024
MAX_ENVELOPE_BYTES = 1024 * 1024
INVALID = "POND_MAP_STREAM_INVALID"
INCOMPLETE = "POND_MAP_STREAM_INCOMPLETE"
TOO_LARGE = "POND_MAP_STREAM_TOO_LARGE"
TIMEOUT = "POND_MAP_STREAM_TIMEOUT"


def _require(condition, code=INVALID):
    if not condition:
        raise ValueError(code)


def _object(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result)
        result[key] = value
    return result


def _constant(_):
    raise ValueError(INVALID)


def _float(value):
    result = float(value)
    _require(math.isfinite(result))
    return result


def _plain(part):
    _require(all(part.get(key) is None for key in ("tool_calls", "function_call", "refusal")))
    _require(all(content in (None, "", [], {}) for key, content in part.items()
                 if key.startswith("reasoning")))


class _Events:
    def __init__(self):
        self.data, self.parts = [], []
        self.event_bytes = self.content_bytes = 0
        self.assistant = self.finished = self.done = False
        self.usage = None
        self.metadata = {}

    def line(self, raw):
        self.event_bytes += len(raw)
        _require(self.event_bytes <= MAX_EVENT_BYTES, TOO_LARGE)
        try:
            text = raw[:-1].removesuffix(b"\r").decode("utf-8")
        except UnicodeError:
            raise ValueError(INVALID) from None
        if not text:
            data, self.data = self.data, []
            self.event_bytes = 0
            if data:
                self.event("\n".join(data))
        elif not text.startswith(":"):
            field, separator, value = text.partition(":")
            value = value.removeprefix(" ") if separator else ""
            if field == "data":
                self.data.append(value)
            elif field == "event":
                _require(value != "error")
            # id/retry及未知SSE字段仅为数据，绝不触发重连。

    def event(self, text):
        if text == "[DONE]":
            _require(self.finished and self.assistant and self.content_bytes > 0, INCOMPLETE)
            self.done = True
            return
        try:
            value = json.loads(text, object_pairs_hook=_object, parse_constant=_constant, parse_float=_float)
        except (ValueError, TypeError, RecursionError):
            raise ValueError(INVALID) from None
        _require(type(value) is dict and "error" not in value)
        for key in ("id", "model"):
            if key in value:
                current = value[key]
                _require(type(current) is str and 0 < len(current) <= 256 and bool(current.strip()))
                _require(key not in self.metadata or self.metadata[key] == current)
                self.metadata.setdefault(key, current)
        _plain(value)
        choices = value.get("choices")
        if type(choices) is list and not choices:
            _require(self.finished and self.usage is None and type(value.get("usage")) is dict)
            _require("delta" not in value and "message" not in value)
            self.usage = value["usage"]
            return
        _require(not self.finished)
        _require(type(choices) is list and len(choices) == 1)
        choice = choices[0]
        _require(type(choice) is dict and type(choice.get("index")) is int and choice["index"] == 0)
        _require("message" not in choice)
        delta = choice.get("delta")
        _require(type(delta) is dict)
        for part in (choice, delta):
            _plain(part)
        _require(set(delta) <= {"role", "content", "tool_calls", "function_call", "refusal",
                                "reasoning_content", "reasoning", "reasoning_details"})
        if "role" in delta:
            _require(delta["role"] == "assistant")
            self.assistant = True
        content = delta.get("content")
        _require(content is None or type(content) is str)
        if content is not None:
            try:
                self.content_bytes += len(content.encode("utf-8"))
            except UnicodeError:
                raise ValueError(INVALID) from None
            _require(self.content_bytes <= MAX_CONTENT_BYTES, TOO_LARGE)
            self.parts.append(content)
        reason = choice.get("finish_reason")
        _require(reason is None or reason == "stop")
        self.finished = reason == "stop"

    def envelope(self):
        _require(self.done, INCOMPLETE)
        result = {"choices": [{"index": 0, "finish_reason": "stop",
                               "message": {"role": "assistant", "content": "".join(self.parts)}}]}
        if self.usage is not None:
            result["usage"] = self.usage
        try:
            wire = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except (ValueError, TypeError, RecursionError):
            raise ValueError(INVALID) from None
        _require(len(wire) <= MAX_ENVELOPE_BYTES, TOO_LARGE)
        return result


def _now(clock):
    try:
        value = clock()
        _require(type(value) in (int, float) and math.isfinite(value))
        return value
    except Exception:
        raise ValueError(INVALID) from None


def _deadline(clock, deadline):
    if _now(clock) >= deadline:
        raise TimeoutError(TIMEOUT)


def _read(response, *, deadline=None, clock=None):
    state, raw, pending = _Events(), bytearray(), bytearray()
    while True:
        if deadline is not None:
            _deadline(clock, deadline)
        try:
            block = response.readline(min(MAX_LINE_BYTES + 1 - len(pending), MAX_WIRE_BYTES + 1 - len(raw)))
        except TimeoutError:
            raise TimeoutError(TIMEOUT) from None
        except Exception:
            raise ValueError(INVALID) from None
        if deadline is not None:
            _deadline(clock, deadline)
        _require(type(block) is bytes)
        _require(bool(block), INCOMPLETE)
        raw.extend(block)
        pending.extend(block)
        _require(len(raw) <= MAX_WIRE_BYTES and len(pending) <= MAX_LINE_BYTES, TOO_LARGE)
        if not pending.endswith(b"\n"):
            continue
        _require(b"\n" not in pending[:-1])
        state.line(bytes(pending))
        pending.clear()
        if deadline is not None:
            _deadline(clock, deadline)
        if state.done:
            return bytes(raw), state.envelope(), state.metadata.get("model")


def decode_bailian_sse_with_model(raw: bytes) -> tuple[dict, str | None]:
    """同 decode_bailian_sse，另带出供应商回报的模型名；没报就是 None。"""
    _require(type(raw) is bytes)
    _require(len(raw) <= MAX_WIRE_BYTES, TOO_LARGE)
    consumed, result, model = _read(io.BytesIO(raw))
    _require(not raw[len(consumed):].strip(b"\r\n"))
    return result, model


def decode_bailian_sse(raw: bytes) -> dict:
    """重组一个index0 assistant；必须同时有stop和独立、完整的[DONE]事件。"""
    return decode_bailian_sse_with_model(raw)[0]


def read_bailian_sse(response, *, timeout, clock=time.monotonic) -> bytes:
    """返回原SSE字节；逐readline前后检查总期限，心跳不续期。

    不能中断阻塞的readline；其阻塞上限须由调用方socket idle timeout提供。
    重组envelope的1MiB限制以compact UTF-8 JSON计，不记录供应商元数据。
    """
    try:
        _require(type(timeout) in (int, float) and timeout > 0 and math.isfinite(timeout))
    except OverflowError:
        raise ValueError(INVALID) from None
    deadline = _now(clock) + timeout
    _require(math.isfinite(deadline))
    raw, _, _ = _read(response, deadline=deadline, clock=clock)
    return raw
