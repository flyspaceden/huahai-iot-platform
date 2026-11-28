"""平台开关（只平台超管）：全平台“详细用药”开关的查看与切换。

- GET /platform-settings                         当前开关值、版本与最近 20 条修改记录（迁移 047）
- PUT /platform-settings/pathogen-drug-detail    切换（CSRF + Idempotency-Key + expected_version + 原因 1–200 字）
平台超管在这里先判一次，数据库函数（迁移 047）按本事务会话再判一次。
开关值的唯一来源是 farm.platform_settings：农事侧每次请求读它，改了对所有进程立即生效（不做缓存）。
"""

from __future__ import annotations

import uuid
from typing import Any
from uuid import UUID

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from .iam_management import effective_user
from .metadata_repository import MetadataRepositoryError
from .models import SystemRole
from .security import user_agent_hash

PREFIX = "/api/iot/admin/v1"
ACTION = "surface.backend.access"
DRUG_DETAIL_KEY = "pathogen_drug_detail"
ROUTE_KEY = "platform.setting.update"
_COMMAND_NAMESPACE = UUID("6f1c2a94-3d7b-5e08-a4c1-9b2e7d5f0a83")
_ERRORS: dict[str, tuple[int, str]] = {
    "ROLE_FORBIDDEN": (403, "只有平台超级管理员可以查看和修改平台开关。"),
    "FUNCTION_FORBIDDEN": (403, "没有权限执行此操作。"),
    "SCOPE_FORBIDDEN": (403, "没有权限执行此操作。"),
    "RESOURCE_NOT_FOUND": (404, "没有这个平台开关。"),
    "VERSION_CONFLICT": (409, "设置已被别人改过，请刷新后再改。"),
    "SETTING_UNCHANGED": (409, "开关已经是这个状态，不用再改。"),
    "VALIDATION_FAILED": (422, "填写内容不完整或格式不正确。"),
    "IDEMPOTENCY_KEY_REUSED": (409, "请求已失效，请刷新后重试。"),
    "IDEMPOTENCY_REQUEST_IN_PROGRESS": (409, "上一次提交仍在处理，请稍后重试。"),
    "SERIALIZATION_CONFLICT": (409, "同时有其他修改，请稍后重试。"),
    "AUTH_SESSION_INVALID": (401, "登录已失效，请重新登录。"),
    "AUTH_SESSION_REVOKED": (401, "登录已失效，请重新登录。"),
}


class PlatformSettingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    enabled: bool = Field(strict=True)
    expected_version: int = Field(strict=True, ge=1, le=2**63 - 1)
    reason: str = Field(min_length=1, max_length=200)


class PostgresPlatformSettings:
    """固定 RPC（迁移 047）；每次调用先由 iam.authorize_request 绑定本事务会话。"""

    def __init__(self, repo):
        self.repo = repo

    def _call(self, statement: str, params: tuple = (), *, write: bool = False) -> dict[str, Any]:
        value = self.repo._protected_rpc(ACTION, statement, params, write=write)
        if not isinstance(value, dict):
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        return value

    def get_platform_settings(self) -> dict[str, Any]:
        return self._call("SELECT admin_rpc.get_platform_settings()")

    def set_platform_setting(self, key, *, enabled, expected_version, reason, command_value):
        from psycopg.types.json import Jsonb

        return self._call(
            "SELECT admin_rpc.set_platform_setting(%s,%s,%s,%s,%s::jsonb)",
            (key, enabled, expected_version, reason, Jsonb(command_value)),
            write=True,
        )


def install_platform_settings_routes(
    app, *, repository, clock, authenticated_dependency, write_dependency, success, api_error, record_event
) -> None:
    store = (
        PostgresPlatformSettings(repository)
        if callable(getattr(repository, "_protected_rpc", None))
        else repository
    )

    def rpc(method_name: str, /, *args, **kwargs):
        method = getattr(store, method_name, None)
        if method is None:
            raise api_error(503, "PLATFORM_SETTINGS_UNAVAILABLE", "当前环境不支持此操作。")
        try:
            return method(*args, **kwargs)
        except MetadataRepositoryError as exc:
            status, message = _ERRORS.get(exc.reason_code, (exc.status_code, "请求未完成，请刷新后重试。"))
            raise api_error(status, exc.reason_code, message) from exc

    def require_platform(request: Request, principal, action: str) -> None:
        if SystemRole.PLATFORM_SUPER_ADMIN in effective_user(principal.user, clock()).roles:
            return
        record_event(
            request,
            action=action,
            result="DENIED",
            reason_code="ROLE_FORBIDDEN",
            actor_hint=principal.user.user_id,
            target_hint=request.url.path,
        )
        raise api_error(403, "ROLE_FORBIDDEN", _ERRORS["ROLE_FORBIDDEN"][1])

    def command_value(request: Request, principal, key: str) -> dict[str, Any]:
        # 同一人、同一开关、同一 Idempotency-Key → 同一个操作编号，数据库据此重放第一次结果。
        command_id = str(
            uuid.uuid5(_COMMAND_NAMESPACE, f"{principal.user.user_id}|{ROUTE_KEY}:{DRUG_DETAIL_KEY}|{key}")
        )
        # 迁移 047：有 command_id 时幂等键 = sha256('platform.setting.update:'||command_id)；
        # audit_event 原样写进审计（trace_id 取操作编号）。
        return {
            "command_id": command_id,
            "audit_event": {
                "event_id": uuid.uuid4().hex,
                "trace_id": command_id,
                "actor_hint": principal.user.user_id,
                "action": ROUTE_KEY,
                "target_hint": DRUG_DETAIL_KEY,
                "result": "SUCCESS",
                "reason_code": "PLATFORM_SETTING_UPDATED",
                "occurred_at": clock().isoformat(),
                "organization_id": None,
                "station_id": None,
                "remote_address": request.client.host if request.client else None,
                "user_agent_hash": user_agent_hash(request.headers.get("user-agent")),
            },
        }

    @app.get(f"{PREFIX}/platform-settings")
    def platform_settings(request: Request, principal=authenticated_dependency):
        require_platform(request, principal, "platform.settings.read")
        return success(request, rpc("get_platform_settings"))

    @app.put(f"{PREFIX}/platform-settings/pathogen-drug-detail")
    def update_pathogen_drug_detail(
        request: Request, payload: PlatformSettingRequest, principal=write_dependency
    ):
        require_platform(request, principal, "platform.settings.update")
        key = request.headers.get("Idempotency-Key", "").strip()
        if not key:
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", "请提供幂等请求编号。")
        if len(key) > 256:
            raise api_error(422, "IDEMPOTENCY_KEY_INVALID", "幂等请求编号无效。")
        value = rpc(
            "set_platform_setting",
            DRUG_DETAIL_KEY,
            enabled=payload.enabled,
            expected_version=payload.expected_version,
            reason=payload.reason,
            command_value=command_value(request, principal, key),
        )
        return success(request, value)
