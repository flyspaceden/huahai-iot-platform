"""果园摄像头收图服务：盒子取相机清单、领上传单、传照片。只听本机，由中继 nginx 转进来。

清单和领单用“上传专用钥匙”验签；传文件只认一次性的上传通行证。
日志只记盒子编号、原因码、上传编号，不记通行证、签名、钥匙和请求体。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import secrets
import shutil
import stat
import time
from collections.abc import Callable
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.requests import ClientDisconnect

from huahai_iot.config_control_service import FileControlKeyVault

from .camera_images import ImageRejected, make_camera_thumb, receive_jpeg, run_image_job
from .camera_intake_repository import CameraIntakeRepository, IntakeError
from .camera_signing import SignatureError, verify

log = logging.getLogger(__name__)

DEVICE_PATH = "/api/iot/control/v1/devices/{node}"
MAX_BEGIN_BYTES = 64 * 1024
MAX_BATCH = 20
MIN_FREE_BYTES = 10 * 1024**3  # 照片和数据库在同一块盘，存满会让数据库停写
_NODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")
_SIGNED_AT = re.compile(r"[0-9]{1,16}")
_BEARER = re.compile(r"Bearer ([A-Za-z0-9_-]{32,256})")
_UUID = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_TEMPORARY = re.compile(_UUID.pattern + r"(\.[0-9a-f]{16}\.tmp)+")


class _Photo(BaseModel):
    """只核对类型；取值范围和归属由数据库函数核对。"""

    model_config = ConfigDict(strict=True)

    camera_no: int
    preset: int | None = None
    kind: str
    round_at: str | None = None
    captured_at: str
    byte_size: int
    sha256: str


class _Failure(BaseModel):
    model_config = ConfigDict(strict=True)

    camera_no: int | None = None
    preset: int | None = None
    round_at: str
    reason: str


class _Begin(BaseModel):
    model_config = ConfigDict(strict=True)

    items: list[_Photo] = Field(default=[], max_length=MAX_BATCH)
    failures: list[_Failure] = Field(default=[], max_length=MAX_BATCH)


def _photo_root(value: Path | str | None) -> Path:
    if not value:
        raise RuntimeError("camera storage root is not configured")
    root = Path(value)
    info = root.lstat()
    if (
        not root.is_absolute()
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o027
    ):
        raise RuntimeError("camera storage root must be owned by this service with mode 0750")
    # 上次被强行停掉时没来得及删的临时文件；本服务只跑一个进程
    for path in root.iterdir():
        if _TEMPORARY.fullmatch(path.name):
            path.unlink(missing_ok=True)
    return root


def create_camera_intake_app(
    repository=None,
    *,
    key_vault=None,
    storage_root: Path | None = None,
    clock: Callable[[], float] = time.time,
) -> FastAPI:
    root = _photo_root(storage_root or os.getenv("HUAI_FARM_CAMERA_STORAGE_ROOT"))
    if key_vault is None:
        directory = os.getenv("HUAI_CAMERA_INTAKE_KEY_DIRECTORY")
        if not directory:
            raise RuntimeError("camera upload key directory is not configured")
        key_vault = FileControlKeyVault(directory)
    if repository is None:
        repository = CameraIntakeRepository.from_environment()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(IntakeError)
    async def refuse(request: Request, error: IntakeError):
        node = request.path_params.get("node", "")
        log.warning(
            "camera intake refused: node=%s reason=%s", node if _NODE.fullmatch(node) else "-", error.code
        )
        return JSONResponse(
            {"error": {"reason_code": error.code}},
            status_code=error.status,
            headers={"Cache-Control": "no-store"},
        )

    def upload_key(node: str) -> bytes:
        if _NODE.fullmatch(node):
            try:
                return key_vault.get_control_key(node)
            except FileNotFoundError:
                pass
            except (OSError, RuntimeError, ValueError) as error:  # 属主、权限或内容不对
                log.warning("camera upload key unusable: node=%s (%s)", node, type(error).__name__)
        raise IntakeError(403, "GATEWAY_NOT_IN_SERVICE")

    def authenticate(request: Request, node: str, body: bytes) -> str:
        """验签，返回随机数（是否用过由数据库核对）。"""
        signed_at = request.headers.get("x-hh-signed-at", "")
        nonce = request.headers.get("x-hh-nonce")
        signature = request.headers.get("x-hh-signature")
        if not _SIGNED_AT.fullmatch(signed_at) or not nonce or not signature:
            raise IntakeError(401, "BAD_SIGNATURE")
        key = upload_key(node)
        try:
            verify(
                key,
                signature,
                request.method,
                request.scope["path"],
                node,
                int(signed_at),
                nonce,
                body,
                now_ms=int(clock() * 1000),
            )
        except SignatureError as error:
            raise IntakeError(401, error.code) from None
        return nonce

    def require_free_space() -> None:
        try:
            free = shutil.disk_usage(root).free
        except OSError as error:
            log.error("camera storage unreadable: root=%s (%s)", root, type(error).__name__)
        else:
            if free >= MIN_FREE_BYTES:
                return
            log.error("camera storage nearly full: root=%s free_bytes=%d", root, free)
        raise IntakeError(503, "UNAVAILABLE")

    @app.get(DEVICE_PATH + "/camera-plan")
    async def plan(request: Request, node: str):
        nonce = authenticate(request, node, b"")
        result = await asyncio.to_thread(repository.plan, node, nonce)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post(DEVICE_PATH + "/camera-uploads")
    async def begin(request: Request, node: str):
        body = bytearray()
        try:
            async for chunk in request.stream():
                body += chunk
                if len(body) > MAX_BEGIN_BYTES:
                    raise IntakeError(413, "TOO_LARGE")
        except ClientDisconnect:
            return Response(status_code=400)  # 对方已断开，收不到
        nonce = authenticate(request, node, bytes(body))
        require_free_space()  # 只在领单时查：领到的一批最多 60 MB，传图不用再查
        try:
            payload = _Begin.model_validate_json(bytes(body))
        except ValidationError:
            raise IntakeError(422, "VALIDATION_FAILED") from None
        grants = [secrets.token_urlsafe(32) for _ in payload.items]
        result = await asyncio.to_thread(
            repository.begin,
            node,
            nonce,
            [item.model_dump() for item in payload.items],
            [failure.model_dump() for failure in payload.failures],
            [hashlib.sha256(grant.encode()).hexdigest() for grant in grants],
        )
        items = [
            {**item, "grant": grant} if item["state"] == "UPLOAD" else item
            for item, grant in zip(result["items"], grants, strict=True)
        ]
        return JSONResponse({**result, "items": items}, headers={"Cache-Control": "no-store"})

    @app.put(DEVICE_PATH + "/camera-uploads/{upload_id}/content")
    async def content(request: Request, node: str, upload_id: str):
        # 没有钥匙的盒子和没登记的盒子回答一样；撤掉钥匙后，手里的通行证也不能再用
        upload_key(node)
        bearer = _BEARER.fullmatch(request.headers.get("authorization", ""))
        if not bearer or not _UUID.fullmatch(upload_id):
            raise IntakeError(401, "GRANT_INVALID")
        upload = UUID(upload_id)
        # 这一步不过不能作废：来人没有证明自己有权动这张单
        grant_hash = hashlib.sha256(bearer[1].encode()).hexdigest()
        target = await asyncio.to_thread(repository.target, node, upload, grant_hash)
        asset_id, thumb_id = UUID(target["asset_id"]), UUID(target["thumb_asset_id"])
        try:
            width, height = await receive_jpeg(
                request.stream(), root, asset_id, byte_size=target["byte_size"], sha256=target["sha256"]
            )
        except ImageRejected as error:
            failure = IntakeError(error.status, error.code)
        except ClientDisconnect:
            failure = IntakeError(422, "SIZE_MISMATCH")
        except OSError as error:  # 磁盘满等
            log.warning("camera upload failed: upload=%s (%s)", upload, type(error).__name__)
            failure = IntakeError(503, "UNAVAILABLE")
        else:
            # 登记失败不作废：原图已经核对落盘，而断线时分不清库里提交了没有。盒子再领单时，
            # 已登记的得到 DONE，没登记的得到同一个编号，重传会用回同一个文件，不留没人认的原图。
            thumb = await run_image_job(make_camera_thumb, root, asset_id, thumb_id) or {}
            await asyncio.to_thread(
                repository.complete, node, upload, width, height, thumb.get("sha256"), thumb.get("byte_size")
            )
            return Response(status_code=204)
        log.warning("camera upload rejected: upload=%s reason=%s", upload, failure.code)
        try:
            await asyncio.to_thread(repository.reject, node, upload, grant_hash, failure.code)
        except IntakeError as error:  # 没作废成也不要紧：再领单会换发通行证
            log.warning("camera upload not voided: upload=%s reason=%s", upload, error.code)
        raise failure

    return app
