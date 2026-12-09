"""收费服务接入用客户端。

决定性约束：authorize / check / quota / report 永远不向业务代码抛异常，也不阻塞模型调用。
连不上就放行（fail-open）、短超时、熔断 30 秒，用量落本地留存目录，恢复后补报。
补报靠服务端按调用编号幂等，同一笔只算一次。
"""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import logging
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlencode

from huahai_billing.files import read_token

logger = logging.getLogger(__name__)

_MAX_RESPONSE_BYTES = 1024 * 1024
_BREAKER_SECONDS = 30.0
_AUTO_FLUSH_SECONDS = 30.0
_MAX_SPOOL_FILES = 10_000
_STALE_SENDING_SECONDS = 300.0
_MAX_OBJECT_IDS = 200  # 与收费服务的字段限制一致；超了服务端会整条拒收（422），用量就丢了
_object_ids_warned = threading.Event()  # 截断提示每个进程只打一次
_URL_PATTERN = re.compile(r"^http://127\.0\.0\.1:\d{2,5}$")


def _limit_object_ids(object_ids: Sequence[str]) -> list[str]:
    """转成字符串、按出现顺序去重，最多留前 200 个（超了服务端会拒收整条用量）。"""
    unique = list(dict.fromkeys(str(item) for item in object_ids))
    if len(unique) > _MAX_OBJECT_IDS:
        if not _object_ids_warned.is_set():
            _object_ids_warned.set()
            logger.warning(
                "billing object_ids truncated to %s (got %s); further truncations not logged",
                _MAX_OBJECT_IDS,
                len(unique),
            )
        unique = unique[:_MAX_OBJECT_IDS]
    return unique


@dataclass(frozen=True)
class CallKey:
    system: str
    feature: str
    source_id: str
    attempt: int = 1
    seq: int = 1


@dataclass(frozen=True)
class Usage:
    input_tokens: int | None = None
    image_tokens: int | None = None
    output_tokens: int | None = None
    calls: int | None = None
    images: int | None = None
    seconds: float | None = None


@dataclass(frozen=True)
class Decision:
    allowed: bool
    mode: str
    reason: str | None
    reachable: bool
    denied_objects: tuple[str, ...] = ()


_UNREACHABLE = Decision(True, "UNREACHABLE", None, False)


def _decision(status: int, value: object) -> Decision | None:
    """authorize / check 的应答 → Decision；形状不对回 None。多出的字段（如 would_deny）不管。"""
    if (
        status != 200
        or not isinstance(value, dict)
        or not isinstance(value.get("allowed"), bool)
        or not isinstance(value.get("mode"), str)
        or not (value.get("reason") is None or isinstance(value.get("reason"), str))
    ):
        return None
    denied = value.get("denied_objects")
    if denied is None:
        denied = []
    if not isinstance(denied, list) or not all(isinstance(item, str) for item in denied):
        return None
    return Decision(value["allowed"], value["mode"], value["reason"], True, tuple(denied))


class BillingError(Exception):
    """只有 admin() 会抛。"""

    def __init__(self, status: int, code: str):
        super().__init__(f"{status} {code}")
        self.status = status
        self.code = code


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.URLError("redirect refused")


class _Unreachable(Exception):
    """连不上 / 超时 / 断线：触发熔断。"""


def _now_utc() -> str:
    return datetime.now(UTC).isoformat()


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


