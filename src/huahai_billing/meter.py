"""模型调用计量包装：每个大模型调用点都经过这里。

- `configure` / `configure_from_env`：进程启动时设一次收费客户端；不设就完全不计量。
- `billing_call`：给一段业务代码挂上“这次调用是谁、为了什么”的身份（放在 contextvars 里，线程各自独立）。
- `metered_transport`：包住原 transport，在身份内每发一次请求就 authorize 一次；
  收费服务明确拒绝（allowed=false）时不调模型、不报用量，抛 `BillingDenied`；
  transport 抛异常立即报 FAILED / UNKNOWN 并原样再抛；拿到回应的等 `billing_call` 退出时
  按 SUCCEEDED / REJECTED 再报。
- `Call.begin` / `Call.finish`：给不走 HTTP 的模型（锦鲤评分）用；`begin` 的 Decision 由调用方自己看。
- `check`：开始一件事之前先问能不能用，不记账。

决定性约束：计量代码自身的任何异常都吞掉并打日志，绝不改变原 transport 的返回值和异常
（唯一例外是收费服务明确拒绝时的 `BillingDenied`）；`billing_call` 不吞业务异常。
"""

from __future__ import annotations

import contextvars
import functools
import json
import logging
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from huahai_billing.client import BillingClient, CallKey, Decision, Usage, client_from_env

logger = logging.getLogger(__name__)

SUCCEEDED = "SUCCEEDED"
REJECTED = "REJECTED"
FAILED = "FAILED"
UNKNOWN = "UNKNOWN"

_UNMETERED = Decision(True, "UNMETERED", None, False)
_FAILED_CODE_SUFFIXES = ("_AUTH_FAILED", "_RATE_LIMITED")

_client: BillingClient | None = None
_system = "IOT"
_current: contextvars.ContextVar[Call | None] = contextvars.ContextVar("huahai_billing_call", default=None)
_warn_lock = threading.Lock()
_warned_unscoped = False


class BillingDenied(Exception):
    """收费服务明确拒绝了这次模型调用（没开通 / 已到期 / 本周额度用完）。"""

    def __init__(self, reason: str, denied_objects: Sequence[str] = ()) -> None:
        super().__init__(reason)
        self.reason = reason
        self.denied_objects = tuple(denied_objects)


def configure(client: BillingClient | None, *, system: str = "IOT") -> None:
    """进程级，启动时调一次。传 None 关闭计量。"""
    global _client, _system
    _client = client
    _system = system


def configure_from_env(environ: Mapping[str, str] | None = None) -> bool:
    """按 HUAI_BILLING_* 环境变量配置；配置有误只打 ERROR 并按未配置处理。返回是否启用。"""
    try:
        client = client_from_env(environ)
    except Exception as exc:  # noqa: BLE001 - 配置错误不得影响业务进程启动
        logger.error("billing disabled: invalid configuration (%s)", exc)
        client = None
    configure(client)
    return client is not None


def check(feature: str, *, tenant_id: str | None, object_ids: Sequence[str] = ()) -> Decision:
    """开始之前先问能不能用，不记账；没配置客户端或出任何错都放行。"""
    client = _client
    if client is None:
        return _UNMETERED
    try:
        return client.check(feature=feature, tenant_id=tenant_id, object_ids=object_ids, system=_system)
    except Exception as exc:  # noqa: BLE001 - 计量故障不得影响业务
        logger.error("billing check raised: %s", type(exc).__name__)
        return _UNMETERED


@dataclass(frozen=True)
class _Pending:
    client: BillingClient
    key: CallKey
    model: str


