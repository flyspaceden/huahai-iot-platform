"""一步开通公司、公司超级管理员名单与添加、短信账号设置登录密码（不需要旧密码）。

手机号只在这里规范化并计算摘要（与短信登录同一把 HMAC 密钥）；数据库只收规范化手机号与摘要。
写接口要求 CSRF + Idempotency-Key；同一个 Idempotency-Key 换算成同一个操作编号，
结果不明时用同一个编号重试由数据库重放第一次结果，不会重复开通。
"""

from __future__ import annotations

import re
import secrets
import uuid
from typing import Any, Literal
from uuid import UUID

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from .iam_management import effective_user
from .metadata_repository import MetadataRepositoryError
from .models import SecurityAuditEvent, SystemRole
from .phone_auth import PhoneAuthError, hmac_phone_hash, is_sms_login_name, normalize_phone
from .security import hash_admin_password, user_agent_hash

PREFIX = "/api/iot/admin/v1"
SMS_LOGIN_PREFIX = "sms_"
_PHONE_LOGIN = re.compile(r"(?:\+86)?1[3-9]\d{9}")
_COMMAND_NAMESPACE = UUID("6f1c2d0e-3a54-5b7e-9c41-1f0a8e2b7d63")
_ERRORS: dict[str, tuple[int, str]] = {
    "ROLE_FORBIDDEN": (403, "没有权限执行此操作。"),
    "FUNCTION_FORBIDDEN": (403, "没有权限执行此操作。"),
    "SCOPE_FORBIDDEN": (403, "没有权限执行此操作。"),
    "RESOURCE_NOT_FOUND": (404, "公司不存在。"),
    "VALIDATION_FAILED": (422, "填写内容不完整或格式不正确。"),
    "PHONE_BELONGS_TO_DISABLED": (409, "该手机号对应的人员已停用，暂时不能设为公司超级管理员。"),
    "PHONE_BELONGS_TO_INSURER": (409, "这个手机号已经是保险公司的人"),
    "PHONE_IDENTITY_CONFLICT": (409, "该手机号已关联其他账号，请联系平台处理。"),
    "IDEMPOTENCY_KEY_REUSED": (409, "请求已失效，请刷新后重试。"),
    "IDEMPOTENCY_REQUEST_IN_PROGRESS": (409, "上一次提交仍在处理，请稍后重试。"),
    "ADMIN_ACCOUNT_UNAVAILABLE": (409, "这个手机号对应的账号已停用，暂时不能设为超级管理员"),
    "AUTH_PASSWORD_SET_FORBIDDEN": (403, "当前账号已有登录密码，请使用“修改密码”。"),
    "AUTH_SESSION_INVALID": (401, "登录已失效，请重新登录。"),
    "AUTH_SESSION_REVOKED": (401, "登录已失效，请重新登录。"),
}


def phone_login_number(login_name: str) -> str | None:
    """登录名是中国大陆手机号（可带 +86、空格、横线）时返回规范化手机号（+86…）；否则返回 None。"""
    compact = re.sub(r"[\s-]", "", login_name)
    if not _PHONE_LOGIN.fullmatch(compact):
        return None
    return normalize_phone(compact)


def phone_login_hash(login_name: str, phone_secret: bytes | None) -> str | None:
    """登录名是中国大陆手机号（可带 +86、空格、横线）时返回手机号摘要；否则返回 None。
    登录时按摘要查手机号身份（iam.phone_identities）找短信账号，换过手机号后新号对应、旧号不再对应。"""
    if phone_secret is None:
        return None
    phone = phone_login_number(login_name)
    return None if phone is None else hmac_phone_hash(phone_secret, phone)


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class OpenCompanyRequest(_Body):
    name: str = Field(min_length=1, max_length=128)
    super_admin_name: str = Field(min_length=1, max_length=128)
    super_admin_phone: str = Field(min_length=1, max_length=32)
    # 公司类型：水产养殖（默认）/ 锦鲤养殖场
    business_type: Literal["AQUACULTURE", "KOI"] = "AQUACULTURE"


class SuperAdminRequest(_Body):
    name: str = Field(min_length=1, max_length=128)
    phone: str = Field(min_length=1, max_length=32)


class PasswordSetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    new_password: str = Field(min_length=1, max_length=1024)