class BillingClient:
    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        spool_dir: Path | None = None,
        timeout: float = 1.5,
        opener=None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._spool_dir = Path(spool_dir) if spool_dir is not None else None
        self._timeout = timeout
        self._opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        self._clock = clock
        self._state_lock = threading.Lock()
        self._flush_lock = threading.Lock()
        self._breaker_until: float | None = None
        self._last_flush: float | None = None
        self._recover_stale_sending()

    def __repr__(self) -> str:  # 不让令牌出现在任何 repr 里
        return f"BillingClient(base_url={self._base_url!r})"

    # ---- 公开接口 ----

    def authorize(
        self, key: CallKey, *, tenant_id: str | None, object_ids: Sequence[str], model: str
    ) -> Decision:
        try:
            if self._breaker_open():
                return _UNREACHABLE
            body = self._base_body(key, tenant_id, object_ids, model)
            try:
                status, value = self._send("POST", "/v1/authorize", body)
            except _Unreachable:
                self._trip()
                return _UNREACHABLE
            decision = _decision(status, value)
            if decision is None:
                logger.warning("billing authorize unexpected response status=%s", status)
                return _UNREACHABLE
            self._maybe_auto_flush()
            return decision
        except Exception as exc:  # noqa: BLE001 - 计量故障不得影响业务
            logger.error("billing authorize failed: %s", type(exc).__name__)
            return _UNREACHABLE

    def check(
        self,
        *,
        feature: str,
        tenant_id: str | None,
        object_ids: Sequence[str],
        timeout: float | None = None,
        system: str = "IOT",
    ) -> Decision:
        """只问“现在能不能用”，服务端不写任何记录。永不抛错：拿不到答案就放行（reachable=False）。"""
        try:
            if self._breaker_open():
                return _UNREACHABLE
            body = {
                "system": str(system),
                "feature": str(feature),
                "tenant_id": None if tenant_id is None else str(tenant_id),
                "object_ids": _limit_object_ids(object_ids),
            }
            try:
                status, value = self._send("POST", "/v1/check", body, timeout=timeout)
            except _Unreachable:
                self._trip()
                return _UNREACHABLE
            decision = _decision(status, value)
            if decision is None:
                logger.warning("billing check unexpected response status=%s", status)
                return _UNREACHABLE
            return decision
        except Exception as exc:  # noqa: BLE001 - 计量故障不得影响业务
            logger.error("billing check failed: %s", type(exc).__name__)
            return _UNREACHABLE

    def quota(self, tenant_id: str, *, timeout: float | None = None) -> dict | None:
        """公司本周额度概况；连不上、出错、形状不对都回 None，永不抛错。"""
        try:
            if self._breaker_open():
                return None
            path = "/v1/tenants/" + quote(str(tenant_id), safe="") + "/quota"
            try:
                status, value = self._send("GET", path, None, timeout=timeout)
            except _Unreachable:
                self._trip()
                return None
            if status != 200 or not isinstance(value, dict):
                logger.warning("billing quota unexpected response status=%s", status)
                return None
            return value
        except Exception as exc:  # noqa: BLE001 - 计量故障不得影响业务
            logger.error("billing quota failed: %s", type(exc).__name__)
            return None

    def report(
        self,
        key: CallKey,
        *,
        tenant_id: str | None,
        object_ids: Sequence[str],
        model: str,
        outcome: str,
        usage: Usage,
        occurred_at: datetime | None = None,
    ) -> bool:
        body: dict | None = None
        try:
            body = self._base_body(key, tenant_id, object_ids, model)
            body["outcome"] = outcome
            body.update(asdict(usage))
            body["occurred_at"] = _iso(occurred_at) if occurred_at is not None else _now_utc()
            if not self._breaker_open():
                try:
                    status, _value = self._send("POST", "/v1/usage", body)
                except _Unreachable:
                    self._trip()
                else:
                    if status == 200:
                        self._maybe_auto_flush()
                        return True
                    logger.warning("billing usage rejected status=%s", status)
            self._spool(key, body)
            return False
        except Exception as exc:  # noqa: BLE001 - 计量故障不得影响业务
            logger.error("billing report failed: %s", type(exc).__name__)
            try:
                if body is not None:
                    self._spool(key, body)
            except Exception:  # noqa: BLE001
                pass
            return False

    def flush(self, limit: int = 20) -> int:
        if self._spool_dir is None or not self._flush_lock.acquire(blocking=False):
            return 0
        try:
            # 长跑进程也要收回别的进程崩溃时留下的 .sending（仍按 300 秒的年龄规则，不抢正在发的）
            self._recover_stale_sending()
            with self._state_lock:
                self._last_flush = self._clock()
            return self._flush_locked(limit)
        except Exception as exc:  # noqa: BLE001
            logger.error("billing flush failed: %s", type(exc).__name__)
            return 0
        finally:
            self._flush_lock.release()

    def admin(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        body: Mapping[str, object] | None = None,
    ) -> dict:
        if not path.startswith("/v1/") or "?" in path or "#" in path:
            raise ValueError("invalid billing admin path")
        if query:
            path = path + "?" + urlencode(dict(query))
        try:
            status, value = self._send(method, path, dict(body) if body is not None else None)
        except _Unreachable:
            raise BillingError(503, "BILLING_UNAVAILABLE") from None
        if 200 <= status < 300:
            if isinstance(value, dict):
                return value
            raise BillingError(503, "BILLING_UNAVAILABLE")
        code = "BILLING_UNAVAILABLE"
        if isinstance(value, dict) and isinstance(value.get("error"), dict):
            candidate = value["error"].get("code")
            if isinstance(candidate, str) and candidate:
                code = candidate
        raise BillingError(status, code)

    # ---- HTTP ----

    def _send(
        self, method: str, path: str, body: dict | None, *, timeout: float | None = None
    ) -> tuple[int, object]:
        """返回 (状态码, 解析后的 JSON 或 None)。连不上 / 超时抛 _Unreachable。"""
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self._base_url + path, data=data, headers=headers, method=method)
        limit = self._timeout if timeout is None else timeout
        try:
            with self._opener.open(request, timeout=limit) as response:
                status = response.status
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                raw = exc.read(_MAX_RESPONSE_BYTES + 1)
            except Exception:  # noqa: BLE001
                raw = b""
            finally:
                exc.close()
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            raise _Unreachable(type(exc).__name__) from None
        if len(raw) > _MAX_RESPONSE_BYTES:
            return status, None
        try:
            return status, json.loads(raw) if raw else None
        except ValueError:
            return status, None

    # ---- 熔断与自动补报 ----

    def _breaker_open(self) -> bool:
        with self._state_lock:
            return self._breaker_until is not None and self._clock() < self._breaker_until

    def _trip(self) -> None:
        with self._state_lock:
            self._breaker_until = self._clock() + _BREAKER_SECONDS
        logger.warning("billing service unreachable; skipping network for %ss", int(_BREAKER_SECONDS))

    def _maybe_auto_flush(self) -> None:
        if self._spool_dir is None:
            return
        with self._state_lock:
            now = self._clock()
            due = self._last_flush is None or now - self._last_flush >= _AUTO_FLUSH_SECONDS
            if due:
                self._last_flush = now
        if due and not self._flush_lock.locked():
            # 后台线程补报，绝不拖慢当前这次模型调用。
            threading.Thread(target=self.flush, name="billing-auto-flush", daemon=True).start()

    # ---- 本地留存 ----

    @staticmethod
    def _base_body(key: CallKey, tenant_id: str | None, object_ids: Sequence[str], model: str) -> dict:
        return {
            "system": key.system,
            "feature": key.feature,
            "source_id": key.source_id,
            "attempt": key.attempt,
            "seq": key.seq,
            "tenant_id": None if tenant_id is None else str(tenant_id),
            "object_ids": _limit_object_ids(object_ids),
            "model": str(model),
        }

    @staticmethod
    def _file_name(key: CallKey) -> str:
        raw = f"{key.system}|{key.feature}|{key.source_id}|{key.attempt}|{key.seq}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest() + ".json"

    def _spool(self, key: CallKey, body: dict) -> None:
        record = json.dumps(body, ensure_ascii=False, sort_keys=True)
        if self._spool_dir is None:
            logger.error("billing usage not recorded (no spool dir): %s", record)
            return
        try:
            self._spool_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            count = sum(1 for entry in os.scandir(self._spool_dir) if entry.is_file(follow_symlinks=False))
            if count >= _MAX_SPOOL_FILES:
                logger.error("billing spool full; usage not recorded: %s", record)
                return
            fd, tmp_name = tempfile.mkstemp(dir=self._spool_dir, prefix=".", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(record)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, self._spool_dir / self._file_name(key))
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_name)
                raise
        except OSError as exc:
            logger.error("billing spool write failed (%s); usage: %s", type(exc).__name__, record)

    def _pending(self, limit: int) -> list[Path]:
        entries = []
        for entry in os.scandir(self._spool_dir):
            if not entry.name.endswith(".json") or not entry.is_file(follow_symlinks=False):
                continue
            try:
                entries.append((entry.stat(follow_symlinks=False).st_mtime_ns, entry.name))
            except FileNotFoundError:
                continue
        entries.sort()
        return [self._spool_dir / name for _mtime, name in entries[:limit]]

    def _flush_locked(self, limit: int) -> int:
        if not self._spool_dir.is_dir() or self._breaker_open():
            return 0
        sent = 0
        for path in self._pending(limit):
            sending = path.with_suffix(".sending")
            try:
                os.replace(path, sending)  # 抢占：别的线程或进程已在发就跳过
                os.utime(sending)  # 记下抢占时间，避免被别的进程当成遗留件收回
            except FileNotFoundError:
                continue
            try:
                body = json.loads(sending.read_text(encoding="utf-8"))
                if not isinstance(body, dict):
                    raise ValueError("spool record is not an object")
            except (OSError, ValueError):
                self._reject(sending, path.name, "unreadable")
                continue
            try:
                status, _value = self._send("POST", "/v1/usage", body)
            except _Unreachable:
                self._trip()
                self._restore(sending, path)
                break
            except Exception as exc:  # noqa: BLE001 - 不让已抢占的记录卡在 .sending
                logger.error("billing replay failed: %s", type(exc).__name__)
                self._restore(sending, path)
                break
            if status == 200:
                sending.unlink(missing_ok=True)
                sent += 1
            elif status == 422:
                self._reject(sending, path.name, "422")
            else:
                logger.warning("billing replay stopped status=%s", status)
                self._restore(sending, path)
                break
        return sent

    @staticmethod
    def _restore(sending: Path, path: Path) -> None:
        with contextlib.suppress(FileNotFoundError):
            os.replace(sending, path)

    def _reject(self, sending: Path, name: str, why: str) -> None:
        rejected = self._spool_dir / "rejected"
        rejected.mkdir(mode=0o700, exist_ok=True)
        try:
            os.replace(sending, rejected / name)
        except FileNotFoundError:
            return
        logger.error("billing spool record rejected (%s): %s", why, name)

    def _recover_stale_sending(self) -> None:
        if self._spool_dir is None:
            return
        try:
            cutoff = time.time() - _STALE_SENDING_SECONDS
            for entry in os.scandir(self._spool_dir):
                if (
                    entry.name.endswith(".sending")
                    and entry.is_file(follow_symlinks=False)
                    and entry.stat(follow_symlinks=False).st_mtime < cutoff
                ):
                    path = Path(entry.path)
                    self._restore(path, path.with_suffix(".json"))
        except FileNotFoundError:
            return
        except OSError as exc:
            logger.error("billing spool recovery failed: %s", type(exc).__name__)


def client_from_env(
    environ: Mapping[str, str] | None = None, *, prefix: str = "HUAI_BILLING", timeout: float = 1.5
) -> BillingClient | None:
    """timeout 默认 1.5 秒给计量用；后台管理接口（8081）传更长的值。"""
    env = os.environ if environ is None else environ
    url = env.get(f"{prefix}_URL", "").strip()
    if not url:
        return None
    if not _URL_PATTERN.fullmatch(url) or not 0 < int(url.rsplit(":", 1)[1]) < 65536:
        raise ValueError(f"{prefix}_URL must be http://127.0.0.1:<port>")
    token_file = env.get(f"{prefix}_TOKEN_FILE", "").strip()
    try:
        token = read_token(token_file)
    except (ValueError, OSError):
        raise ValueError(f"{prefix}_TOKEN_FILE is unreadable or invalid") from None
    spool_raw = env.get(f"{prefix}_SPOOL_DIR", "").strip()
    spool_dir = None
    if spool_raw:
        if not os.path.isabs(spool_raw):
            raise ValueError(f"{prefix}_SPOOL_DIR must be an absolute path")
        spool_dir = Path(spool_raw)
    return BillingClient(base_url=url, token=token, spool_dir=spool_dir, timeout=timeout)
