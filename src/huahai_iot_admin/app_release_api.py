"""Opt-in admin routes for selecting reviewed application releases.

There is intentionally no browser upload or release-registration route here.
An operator CLI must first register a package read from the private artifact
directory.  These routes only list released packages, create an audited
deployment target, and request a rollback target; the device offer/download
and health ACK paths remain in the separate control service.
"""

from __future__ import annotations

import asyncio
import inspect
import re
import uuid
from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

from fastapi import FastAPI, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr

from huahai_iot.app_release import AppReleaseError

from .metadata_repository import MetadataRepositoryError

API_PREFIX = "/api/iot/admin/v1"
RELEASES_PATH = API_PREFIX + "/gateway-app-releases"
DEPLOYMENTS_PATH = API_PREFIX + "/gateway-app-deployments"
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,31}$")
_SENSITIVE = frozenset(
    {
        "password",
        "secret",
        "token",
        "credential",
        "control_key",
        "private_key",
        "body_b64",
        "file_body",
    }
)


class DeploymentRequest(BaseModel):
    # UUIDs arrive as JSON strings; StrictInt/StrictStr below keep scalar
    # counters/text strict without rejecting the standard UUID wire form.
    model_config = ConfigDict(extra="forbid")

    gateway_id: UUID
    release_version: StrictStr = Field(pattern=_VERSION_RE.pattern)
    expected_version: StrictInt = Field(ge=0)
    replace_pending: StrictBool = False  # 只给插 USB 换程序用：盒子离线时顶掉卡住的升级


class RollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_version: StrictInt = Field(ge=0)


def _redact(value: object) -> object:
    if isinstance(value, Mapping):
        result: dict[object, object] = {}
        for key, item in value.items():
            normalized = str(key).casefold().replace("-", "_")
            if normalized in _SENSITIVE or any(part in normalized for part in _SENSITIVE):
                continue
            result[key] = _redact(item)
        return result
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    return value


def _trace_id(request: Request) -> str:
    value = getattr(request.state, "trace_id", None)
    try:
        return str(uuid.UUID(str(value)))
    except (AttributeError, TypeError, ValueError):
        return str(uuid.uuid4())


