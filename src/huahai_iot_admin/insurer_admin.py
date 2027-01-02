"""保险公司查看授权（第 1 期，只平台超管）：保险公司、人员、授权的平台后台接口。

- GET   /insurers/catalog                               九类数据与四套权限包（固定目录，不进库）
- GET   /insurers/grant-options?organization_id=        某家养殖公司可授权的基地与塘
- GET   /insurers                                       保险公司列表
- POST  /insurers                                       新建保险公司
- PATCH /insurers/{insurer_id}                          改名称/备注/状态（expected_version）
- GET   /insurers/{insurer_id}/members                  人员名单
- POST  /insurers/{insurer_id}/members                  加人（11 位手机号）
- PATCH /insurers/{insurer_id}/members/{member_id}      改称呼/状态
- POST  /insurers/{insurer_id}/members/{member_id}/unbind-wechat  解除微信绑定（第 2 期，迁移 074）
- GET   /insurers/{insurer_id}/grants                   授权列表
- POST  /insurers/{insurer_id}/grants                   新建授权
- PATCH /insurers/{insurer_id}/grants/{grant_id}        整条替换授权（expected_version）
- POST  /insurers/{insurer_id}/grants/{grant_id}/revoke 收回授权（expected_version）
- GET   /insurers/{insurer_id}/unit-matrix              每口塘的生效/待生效种类
- PUT   /insurers/{insurer_id}/camera-access            相机照片总开关（迁移 148）
        请求体 {enabled, expected_version, reason}；
        当前值经保险公司列表的 camera_enabled / camera_version 返回

平台超管在这里先判一次，数据库函数（迁移 070）按本事务会话再判一次。
改人员、解除绑定、收回授权先核对编号属于路径里的保险公司，不属于就 404，不调写函数。
写接口要求 CSRF + Idempotency-Key；同一人、同一操作、同一 Key → 同一个操作编号，数据库据此重放。
手机号：接口收 11 位，规范化成 +86… 再进库；返回时去掉 +86。
授权日期：YYYY-MM-DD 且开始不晚于结束，种类按固定目录校验并补上“基本档案”，都在进库之前判。
大屏幕账号的密码在这里核规则、用 argon2id 哈希后作为单独参数进库；command_value（会原样写进审计）里没有密码。
"""

from __future__ import annotations

import re
import uuid
from datetime import date
from typing import Any, Literal
from uuid import UUID

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from huahai_iot_farm.insurer_catalog import CATEGORIES, PRESETS, normalize_categories

from .iam_management import effective_user
from .metadata_repository import MetadataRepositoryError
from .models import SystemRole
from .phone_auth import PhoneAuthError, normalize_phone
from .security import hash_admin_password, user_agent_hash