def install_company_opening_routes(
    app,
    *,
    repository,
    settings,
    phone_secret: bytes | None,
    clock,
    authenticated_dependency,
    write_dependency,
    success,
    api_error,
    record_event,
) -> None:
    def rpc(operation):
        try:
            return operation()
        except MetadataRepositoryError as exc:
            status, message = _ERRORS.get(exc.reason_code, (exc.status_code, "请求未完成，请刷新后重试。"))
            raise api_error(status, exc.reason_code, message) from exc

    def repository_method(name: str):
        method = getattr(repository, name, None)
        if method is None:
            raise api_error(503, "COMPANY_OPENING_UNAVAILABLE", "当前环境不支持此操作。")
        return method

    def idempotency_key(request: Request) -> str:
        value = request.headers.get("Idempotency-Key", "").strip()
        if not value:
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", "请提供幂等请求编号。")
        if len(value) > 256:
            raise api_error(422, "IDEMPOTENCY_KEY_INVALID", "幂等请求编号无效。")
        return value

    def command_id(principal, route_key: str, key: str) -> str:
        # 同一人、同一操作、同一 Idempotency-Key → 同一个操作编号，数据库据此重放。
        return str(uuid.uuid5(_COMMAND_NAMESPACE, f"{principal.user.user_id}|{route_key}|{key}"))

    def phone_identity(raw: str) -> tuple[str, str]:
        if phone_secret is None:
            raise api_error(503, "SMS_UNAVAILABLE", "短信服务未配置，暂时不能开通")
        try:
            phone = normalize_phone(raw)
        except PhoneAuthError as exc:
            raise api_error(422, "PHONE_INVALID", "手机号格式不正确，仅支持中国大陆手机号。") from exc
        return phone, hmac_phone_hash(phone_secret, phone)

    def shadow_password_hash() -> str:
        # 影子后台账号的初始口令谁也不知道；本人短信登录后可自行设置登录密码。
        return hash_admin_password(secrets.token_urlsafe(32))

    def deny(request: Request, principal, *, action: str, reason_code: str, message: str):
        record_event(
            request,
            action=action,
            result="DENIED",
            reason_code=reason_code,
            actor_hint=principal.user.user_id,
            target_hint=request.url.path,
        )
        raise api_error(403, reason_code, message)

    @app.post(f"{PREFIX}/organizations/open")
    def open_company(request: Request, payload: OpenCompanyRequest, principal=write_dependency):
        if SystemRole.PLATFORM_SUPER_ADMIN not in effective_user(principal.user, clock()).roles:
            deny(request, principal, action="organization.open", reason_code="ROLE_FORBIDDEN",
                 message="只有平台超级管理员可以开通公司。")
        key = idempotency_key(request)
        phone, hashed = phone_identity(payload.super_admin_phone)
        opener = repository_method("open_company")
        result: dict[str, Any] = rpc(lambda: opener(
            name=payload.name,
            display_name=payload.super_admin_name,
            phone=phone,
            phone_hash=hashed,
            password_hash=shadow_password_hash(),
            command_id=command_id(principal, "organization.open", key),
            business_type=payload.business_type,
        ))
        return success(request, result)

    @app.get(f"{PREFIX}/organizations/{{organization_id}}/super-admins")
    def list_super_admins(request: Request, organization_id: UUID, principal=authenticated_dependency):
        lister = repository_method("list_company_super_admins")
        return success(request, rpc(lambda: lister(str(organization_id))))

    @app.post(f"{PREFIX}/organizations/{{organization_id}}/super-admins")
    def add_super_admin(
        request: Request, organization_id: UUID, payload: SuperAdminRequest, principal=write_dependency
    ):
        # 平台超管或本公司在任公司超管由数据库函数判定。
        key = idempotency_key(request)
        phone, hashed = phone_identity(payload.phone)
        adder = repository_method("add_company_super_admin")
        platform = SystemRole.PLATFORM_SUPER_ADMIN in effective_user(principal.user, clock()).roles

        def add():
            try:
                return adder(
                    str(organization_id),
                    display_name=payload.name,
                    phone=phone,
                    phone_hash=hashed,
                    password_hash=shadow_password_hash(),
                    command_id=command_id(principal, f"company.super_admin.add:{organization_id}", key),
                )
            except MetadataRepositoryError as exc:
                # 养殖公司一侧（不是平台超管）不透露“这是保险公司的人”，只说不能添加
                if exc.reason_code == "PHONE_BELONGS_TO_INSURER" and not platform:
                    raise api_error(409, "PHONE_NOT_ADDABLE", "这个手机号不能添加，请联系平台") from None
                raise

        result = rpc(add)
        return success(request, result)

    @app.post(f"{PREFIX}/auth/password/set")
    def set_password(request: Request, payload: PasswordSetRequest, principal=write_dependency):
        if not is_sms_login_name(principal.user.login_name):
            deny(request, principal, action="auth.password.set", reason_code="AUTH_PASSWORD_SET_FORBIDDEN",
                 message=_ERRORS["AUTH_PASSWORD_SET_FORBIDDEN"][1])
        idempotency_key(request)
        password = payload.new_password
        if not 8 <= len(password) <= 1024 or any(character.isspace() for character in password):
            raise api_error(422, "AUTH_PASSWORD_POLICY", "登录密码需为 8 至 1024 位，且不能包含空格。")
        setter = repository_method("set_own_password_without_old")
        changed_at = clock()
        event = SecurityAuditEvent(
            event_id=uuid.uuid4().hex,
            trace_id=getattr(request.state, "trace_id", None) or uuid.uuid4().hex,
            actor_hint=principal.user.user_id,
            action="auth.password.set",
            target_hint=principal.user.user_id,
            result="SUCCESS",
            reason_code="AUTH_PASSWORD_SET",
            occurred_at=changed_at,
            remote_address=request.client.host if request.client else None,
            user_agent_hash=user_agent_hash(request.headers.get("user-agent")),
        )
        new_hash = hash_admin_password(password)
        # 本次登录保留；其他电脑上的登录全部退出（“退出其他电脑”的效果）
        revoked = rpc(lambda: setter(
            user_id=principal.user.user_id, new_password_hash=new_hash, at=changed_at, audit_event=event,
            keep_session_id=principal.session.session_id,
        ))
        return success(request, {"status": "PASSWORD_SET", "revoked_sessions": revoked})