class Call:
    """一次 `billing_call` 的状态。只由 `billing_call` 创建。"""

    def __init__(
        self, feature: str, *, tenant_id: str | None, source_id: str, attempt: int, object_ids: Sequence[str]
    ) -> None:
        self._feature = feature
        self._tenant_id = tenant_id
        self._source_id = source_id
        self._attempt = attempt
        self._object_ids = tuple(object_ids)
        self._lock = threading.Lock()
        self._seq = 0
        self._rejected = False
        self._closed = False
        self._responses: list[tuple[_Pending, Usage, datetime]] = []
        self._begun: _Pending | None = None

    # ---- 业务代码用 ----

    def reject(self) -> None:
        """结果没被采用：已拿到的回应在退出时报 REJECTED。"""
        self._rejected = True

    def begin(self, model: str) -> Decision:
        """给不走 HTTP 的模型用：authorize 并记下这一笔，之后 `finish` 报用量。"""
        try:
            client = _client
            if client is None or self._closed:
                return _UNMETERED
            with self._lock:
                previous, self._begun = self._begun, None
            if previous is not None:
                self._report(previous, UNKNOWN, Usage())
            pending = self._authorize(client, model)
            if pending is None:
                return _UNMETERED
            if _denial(pending) is not None:
                return pending[1]  # 被拒：调用方不会调模型，这一笔不记、不报
            with self._lock:
                self._begun = pending[0]
            return pending[1]
        except Exception as exc:  # noqa: BLE001
            logger.error("billing begin failed: %s", type(exc).__name__)
            return _UNMETERED

    def finish(self, outcome: str, usage: Usage) -> None:
        """立即报 `begin` 那一笔；没 begin 或重复 finish 什么都不做。"""
        try:
            with self._lock:
                pending, self._begun = self._begun, None
            if pending is not None:
                self._report(pending, outcome, usage)
        except Exception as exc:  # noqa: BLE001
            logger.error("billing finish failed: %s", type(exc).__name__)

    # ---- metered_transport 用 ----

    def _authorize(self, client: BillingClient, model: str) -> tuple[_Pending, Decision] | None:
        try:
            with self._lock:
                self._seq += 1
                seq = self._seq
            key = CallKey(_system, self._feature, self._source_id, self._attempt, seq)
            pending = _Pending(client, key, model)
        except Exception as exc:  # noqa: BLE001
            logger.error("billing call key failed: %s", type(exc).__name__)
            return None
        try:
            decision = client.authorize(
                key, tenant_id=self._tenant_id, object_ids=self._object_ids, model=model
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("billing authorize raised: %s", type(exc).__name__)
            decision = _UNMETERED
        return pending, decision

    def _record_response(
        self, pending: _Pending, raw: bytes, read_usage: Callable[[bytes], Usage | None]
    ) -> None:
        try:
            usage = read_usage(raw)
        except Exception as exc:  # noqa: BLE001
            logger.error("billing usage parse failed: %s", type(exc).__name__)
            usage = None
        with self._lock:
            self._responses.append((pending, usage or Usage(), datetime.now(UTC)))

    def _report(
        self, pending: _Pending, outcome: str, usage: Usage, occurred_at: datetime | None = None
    ) -> None:
        try:
            pending.client.report(
                pending.key,
                tenant_id=self._tenant_id,
                object_ids=self._object_ids,
                model=pending.model,
                outcome=outcome,
                usage=usage,
                occurred_at=occurred_at,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("billing report raised: %s", type(exc).__name__)

    def _close(self, errored: bool) -> None:
        with self._lock:
            self._closed = True
            responses, self._responses = self._responses, []
            begun, self._begun = self._begun, None
        outcome = REJECTED if errored or self._rejected else SUCCEEDED
        for pending, usage, occurred_at in responses:
            self._report(pending, outcome, usage, occurred_at)
        if begun is not None:
            self._report(begun, UNKNOWN, Usage())


@contextmanager
def billing_call(
    feature: str,
    *,
    tenant_id: str | None,
    source_id: str,
    attempt: int = 1,
    object_ids: Sequence[str] = (),
) -> Iterator[Call]:
    call = Call(feature, tenant_id=tenant_id, source_id=source_id, attempt=attempt, object_ids=object_ids)
    token = _current.set(call)
    errored = False
    try:
        yield call
    except BaseException:
        errored = True
        raise
    finally:
        try:
            _current.reset(token)
        except Exception as exc:  # noqa: BLE001 - 跨上下文退出等情况：照样收尾，不改变业务结果
            logger.error("billing scope reset failed: %s", type(exc).__name__)
        try:
            call._close(errored)
        except Exception as exc:  # noqa: BLE001 - 计量故障不得改变业务结果
            logger.error("billing scope close failed: %s", type(exc).__name__)


def openai_usage(raw: bytes) -> Usage | None:
    """读 OpenAI 兼容回应顶层 usage；不是合法非负整数的字段为空，整体读不到返回 None。"""
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(value, dict) or not isinstance(value.get("usage"), dict):
        return None
    usage = value["usage"]
    details = usage.get("prompt_tokens_details")
    image = details.get("image_tokens") if isinstance(details, dict) else None
    return Usage(
        input_tokens=_count(usage.get("prompt_tokens")),
        image_tokens=_count(image),
        output_tokens=_count(usage.get("completion_tokens")),
    )


def metered_transport(transport, *, read_usage: Callable[[bytes], Usage | None] = openai_usage):
    """返回与 transport 同签名的函数：(endpoint, token, body, timeout, **kwargs) -> bytes。"""

    @functools.wraps(transport)
    def send(endpoint, token, body, timeout, **kwargs):
        client = _client
        call = _current.get() if client is not None else None
        if client is None:
            return transport(endpoint, token, body, timeout, **kwargs)
        if call is None:
            _warn_unscoped()
            return transport(endpoint, token, body, timeout, **kwargs)
        prepared = call._authorize(client, _model_of(body))
        denied = _denial(prepared)
        if denied is not None:
            raise denied
        try:
            raw = transport(endpoint, token, body, timeout, **kwargs)
        except Exception as exc:
            if prepared is not None:
                call._report(prepared[0], _classify(exc), Usage())
            raise
        if prepared is not None:
            try:
                call._record_response(prepared[0], raw, read_usage)
            except Exception as exc:  # noqa: BLE001
                logger.error("billing record failed: %s", type(exc).__name__)
        return raw

    return send


def _denial(prepared: tuple[_Pending, Decision] | None) -> BillingDenied | None:
    """收费服务明确说“不放行”才拒绝；Decision 读不了一律当放行。"""
    try:
        if prepared is None or prepared[1].allowed is not False:
            return None
        decision = prepared[1]
        return BillingDenied(decision.reason or "", decision.denied_objects)
    except Exception as exc:  # noqa: BLE001
        logger.error("billing decision unreadable: %s", type(exc).__name__)
        return None


def _count(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _model_of(body: object) -> str:
    try:
        model = json.loads(body).get("model")
    except Exception:  # noqa: BLE001
        return "unknown"
    return model if isinstance(model, str) and model else "unknown"


def _classify(exc: BaseException) -> str:
    try:
        code = getattr(exc, "code", None)
    except Exception:  # noqa: BLE001
        return UNKNOWN
    if isinstance(code, str) and code.endswith(_FAILED_CODE_SUFFIXES):
        return FAILED
    return UNKNOWN


def _warn_unscoped() -> None:
    global _warned_unscoped
    with _warn_lock:
        if _warned_unscoped:
            return
        _warned_unscoped = True
    logger.warning("模型调用没有计量身份（未在 billing_call 内），本次不计量")
