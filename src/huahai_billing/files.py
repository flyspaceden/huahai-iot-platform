"""受保护文件读取：令牌等凭据只从属主本人、权限 0600 或更严的普通文件读。"""

from __future__ import annotations

import os
import stat


def read_protected(path: str, *, maximum_bytes: int = 4096) -> bytes:
    # 错误信息不带路径和内容，避免泄露到日志。
    if not isinstance(path, str) or not os.path.isabs(path):
        raise ValueError("protected file path must be absolute")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        raise ValueError("protected file cannot be opened") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("protected file must be a regular file")
        if info.st_uid != os.geteuid():
            raise ValueError("protected file must be owned by the service user")
        if info.st_mode & 0o077:
            raise ValueError("protected file permissions must be 0600 or stricter")
        if info.st_size <= 0 or info.st_size > maximum_bytes:
            raise ValueError("protected file has an invalid size")
        chunks: list[bytes] = []
        remaining = maximum_bytes + 1
        while remaining > 0:
            chunk = os.read(fd, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
    finally:
        os.close(fd)
    value = b"".join(chunks)
    if not value or len(value) > maximum_bytes:
        raise ValueError("protected file has an invalid size")
    return value


def read_token(path: str) -> str:
    try:
        token = read_protected(path).decode("utf-8").strip()
    except UnicodeDecodeError:
        raise ValueError("token file content is invalid") from None
    if (
        not 32 <= len(token) <= 256
        or any(c.isspace() for c in token)
        or not (token.isascii() and token.isprintable())
    ):
        raise ValueError("token file content is invalid")
    return token
