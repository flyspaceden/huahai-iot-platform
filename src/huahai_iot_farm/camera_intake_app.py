"""果园摄像头收图服务：盒子取相机清单、领上传单、传照片。只听本机，由中继 nginx 转进来。

调球机后的预览图另走 camera-previews，不做缩略图，存满 7 天由后台任务删除。
盒子报联网状态、取联网设置走 network-settings；WiFi 密码只在这里解开，遮住后回给盒子，不落库不进日志。

清单和领单用“上传专用钥匙”验签；传文件只认一次性的上传通行证。
日志只记盒子编号、原因码、上传编号，不记通行证、签名、钥匙和请求体。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import stat
import time
from base64 import b64decode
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
from .network_secret import SealError, ack, load_private, mask_password, open_with

log = logging.getLogger(__name__)

DEVICE_PATH = "/api/iot/control/v1/devices/{node}"
MAX_BEGIN_BYTES = 64 * 1024
MAX_NETWORK_BYTES = 2 * 1024
MAX_BATCH = 20
MIN_FREE_BYTES = 10 * 1024**3  # 照片和数据库在同一块盘，存满会让数据库停写
PURGE_SECONDS = 3600  # 预览图、没换成的 WiFi 密文存满 7 天后删除，每小时查一次
PURGE_BATCH = 200
_NODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")
_SIGNED_AT = re.compile(r"[0-9]{1,16}")
_BEARER = re.compile(r"Bearer ([A-Za-z0-9_-]{32,256})")
_UUID = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_WIFI_PASSWORD = re.compile(r"[\x20-\x7e]{8,63}")  # 和 admin-web/src/boxWifi.ts 的 wifiProblem 一致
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


class _Preview(BaseModel):
    """调球机后的预览图（约定 C）。多一个字段就 422；归属、时间和大小由数据库函数核对。"""

    model_config = ConfigDict(strict=True, extra="forbid")

    request_id: UUID
    captured_at: str
    byte_size: int
    sha256: str


class _Rejected(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    version: int
    reason: str


class _Switch(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    at: int | None = None
    reason: str
    from_: str | None = Field(default=None, alias="from")
    to: str | None = None


class _NetworkReport(BaseModel):
    """盒子的联网报告。多一个字段就 422；取值范围和枚举由数据库函数核对。"""

    model_config = ConfigDict(strict=True, extra="forbid")

    schema_: str = Field(alias="schema")
    active_version: int
    trying_version: int | None = None
    rejected: _Rejected | None = None
    link: str
    role: str
    signal: int | None = None
    wifi_ssid_hex: str | None = None
    backup_ok: bool | None = None
    backup_reason: str | None = None
    switch_count: int
    last_switch: _Switch | None = None
    blocked: str | None = None
    override: str | None = None


def purge_previews_once(repository, root: Path) -> int:
    """删掉数据库判定存满 7 天的预览图，删到数据库返回空为止，返回删掉的文件数。

    数据库行先删、文件后删：删文件出错只留下没人引用的文件，不会留下指向空文件的行。"""
    removed = 0
    while True:
        assets = repository.preview_purge(PURGE_BATCH)
        if not assets:
            return removed
        for asset in assets:
            path = root / str(UUID(str(asset)))
            try:
                path.unlink()
            except FileNotFoundError:
                continue
            except OSError as error:
                log.warning("camera preview file not removed: asset=%s (%s)", path.name, type(error).__name__)
                continue
            removed += 1


async def _purge_previews_forever(repository, root: Path) -> None:
    """启动后先跑一次，以后每小时一次；出错只记一行警告，等下一轮再试。"""
    while True:
        try:
            await asyncio.to_thread(purge_previews_once, repository, root)
        except IntakeError as error:
            log.warning("camera preview purge failed: reason=%s", error.code)
        except Exception as error:  # noqa: BLE001 — 清理失败不能拖垮收图
            log.warning("camera preview purge failed (%s)", type(error).__name__)
        await asyncio.sleep(PURGE_SECONDS)


async def _purge_network_forever(repository) -> None:
    """清掉存满 7 天还没换成的 WiFi 密文；节奏和出错处理同上。"""
    while True:
        try:
            await asyncio.to_thread(repository.network_purge)
        except IntakeError as error:
            log.warning("network settings purge failed: reason=%s", error.code)
        except Exception as error:  # noqa: BLE001 — 清理失败不能拖垮收图
            log.warning("network settings purge failed (%s)", type(error).__name__)
        await asyncio.sleep(PURGE_SECONDS)


def _network_private_key():
    """启动时读一次解 WiFi 密码的私钥，返回（钥匙，用不了的原因码）。
    用不了也不挡启动：收图和不带密码的设置照常。文件的核对同 FileControlKeyVault。"""
    value = os.getenv("HUAI_CAMERA_INTAKE_NETWORK_PRIVATE_KEY_FILE")
    if not value:
        log.warning("network private key unusable: reason=SEAL_KEY_NOT_CONFIGURED")
        return None, "SEAL_KEY_NOT_CONFIGURED"
    code, detail = "SEAL_KEY_INVALID", "content"
    try:
        # O_NONBLOCK：指到管道上时不会卡住启动
        descriptor = os.open(value, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(descriptor)
            if (
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.geteuid()
                and not info.st_mode & 0o077
                and info.st_nlink == 1
            ):
                return load_private(stream.read(16 * 1024)), None
            detail = "owner or mode"
    except SealError as error:
        code = error.code
    except ImportError:
        code, detail = "SEAL_LIBRARY_MISSING", "cryptography"
    except OSError as error:
        detail = type(error).__name__
    log.error("network private key unusable: reason=%s (%s)", code, detail)
    return None, code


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

    network_key, network_key_problem = _network_private_key()

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        tasks = [
            asyncio.create_task(_purge_previews_forever(repository, root)),
            asyncio.create_task(_purge_network_forever(repository)),
        ]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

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

    async def read_body(request: Request, limit: int = MAX_BEGIN_BYTES) -> bytes | None:
        """请求体，领单最多 64 KB；对方中途断开返回 None。"""
        body = bytearray()
        try:
            async for chunk in request.stream():
                body += chunk
                if len(body) > limit:
                    raise IntakeError(413, "TOO_LARGE")
        except ClientDisconnect:
            return None
        return bytes(body)

    def grant_hash_of(request: Request, node: str, upload_id: str) -> tuple[UUID, str]:
        # 没有钥匙的盒子和没登记的盒子回答一样；撤掉钥匙后，手里的通行证也不能再用
        upload_key(node)
        bearer = _BEARER.fullmatch(request.headers.get("authorization", ""))
        if not bearer or not _UUID.fullmatch(upload_id):
            raise IntakeError(401, "GRANT_INVALID")
        return UUID(upload_id), hashlib.sha256(bearer[1].encode()).hexdigest()

    @app.post(DEVICE_PATH + "/camera-uploads")
    async def begin(request: Request, node: str):
        body = await read_body(request)
        if body is None:
            return Response(status_code=400)  # 对方已断开，收不到
        nonce = authenticate(request, node, body)
        require_free_space()  # 只在领单时查：领到的一批最多 60 MB，传图不用再查
        try:
            payload = _Begin.model_validate_json(body)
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
        upload, grant_hash = grant_hash_of(request, node, upload_id)
        # 这一步不过不能作废：来人没有证明自己有权动这张单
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

    @app.post(DEVICE_PATH + "/camera-previews")
    async def preview_begin(request: Request, node: str):
        body = await read_body(request)
        if body is None:
            return Response(status_code=400)
        nonce = authenticate(request, node, body)
        require_free_space()
        try:
            payload = _Preview.model_validate_json(body)
        except ValidationError:
            raise IntakeError(422, "VALIDATION_FAILED") from None
        grant = secrets.token_urlsafe(32)
        result = await asyncio.to_thread(
            repository.preview_begin,
            node,
            nonce,
            payload.request_id,
            payload.captured_at,
            payload.byte_size,
            payload.sha256,
            hashlib.sha256(grant.encode()).hexdigest(),
        )
        if result.get("state") == "UPLOAD":
            result = {**result, "grant": grant}
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.put(DEVICE_PATH + "/camera-previews/{upload_id}/content")
    async def preview_content(request: Request, node: str, upload_id: str):
        upload, grant_hash = grant_hash_of(request, node, upload_id)
        target = await asyncio.to_thread(repository.preview_target, node, upload, grant_hash)
        asset_id = UUID(target["asset_id"])
        try:
            width, height = await receive_jpeg(
                request.stream(), root, asset_id, byte_size=target["byte_size"], sha256=target["sha256"]
            )
        except ImageRejected as error:
            failure = IntakeError(error.status, error.code)
        except ClientDisconnect:
            failure = IntakeError(422, "SIZE_MISMATCH")
        except OSError as error:
            log.warning("camera preview failed: upload=%s (%s)", upload, type(error).__name__)
            failure = IntakeError(503, "UNAVAILABLE")
        else:
            # 同照片：登记失败不作废，再领单沿用同一张单和同一个文件
            await asyncio.to_thread(repository.preview_complete, node, upload, width, height)
            return Response(status_code=204)
        log.warning("camera preview rejected: upload=%s reason=%s", upload, failure.code)
        try:
            await asyncio.to_thread(repository.preview_reject, node, upload, grant_hash, failure.code)
        except IntakeError as error:
            log.warning("camera preview not voided: upload=%s reason=%s", upload, error.code)
        raise failure

    def settings_text(
        node: str, gateway_id: UUID, settings: dict, key: bytes, nonce: str, version: int
    ) -> str | None:
        """回给盒子的那段文本，里面的密码只有这台盒子这一次解得开；这次给不了返回 None。"""
        wifi = settings["wifi"]
        if wifi is None:
            return json.dumps(settings, separators=(",", ":"))
        sealed, masked = wifi["wifi_password_sealed"], None
        if sealed is not None:
            if network_key is None:
                # 平台自己没配好，不是密码有问题：那一版留着，配好并重启后盒子下次来取就给
                log.error("network settings withheld: node=%s reason=%s", node, network_key_problem)
                return None
            try:
                password = open_with(network_key, gateway_id, b64decode(sealed))
                if not _WIFI_PASSWORD.fullmatch(password):
                    raise SealError("PASSWORD_UNREADABLE")
                masked = mask_password(key, node, nonce, version, password)
            except SealError as error:
                log.warning("network settings withheld: node=%s reason=%s", node, error.code)
                try:
                    repository.network_unreadable(gateway_id, settings["version"])
                except IntakeError as failed:  # 没标成也照常回执，盒子下次来取会再标
                    log.warning("network settings not marked: node=%s reason=%s", node, failed.code)
                return None
        wifi = {"ssid_hex": wifi["ssid_hex"], "password_enc": masked}
        return json.dumps({**settings, "wifi": wifi}, separators=(",", ":"))

    @app.post(DEVICE_PATH + "/network-settings")
    async def network_settings(request: Request, node: str):
        body = await read_body(request, MAX_NETWORK_BYTES)
        if body is None:
            return Response(status_code=400)
        nonce = authenticate(request, node, body)
        key = upload_key(node)
        try:
            report = _NetworkReport.model_validate_json(body)
        except ValidationError:
            raise IntakeError(422, "VALIDATION_FAILED") from None
        result = await asyncio.to_thread(
            repository.network_exchange, node, nonce, report.model_dump(by_alias=True)
        )
        settings, version = result["settings"], result["desired_version"]
        if settings is not None:
            settings = await asyncio.to_thread(
                settings_text, node, UUID(result["gateway_id"]), settings, key, nonce, version
            )
        return JSONResponse(
            {
                "ack": ack(key, node, nonce, version, settings),
                "desired_version": version,
                "settings": settings,
            },
            headers={"Cache-Control": "no-store"},
        )

    return app
