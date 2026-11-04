"""MQTT requests and independent review; Broker access stays in a separate worker."""

from __future__ import annotations

import asyncio
import hashlib
import re
import uuid
from typing import Any, Literal

from fastapi import FastAPI, Request
from pydantic import BaseModel, ConfigDict, Field

from .metadata_repository import MetadataRepositoryError
from .models import SystemRole
from .permission_context import has_function_grant

REQUEST_ROLES = {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.STATION_OPERATOR}


class MqttRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    station_id: uuid.UUID
    gateway_id: uuid.UUID
    action: Literal["ENROLL", "ROTATE", "REVOKE"]
    expected_version: int = Field(ge=0, strict=True)
    reason: str = Field(min_length=1, max_length=1024)


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    decision: Literal["APPROVE", "REJECT"]
    version: int = Field(ge=1, strict=True)
    note: str = Field(min_length=1, max_length=1024)


class CancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1, strict=True)


def install_mqtt_admin_routes(
    app: FastAPI,
    *,
    repository: Any,
    authenticated_dependency: Any,
    write_dependency: Any,
    api_error: Any,
    success: Any = None,
    **_unused: Any,
) -> None:
    """Dependencies must be the existing session and CSRF-enforcing write dependencies."""

    def result(request: Request, value: dict, status_code: int = 200):
        return success(request, value, status_code=status_code) if success is not None else value

    async def invoke(method, *args):
        try:
            return await asyncio.to_thread(method, *args)
        except MetadataRepositoryError as exc:
            raise api_error(exc.status_code, exc.reason_code, exc.message) from exc

    def decision_context(request, version):
        header = request.headers.get("If-Match", "")
        matched = re.fullmatch(r'(?:([1-9][0-9]*)|"([1-9][0-9]*)")', header)
        if not header:
            raise api_error(428, "VERSION_PRECONDITION_REQUIRED", "请刷新申请后重试。")
        if not matched or (matched[1] or matched[2]) != str(version):
            raise api_error(409, "VERSION_CONFLICT", "申请版本不一致，请刷新核对。")
        key = request.headers.get("Idempotency-Key", "").strip()
        if not key:
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", "请提供幂等请求编号。")
        if len(key) > 256 or any(ord(c) < 33 or ord(c) > 126 for c in key):
            raise api_error(422, "IDEMPOTENCY_KEY_INVALID", "请求编号格式无效。")
        trace = getattr(request.state, "trace_id", None)
        try:
            trace = str(uuid.UUID(str(trace)))
        except ValueError:
            trace = str(uuid.uuid4())
        return hashlib.sha256(key.encode()).hexdigest(), trace

    @app.post("/api/iot/admin/v1/mqtt/requests/{request_id}/review")
    async def review_request(
        request_id: uuid.UUID, payload: ReviewRequest, request: Request, principal=write_dependency
    ):
        if not principal.user.roles & {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN}:
            if not callable(getattr(repository, "request_scope", None)):
                raise api_error(403, "ROLE_FORBIDDEN", "当前角色不能审批 MQTT 申请。")
            scope = await invoke(repository.request_scope, str(request_id))
            if not has_function_grant(principal.user, scope["organization_id"]):
                raise api_error(403, "ROLE_FORBIDDEN", "当前账号未获本公司 MQTT 审核权限。")
        key, trace = decision_context(request, payload.version)
        data = await invoke(
            repository.review, str(request_id), payload.decision, payload.version, payload.note, key, trace
        )
        return result(request, data)

    @app.post("/api/iot/admin/v1/mqtt/requests/{request_id}/cancel")
    async def cancel_request(
        request_id: uuid.UUID, payload: CancelRequest, request: Request, principal=write_dependency
    ):
        key, trace = decision_context(request, payload.version)
        data = await invoke(repository.cancel, str(request_id), payload.version, key, trace)
        return result(request, data)

    @app.get("/api/iot/admin/v1/mqtt/stations/{station_id}")
    async def station(station_id: uuid.UUID, request: Request, principal=authenticated_dependency):
        data = await invoke(repository.station, str(station_id))
        verified_actions = data.pop("permission_actions_verified", False) is True
        data["actions"] = {
            "request": (verified_actions or bool(principal.user.roles & REQUEST_ROLES))
            and data.get("actions", {}).get("request", False) is True
        }
        data["deployment_ready"] = False
        data["endpoint"] = None
        return result(request, data)

    @app.post("/api/iot/admin/v1/mqtt/requests", status_code=202)
    async def submit(payload: MqttRequest, request: Request, principal=write_dependency):
        if not principal.user.roles & REQUEST_ROLES:
            if not callable(getattr(repository, "station_scope", None)):
                raise api_error(403, "ROLE_FORBIDDEN", "此角色不能申请 MQTT 配置变更。")
            scope = await invoke(repository.station_scope, str(payload.station_id))
            if not has_function_grant(principal.user, scope["organization_id"]):
                raise api_error(403, "ROLE_FORBIDDEN", "当前账号未获本公司 MQTT 申请权限。")
        key = request.headers.get("Idempotency-Key", "").strip()
        if not key:
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", "请提供幂等请求编号。")
        if len(key) > 256 or any(ord(c) < 33 or ord(c) > 126 for c in key):
            raise api_error(422, "IDEMPOTENCY_KEY_INVALID", "幂等请求编号格式无效。")
        trace = getattr(request.state, "trace_id", None)
        try:
            trace = str(uuid.UUID(str(trace)))
        except ValueError:
            trace = str(uuid.uuid4())
        data = await invoke(
            repository.request,
            payload.model_dump(mode="json"),
            hashlib.sha256(key.encode()).hexdigest(),
            trace,
        )
        return result(request, data, 202)
