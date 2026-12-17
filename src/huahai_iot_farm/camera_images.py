"""果园摄像头：把盒子传来的照片边收边核对，落到照片目录，并做缩略图。

文件名就是资产编号。先写临时文件，全部核对通过、刷盘后才改成正式名字；
已有的同名文件直接换掉（内容由 sha256 保证相同）。正式文件一律不删：可能已经登记，或另一个请求正在用。
权限显式设成 0640（农事接口在本组里，只读）；UMask 只会减权限，不能指望它。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import secrets
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID

from PIL import Image

from .koi_fish_photos import make_thumbnail

log = logging.getLogger(__name__)

MAX_PHOTO_BYTES = 3_000_000
MAX_PIXELS = 40_000_000
FILE_MODE = 0o640
RECEIVE_SECONDS = 600  # 收一张照片的总时长上限，和上传通行证的有效期一样长
_JPEG_HEAD = b"\xff\xd8\xff"


# 处理图片专用的两个线程：最多同时处理 2 张，多的排队；不占数据库调用用的默认线程池
_IMAGE_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="camera-image")


async def run_image_job(job: Callable, *args):
    return await asyncio.get_running_loop().run_in_executor(_IMAGE_POOL, job, *args)


class ImageRejected(Exception):
    def __init__(self, code: str, status: int):
        super().__init__(code)
        self.code, self.status = code, status


def _temporary(root: Path, name: UUID) -> Path:
    return root / f"{name}.{secrets.token_hex(8)}.tmp"


def _sync(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _replace(temporary: Path, target: Path) -> None:
    _sync(temporary)
    os.replace(temporary, target)
    _sync(target.parent)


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


def _publish(temporary: Path, target: Path) -> tuple[int, int]:
    size = _jpeg_size(temporary)
    _replace(temporary, target)
    return size


async def receive_jpeg(
    chunks: AsyncIterator[bytes], root: Path, asset_id: UUID, *, byte_size: int, sha256: str
) -> tuple[int, int]:
    """收一张照片到 <root>/<asset_id>，返回宽高。出任何错（包括对方中途断开、超时）都不留临时文件。"""
    limit = min(byte_size, MAX_PHOTO_BYTES)
    temporary = _temporary(root, asset_id)
    digest, size = hashlib.sha256(), 0
    try:
        with temporary.open("xb") as file:
            os.fchmod(file.fileno(), FILE_MODE)
            try:
                async with asyncio.timeout(RECEIVE_SECONDS) as deadline:
                    async for chunk in chunks:
                        size += len(chunk)
                        if size > limit:
                            raise ImageRejected("TOO_LARGE", 413)
                        digest.update(chunk)
                        file.write(chunk)
            except TimeoutError:
                # 只认自己的时限；系统调用超时也是 TimeoutError，外面来的取消是 CancelledError，都照原样抛出
                if not deadline.expired():
                    raise
                # 是网络慢，不是照片坏了：不能回 422，盒子对 422 重试几次就丢照片
                raise ImageRejected("UNAVAILABLE", 503) from None
        if size != byte_size:
            raise ImageRejected("SIZE_MISMATCH", 422)
        if not hmac.compare_digest(digest.hexdigest(), sha256):
            raise ImageRejected("SHA256_MISMATCH", 422)
        return await run_image_job(_publish, temporary, root / str(asset_id))
    finally:
        temporary.unlink(missing_ok=True)


def make_camera_thumb(root: Path, asset_id: UUID, thumb_id: UUID) -> dict | None:
    """做缩略图，返回 {sha256, byte_size}；做不成返回 None，照片照常登记。"""
    temporary = _temporary(root, thumb_id)
    try:
        thumb = make_thumbnail(root / str(asset_id), temporary)
        if thumb is not None:
            temporary.chmod(FILE_MODE)
            _replace(temporary, root / str(thumb_id))
        return thumb
    except OSError as error:
        log.warning("camera thumbnail skipped: %s (%s)", thumb_id, type(error).__name__)
        return None
    finally:
        temporary.unlink(missing_ok=True)
