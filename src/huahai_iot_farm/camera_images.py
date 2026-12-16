"""果园摄像头：把盒子传来的照片边收边核对，落到照片目录，并做缩略图。

文件名就是资产编号。先写临时文件，全部核对通过、刷盘后才改成正式名字，不覆盖已有文件。
权限显式设成 0640（农事接口在本组里，只读）；UMask 只会减权限，不能指望它。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import secrets
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID

from PIL import Image

from .koi_fish_photos import make_thumbnail

log = logging.getLogger(__name__)

MAX_PHOTO_BYTES = 3_000_000
MAX_PIXELS = 40_000_000
FILE_MODE = 0o640
_JPEG_HEAD = b"\xff\xd8\xff"


class ImageRejected(Exception):
    def __init__(self, code: str, status: int):
        super().__init__(code)
        self.code, self.status = code, status


def _sync(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _jpeg_size(path: Path) -> tuple[int, int]:
    """只读文件头取宽高，不解码整张；像素过大和打不开都算不是可用的 JPEG。"""
    try:
        with path.open("rb") as file:
            if file.read(len(_JPEG_HEAD)) != _JPEG_HEAD:
                raise ValueError("not a jpeg")
        with Image.open(path, formats=["JPEG"]) as image:
            width, height = image.size
            if width * height > MAX_PIXELS:
                raise ValueError("too many pixels")
            image.verify()
    except Exception:  # PIL 对坏文件会抛各种异常
        raise ImageRejected("NOT_JPEG", 422) from None
    return width, height


def _publish(temporary: Path, target: Path, sha256: str) -> tuple[int, int]:
    size = _jpeg_size(temporary)
    _sync(temporary)
    try:
        os.link(temporary, target)
    except FileExistsError:
        # 上次传完、没登记成的同一张
        if hashlib.sha256(target.read_bytes()).hexdigest() != sha256:
            raise ImageRejected("SHA256_MISMATCH", 422) from None
    _sync(target.parent)
    return size


async def receive_jpeg(
    chunks: AsyncIterator[bytes], root: Path, asset_id: UUID, *, byte_size: int, sha256: str
) -> tuple[int, int]:
    """收一张照片到 <root>/<asset_id>，返回宽高。出任何错（包括对方中途断开）都不留临时文件。"""
    limit = min(byte_size, MAX_PHOTO_BYTES)
    temporary = root / f"{asset_id}.{secrets.token_hex(8)}.tmp"
    digest, size = hashlib.sha256(), 0
    try:
        with temporary.open("xb") as file:
            os.fchmod(file.fileno(), FILE_MODE)
            async for chunk in chunks:
                size += len(chunk)
                if size > limit:
                    raise ImageRejected("TOO_LARGE", 413)
                digest.update(chunk)
                file.write(chunk)
        if size != byte_size:
            raise ImageRejected("SIZE_MISMATCH", 422)
        if not hmac.compare_digest(digest.hexdigest(), sha256):
            raise ImageRejected("SHA256_MISMATCH", 422)
        return await asyncio.to_thread(_publish, temporary, root / str(asset_id), sha256)
    finally:
        temporary.unlink(missing_ok=True)


def make_camera_thumb(root: Path, asset_id: UUID, thumb_id: UUID) -> dict | None:
    """做缩略图，返回 {sha256, byte_size}；做不成返回 None，照片照常登记。"""
    target = root / str(thumb_id)
    thumb = make_thumbnail(root / str(asset_id), target)
    if thumb is None:
        return None
    try:
        target.chmod(FILE_MODE)
        _sync(target)
        _sync(root)
    except OSError as error:
        log.warning("camera thumbnail skipped: %s (%s)", thumb_id, type(error).__name__)
        target.unlink(missing_ok=True)
        return None
    return thumb


def remove_photo(root: Path, asset_id: UUID, thumb_id: UUID) -> None:
    for name in (thumb_id, asset_id):
        (root / str(name)).unlink(missing_ok=True)