PREFIX = "/api/iot/admin/v1"
ACTION = "surface.backend.access"
_COMMAND_NAMESPACE = UUID("8d3e5b71-2c4a-5f96-b1e7-4a0c9d2f6e15")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# 大屏幕账号的登录名与密码规则，同养殖公司大屏幕账号（huahai_iot_farm/screen_accounts.py）
_LOGIN_NAME = re.compile(r"[a-z0-9_]{4,32}")
_RESERVED_LOGIN_PREFIXES = ("sms_", "released_")
_PASSWORD_MIN, _PASSWORD_MAX = 8, 1024
_VALIDATION_MESSAGE = "填写的内容不完整或格式不对"
_ERRORS: dict[str, tuple[int, str]] = {
    "ROLE_FORBIDDEN": (403, "只有平台超级管理员可以操作"),
    "FUNCTION_FORBIDDEN": (403, "只有平台超级管理员可以操作"),
    "SCOPE_FORBIDDEN": (403, "只有平台超级管理员可以操作"),
    "VALIDATION_FAILED": (422, _VALIDATION_MESSAGE),
    "RESOURCE_NOT_FOUND": (404, "没有找到，可能已被删除"),
    "VERSION_CONFLICT": (409, "内容已被别人修改，请刷新后再试"),
    "INSURER_NAME_TAKEN": (409, "已经有同名的保险公司"),
    "COMPANY_NOT_GRANTABLE": (422, "这家公司现在不能授权（已停用，或不是水产养殖公司）"),
    "GRANT_SCOPE_INVALID": (422, "选的基地、塘或地块不属于这家公司，或已停用"),
    "PHONE_BELONGS_TO_FARM": (409, "这个手机号已经是养殖公司的人，不能再加为保险公司的人"),
    "PHONE_BELONGS_TO_OTHER_INSURER": (409, "这个手机号已经是另一家保险公司的人"),
    "PHONE_ACTIVE_HERE": (409, "这个人已经在这家保险公司里"),
    "PHONE_BELONGS_TO_DISABLED": (409, "这个手机号对应的人已被平台停用"),
    "IDEMPOTENCY_KEY_REUSED": (409, "请求已失效，请刷新后重试。"),
    "IDEMPOTENCY_REQUEST_IN_PROGRESS": (409, "上一次提交仍在处理，请稍后重试。"),
    "SERIALIZATION_CONFLICT": (409, "同时有其他修改，请稍后重试。"),
    "AUTH_SESSION_INVALID": (401, "登录已失效，请重新登录。"),
    "AUTH_SESSION_REVOKED": (401, "登录已失效，请重新登录。"),
    "LOGIN_NAME_TAKEN": (409, "这个登录账号已经被占用"),
    "LOGIN_NAME_INVALID": (422, "登录账号只能用 4–32 位小写字母、数字或下划线"),
    "PASSWORD_TOO_SHORT": (422, "密码至少 8 位"),
    "PASSWORD_POLICY": (422, "密码不能包含空格"),
    "INSURER_SUSPENDED": (409, "这家保险公司已停用，先恢复保险公司"),
    "SETTING_UNCHANGED": (409, "已经是这个状态，不用再改"),
}


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class InsurerCreateRequest(_Body):
    name: str = Field(min_length=1, max_length=128)
    note: str | None = Field(default=None, max_length=500)


class InsurerUpdateRequest(_Body):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    note: str | None = Field(default=None, max_length=500)
    status: Literal["ACTIVE", "SUSPENDED"] | None = None
    expected_version: int = Field(strict=True, ge=1, le=2**63 - 1)


class MemberAddRequest(_Body):
    display_name: str = Field(min_length=1, max_length=128)
    phone: str = Field(min_length=1, max_length=32)


class MemberUpdateRequest(_Body):
    display_name: str | None = Field(default=None, min_length=1, max_length=128)
    status: Literal["ACTIVE", "SUSPENDED"] | None = None


class GrantScope(_Body):
    mode: Literal["STATIONS", "UNITS"]
    station_ids: list[UUID] = Field(default_factory=list, max_length=500)
    unit_ids: list[UUID] = Field(default_factory=list, max_length=2000)


class GrantRequest(_Body):
    organization_id: UUID
    scope: GrantScope
    categories: list[str] = Field(max_length=32)
    valid_from: str = Field(max_length=10)
    valid_until: str = Field(max_length=10)
    note: str | None = Field(default=None, max_length=500)


class GrantUpdateRequest(GrantRequest):
    expected_version: int = Field(strict=True, ge=1, le=2**63 - 1)


class GrantRevokeRequest(_Body):
    expected_version: int = Field(strict=True, ge=1, le=2**63 - 1)


class DisplayAccountCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")  # 密码原样，不去首尾空格；名称在接口里去空格
    name: str = Field(min_length=1, max_length=64)
    login_name: str = Field(min_length=1, max_length=64)
    password: str = Field(max_length=_PASSWORD_MAX)


class DisplayAccountUpdateRequest(_Body):
    name: str | None = Field(default=None, min_length=1, max_length=32)
    status: Literal["ACTIVE", "SUSPENDED"] | None = None
    expected_version: int = Field(strict=True, ge=1, le=2**63 - 1)


class DisplayAccountPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(max_length=_PASSWORD_MAX)


class CameraAccessRequest(_Body):
    enabled: bool = Field(strict=True)
    # 没有开关记录的保险公司版本是 0
    expected_version: int = Field(strict=True, ge=0, le=2**63 - 1)
    reason: str = Field(min_length=1, max_length=200)


class PostgresInsurerStore:
    """固定 RPC（迁移 070）；每次调用先由 iam.authorize_request 绑定本事务会话。方法名与数据库函数同名。"""

    def __init__(self, repo):
        self.repo = repo

    def _call(self, statement: str, params: tuple = (), *, write: bool = False) -> dict[str, Any]:
        value = self.repo._protected_rpc(ACTION, statement, params, write=write)
        if not isinstance(value, dict):
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        return value

    @staticmethod
    def _json(value):
        from psycopg.types.json import Jsonb

        return Jsonb(value)

    def insurer_list(self):
        return self._call("SELECT admin_rpc.insurer_list()")

    def insurer_create(self, name, note, command_value):
        return self._call(
            "SELECT admin_rpc.insurer_create(%s,%s,%s::jsonb)",
            (name, note, self._json(command_value)), write=True,
        )

    def insurer_update(self, insurer_id, patch, expected_version, command_value):
        return self._call(
            "SELECT admin_rpc.insurer_update(%s::uuid,%s::jsonb,%s::bigint,%s::jsonb)",
            (insurer_id, self._json(patch), expected_version, self._json(command_value)), write=True,
        )

    def insurer_member_list(self, insurer_id):
        return self._call("SELECT admin_rpc.insurer_member_list(%s::uuid)", (insurer_id,))

    def insurer_member_add(self, insurer_id, display_name, phone, command_value):
        return self._call(
            "SELECT admin_rpc.insurer_member_add(%s::uuid,%s,%s,%s::jsonb)",
            (insurer_id, display_name, phone, self._json(command_value)), write=True,
        )

    def insurer_member_update(self, member_id, patch, command_value):
        return self._call(
            "SELECT admin_rpc.insurer_member_update(%s::uuid,%s::jsonb,%s::jsonb)",
            (member_id, self._json(patch), self._json(command_value)), write=True,
        )

    def insurer_member_unbind_wechat(self, member_id, command_value):
        return self._call(
            "SELECT admin_rpc.insurer_member_unbind_wechat(%s::uuid,%s::jsonb)",
            (member_id, self._json(command_value)), write=True,
        )

    def insurer_grant_list(self, insurer_id):
        return self._call("SELECT admin_rpc.insurer_grant_list(%s::uuid)", (insurer_id,))

    def insurer_grant_save(self, insurer_id, grant_id, body, expected_version, command_value):
        return self._call(
            "SELECT admin_rpc.insurer_grant_save(%s::uuid,%s::uuid,%s::jsonb,%s::bigint,%s::jsonb)",
            (insurer_id, grant_id, self._json(body), expected_version, self._json(command_value)),
            write=True,
        )

    def insurer_grant_revoke(self, grant_id, expected_version, command_value):
        return self._call(
            "SELECT admin_rpc.insurer_grant_revoke(%s::uuid,%s::bigint,%s::jsonb)",
            (grant_id, expected_version, self._json(command_value)), write=True,
        )

    def insurer_unit_matrix(self, insurer_id):
        return self._call("SELECT admin_rpc.insurer_unit_matrix(%s::uuid)", (insurer_id,))

    def insurer_grant_options(self, organization_id):
        return self._call("SELECT admin_rpc.insurer_grant_options(%s::uuid)", (organization_id,))

    # 大屏幕账号（迁移 077）：密码只以哈希作为单独参数传入，不进 command_value。
    def insurer_display_list(self, insurer_id):
        return self._call("SELECT admin_rpc.insurer_display_list(%s::uuid)", (insurer_id,))

    def insurer_display_create(self, insurer_id, name, login_name, password_hash, command_value):
        return self._call(
            "SELECT admin_rpc.insurer_display_create(%s::uuid,%s,%s,%s,%s::jsonb)",
            (insurer_id, name, login_name, password_hash, self._json(command_value)), write=True,
        )

    def insurer_display_update(self, account_id, patch, expected_version, command_value):
        return self._call(
            "SELECT admin_rpc.insurer_display_update(%s::uuid,%s::jsonb,%s::bigint,%s::jsonb)",
            (account_id, self._json(patch), expected_version, self._json(command_value)), write=True,
        )

    def insurer_display_set_password(self, account_id, password_hash, command_value):
        return self._call(
            "SELECT admin_rpc.insurer_display_set_password(%s::uuid,%s,%s::jsonb)",
            (account_id, password_hash, self._json(command_value)), write=True,
        )

    def insurer_camera_access_set(self, insurer_id, enabled, expected_version, reason, command_value):
        return self._call(
            "SELECT admin_rpc.insurer_camera_access_set(%s::uuid,%s,%s::bigint,%s,%s::jsonb)",
            (insurer_id, enabled, expected_version, reason, self._json(command_value)), write=True,
        )