def install_app_release_routes(
    app: FastAPI,
    *,
    repository: Any,
    authenticated_dependency: Any,
    write_dependency: Any,
    api_error: Callable[[int, str, str], Exception],
    success: Callable[..., Any] | None = None,
) -> None:
    """Install selection/rollback routes without enabling artifact upload."""

    def result(request: Request, value: object, status_code: int = 200) -> Any:
        safe = _redact(value)
        return success(request, safe, status_code=status_code) if success is not None else safe

    def fail_domain(error: MetadataRepositoryError) -> None:
        messages = {
            "RESOURCE_NOT_FOUND": "资源不存在。",
            "SCOPE_FORBIDDEN": "资源不在当前权限范围内。",
            "FUNCTION_FORBIDDEN": "当前人员没有该项功能权限。",
            "VERSION_CONFLICT": "部署版本已变化，请刷新后重试。",
            "IDEMPOTENCY_CONFLICT": "幂等请求与已有请求不一致。",
            "APP_RELEASE_VERSION_CONFLICT": "应用发布版本已变化。",
            "APP_RELEASE_DEPLOYMENT_CONFLICT": "部署目标当前不可变更。",
            "APP_RELEASE_NOT_COMPATIBLE": "应用版本与网关能力不兼容。",
            "NO_PREVIOUS_HEALTHY_RELEASE": "没有可用的上一健康版本。",
        }
        raise api_error(
            error.status_code,
            error.reason_code,
            messages.get(error.reason_code, "应用发布请求无法完成。"),
        ) from error

    def fail_release(error: AppReleaseError) -> None:
        conflicts = {"DEPLOYMENT_VERSION_CONFLICT", "APP_RELEASE_DEPLOYMENT_CONFLICT"}
        status = 409 if error.reason_code in conflicts else 422
        messages = {
            "INVALID_RELEASE_VERSION": "应用发布版本格式无效。",
            "APP_RELEASE_NOT_COMPATIBLE": "应用版本与网关能力不兼容。",
            "NO_PREVIOUS_HEALTHY_RELEASE": "没有可用的上一健康版本。",
        }
        raise api_error(
            status,
            error.reason_code,
            messages.get(error.reason_code, "应用发布请求无效。"),
        ) from error

    async def invoke(method: Callable[..., Any], *args: object, **kwargs: object) -> object:
        try:
            value = await asyncio.to_thread(method, *args, **kwargs)
            if inspect.isawaitable(value):
                return await value
            return value
        except MetadataRepositoryError as error:
            fail_domain(error)
        except AppReleaseError as error:
            fail_release(error)
        except ValueError as error:
            raise api_error(422, "APP_RELEASE_REQUEST_INVALID", "应用发布请求无效。") from error
        except Exception as error:
            raise api_error(500, "INTERNAL_ERROR", "应用发布请求无法完成。") from error
        raise AssertionError("unreachable")

    def idempotency_key(request: Request) -> str:
        value = request.headers.get("Idempotency-Key")
        if value is None or not value.strip():
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", "请提供幂等请求编号。")
        value = value.strip()
        if len(value) > 256 or any(ord(character) < 33 or ord(character) > 126 for character in value):
            raise api_error(422, "IDEMPOTENCY_KEY_INVALID", "幂等请求编号格式无效。")
        return value

    @app.get(RELEASES_PATH)
    async def list_releases(request: Request, principal=authenticated_dependency):
        del principal
        return result(request, await invoke(repository.list_releases))

    @app.get(API_PREFIX + "/gateways/{gateway_id}/application-state")
    async def gateway_application_state(
        gateway_id: UUID, request: Request, principal=authenticated_dependency
    ):
        return result(request, await invoke(repository.gateway_state, str(gateway_id)))

    @app.get(RELEASES_PATH + "/{release_version}")
    async def get_release(
        release_version: str,
        request: Request,
        principal=authenticated_dependency,
    ):
        del principal
        # ?files=true 连程序文件一起给，权限不同，见 permission_routes
        if request.query_params.get("files") == "true":
            return result(request, await invoke(repository.get_release_files, release_version))
        return result(request, await invoke(repository.get_release, release_version))

    @app.get(DEPLOYMENTS_PATH + "/{deployment_id}")
    async def get_deployment(
        deployment_id: UUID,
        request: Request,
        principal=authenticated_dependency,
    ):
        del principal
        return result(request, await invoke(repository.get_deployment, str(deployment_id)))

    @app.post(DEPLOYMENTS_PATH, status_code=202)
    async def create_deployment(
        payload: DeploymentRequest,
        request: Request,
        principal=write_dependency,
    ):
        del principal
        value = await invoke(
            repository.create_deployment,
            str(payload.gateway_id),
            payload.release_version,
            payload.expected_version,
            idempotency_key(request),
            _trace_id(request),
            **({"replace_pending": True} if payload.replace_pending else {}),
        )
        return result(request, value, status_code=202)

    @app.post(DEPLOYMENTS_PATH + "/{deployment_id}/rollback", status_code=202)
    async def rollback_deployment(
        deployment_id: UUID,
        payload: RollbackRequest,
        request: Request,
        principal=write_dependency,
    ):
        del principal
        value = await invoke(
            repository.rollback_deployment,
            str(deployment_id),
            payload.expected_version,
            idempotency_key(request),
            _trace_id(request),
        )
        return result(request, value, status_code=202)


__all__ = [
    "DEPLOYMENTS_PATH",
    "DeploymentRequest",
    "RELEASES_PATH",
    "RollbackRequest",
    "install_app_release_routes",
]
