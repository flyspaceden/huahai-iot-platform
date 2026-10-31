"""仅供本地演练的出口候选；同 UID 可篡改核对日志，禁止真实外发。"""

from __future__ import annotations

import fcntl
import json
import os
import stat
import threading
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

MAX_JOURNAL_BYTES = 4 * 1024 * 1024


class EgressUnavailable(RuntimeError):
    """关闭或无法证明公司授权时，不发起外部识别。"""


class DefinitiveSettingRejection(RuntimeError):
    """调用方已确认设置命令明确拒绝且没有提交。"""


def _open_trusted_lock(path: Path) -> int:
    """锁文件须由部署预创建；运行账号不可替换文件或任一父目录。"""
    path = Path(path)
    if (not path.is_absolute() or ".." in path.parts or len(path.parts) < 3
            or os.geteuid() == 0):
        raise EgressUnavailable("出口须由非 root 账号使用可信绝对路径")
    directory = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                            dir_fd=directory)
            os.close(directory)
            directory = child
            info = os.fstat(directory)
            if info.st_uid != 0 or info.st_mode & 0o022:
                raise EgressUnavailable("出口锁目录必须由 root 控制且不可由其他账号写入")
        fd = os.open(path.name, os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
    finally:
        os.close(directory)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or info.st_mode & 0o077):
            raise EgressUnavailable("出口锁文件不安全")
        return fd
    except Exception:
        os.close(fd)
        raise


@dataclass
class _Company:
    send_lock: threading.Lock = field(default_factory=threading.Lock)
    change_lock: threading.Lock = field(default_factory=threading.Lock)
    entry_lock: threading.Lock = field(default_factory=threading.Lock)
    closing: threading.Event = field(default_factory=threading.Event)
    close_requested: threading.Event = field(default_factory=threading.Event)
    changing: threading.Event = field(default_factory=threading.Event)
    restore_pending: bool = False