def _display_phone(member: Any) -> Any:
    """库里是 +861xxxxxxxxxx，界面只显示 11 位。"""
    phone = member.get("phone") if isinstance(member, dict) else None
    if isinstance(phone, str) and phone.startswith("+86"):
        return {**member, "phone": phone[3:]}
    return member


def platform_write_helpers(*, clock, api_error, record_event):
    """只平台超管的后台接口共用（保险公司、作物管理）：
    先判平台超管、取 Idempotency-Key、生成 command_value。"""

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

    def idempotency_key(request: Request) -> str:
        key = request.headers.get("Idempotency-Key", "").strip()
        if not key:
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", "请提供幂等请求编号。")
        if len(key) > 256:
            raise api_error(422, "IDEMPOTENCY_KEY_INVALID", "幂等请求编号无效。")
        return key

    def command_value(request: Request, principal, route_key: str, target: str) -> dict[str, Any]:
        # 同一人、同一操作与对象、同一 Idempotency-Key → 同一个操作编号，数据库据此重放第一次结果。
        key = idempotency_key(request)
        seed = f"{principal.user.user_id}|{route_key}:{target}|{key}"
        command_id = str(uuid.uuid5(_COMMAND_NAMESPACE, seed))
        # 写法照迁移 047：audit_event 原样写进审计（trace_id 取操作编号）。
        return {
            "command_id": command_id,
            "audit_event": {
                "event_id": uuid.uuid4().hex,
                "trace_id": command_id,
                "actor_hint": principal.user.user_id,
                "action": route_key,
                "target_hint": target,
                "result": "SUCCESS",
                "reason_code": route_key.upper().replace(".", "_"),
                "occurred_at": clock().isoformat(),
                "organization_id": None,
                "station_id": None,
                "remote_address": request.client.host if request.client else None,
                "user_agent_hash": user_agent_hash(request.headers.get("user-agent")),
            },
        }

    return require_platform, idempotency_key, command_value


