"""职责设置（平台）：权限清单、7 个职责与默认项、改默认（含试算与修改记录）。

- GET  /permission-items                      权限清单（任何登录者可读；来自 permission_items 常量）
- GET  /role-definitions                      7 个职责、默认项、版本、在用人数 / 公司数（只平台超管）
- PUT  /role-definitions/{role_code}          改默认与显示文字（只平台超管；
                                                CSRF + Idempotency-Key + expected_version）
- POST /role-definitions/{role_code}/preview  同上只试算不写入
- GET  /role-definitions/{role_code}/events   修改记录（?limit=20；只平台超管）
平台超管在这里先判一次，数据库函数（迁移 016）按本事务会话再判一次。
职责默认的唯一来源是 farm.role_default_items：农事侧每个事务读它，改了对所有公司立即生效。
跟随项（背后的码被另一项包含，如“查看接入消息与拒绝”跟随“看读数和曲线”）在保存前按所跟随的项对齐；
读出的默认项同样按所跟随的项补齐，增加 / 收回与修改记录里不单列跟随项（它不是独立的改动）。
"""

from __future__ import annotations

import uuid
from typing import Any
from uuid import UUID

from fastapi import Query, Request
from pydantic import BaseModel, ConfigDict, Field

from huahai_iot_farm.member_adjustments import FOLLOWS, sort_keys
from huahai_iot_farm.permission_items import CATEGORIES, ITEM_KEYS, ITEMS, KOI_ONLY_ITEMS, ROLE_CODES

from .iam_management import effective_user
from .metadata_repository import MetadataRepositoryError
from .models import SystemRole

PREFIX = "/api/iot/admin/v1"
ACTION = "surface.backend.access"
_COMMAND_NAMESPACE = UUID("2b7e6d41-8c3f-5a90-b1d4-7e0c5f9a3b62")
_ERRORS: dict[str, tuple[int, str]] = {
    "ROLE_FORBIDDEN": (403, "只有平台超级管理员可以修改职责设置。"),
    "FUNCTION_FORBIDDEN": (403, "没有权限执行此操作。"),
    "SCOPE_FORBIDDEN": (403, "没有权限执行此操作。"),
    "ROLE_NOT_FOUND": (404, "没有这个职责。"),
    "ROLE_NOT_EDITABLE": (409, "公司超级管理员恒为本公司全部功能，不能修改。"),
    "VERSION_CONFLICT": (409, "这个职责刚被别人改过，请刷新后再改。"),
    "VALIDATION_FAILED": (422, "填写内容不完整或格式不正确。"),
    "IDEMPOTENCY_KEY_REUSED": (409, "请求已失效，请刷新后重试。"),
    "IDEMPOTENCY_REQUEST_IN_PROGRESS": (409, "上一次提交仍在处理，请稍后重试。"),
    "SERIALIZATION_CONFLICT": (409, "同时有其他修改，请稍后重试。"),
    "AUTH_SESSION_INVALID": (401, "登录已失效，请重新登录。"),
    "AUTH_SESSION_REVOKED": (401, "登录已失效，请重新登录。"),
}


class RoleDefaultsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    item_keys: list[str] = Field(max_length=len(ITEMS) * 2)
    expected_version: int = Field(strict=True, ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=32)
    who: str | None = Field(default=None, min_length=1, max_length=128)
    device: str | None = Field(default=None, min_length=1, max_length=64)


def catalog(*, include_koi: bool = True) -> dict[str, Any]:
    items = []
    for item in ITEMS:
        if not include_koi and item.key in KOI_ONLY_ITEMS:
            continue
        row: dict[str, Any] = {
            "key": item.key,
            "category": item.category,
            "label": item.label,
            "tier": item.tier,
        }
        if item.key in FOLLOWS:
            row["follows"] = FOLLOWS[item.key]
        items.append(row)
    return {
        "categories": [{"id": cid, "name": name, "icon": icon} for cid, name, icon in CATEGORIES],
        "items": items,
    }


_FOLLOWER_LABELS = {item.label for item in ITEMS if item.key in FOLLOWS}


def align_followers(keys) -> list[str]:
    wanted = set(keys)
    for follower, leader in FOLLOWS.items():
        if leader in wanted:
            wanted.add(follower)
        else:
            wanted.discard(follower)
    return sort_keys(wanted)


def without_followers(values, labels: bool = False) -> list[str]:
    hidden = _FOLLOWER_LABELS if labels else FOLLOWS.keys()
    return [value for value in values or [] if value not in hidden]


def normalize_items(keys: list[str], api_error) -> list[str]:
    wanted = set(keys)
    if wanted - ITEM_KEYS:
        raise api_error(422, "VALIDATION_FAILED", "清单里没有这一项，请刷新后重试。")
    for follower, leader in FOLLOWS.items():
        if leader in wanted:
            wanted.add(follower)
        else:
            wanted.discard(follower)
    return sort_keys(wanted)