class CandidateEgress:
    """仅用于隔离演练；正式使用须禁止旁路、保证所有配置经此出口。"""

    # shortcut: 同 UID 可伪造或截断日志，接入独立可信日志并复核前禁止真实外发。

    def __init__(self, lock_path: Path, read_enabled, write_enabled):
        self._read_enabled, self._write_enabled = read_enabled, write_enabled
        self._pid = os.getpid()
        self._state_lock, self._journal_lock = threading.Lock(), threading.Lock()
        self._companies: dict[UUID, _Company] = {}
        self._pending: dict[UUID, dict] = {}
        self._closed = self._fatal = False
        self._fd = _open_trusted_lock(lock_path)
        try:
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._load_journal()
        except BlockingIOError:
            os.close(self._fd)
            raise EgressUnavailable("本机已有图片识别出口") from None
        except Exception:
            os.close(self._fd)
            raise

    def _load_journal(self):
        size = os.fstat(self._fd).st_size
        if size > MAX_JOURNAL_BYTES:
            raise EgressUnavailable("出口核对记录过大")
        os.lseek(self._fd, 0, os.SEEK_SET)
        raw = b""
        while len(raw) < size:
            part = os.read(self._fd, size - len(raw))
            if not part:
                raise EgressUnavailable("出口核对记录不完整")
            raw += part
        try:
            if raw and not raw.endswith(b"\n"):
                raise ValueError()
            for line in raw.splitlines():
                record = json.loads(line)
                company, command = UUID(record["organization"]), UUID(record["command"])
                if record["event"] == "begin" and company not in self._pending:
                    if (set(record) != {"event", "organization", "command", "actor", "enabled", "version"}
                            or type(record["enabled"]) is not bool or type(record["version"]) is not int
                            or record["version"] < 0):
                        raise ValueError()
                    UUID(record["actor"])
                    self._pending[company] = record
                elif (record["event"] == "end" and set(record) == {"event", "organization", "command"}
                      and self._pending.get(company, {}).get("command") == str(command)):
                    del self._pending[company]
                else:
                    raise ValueError()
        except Exception:
            raise EgressUnavailable("出口核对记录损坏，暂停所有发送") from None

    def _record(self, record):
        company = UUID(record["organization"])
        raw = (json.dumps(record, separators=(",", ":")) + "\n").encode()
        with self._journal_lock:
            try:
                if os.fstat(self._fd).st_size + len(raw) > MAX_JOURNAL_BYTES:
                    raise OSError("journal full")
                if os.write(self._fd, raw) != len(raw):
                    raise OSError("short write")
                os.fsync(self._fd)
                if record["event"] == "begin":
                    self._pending[company] = record
                else:
                    del self._pending[company]
            except Exception:
                self._fatal = True
                raise EgressUnavailable("出口核对记录未安全保存，暂停所有发送") from None

    def _company(self, company: UUID) -> _Company:
        if not isinstance(company, UUID) or os.getpid() != self._pid:
            raise EgressUnavailable("出口进程或公司身份无效")
        with self._state_lock:
            if self._closed or self._fatal:
                raise EgressUnavailable("出口已关闭")
            state = self._companies.setdefault(company, _Company())
            if company in self._pending:
                state.closing.set()
            return state

    def _check_open(self):
        if os.getpid() != self._pid or self._closed or self._fatal:
            raise EgressUnavailable("出口已关闭")

    def _restore(self, state, company):
        try:
            enabled = self._read_enabled(company)
        except Exception:
            state.restore_pending = True
            state.closing.set()
            return
        state.restore_pending = False
        if enabled is True:
            state.closing.clear()
        else:
            state.closing.set()

    def send(self, company: UUID, transmit):
        """仅模拟入口串行；回调进入不证明真实数据已经发送。"""
        state = self._company(company)
        with state.send_lock:
            self._check_open()
            if state.changing.is_set() or state.close_requested.is_set():
                raise EgressUnavailable("公司图片识别设置正在更改")
            if state.restore_pending and company not in self._pending:
                self._restore(state, company)
            if state.changing.is_set() or state.close_requested.is_set():
                state.closing.set()
                raise EgressUnavailable("公司图片识别设置正在更改")
            if state.closing.is_set() or company in self._pending:
                raise EgressUnavailable("公司图片识别已暂停或设置待核对")
            try:
                enabled = self._read_enabled(company)
            except Exception:
                raise EgressUnavailable("无法确认公司图片识别设置") from None
            if enabled is not True:
                raise EgressUnavailable("公司图片识别已暂停")
            with state.entry_lock:
                self._check_open()
                if state.changing.is_set() or state.close_requested.is_set() or state.closing.is_set():
                    raise EgressUnavailable("公司图片识别设置正在更改")
                return transmit()

    def _execute_change(self, state, company, intent):
        command, actor = UUID(intent["command"]), UUID(intent["actor"])
        try:
            result = self._write_enabled(company, actor, intent["enabled"], intent["version"], command)
        except DefinitiveSettingRejection:
            self._record({"event": "end", "organization": str(company), "command": str(command)})
            self._restore(state, company)
            raise
        self._record({"event": "end", "organization": str(company), "command": str(command)})
        self._restore(state, company)
        return result

    def set_enabled(self, company: UUID, actor: UUID, enabled: bool, expected_version: int, command: UUID):
        """设置回调须完成事务内授权、版本核对和审计；成功返回须代表已提交。"""
        if (type(enabled) is not bool or not isinstance(command, UUID) or not isinstance(actor, UUID)
                or type(expected_version) is not int or expected_version < 0):
            raise ValueError("设置值或命令编号无效")
        state = self._company(company)
        with state.change_lock:
            state.close_requested.set()
            try:
                with state.entry_lock:
                    state.changing.set()
                    state.closing.set()
                with state.send_lock:
                    self._check_open()
                    if company in self._pending:
                        raise EgressUnavailable("原设置结果待核对")
                    intent = {"event": "begin", "organization": str(company), "actor": str(actor),
                              "enabled": enabled, "version": expected_version, "command": str(command)}
                    self._record(intent)
                    return self._execute_change(state, company, intent)
            finally:
                state.changing.clear()
                state.close_requested.clear()

    def _original_intent(self, company, actor, command):
        intent = self._pending.get(company)
        if (not intent or not isinstance(actor, UUID) or not isinstance(command, UUID)
                or intent["actor"] != str(actor) or intent["command"] != str(command)):
            raise EgressUnavailable("没有匹配的待核对设置")
        return intent

    def resolve(self, company: UUID, actor: UUID, command: UUID, read_receipt):
        """回执回调须核对公司、原命令和权限；不明确时返回 UNKNOWN。"""
        state = self._company(company)
        with state.change_lock, state.send_lock:
            self._check_open()
            intent = self._original_intent(company, actor, command)
            outcome = read_receipt(company, actor, command, intent["enabled"], intent["version"])
            if outcome not in {"APPLIED", "REJECTED"}:
                raise EgressUnavailable("原设置结果仍未确定")
            self._record({"event": "end", "organization": str(company), "command": str(command)})
            self._restore(state, company)
            return outcome

    def continue_original(self, company: UUID, actor: UUID, command: UUID):
        """只重用保存的原请求；回调须保证同一命令并发幂等。"""
        state = self._company(company)
        with state.change_lock, state.send_lock:
            self._check_open()
            intent = self._original_intent(company, actor, command)
            return self._execute_change(state, company, intent)

    def shutdown(self):
        if os.getpid() != self._pid:
            raise EgressUnavailable("不能从其他进程关闭出口")
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            states = list(self._companies.values())
            for state in states:
                state.closing.set()
        for state in states:
            with state.send_lock:
                pass
        os.close(self._fd)