def install_insurer_routes(
    app, *, repository, clock, authenticated_dependency, write_dependency, success, api_error, record_event
) -> None:
    store = (
        PostgresInsurerStore(repository)
        if callable(getattr(repository, "_protected_rpc", None))
        else repository
    )

    def rpc(method_name: str, /, *args):
        method = getattr(store, method_name, None)
        if method is None:
            raise api_error(503, "INSURER_ACCESS_UNAVAILABLE", "当前环境不支持此操作。")
        try:
            return method(*args)
        except MetadataRepositoryError as exc:
            status, message = _ERRORS.get(exc.reason_code, (exc.status_code, "请求未完成，请刷新后重试。"))
            raise api_error(status, exc.reason_code, message) from exc

    def invalid(message: str = _VALIDATION_MESSAGE):
        return api_error(422, "VALIDATION_FAILED", message)

    require_platform, idempotency_key, command_value = platform_write_helpers(
        clock=clock, api_error=api_error, record_event=record_event
    )

    def grant_body(payload: GrantRequest) -> dict[str, Any]:
        try:
            categories = normalize_categories(payload.categories)
        except ValueError as exc:
            raise invalid() from exc
        days = []
        for value in (payload.valid_from, payload.valid_until):
            if not _DATE.fullmatch(value):
                raise invalid()
            try:
                days.append(date.fromisoformat(value))
            except ValueError as exc:
                raise invalid() from exc
        if days[0] > days[1]:
            raise invalid("开始日期不能晚于结束日期")
        return {
            "organization_id": str(payload.organization_id),
            "scope": {
                "mode": payload.scope.mode,
                "station_ids": [str(item) for item in payload.scope.station_ids],
                "unit_ids": [str(item) for item in payload.scope.unit_ids],
            },
            "categories": categories,
            "valid_from": payload.valid_from,
            "valid_until": payload.valid_until,
            "note": payload.note,
        }

    def require_owned(list_method: str, id_field: str, insurer_id: UUID, object_id: UUID) -> None:
        # 改写之前核对：这个编号属于路径里的保险公司，否则一律 404，不调写函数。
        items = rpc(list_method, str(insurer_id)).get("items") or []
        if not any(isinstance(item, dict) and str(item.get(id_field)) == str(object_id) for item in items):
            raise api_error(404, "RESOURCE_NOT_FOUND", _ERRORS["RESOURCE_NOT_FOUND"][1])

    def failure(reason_code: str):
        status, message = _ERRORS[reason_code]
        return api_error(status, reason_code, message)

    def display_password_hash(password: str) -> str:
        if len(password) < _PASSWORD_MIN:
            raise failure("PASSWORD_TOO_SHORT")
        if any(character.isspace() for character in password):
            raise failure("PASSWORD_POLICY")
        return hash_admin_password(password)

    def patch_of(payload: BaseModel) -> dict[str, Any]:
        fields = payload.model_fields_set - {"expected_version"}
        patch = {name: getattr(payload, name) for name in fields}
        if not patch or any(value is None for name, value in patch.items() if name != "note"):
            raise invalid()
        return patch

    # 固定路径先登记，避免被 /insurers/{insurer_id} 的路径参数吃掉。
    @app.get(f"{PREFIX}/insurers/catalog")
    def insurer_catalog(request: Request, principal=authenticated_dependency):
        require_platform(request, principal, "insurer.catalog.read")
        return success(request, {"categories": list(CATEGORIES), "presets": list(PRESETS)})

    @app.get(f"{PREFIX}/insurers/grant-options")
    def insurer_grant_options(request: Request, organization_id: UUID, principal=authenticated_dependency):
        require_platform(request, principal, "insurer.grant.options")
        return success(request, rpc("insurer_grant_options", str(organization_id)))

    @app.get(f"{PREFIX}/insurers")
    def insurer_list(request: Request, principal=authenticated_dependency):
        require_platform(request, principal, "insurer.read")
        return success(request, rpc("insurer_list"))

    @app.post(f"{PREFIX}/insurers")
    def insurer_create(request: Request, payload: InsurerCreateRequest, principal=write_dependency):
        require_platform(request, principal, "insurer.create")
        command = command_value(request, principal, "insurer.create", "new")
        value = rpc("insurer_create", payload.name, payload.note, command)
        return success(request, value, status_code=201)

    @app.patch(f"{PREFIX}/insurers/{{insurer_id}}")
    def insurer_update(
        request: Request, insurer_id: UUID, payload: InsurerUpdateRequest, principal=write_dependency
    ):
        require_platform(request, principal, "insurer.update")
        command = command_value(request, principal, "insurer.update", str(insurer_id))
        patch = patch_of(payload)
        value = rpc("insurer_update", str(insurer_id), patch, payload.expected_version, command)
        return success(request, value)

    @app.get(f"{PREFIX}/insurers/{{insurer_id}}/members")
    def insurer_member_list(request: Request, insurer_id: UUID, principal=authenticated_dependency):
        require_platform(request, principal, "insurer.member.read")
        value = rpc("insurer_member_list", str(insurer_id))
        return success(request, {**value, "items": [_display_phone(item) for item in value.get("items", [])]})

    @app.post(f"{PREFIX}/insurers/{{insurer_id}}/members")
    def insurer_member_add(
        request: Request, insurer_id: UUID, payload: MemberAddRequest, principal=write_dependency
    ):
        require_platform(request, principal, "insurer.member.add")
        command = command_value(request, principal, "insurer.member.add", str(insurer_id))
        try:
            phone = normalize_phone(payload.phone)
        except PhoneAuthError as exc:
            raise invalid("手机号格式不正确，仅支持中国大陆手机号。") from exc
        value = rpc("insurer_member_add", str(insurer_id), payload.display_name, phone, command)
        return success(request, _display_phone(value), status_code=201)

    @app.patch(f"{PREFIX}/insurers/{{insurer_id}}/members/{{member_id}}")
    def insurer_member_update(
        request: Request, insurer_id: UUID, member_id: UUID, payload: MemberUpdateRequest,
        principal=write_dependency,
    ):
        require_platform(request, principal, "insurer.member.update")
        command = command_value(request, principal, "insurer.member.update", str(member_id))
        patch = patch_of(payload)
        require_owned("insurer_member_list", "insurer_member_id", insurer_id, member_id)
        return success(request, _display_phone(rpc("insurer_member_update", str(member_id), patch, command)))

    @app.post(f"{PREFIX}/insurers/{{insurer_id}}/members/{{member_id}}/unbind-wechat")
    def insurer_member_unbind_wechat(
        request: Request, insurer_id: UUID, member_id: UUID, principal=write_dependency,
    ):
        require_platform(request, principal, "insurer.member.unbind_wechat")
        command = command_value(request, principal, "insurer.member.unbind_wechat", str(member_id))
        require_owned("insurer_member_list", "insurer_member_id", insurer_id, member_id)
        return success(request, _display_phone(rpc("insurer_member_unbind_wechat", str(member_id), command)))

    @app.get(f"{PREFIX}/insurers/{{insurer_id}}/grants")
    def insurer_grant_list(request: Request, insurer_id: UUID, principal=authenticated_dependency):
        require_platform(request, principal, "insurer.grant.read")
        return success(request, rpc("insurer_grant_list", str(insurer_id)))

    @app.post(f"{PREFIX}/insurers/{{insurer_id}}/grants")
    def insurer_grant_create(
        request: Request, insurer_id: UUID, payload: GrantRequest, principal=write_dependency
    ):
        require_platform(request, principal, "insurer.grant.save")
        command = command_value(request, principal, "insurer.grant.save", f"{insurer_id}:new")
        body = grant_body(payload)
        value = rpc("insurer_grant_save", str(insurer_id), None, body, None, command)
        return success(request, value, status_code=201)

    @app.patch(f"{PREFIX}/insurers/{{insurer_id}}/grants/{{grant_id}}")
    def insurer_grant_update(
        request: Request, insurer_id: UUID, grant_id: UUID, payload: GrantUpdateRequest,
        principal=write_dependency,
    ):
        require_platform(request, principal, "insurer.grant.save")
        command = command_value(request, principal, "insurer.grant.save", f"{insurer_id}:{grant_id}")
        body = grant_body(payload)
        value = rpc(
            "insurer_grant_save", str(insurer_id), str(grant_id), body, payload.expected_version, command
        )
        return success(request, value)

    @app.post(f"{PREFIX}/insurers/{{insurer_id}}/grants/{{grant_id}}/revoke")
    def insurer_grant_revoke(
        request: Request, insurer_id: UUID, grant_id: UUID, payload: GrantRevokeRequest,
        principal=write_dependency,
    ):
        require_platform(request, principal, "insurer.grant.revoke")
        command = command_value(request, principal, "insurer.grant.revoke", str(grant_id))
        require_owned("insurer_grant_list", "grant_id", insurer_id, grant_id)
        value = rpc("insurer_grant_revoke", str(grant_id), payload.expected_version, command)
        return success(request, value)

    @app.get(f"{PREFIX}/insurers/{{insurer_id}}/unit-matrix")
    def insurer_unit_matrix(request: Request, insurer_id: UUID, principal=authenticated_dependency):
        require_platform(request, principal, "insurer.matrix.read")
        return success(request, rpc("insurer_unit_matrix", str(insurer_id)))

    @app.get(f"{PREFIX}/insurers/{{insurer_id}}/display-accounts")
    def insurer_display_list(request: Request, insurer_id: UUID, principal=authenticated_dependency):
        require_platform(request, principal, "insurer.display.read")
        return success(request, rpc("insurer_display_list", str(insurer_id)))

    @app.post(f"{PREFIX}/insurers/{{insurer_id}}/display-accounts")
    def insurer_display_create(
        request: Request, insurer_id: UUID, payload: DisplayAccountCreateRequest, principal=write_dependency
    ):
        require_platform(request, principal, "insurer.display.create")
        command = command_value(request, principal, "insurer.display.create", str(insurer_id))
        name = payload.name.strip()
        if not name or len(name) > 32:
            raise invalid("名称不能为空，最多 32 个字")
        login_name = payload.login_name
        if not _LOGIN_NAME.fullmatch(login_name) or login_name.startswith(_RESERVED_LOGIN_PREFIXES):
            raise failure("LOGIN_NAME_INVALID")
        password_hash = display_password_hash(payload.password)
        value = rpc("insurer_display_create", str(insurer_id), name, login_name, password_hash, command)
        return success(request, value, status_code=201)

    @app.patch(f"{PREFIX}/insurers/{{insurer_id}}/display-accounts/{{account_id}}")
    def insurer_display_update(
        request: Request, insurer_id: UUID, account_id: UUID, payload: DisplayAccountUpdateRequest,
        principal=write_dependency,
    ):
        require_platform(request, principal, "insurer.display.update")
        command = command_value(request, principal, "insurer.display.update", str(account_id))
        patch = patch_of(payload)
        require_owned("insurer_display_list", "display_account_id", insurer_id, account_id)
        value = rpc("insurer_display_update", str(account_id), patch, payload.expected_version, command)
        return success(request, value)

    @app.post(f"{PREFIX}/insurers/{{insurer_id}}/display-accounts/{{account_id}}/password")
    def insurer_display_set_password(
        request: Request, insurer_id: UUID, account_id: UUID, payload: DisplayAccountPasswordRequest,
        principal=write_dependency,
    ):
        require_platform(request, principal, "insurer.display.password")
        command = command_value(request, principal, "insurer.display.password", str(account_id))
        password_hash = display_password_hash(payload.password)
        require_owned("insurer_display_list", "display_account_id", insurer_id, account_id)
        return success(request, rpc("insurer_display_set_password", str(account_id), password_hash, command))

    @app.put(f"{PREFIX}/insurers/{{insurer_id}}/camera-access")
    def insurer_camera_access_set(
        request: Request, insurer_id: UUID, payload: CameraAccessRequest, principal=write_dependency,
    ):
        require_platform(request, principal, "insurer.camera_access.update")
        command = command_value(request, principal, "insurer.camera_access.update", str(insurer_id))
        value = rpc(
            "insurer_camera_access_set", str(insurer_id), payload.enabled, payload.expected_version,
            payload.reason, command,
        )
        return success(request, value)
