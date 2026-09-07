"""MQTT read and request-only endpoints. Approval/provisioning is deliberately absent."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from typing import Any, Literal

from fastapi import FastAPI, Request
from pydantic import BaseModel, ConfigDict, Field

from .metadata_repository import MetadataRepositoryError
from .models import SystemRole

REQUEST_ROLES = {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.STATION_OPERATOR}


class MqttRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    station_id: uuid.UUID
    gateway_id: uuid.UUID
    action: Literal["ENROLL", "ROTATE", "REVOKE"]
    expected_version: int = Field(ge=0, strict=True)
    reason: str = Field(min_length=1, max_length=1024)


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

    @app.get("/api/iot/admin/v1/mqtt/stations/{station_id}")
    async def station(station_id: uuid.UUID, request: Request, principal=authenticated_dependency):
        data = await invoke(repository.station, str(station_id))
        data["actions"] = {
            "request": bool(principal.user.roles & REQUEST_ROLES)
            and data.get("actions", {}).get("request", False) is True
        }
        data["deployment_ready"] = False
        data["endpoint"] = None
        return result(request, data)

    @app.post("/api/iot/admin/v1/mqtt/requests", status_code=202)
    async def submit(payload: MqttRequest, request: Request, principal=write_dependency):
        if not principal.user.roles & REQUEST_ROLES:
            raise api_error(403, "ROLE_FORBIDDEN", "此角色不能申请 MQTT 配置变更。")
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