class PostgresRoleSettings:
    """固定 RPC（迁移 016）；每次调用先由 iam.authorize_request 绑定本事务会话。"""

    def __init__(self, repo):
        self.repo = repo

    def _call(self, statement: str, params: tuple = (), *, write: bool = False) -> dict[str, Any]:
        value = self.repo._protected_rpc(ACTION, statement, params, write=write)
        if not isinstance(value, dict):
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        return value

    def list_role_definitions(self) -> dict[str, Any]:
        return self._call("SELECT admin_rpc.list_role_definitions()")

    def preview_role_defaults(self, role_code, *, item_keys, expected_version, name, who, device):
        return self._call(
            "SELECT admin_rpc.preview_role_defaults(%s,%s::text[],%s,%s,%s,%s)",
            (role_code, item_keys, expected_version, name, who, device),
        )

    def update_role_defaults(self, role_code, *, item_keys, expected_version, name, who, device, command_id):
        return self._call(
            "SELECT admin_rpc.update_role_defaults(%s,%s::text[],%s,%s::uuid,%s,%s,%s)",
            (role_code, item_keys, expected_version, command_id, name, who, device),
            write=True,
        )

    def role_default_events(self, role_code, *, limit):
        return self._call("SELECT admin_rpc.list_role_default_events(%s,%s)", (role_code, limit))


def install_role_settings_routes(
    app, *, repository, clock, authenticated_dependency, write_dependency, success, api_error, record_event
) -> None:
    store = (
        PostgresRoleSettings(repository)
        if callable(getattr(repository, "_protected_rpc", None))
        else repository
    )

    def rpc(method_name: str, /, *args, **kwargs):
        method = getattr(store, method_name, None)
        if method is None:
            raise api_error(503, "ROLE_SETTINGS_UNAVAILABLE", "当前环境不支持此操作。")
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

    def role(code: str) -> str:
        if code not in ROLE_CODES:
            raise api_error(404, "ROLE_NOT_FOUND", _ERRORS["ROLE_NOT_FOUND"][1])
        return code

    def change_args(code: str, payload: RoleDefaultsRequest) -> dict[str, Any]:
        return {
            "item_keys": normalize_items(payload.item_keys, api_error),
            "expected_version": payload.expected_version,
            "name": payload.name,
            "who": payload.who,
            "device": payload.device,
        }

    def change_result(value: dict[str, Any]) -> dict[str, Any]:
        return {
            **value,
            "added": sort_keys(without_followers(value.get("added"))),
            "removed": sort_keys(without_followers(value.get("removed"))),
        }

    @app.get(f"{PREFIX}/permission-items")
    def permission_items(request: Request, principal=authenticated_dependency):
        # 锦鲤专用项只给平台超管（平台“职责设置”）看；公司侧页面（人员、个人调整）不显示，与改动前一致
        platform = SystemRole.PLATFORM_SUPER_ADMIN in effective_user(principal.user, clock()).roles
        return success(request, catalog(include_koi=platform))

    @app.get(f"{PREFIX}/role-definitions")
    def role_definitions(request: Request, principal=authenticated_dependency):
        require_platform(request, principal, "role.definitions.read")
        value = rpc("list_role_definitions")
        items = [
            {**row, "item_keys": align_followers(row.get("item_keys") or [])}
            for row in value.get("items", [])
        ]
        return success(request, {"items": items})

    @app.post(f"{PREFIX}/role-definitions/{{role_code}}/preview")
    def preview_role_defaults(
        request: Request, role_code: str, payload: RoleDefaultsRequest, principal=write_dependency
    ):
        require_platform(request, principal, "role.defaults.preview")
        code = role(role_code)
        return success(
            request, change_result(rpc("preview_role_defaults", code, **change_args(code, payload)))
        )

    @app.put(f"{PREFIX}/role-definitions/{{role_code}}")
    def update_role_defaults(
        request: Request, role_code: str, payload: RoleDefaultsRequest, principal=write_dependency
    ):
        require_platform(request, principal, "role.defaults.update")
        code = role(role_code)
        key = request.headers.get("Idempotency-Key", "").strip()
        if not key:
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", "请提供幂等请求编号。")
        if len(key) > 256:
            raise api_error(422, "IDEMPOTENCY_KEY_INVALID", "幂等请求编号无效。")
        # 同一人、同一职责、同一 Idempotency-Key → 同一个操作编号，数据库据此重放第一次结果。
        command_id = str(
            uuid.uuid5(_COMMAND_NAMESPACE, f"{principal.user.user_id}|role.defaults:{code}|{key}")
        )
        value = rpc("update_role_defaults", code, command_id=command_id, **change_args(code, payload))
        return success(request, change_result(value))

    @app.get(f"{PREFIX}/role-definitions/{{role_code}}/events")
    def role_default_events(
        request: Request,
        role_code: str,
        limit: int = Query(default=20, ge=1, le=100),
        principal=authenticated_dependency,
    ):
        require_platform(request, principal, "role.definitions.read")
        value = rpc("role_default_events", role(role_code), limit=limit)
        items = [
            {**row, "added": without_followers(row.get("added"), labels=True),
             "removed": without_followers(row.get("removed"), labels=True)}
            for row in value.get("items", [])
        ]
        return success(request, {**value, "items": items})
