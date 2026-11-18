"""塘图同次响应的私有追加档案；不调用供应商、不改业务状态、不覆盖旧档案。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from uuid import UUID

MAX_RAW_BYTES = 8 * 1024 * 1024 + 1
MAX_DIAGNOSTIC_BYTES = 32768
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")


class ResponseArchiveError(RuntimeError):
    code = "POND_MAP_RESPONSE_ARCHIVE_FAILED"

    def __init__(self, reason):
        self.reason = reason
        super().__init__("pond-map response archive unavailable: " + reason)


def _uuid(value):
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        raise ResponseArchiveError("INVALID_BINDING") from None


def _hash(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ResponseArchiveError("INVALID_BINDING")
    return value


def _text(value, pattern, maximum):
    if not isinstance(value, str) or not 0 < len(value) <= maximum or not re.fullmatch(pattern, value):
        raise ResponseArchiveError("INVALID_BINDING")
    return value


def _diagnostic(value):
    allowed = {"error_type", "code", "error_count", "errors_truncated", "errors"}
    if type(value) is not dict or set(value) - allowed:
        raise ResponseArchiveError("DIAGNOSTIC_INVALID")
    result = {}
    for key in ("error_type", "code"):
        if key in value:
            text = value[key]
            if not isinstance(text, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,99}", text):
                raise ResponseArchiveError("DIAGNOSTIC_INVALID")
            result[key] = text
    if "error_count" in value:
        count = value["error_count"]
        if type(count) is not int or not 0 <= count <= 1000000:
            raise ResponseArchiveError("DIAGNOSTIC_INVALID")
        result["error_count"] = count
    if "errors_truncated" in value:
        if type(value["errors_truncated"]) is not bool:
            raise ResponseArchiveError("DIAGNOSTIC_INVALID")
        result["errors_truncated"] = value["errors_truncated"]
    if "errors" in value:
        errors = value["errors"]
        if type(errors) is not list or len(errors) > 100:
            raise ResponseArchiveError("DIAGNOSTIC_INVALID")
        result["errors"] = []
        for error in errors:
            if type(error) is not dict or set(error) != {"loc", "type"}:
                raise ResponseArchiveError("DIAGNOSTIC_INVALID")
            loc, kind = error["loc"], error["type"]
            if (
                type(loc) is not list
                or len(loc) > 16
                or not isinstance(kind, str)
                or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,79}", kind)
            ):
                raise ResponseArchiveError("DIAGNOSTIC_INVALID")
            if any(
                not (
                    (type(part) is int and 0 <= part <= 1000000)
                    or (isinstance(part, str) and _IDENTIFIER.fullmatch(part))
                )
                for part in loc
            ):
                raise ResponseArchiveError("DIAGNOSTIC_INVALID")
            result["errors"].append({"loc": list(loc), "type": kind})
        if result.get("error_count", len(errors)) < len(errors):
            raise ResponseArchiveError("DIAGNOSTIC_INVALID")
    if len(json.dumps(result, separators=(",", ":")).encode()) > MAX_DIAGNOSTIC_BYTES:
        raise ResponseArchiveError("DIAGNOSTIC_INVALID")
    return result


class PondMapResponseArchive:
    def __init__(self, private_root: Path, job: dict):
        self.private_root = Path(private_root)
        if not self.private_root.is_absolute() or ".." in self.private_root.parts or type(job) is not dict:
            raise ResponseArchiveError("INVALID_BINDING")
        try:
            self.binding = {
                key: _uuid(job[key]) for key in ("job_id", "organization_id", "map_id", "input_asset_id")
            }
            self.binding.update(
                {
                    "image_sha256": _hash(job["image_sha256"]),
                    "provider_code": _text(job["provider_code"], r"[A-Z][A-Z0-9_]*", 80),
                    "model": _text(job["model"], r"[A-Za-z0-9][A-Za-z0-9_.:/-]*", 128),
                    "provider_profile": _hash(job["provider_profile"]),
                    "processing_version": _text(job["processing_version"], r"[A-Za-z0-9][A-Za-z0-9_.-]*", 64),
                }
            )
            if "input_map_version" in job:
                if type(job["input_map_version"]) is not int or job["input_map_version"] < 1:
                    raise ResponseArchiveError("INVALID_BINDING")
                self.binding["input_map_version"] = job["input_map_version"]
        except KeyError:
            raise ResponseArchiveError("INVALID_BINDING") from None
        self.path = (
            self.private_root
            / "pond-map-responses"
            / self.binding["organization_id"]
            / self.binding["job_id"]
        )
        self._dir_fd = self._raw_fd = None
        self._digest = hashlib.sha256()
        self._bytes = 0
        self._prepared = self._started = self._transport = self._validated = False
        self._failed = self._closed = self._truncated = self._io_failed = False
        self._failures = 0

    def _state(self):
        return {
            "byte_size": self._bytes,
            "sha256": self._digest.hexdigest(),
            "truncated": self._truncated,
            "partial": not self._transport or self._truncated,
            "transport_complete": self._transport,
            "validated": self._validated,
            "failed": self._failed,
            "storage_failed": self._io_failed,
        }

    def _error(self, reason):
        self._failed = True
        raise ResponseArchiveError(reason)

    def _check(self):
        if not self._prepared or self._closed or self._failed or self._io_failed:
            self._error("NOT_READY")

    def _sync(self):
        try:
            if self._raw_fd is not None:
                os.fsync(self._raw_fd)
            if self._dir_fd is not None:
                os.fsync(self._dir_fd)
        except OSError:
            self._io_failed = True
            self._error("IO_ERROR")

    def _receipt(self, name, value):
        fd = None
        try:
            fd = os.open(
                name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self._dir_fd
            )
            os.fchmod(fd, 0o600)
            data = (
                json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
            ).encode()
            position = 0
            while position < len(data):
                count = os.write(fd, data[position:])
                if count <= 0:
                    raise OSError("short archive write")
                position += count
            os.fsync(fd)
            os.fsync(self._dir_fd)
        except OSError:
            self._io_failed = True
            self._error("IO_ERROR")
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    self._io_failed = self._failed = True
                    raise ResponseArchiveError("IO_ERROR") from None

    @staticmethod
    def _private_directory(parent, name):
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
            os.fsync(parent)
        except FileExistsError:
            pass
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            st = os.fstat(fd)
            if not stat.S_ISDIR(st.st_mode) or stat.S_IMODE(st.st_mode) != 0o700 or st.st_uid != os.geteuid():
                raise ResponseArchiveError("UNSAFE_DIRECTORY")
        except BaseException:
            os.close(fd)
            raise
        return fd

    def prepare(self, request_body: bytes):
        if self._prepared or self._closed or self._dir_fd is not None or self._failed:
            self._error("ORDER_INVALID")
        if type(request_body) is not bytes or not request_body:
            self._error("INVALID_REQUEST")
        root_fd = container_fd = org_fd = None
        try:
            root_fd = os.open(self.private_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            container_fd = self._private_directory(root_fd, "pond-map-responses")
            org_fd = self._private_directory(container_fd, self.binding["organization_id"])
            # 一个job只获得一个档案；已存在即停止，不能覆盖或接续未知的旧调用。
            os.mkdir(self.binding["job_id"], 0o700, dir_fd=org_fd)
            os.fsync(org_fd)
            self._dir_fd = os.open(
                self.binding["job_id"], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=org_fd
            )
            self._raw_fd = os.open(
                "response.raw",
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=self._dir_fd,
            )
            os.fchmod(self._raw_fd, 0o600)
            self._receipt(
                "metadata.json",
                {
                    "schema_version": 1,
                    "binding": self.binding,
                    "request": {
                        "sha256": hashlib.sha256(request_body).hexdigest(),
                        "byte_size": len(request_body),
                    },
                    "capture_limit": MAX_RAW_BYTES,
                    "capture_semantics": "TRANSPORT_READ_BYTES_ONLY",
                },
            )
            self._sync()
            self._prepared = True
        except FileExistsError:
            self._failed = True
            self._release()
            self._closed = True
            raise ResponseArchiveError("ARCHIVE_EXISTS") from None
        except (OSError, ResponseArchiveError):
            self._failed = True
            self._release()
            self._closed = True
            raise ResponseArchiveError("PREPARE_FAILED") from None
        finally:
            close_failed = False
            for fd in (org_fd, container_fd, root_fd):
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        close_failed = True
            if close_failed:
                self._io_failed = self._failed = True
                raise ResponseArchiveError("IO_ERROR")

    def started(self):
        self._check()
        if self._started:
            self._error("ORDER_INVALID")
        self._sync()
        self._receipt("01-started.json", {"phase": "STARTED"})
        self._started = True

    def write(self, data: bytes):
        self._check()
        if not self._started or self._transport or type(data) is not bytes:
            self._error("ORDER_INVALID")
        allowed = data[: max(0, MAX_RAW_BYTES - self._bytes)]
        position = 0
        try:
            while position < len(allowed):
                count = os.write(self._raw_fd, allowed[position:])
                if count <= 0:
                    raise OSError("short archive write")
                piece = allowed[position : position + count]
                self._digest.update(piece)
                self._bytes += count
                position += count
            os.fsync(self._raw_fd)
        except OSError:
            self._io_failed = True
            self._error("IO_ERROR")
        if len(data) > len(allowed) or self._bytes == MAX_RAW_BYTES:
            self._truncated = True
            self._failed = True
            self._receipt("capture-limit.json", {"phase": "CAPTURE_LIMIT", **self._state()})
            raise ResponseArchiveError("CAPTURE_LIMIT")

    def transport_complete(self):
        self._check()
        if not self._started or self._transport:
            self._error("ORDER_INVALID")
        self._sync()
        self._receipt(
            "02-transport.json",
            {"phase": "TRANSPORT_COMPLETE", **self._state(), "transport_complete": True, "partial": False},
        )
        self._transport = True

    def validated(self):
        self._check()
        if not self._transport or self._validated or self._truncated:
            self._error("ORDER_INVALID")
        self._sync()
        self._receipt("03-validated.json", {"phase": "VALIDATED", **self._state(), "validated": True})
        self._validated = True

    def failed(self, phase: str, diagnostic: dict):
        if self._closed or self._dir_fd is None or not self._prepared:
            raise ResponseArchiveError("NOT_READY")
        self._failed = True
        if not isinstance(phase, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", phase):
            raise ResponseArchiveError("DIAGNOSTIC_INVALID")
        clean = _diagnostic(diagnostic)
        if self._failures >= 8:
            raise ResponseArchiveError("DIAGNOSTIC_LIMIT")
        self._sync()
        self._receipt(
            "failure-" + str(self._failures) + ".json",
            {"phase": phase.upper(), "diagnostic": clean, **self._state()},
        )
        self._failures += 1

    def _release(self):
        failed = False
        for attribute in ("_raw_fd", "_dir_fd"):
            fd = getattr(self, attribute)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    failed = True
                finally:
                    setattr(self, attribute, None)
        if failed:
            self._io_failed = self._failed = True
            raise ResponseArchiveError("IO_ERROR")

    def close(self):
        if self._closed:
            return
        try:
            if self._dir_fd is not None:
                self._sync()
                self._receipt("04-closed.json", {"phase": "CLOSED", **self._state()})
        finally:
            try:
                self._release()
            finally:
                self._closed = True
