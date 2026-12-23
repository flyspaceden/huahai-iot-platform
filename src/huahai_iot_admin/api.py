"""Independent FastAPI application for administration, IAM, and metadata."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
import secrets
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .aquaculture import install_aquaculture_routes
from .aquaculture_real import install_aquaculture_real_routes
from .company_opening import (
    SMS_LOGIN_PREFIX,
    install_company_opening_routes,
    is_sms_login_name,
    phone_login_hash,
)
from .disease_demo_api import install_disease_demo_routes
from .metadata_repository import MetadataRepositoryError, WriteCommand
from .models import (
    AdminSession,
    AdminUser,
    ManagedUserRecord,
    MfaChallenge,
    OrganizationRecord,
    OrganizationStatus,
    SecurityAuditEvent,
    SessionState,
    StationRecord,
    StationStatus,
    SystemRole,
    UserStatus,
)
from .mqtt_admin import install_mqtt_admin_routes
from .mqtt_admin_repository import MqttAdminRepository
from .operations import install_operations_routes
from .phase2 import install_phase2_routes
from .phase3 import install_phase3_routes
from .phase4 import install_phase4_routes
from .phase5 import install_phase5_routes
from .repository import AdminRepository, InMemoryAdminRepository
from .request_paths import redact_private_request_path
from .security import (
    canonical_json_hash,
    hash_admin_password,
    login_hint,
    matching_totp_counter,
    new_opaque_token,
    token_hash,
    user_agent_hash,
    validate_new_admin_password,
    verify_admin_password,
)

API_PREFIX = "/api/iot/admin/v1"
CHINA = ZoneInfo("Asia/Shanghai")
SESSION_COOKIE = "__Host-huai_admin_session"
MFA_COOKIE = "__Host-huai_admin_mfa"
# 保险电脑账号能用的全部带会话接口（登录本身不带会话、不经 require_session）：其余一律 INSURER_SCREEN_ONLY
INSURER_SCREEN_ROUTES = frozenset({
    ("GET", f"{API_PREFIX}/me"),
    ("GET", f"{API_PREFIX}/me/logins"),
    ("POST", f"{API_PREFIX}/auth/session/bootstrap"),
    ("POST", f"{API_PREFIX}/auth/refresh"),
    ("POST", f"{API_PREFIX}/auth/logout"),
})
INSURER_FARM_PREFIX = "/api/iot/farm/v1/insurer/"


@dataclass(frozen=True, slots=True)
class AdminSettings:
    allowed_origins: frozenset[str] = frozenset({"https://iot-admin.huahainongke.com"})
    session_idle_seconds: int = 15 * 60
    session_absolute_seconds: int = 8 * 60 * 60
    # 保险公司大屏幕账号（迁移 077，挂墙屏幕）一直登录：空闲时长和最长时长都是 10 年，Cookie 同样长；
    # 只有重设密码、停用账号、停用保险公司、077 回退时才退出。其他账号仍按上面两项。
    insurer_display_session_seconds: int = 3650 * 24 * 60 * 60
    mfa_challenge_seconds: int = 5 * 60
    mfa_failure_threshold: int = 5
    mfa_failure_window_seconds: int = 10 * 60
    mfa_lock_seconds: int = 15 * 60
    login_failure_threshold: int = 5
    login_failure_window_seconds: int = 10 * 60
    login_lock_seconds: int = 15 * 60
    cookie_secure: bool = True
    allow_insecure_loopback: bool = False
    session_cookie_name: str = SESSION_COOKIE
    mfa_cookie_name: str = MFA_COOKIE
    require_login_mfa: bool = True
    gateway_onboarding_enabled: bool = False
    sensor_config_enabled: bool = False
    sensor_diagnostic_enabled: bool = False
    sensor_address_enabled: bool = False
    screens_enabled: bool = False
    disease_demo_enabled: bool = False

    def __post_init__(self) -> None:
        if self.sensor_diagnostic_enabled and not self.sensor_config_enabled:
            raise ValueError("diagnostic reads require sensor configuration")
        if self.sensor_address_enabled and not self.sensor_config_enabled:
            raise ValueError("address maintenance requires sensor configuration")
        if self.sensor_address_enabled and not self.sensor_diagnostic_enabled:
            raise ValueError("address maintenance requires diagnostic result transport")
        if not self.allowed_origins:
            raise ValueError("at least one admin origin is required")
        for origin in self.allowed_origins:
            parsed = urlsplit(origin)
            loopback_http = (
                self.allow_insecure_loopback
                and parsed.scheme == "http"
                and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
            )
            if (
                (parsed.scheme != "https" and not loopback_http)
                or not parsed.netloc
                or parsed.path not in {"", "/"}
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError("admin origins must be exact HTTPS origins")
        for field_name in (
            "session_idle_seconds",
            "session_absolute_seconds",
            "insurer_display_session_seconds",
            "mfa_challenge_seconds",
            "mfa_failure_threshold",
            "mfa_failure_window_seconds",
            "mfa_lock_seconds",
            "login_failure_threshold",
            "login_failure_window_seconds",
            "login_lock_seconds",
        ):
            value = getattr(self, field_name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{field_name} must be a positive integer")
        if self.session_idle_seconds > self.session_absolute_seconds:
            raise ValueError("session idle timeout cannot exceed absolute timeout")
        if not self.cookie_secure and not self.allow_insecure_loopback:
            raise ValueError("insecure admin cookies are limited to an explicit loopback demo")
        if not self.cookie_secure and (
            self.session_cookie_name.startswith("__Host-") or self.mfa_cookie_name.startswith("__Host-")
        ):
            raise ValueError("insecure loopback cookies cannot use the __Host- prefix")


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginRequest(StrictRequest):
    login_name: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)


class MfaVerifyRequest(StrictRequest):
    code: str = Field(pattern=r"^[0-9]{6}$")


class MfaEnrollStartRequest(StrictRequest):
    password: str = Field(min_length=1, max_length=1024)


class MfaEnrollConfirmRequest(StrictRequest):
    code: str = Field(pattern=r"^[0-9]{6}$")


class MfaRecoveryVerifyRequest(StrictRequest):
    recovery_code: str = Field(min_length=8, max_length=256)


class PasswordChangeRequest(StrictRequest):
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=1, max_length=1024)


@dataclass(frozen=True, slots=True)
class Principal:
    user: AdminUser
    session: AdminSession
    raw_token: str


class AdminApiError(Exception):
    def __init__(self, status_code: int, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.reason_code = reason_code
        self.message = message


def _cursor_page(
    items: list[Any],
    *,
    key: Callable[[Any], str],
    cursor: str | None,
    limit: int,
) -> tuple[list[Any], str | None]:
    after = ""
    if cursor:
        try:
            padding = "=" * ((4 - len(cursor) % 4) % 4)
            after = base64.urlsafe_b64decode(cursor + padding).decode("utf-8")
        except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
            raise AdminApiError(422, "CURSOR_INVALID", "The pagination cursor is invalid.") from exc
    eligible = [item for item in items if key(item) > after]
    page = eligible[:limit]
    if len(eligible) <= limit or not page:
        return page, None
    encoded = base64.urlsafe_b64encode(key(page[-1]).encode("utf-8")).decode("ascii").rstrip("=")
    return page, encoded


def _page_success(request: Request, data: list[Any], next_cursor: str | None) -> JSONResponse:
    response = _success(request, data)
    if next_cursor:
        response.headers["X-Next-Cursor"] = next_cursor
    return response


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _trace_id(request: Request) -> str:
    return getattr(request.state, "trace_id", uuid.uuid4().hex)


def _success(request: Request, data: Any, *, status_code: int = 200) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"data": data, "trace_id": _trace_id(request)},
    )


def _error_response(request: Request, status_code: int, reason_code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {"reason_code": reason_code, "message": message},
            "trace_id": _trace_id(request),
        },
    )


def _request_origin(request: Request) -> str | None:
    origin = request.headers.get("origin")
    if origin:
        return origin.rstrip("/")
    referer = request.headers.get("referer")
    if not referer:
        return None
    parsed = urlsplit(referer)
    if not parsed.scheme or not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}"


def _organization_json(item: OrganizationRecord) -> dict[str, Any]:
    return {
        "organization_id": item.organization_id,
        "name": item.name,
        "status": item.status,
        "source_type": item.source_type,
        "data_truth": item.data_truth,
        "truth_label": item.truth_label,
        "field_telemetry_verified": item.field_telemetry_verified,
        "credit_subject_ref": item.credit_subject_ref,
        "version": item.version,
        "business_type": item.business_type,
    }


def _station_json(item: StationRecord) -> dict[str, Any]:
    result = {
        "station_id": item.station_id,
        "organization_id": item.organization_id,
        "station_code": item.station_code,
        "name": item.name,
        "status": item.status,
        "source_type": item.source_type,
        "data_truth": item.data_truth,
        "truth_label": item.truth_label,
        "field_telemetry_verified": item.field_telemetry_verified,
        "gateway_count": item.gateway_count,
        "sensor_count": item.sensor_count,
        "batch_count": item.batch_count,
        "station_type": item.station_type,
        "subtype": item.subtype,
        "province": item.province,
        "city": item.city,
        "district": item.district,
        "latitude": item.latitude,
        "longitude": item.longitude,
        "demo_capabilities": item.demo_capabilities,
        "version": item.version,
    }
    if item.address_detail is not None:
        result["address_detail"] = item.address_detail
    if item.remote_monitoring is not None:
        result["remote_monitoring"] = item.remote_monitoring
    if item.selection_only:
        for key in ("gateway_count", "sensor_count", "batch_count"):
            result.pop(key)
        result["selection_only"] = True
    return result


def _user_json(user: AdminUser) -> dict[str, Any]:
    return {
        "user_id": user.user_id,
        "display_name": user.display_name,
        "roles": sorted(role.value for role in user.roles),
        "organization_scopes": sorted(user.organization_scopes),
        "station_scopes": sorted(user.station_scopes),
        "mfa_assurance_required": user.requires_mfa,
        "version": user.version,
    }


def _managed_user_json(user: ManagedUserRecord) -> dict[str, Any]:
    return {
        "user_id": user.user_id,
        "login_name": user.login_name,
        "display_name": user.display_name,
        "status": user.status.value,
        "mfa_status": user.mfa_status,
        "roles": sorted(role.value for role in user.roles),
        "organization_scopes": sorted(user.organization_scopes),
        "station_scopes": sorted(user.station_scopes),
        "version": user.version,
    }


def create_admin_app(
    *,
    repository: AdminRepository | None = None,
    settings: AdminSettings | None = None,
    now: Callable[[], datetime] | None = None,
    sensor_extraction_provider: Any = None,
    phone_service: Any = None,
    gateway_delivery_client: Any = None,
    farm_service: Any = None,
    function_permission_service: Any = None,
    qr_code_generator: Any = None,
    billing_client: Any = None,
    billing_company_units: Any = None,
) -> FastAPI:
    """Build the isolated administration API.

    The default adapter is visibly demo-only and contains no credentials.
    Production must inject a PostgreSQL implementation after the separate IAM
    migrations and database authorization gates have been completed.
    """

    repo = repository or InMemoryAdminRepository.demo()
    current_settings = settings or AdminSettings()

    _identity_missing = object()

    def insurer_identity(request: Request | None, user_id: str) -> Any:
        """admin_rpc.insurer_screen_identity：同一请求只查一次（结果存在 request.state，按账号核对）。
        不是保险电脑账号 → None；是 → {"kind": "PERSON"|"DISPLAY", "insurer": {…}|None, …}。
        没有这个方法的仓库（内存演示 / 测试替身）不会有保险电脑账号；查询失败照常抛错（= 拒绝）。"""
        lookup = getattr(repo, "insurer_screen_identity", None)
        if lookup is None:
            return None
        if request is not None:
            cached = getattr(request.state, "insurer_screen_identity", _identity_missing)
            if cached is not _identity_missing and cached[0] == user_id:
                return cached[1]
        value = lookup(user_id)
        if request is not None:
            request.state.insurer_screen_identity = (user_id, value)
        return value

    def is_insurer_display(identity: Any) -> bool:
        return isinstance(identity, dict) and identity.get("kind") == "DISPLAY"

    def session_seconds(identity: Any) -> tuple[int, int]:
        """(空闲时长, 最长时长)：保险公司大屏幕账号一直登录，其他账号照常。"""
        if is_insurer_display(identity):
            return (current_settings.insurer_display_session_seconds,
                    current_settings.insurer_display_session_seconds)
        return current_settings.session_idle_seconds, current_settings.session_absolute_seconds

    def configured_user_json(user: AdminUser, request: Request | None = None) -> dict[str, Any]:
        value = _user_json(user)
        value["farm_enabled"] = farm_service is not None
        value["mfa_assurance_required"] = current_settings.require_login_mfa and user.requires_mfa
        if function_permission_service is not None:
            # 本请求入口已查过保险身份就直接用，不再查库
            reuse = (
                {"insurer_identity": insurer_identity(request, user.user_id)}
                if request is not None and getattr(repo, "insurer_screen_identity", None) is not None
                else {}
            )
            value["function_access"] = function_permission_service.effective(user, **reuse)
            if value["function_access"]["surface_mode"] == "INSURER_SCREEN":
                value["function_access"]["route_permissions"] = []
                return value
            from .permission_routes import route_permission

            routes = []
            for path, operations in app.openapi()["paths"].items():
                if not path.startswith(API_PREFIX):
                    continue
                for method in operations:
                    permission = route_permission(path, method.upper())
                    if permission is not None:
                        routes.append({"path": path, "method": method.upper(),
                                       "permission_code": permission.code, "surface": permission.surface})
            value["function_access"]["route_permissions"] = routes
        return value

    clock = now or _utc_now
    dummy_password_hash = hash_admin_password(new_opaque_token())
    # 手机号摘要与短信登录同一把密钥；未配置短信时为 None（手机号不作登录名，开通接口返回 503）。
    phone_secret = getattr(getattr(phone_service, "otp", None), "secret", None)
    app = FastAPI(title="Huahai IoT Admin API", version="0.4.0-phase4-memory")
    app.state.admin_repository = repo
    app.state.admin_settings = current_settings

    def record_event(
        request: Request,
        *,
        action: str,
        result: str,
        reason_code: str,
        actor_hint: str | None = None,
        target_hint: str | None = None,
        organization_id: str | None = None,
        station_id: str | None = None,
    ) -> None:
        if result in {"DENIED", "FAILED", "CONFLICT", "RATE_LIMITED"}:
            request.state.failure_audited = True
        repo.record_security_event(
            SecurityAuditEvent(
                event_id=uuid.uuid4().hex,
                trace_id=_trace_id(request),
                actor_hint=actor_hint,
                action=action,
                target_hint=redact_private_request_path(target_hint),
                result=result,
                reason_code=reason_code,
                occurred_at=clock(),
                organization_id=organization_id,
                station_id=station_id,
                remote_address=request.client.host if request.client else None,
                user_agent_hash=user_agent_hash(request.headers.get("user-agent")),
            )
        )

    def mfa_throttle_key(request: Request, user_id: str) -> str:
        remote_hint = request.client.host if request.client else "unknown"
        return f"mfa:{user_id}:{remote_hint}"

    async def pond_request_boundary(request: Request, call_next):
        from .pond_request_context import current_pond_request
        from .permission_context import current_function_context

        marker = current_pond_request.set(None)
        function_marker = current_function_context.set(None)
        try:
            return await call_next(request)
        finally:
            current_function_context.reset(function_marker)
            current_pond_request.reset(marker)

    @app.middleware("http")
    async def trace_and_origin_boundary(request: Request, call_next):
        request.state.trace_id = uuid.uuid4().hex

        trace_history = (
            request.headers.get("X-Huahai-History-Trace") == "1"
            and request.url.path.startswith((API_PREFIX + "/", "/api/iot/farm/v1/"))
            and (request.method == "GET" or (
                request.method == "POST" and request.url.path in {
                    f"{API_PREFIX}/auth/session/bootstrap", "/api/iot/farm/v1/auth/company-context",
                }
            ))
        )
        if trace_history:
            from time import perf_counter

            started = perf_counter()

        def secure_admin_response(response: Response) -> Response:
            response.headers["X-Trace-Id"] = request.state.trace_id
            if trace_history:
                response.headers["Server-Timing"] = f"app;dur={(perf_counter() - started) * 1000:.1f}"
            if request.url.path.startswith(API_PREFIX):
                response.headers["Cache-Control"] = "no-store"
                response.headers["Pragma"] = "no-cache"
                response.headers["X-Content-Type-Options"] = "nosniff"
                response.headers["Referrer-Policy"] = "no-referrer"
            return response

        if request.url.path.startswith(API_PREFIX) and request.method.upper() in {
            "POST",
            "PUT",
            "PATCH",
            "DELETE",
        }:
            origin = _request_origin(request)
            if origin is None:
                record_event(
                    request,
                    action="request.origin",
                    result="DENIED",
                    reason_code="ORIGIN_REQUIRED",
                    target_hint=request.url.path,
                )
                response = _error_response(
                    request, 403, "ORIGIN_REQUIRED", "A trusted admin origin is required."
                )
                return secure_admin_response(response)
            if origin not in current_settings.allowed_origins:
                record_event(
                    request,
                    action="request.origin",
                    result="DENIED",
                    reason_code="ORIGIN_DENIED",
                    target_hint=request.url.path,
                )
                response = _error_response(
                    request, 403, "ORIGIN_DENIED", "The request origin is not allowed."
                )
                return secure_admin_response(response)
        response = await call_next(request)
        return secure_admin_response(response)

    @app.exception_handler(AdminApiError)
    async def admin_error_handler(request: Request, exc: AdminApiError):
        if (
            request.url.path.startswith(API_PREFIX)
            and request.method.upper() in {"POST", "PUT", "PATCH", "DELETE"}
            and not getattr(request.state, "failure_audited", False)
        ):
            record_event(
                request,
                action="request.write",
                result="CONFLICT" if exc.status_code == 409 else "DENIED",
                reason_code=exc.reason_code,
                target_hint=request.url.path,
            )
        return _error_response(request, exc.status_code, exc.reason_code, exc.message)

    @app.exception_handler(MetadataRepositoryError)
    async def metadata_error_handler(request: Request, exc: MetadataRepositoryError):
        if not getattr(request.state, "failure_audited", False):
            record_event(
                request,
                action="request.metadata",
                result="CONFLICT" if exc.status_code == 409 else "FAILED" if exc.status_code >= 500 else "DENIED",
                reason_code=exc.reason_code,
                target_hint=request.url.path,
            )
        message = {
            401: "登录状态已失效，请重新登录。",
            403: "当前账号无权访问此资源。",
            404: "资源不存在或当前不可访问。",
            409: "资料或状态已变化，请重新读取后核对。",
            422: "请求参数未通过校验，请检查后重试。",
            503: "服务暂不可用，请稍后核对当前状态。",
        }.get(exc.status_code, "操作未能完成，请核对当前状态。")
        return _error_response(request, exc.status_code, exc.reason_code, message)

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, _exc: RequestValidationError):
        record_event(
            request,
            action="request.validation",
            result="DENIED",
            reason_code="REQUEST_INVALID",
            target_hint=request.url.path,
        )
        return _error_response(request, 422, "REQUEST_INVALID", "The request body or query is invalid.")

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(request: Request, exc: StarletteHTTPException):
        reason = {
            404: "ROUTE_NOT_FOUND",
            405: "METHOD_NOT_ALLOWED",
        }.get(exc.status_code, "HTTP_REQUEST_REJECTED")
        record_event(
            request,
            action="request.route",
            result="DENIED",
            reason_code=reason,
            target_hint=request.url.path,
        )
        return _error_response(request, exc.status_code, reason, "The request was rejected.")

    @app.exception_handler(Exception)
    async def internal_error_handler(request: Request, _exc: Exception):
        record_event(
            request,
            action="request.internal",
            result="FAILED",
            reason_code="INTERNAL_ERROR",
            target_hint=request.url.path,
        )
        return _error_response(request, 500, "INTERNAL_ERROR", "The request could not be completed.")

    def set_session_cookie(response: Response, raw_token: str, max_age: int | None = None) -> None:
        response.set_cookie(
            key=current_settings.session_cookie_name,
            value=raw_token,
            max_age=current_settings.session_absolute_seconds if max_age is None else max_age,
            secure=current_settings.cookie_secure,
            httponly=True,
            samesite="strict",
            path="/",
        )

    def set_mfa_cookie(response: Response, raw_token: str) -> None:
        response.set_cookie(
            key=current_settings.mfa_cookie_name,
            value=raw_token,
            max_age=current_settings.mfa_challenge_seconds,
            secure=current_settings.cookie_secure,
            httponly=True,
            samesite="strict",
            path="/",
        )

    def build_session(
        request: Request, user: AdminUser, *, mfa_assurance: bool
    ) -> tuple[AdminSession, str, str]:
        issued_at = clock()
        raw_token = new_opaque_token()
        csrf_token = new_opaque_token()
        # 按登录时的保险身份定会话时长（大屏幕账号一直登录）
        idle_seconds, absolute_seconds = session_seconds(insurer_identity(request, user.user_id))
        session = AdminSession(
            session_id=uuid.uuid4().hex,
            family_id=uuid.uuid4().hex,
            user_id=user.user_id,
            user_version=user.version,
            token_hash=token_hash(raw_token),
            csrf_hash=token_hash(csrf_token),
            issued_at=issued_at,
            last_seen_at=issued_at,
            idle_expires_at=issued_at + timedelta(seconds=idle_seconds),
            absolute_expires_at=issued_at + timedelta(seconds=absolute_seconds),
            auth_time=issued_at,
            mfa_assurance=mfa_assurance,
        )
        return session, raw_token, csrf_token

    from .login_records import LoginRecorder

    # 电脑登录记录与设备 Cookie（迁移 020）：每次签发会话后写一条，method 为 QR / SMS / PASSWORD
    login_recorder = LoginRecorder(repo, current_settings)

    def set_device_cookie(request: Request, response: Response) -> None:
        login_recorder.set_cookie(request, response)

    def issue_session(
        request: Request, user: AdminUser, *, mfa_assurance: bool, method: str
    ) -> tuple[AdminSession, str, str]:
        session, raw_token, csrf_token = build_session(request, user, mfa_assurance=mfa_assurance)
        repo.create_session(session)
        if function_permission_service is not None and hasattr(repo, "bind_session_context"):
            repo.bind_session_context(token_hash(raw_token))
        login_recorder.record(request, raw_token, method)
        record_event(
            request,
            action="auth.session.create",
            result="SUCCESS",
            reason_code="AUTH_SESSION_CREATED",
            actor_hint=user.user_id,
        )
        return session, raw_token, csrf_token

    def require_session(request: Request, *, csrf: bool = False) -> Principal:
        raw_token = request.cookies.get(current_settings.session_cookie_name)
        if not raw_token:
            record_event(
                request,
                action="auth.session.resolve",
                result="DENIED",
                reason_code="AUTH_SESSION_REQUIRED",
                target_hint=request.url.path,
            )
            raise AdminApiError(401, "AUTH_SESSION_REQUIRED", "Authentication is required.")
        hashed = token_hash(raw_token)
        resolution = repo.resolve_session(hashed, clock())
        if resolution.state is SessionState.REUSED:
            record_event(
                request,
                action="auth.session.reuse",
                result="DENIED",
                reason_code="AUTH_SESSION_TOKEN_REUSED",
                target_hint=request.url.path,
            )
            raise AdminApiError(
                401,
                "AUTH_SESSION_TOKEN_REUSED",
                "The session family has been revoked.",
            )
        if resolution.state is SessionState.EXPIRED:
            record_event(
                request,
                action="auth.session.resolve",
                result="DENIED",
                reason_code="AUTH_SESSION_EXPIRED",
                target_hint=request.url.path,
            )
            raise AdminApiError(401, "AUTH_SESSION_EXPIRED", "The session has expired.")
        if resolution.state is SessionState.REVOKED:
            record_event(
                request,
                action="auth.session.resolve",
                result="DENIED",
                reason_code="AUTH_SESSION_REVOKED",
                target_hint=request.url.path,
            )
            raise AdminApiError(401, "AUTH_SESSION_REVOKED", "The session was revoked.")
        if (
            resolution.state is not SessionState.ACTIVE
            or resolution.session is None
            or resolution.user is None
        ):
            record_event(
                request,
                action="auth.session.resolve",
                result="DENIED",
                reason_code="AUTH_SESSION_INVALID",
                target_hint=request.url.path,
            )
            raise AdminApiError(401, "AUTH_SESSION_INVALID", "The session is invalid.")
        if (
            current_settings.require_login_mfa
            and resolution.user.requires_mfa
            and not resolution.session.mfa_assurance
        ):
            repo.revoke_session(hashed, clock())
            raise AdminApiError(401, "AUTH_MFA_ASSURANCE_REQUIRED", "MFA assurance is required.")
        if csrf:
            supplied_csrf = request.headers.get("X-CSRF-Token")
            if not supplied_csrf:
                record_event(
                    request,
                    action="request.csrf",
                    result="DENIED",
                    reason_code="CSRF_REQUIRED",
                    actor_hint=resolution.user.user_id,
                    target_hint=request.url.path,
                )
                raise AdminApiError(403, "CSRF_REQUIRED", "A CSRF token is required.")
            if not hmac.compare_digest(token_hash(supplied_csrf), resolution.session.csrf_hash):
                record_event(
                    request,
                    action="request.csrf",
                    result="DENIED",
                    reason_code="CSRF_INVALID",
                    actor_hint=resolution.user.user_id,
                    target_hint=request.url.path,
                )
                raise AdminApiError(403, "CSRF_INVALID", "The CSRF token is invalid.")
        # 保险电脑账号（登记在 iam.insurer_screen_accounts 的人的账号，或 iam.insurer_display_accounts 的
        # 大屏幕账号，与登录方式无关）只能读自己的登录信息、续期、退出、调 /api/iot/farm/v1/insurer/…；
        # 其他一律 403，在这里统一判（farm_iam_authenticator 也经过这里）。
        # 不挂在可选的功能权限服务上：扫码签发保险账号不依赖它，直接经后台仓库查（查询失败抛错 = 拒绝）。
        # 同一请求只查一次（存进 request.state，/me 的 effective()、farm_iam_authenticator 都复用）。
        identity = insurer_identity(request, resolution.user.user_id)
        insurer_screen = identity is not None
        checked_at = clock()
        touched = repo.touch_session(
            resolution.session.session_id,
            checked_at,
            checked_at + timedelta(seconds=session_seconds(identity)[0]),
        )
        if touched is None:
            raise AdminApiError(401, "AUTH_SESSION_REVOKED", "The session was revoked.")
        principal = Principal(user=resolution.user, session=touched, raw_token=raw_token)
        if insurer_screen:
            route_path = getattr(request.scope.get("route"), "path", request.url.path)
            if not (
                (request.method, route_path) in INSURER_SCREEN_ROUTES
                or (route_path.startswith(INSURER_FARM_PREFIX)
                    and request.url.path.startswith(INSURER_FARM_PREFIX))
            ):
                record_event(
                    request,
                    action="request.insurer_screen",
                    result="DENIED",
                    reason_code="INSURER_SCREEN_ONLY",
                    actor_hint=resolution.user.user_id,
                    target_hint=request.url.path,
                )
                raise AdminApiError(403, "INSURER_SCREEN_ONLY", "该账号只能查看保险大屏。")
        from .pond_request_context import current_pond_request, parse_pond_request
        request.state.pond_request_context = parse_pond_request(request, principal.user.user_id) if farm_service is not None else None
        current_pond_request.set(request.state.pond_request_context)
        if function_permission_service is not None:
            from .iam_management import effective_user
            from .permission_routes import route_permission

            bind = getattr(repo, "bind_session_context", None)
            if bind is not None:
                bind(hashed)
            if insurer_screen:
                # 放行的几条不算后台功能权限（保险接口的可见范围由农事侧按保险身份判）
                return principal
            route = request.scope.get("route")
            permission = route_permission(getattr(route, "path", request.url.path), request.method,
                                          body=getattr(request, "_json", None), query=dict(request.query_params))
            if permission is not None:
                # 私有下载的公司来自验签后的服务端上下文，不能汇总其他公司的后台权限。
                organization_id = (getattr(request.state, "farm_organization_id", None)
                                   if request.url.path.startswith("/api/iot/farm/v1/") else None)
                organization_id = organization_id or request.path_params.get("organization_id") or request.query_params.get("organization_id")
                state = function_permission_service.require(
                    effective_user(principal.user, clock()), permission.code, organization_id,
                    surface=permission.surface,
                )
                function_permission_service.require(principal.user,
                    "surface.screen.access" if permission.surface == "SCREEN" else "surface.backend.access",
                    organization_id, surface=permission.surface)
                contexts = [state, *state.get("organization_permissions", [])]
                # 旧角色门禁的衔接标记：显式授权（含职责派生行），或来自有效公司超级管理员任命
                # （任命不落授权行，且只对非平台专属码；超管若另有旧角色基线含 audit:* 也不放开）；
                # 两种都要求该码确在有效权限里。
                from .function_permissions import PLATFORM_ONLY

                owner_bridge = permission.code not in PLATFORM_ONLY
                request.state.function_permission_granted = any(
                    permission.code in context.get("effective_permissions", []) and (
                        (owner_bridge and bool(context.get("is_company_permission_owner"))) or any(
                            item["permission_code"] == permission.code and item["allowed"]
                            for item in context.get("grants", [])))
                    for context in contexts
                )
                request.state.function_permission_code = permission.code
                request.state.function_permission_context = (
                    permission.code, permission.surface,
                )
                from .permission_context import FunctionContext, current_function_context, function_state_key

                context = FunctionContext(principal.user.user_id, permission.code,
                                          permission.surface, function_permission_service)
                context.cache[function_state_key(context.user_id, context.code, context.surface, organization_id)] = state
                surface_code = "surface.screen.access" if permission.surface == "SCREEN" else "surface.backend.access"
                for value in contexts:
                    org = value.get("organization_id")
                    if org and permission.code in value.get("effective_permissions", []) and surface_code in value.get("effective_permissions", []):
                        context.cache[function_state_key(context.user_id, context.code, context.surface, org)] = value
                request.state.function_permission_cache = context.cache
                current_function_context.set(context)
        return principal

    async def resolve_principal(request: Request, *, csrf: bool = False) -> Principal:
        # Database session locks must not stop unrelated ASGI requests. Bind the
        # verified identity in this task after the worker returns: ContextVar
        # changes made in a worker do not propagate back into the request task.
        try:
            principal = await run_in_threadpool(require_session, request, csrf=csrf)
        except MetadataRepositoryError as exc:
            from .pond_request_context import current_pond_request
            current_pond_request.set(None)
            raise AdminApiError(exc.status_code, exc.reason_code, exc.message) from exc
        from .pond_request_context import current_pond_request
        current_pond_request.set(getattr(request.state, "pond_request_context", None))
        bind = getattr(repo, "bind_session_context", None)
        if bind is not None:
            bind(token_hash(principal.raw_token))
        if function_permission_service is not None and hasattr(request.state, "function_permission_context"):
            from .permission_context import FunctionContext, current_function_context

            code, surface = request.state.function_permission_context
            current_function_context.set(FunctionContext(principal.user.user_id, code, surface, function_permission_service,
                                                         request.state.function_permission_cache))
        return principal

    async def authenticated(request: Request) -> Principal:
        return await resolve_principal(request)

    authenticated_dependency = Depends(authenticated)

    async def authenticated_write(request: Request) -> Principal:
        return await resolve_principal(request, csrf=True)

    write_dependency = Depends(authenticated_write)

    async def platform_write(principal: Principal = write_dependency) -> Principal:
        from .iam_management import effective_user

        if SystemRole.PLATFORM_SUPER_ADMIN not in effective_user(principal.user, clock()).roles:
            raise AdminApiError(403, "ROLE_FORBIDDEN", "探头型号由平台统一发布，请联系平台。")
        return principal

    platform_write_dependency = Depends(platform_write)

    def require_global_auditor(request: Request, principal: Principal) -> None:
        if not principal.user.roles & {
            SystemRole.PLATFORM_SUPER_ADMIN,
            SystemRole.AUDITOR,
        } and not getattr(request.state, "function_permission_granted", False):
            record_event(
                request,
                action="audit.read",
                result="DENIED",
                reason_code="ROLE_FORBIDDEN",
                actor_hint=principal.user.user_id,
                target_hint=request.url.path,
            )
            raise AdminApiError(403, "ROLE_FORBIDDEN", "The role cannot perform this action.")

    def can_access_organization(user: AdminUser, organization_id: str) -> bool:
        from .permission_context import permits_resource

        return permits_resource(user, organization_id) and (user.has_global_read_scope or organization_id in user.organization_scopes)

    def can_access_station(user: AdminUser, station: StationRecord) -> bool:
        from .permission_context import has_company_full_access, pond_station_access

        if not can_access_organization(user, station.organization_id):
            return False
        if has_company_full_access(user, station.organization_id):
            return True
        scoped = pond_station_access(user, station.organization_id, station.station_id)
        if scoped is not None:
            return scoped
        return not user.has_station_scope_limit or station.station_id in user.station_scopes

    def deny_scope(
        request: Request,
        principal: Principal,
        *,
        organization_id: str | None = None,
        station_id: str | None = None,
    ) -> None:
        record_event(
            request,
            action="scope.read",
            result="DENIED",
            reason_code="SCOPE_FORBIDDEN",
            actor_hint=principal.user.user_id,
            target_hint=request.url.path,
            organization_id=organization_id,
            station_id=station_id,
        )
        raise AdminApiError(403, "SCOPE_FORBIDDEN", "The resource is outside the assigned scope.")

    def require_iam_admin(request: Request, principal: Principal, *, action: str) -> None:
        from .permission_context import has_function_grant

        if has_function_grant(principal.user) or principal.user.roles & {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN}:
            return
        record_event(
            request,
            action=action,
            result="DENIED",
            reason_code="ROLE_FORBIDDEN",
            actor_hint=principal.user.user_id,
            target_hint=request.url.path,
        )
        raise AdminApiError(403, "ROLE_FORBIDDEN", "The role cannot manage users.")

    def idempotency_hash(request: Request) -> str:
        value = request.headers.get("Idempotency-Key", "").strip()
        if not value:
            raise AdminApiError(428, "IDEMPOTENCY_KEY_REQUIRED", "An Idempotency-Key is required.")
        if len(value) > 256:
            raise AdminApiError(422, "IDEMPOTENCY_KEY_INVALID", "The Idempotency-Key is invalid.")
        return token_hash(value)

    def iam_command(
        request: Request,
        principal: Principal,
        *,
        route_key: str,
        safe_body: object,
        reason_code: str,
        target_hint: str,
        organization_id: str | None = None,
        idempotent: bool = False,
    ) -> WriteCommand:
        return WriteCommand(
            actor_id=principal.user.user_id,
            route_key=f"{route_key}|{request.url.path}",
            request_hash=canonical_json_hash(safe_body),
            idempotency_key_hash=idempotency_hash(request) if idempotent else None,
            audit_event=SecurityAuditEvent(
                event_id=uuid.uuid4().hex,
                trace_id=_trace_id(request),
                actor_hint=principal.user.user_id,
                action=route_key,
                target_hint=target_hint,
                result="SUCCESS",
                reason_code=reason_code,
                occurred_at=clock(),
                organization_id=organization_id,
                remote_address=request.client.host if request.client else None,
                user_agent_hash=user_agent_hash(request.headers.get("user-agent")),
            ),
        )

    def run_iam(operation: Callable[[], Any]) -> Any:
        try:
            return operation()
        except MetadataRepositoryError as exc:
            raise AdminApiError(exc.status_code, exc.reason_code, exc.message) from exc

    @app.get("/healthz")
    async def healthz(request: Request):
        return _success(
            request,
            {
                "status": "ok",
                "service": "huahai-iot-admin-api",
            },
        )

    @app.get("/readyz")
    async def readyz(request: Request):
        ready = True
        if hasattr(repo, "readiness"):
            ready = await asyncio.to_thread(repo.readiness)
        if not ready:
            return JSONResponse(
                status_code=503,
                content={
                    "error": {
                        "reason_code": "ADMIN_DEPENDENCY_UNAVAILABLE",
                        "message": "The administration service dependency is unavailable.",
                    },
                    "trace_id": _trace_id(request),
                },
            )
        return _success(request, {"status": "ready", "service": "huahai-iot-admin-api"})

    @app.post(f"{API_PREFIX}/auth/login")
    async def login(request: Request, payload: LoginRequest):
        # 登录名是手机号：按手机号摘要查手机号身份找到短信账号（换过手机号后新号能登录、旧号不能）；
        # 各种写法共用同一个失败计数（按 sms_<摘要> 计）。
        phone_hash = phone_login_hash(payload.login_name, phone_secret)
        actor_hint = login_hint(SMS_LOGIN_PREFIX + phone_hash if phone_hash else payload.login_name)
        remote_hint = request.client.host if request.client else "unknown"
        throttle_key = f"{actor_hint}:{remote_hint}"
        user = phone_service.user_for_phone_hash(phone_hash) if phone_hash and phone_service else None
        if user is not None and not is_sms_login_name(user.login_name):
            user = None
        via_phone = user is not None
        if user is None:
            user = repo.find_user_by_login(payload.login_name)
        candidate_hash = user.password_hash if user is not None else dummy_password_hash
        password_valid = verify_admin_password(candidate_hash, payload.password)
        if via_phone and not password_valid:
            # 已有以手机号为登录名的旧账号保持原样可用。
            legacy = repo.find_user_by_login(payload.login_name)
            if legacy is not None and verify_admin_password(legacy.password_hash, payload.password):
                user, via_phone, password_valid = legacy, False, True
        if repo.is_login_throttled(throttle_key, clock()):
            record_event(
                request,
                action="auth.login",
                result="DENIED",
                reason_code="AUTH_LOGIN_TEMPORARILY_LOCKED",
                actor_hint=actor_hint,
            )
            raise AdminApiError(
                429,
                "AUTH_LOGIN_TEMPORARILY_LOCKED",
                "Login is temporarily unavailable for this client.",
            )
        # 直接输入 sms_ 登录名仍然拒绝；只有输入手机号时才能用短信账号的密码登录。
        if (user is None or not password_valid or user.status.value != "ACTIVE"
                or (not via_phone and is_sms_login_name(user.login_name))):
            locked = repo.record_login_failure(
                throttle_key,
                clock(),
                window_seconds=current_settings.login_failure_window_seconds,
                threshold=current_settings.login_failure_threshold,
                lock_seconds=current_settings.login_lock_seconds,
            )
            reason_code = "AUTH_LOGIN_TEMPORARILY_LOCKED" if locked else "AUTH_INVALID_CREDENTIALS"
            record_event(
                request,
                action="auth.login",
                result="DENIED",
                reason_code=reason_code,
                actor_hint=actor_hint,
            )
            if locked:
                raise AdminApiError(
                    429,
                    "AUTH_LOGIN_TEMPORARILY_LOCKED",
                    "Login is temporarily unavailable for this client.",
                )
            raise AdminApiError(401, "AUTH_INVALID_CREDENTIALS", "The credentials are invalid.")

        repo.clear_login_failures(throttle_key)

        if current_settings.require_login_mfa and user.requires_mfa:
            if repo.is_login_throttled(mfa_throttle_key(request, user.user_id), clock()):
                record_event(
                    request,
                    action="auth.mfa.challenge",
                    result="DENIED",
                    reason_code="AUTH_MFA_TEMPORARILY_LOCKED",
                    actor_hint=user.user_id,
                )
                raise AdminApiError(
                    429,
                    "AUTH_MFA_TEMPORARILY_LOCKED",
                    "MFA verification is temporarily unavailable for this account and client.",
                )
            if not user.totp_secret:
                record_event(
                    request,
                    action="auth.login",
                    result="DENIED",
                    reason_code="AUTH_MFA_NOT_ENROLLED",
                    actor_hint=user.user_id,
                )
                raise AdminApiError(
                    403,
                    "AUTH_MFA_NOT_ENROLLED",
                    "MFA enrollment is required before login.",
                )
            challenge_token = new_opaque_token()
            issued_at = clock()
            repo.save_mfa_challenge(
                MfaChallenge(
                    challenge_hash=token_hash(challenge_token),
                    user_id=user.user_id,
                    created_at=issued_at,
                    expires_at=issued_at + timedelta(seconds=current_settings.mfa_challenge_seconds),
                )
            )
            response = _success(
                request,
                {
                    "status": "MFA_REQUIRED",
                    "expires_in_seconds": current_settings.mfa_challenge_seconds,
                },
            )
            set_mfa_cookie(response, challenge_token)
            record_event(
                request,
                action="auth.login",
                result="CHALLENGE",
                reason_code="AUTH_MFA_REQUIRED",
                actor_hint=user.user_id,
            )
            return response

        # In password-only policy mode the password-authenticated session is the
        # configured high-assurance session; downstream database capabilities
        # must receive that assurance bit even though no TOTP challenge is shown.
        _session, raw_token, csrf_token = issue_session(
            request,
            user,
            mfa_assurance=not current_settings.require_login_mfa,
            method="PASSWORD",
        )
        response = _success(
            request,
            {
                "status": "AUTHENTICATED",
                "csrf_token": csrf_token,
                "user": configured_user_json(user, request),
            },
        )
        set_session_cookie(response, raw_token, session_seconds(insurer_identity(request, user.user_id))[1])
        set_device_cookie(request, response)
        return response

    @app.post(f"{API_PREFIX}/auth/mfa/verify")
    async def verify_mfa(request: Request, payload: MfaVerifyRequest):
        challenge_token = request.cookies.get(current_settings.mfa_cookie_name)
        challenge_hash = token_hash(challenge_token) if challenge_token else ""
        challenge = repo.get_mfa_challenge(challenge_hash)
        checked_at = clock()
        if challenge is None or challenge.consumed_at is not None or challenge.expires_at <= checked_at:
            record_event(
                request,
                action="auth.mfa.verify",
                result="DENIED",
                reason_code="AUTH_MFA_CHALLENGE_INVALID",
            )
            raise AdminApiError(401, "AUTH_MFA_CHALLENGE_INVALID", "The MFA challenge is invalid.")
        user = repo.get_user(challenge.user_id)
        if user is None or not user.totp_secret:
            record_event(
                request,
                action="auth.mfa.verify",
                result="DENIED",
                reason_code="AUTH_MFA_CHALLENGE_INVALID",
            )
            raise AdminApiError(401, "AUTH_MFA_CHALLENGE_INVALID", "The MFA challenge is invalid.")
        counter = matching_totp_counter(user.totp_secret, payload.code, at=checked_at)
        throttle_key = mfa_throttle_key(request, user.user_id)
        if repo.is_login_throttled(throttle_key, checked_at):
            raise AdminApiError(
                429,
                "AUTH_MFA_TEMPORARILY_LOCKED",
                "MFA verification is temporarily unavailable for this account and client.",
            )
        if counter is None:
            failure_result = repo.record_mfa_failure(
                challenge_hash,
                checked_at,
                max_attempts=current_settings.mfa_failure_threshold,
            )
            account_locked = repo.record_login_failure(
                throttle_key,
                checked_at,
                window_seconds=current_settings.mfa_failure_window_seconds,
                threshold=current_settings.mfa_failure_threshold,
                lock_seconds=current_settings.mfa_lock_seconds,
            )
            if failure_result == "LOCKED" or account_locked:
                record_event(
                    request,
                    action="auth.mfa.verify",
                    result="DENIED",
                    reason_code="AUTH_MFA_TEMPORARILY_LOCKED",
                    actor_hint=user.user_id,
                )
                raise AdminApiError(
                    429,
                    "AUTH_MFA_TEMPORARILY_LOCKED",
                    "MFA verification is temporarily unavailable for this account and client.",
                )
            record_event(
                request,
                action="auth.mfa.verify",
                result="DENIED",
                reason_code="AUTH_MFA_CODE_INVALID",
                actor_hint=user.user_id,
            )
            raise AdminApiError(401, "AUTH_MFA_CODE_INVALID", "The MFA code is invalid.")
        result, completed_user = repo.complete_mfa_challenge(challenge_hash, counter, checked_at)
        if result == "REPLAYED":
            record_event(
                request,
                action="auth.mfa.verify",
                result="DENIED",
                reason_code="AUTH_MFA_CODE_REPLAYED",
                actor_hint=user.user_id,
            )
            raise AdminApiError(409, "AUTH_MFA_CODE_REPLAYED", "The MFA code was already used.")
        if result != "ACCEPTED" or completed_user is None:
            record_event(
                request,
                action="auth.mfa.verify",
                result="DENIED",
                reason_code="AUTH_MFA_CHALLENGE_INVALID",
                actor_hint=user.user_id,
            )
            raise AdminApiError(401, "AUTH_MFA_CHALLENGE_INVALID", "The MFA challenge is invalid.")
        repo.clear_login_failures(throttle_key)
        # 验证器步骤已不在任何登录流程里（§6.4，开关关着）；仍走到这里时按密码登录记
        _session, raw_token, csrf_token = issue_session(
            request, completed_user, mfa_assurance=True, method="PASSWORD"
        )
        response = _success(
            request,
            {
                "status": "AUTHENTICATED",
                "csrf_token": csrf_token,
                "user": configured_user_json(completed_user, request),
            },
        )
        response.delete_cookie(
            current_settings.mfa_cookie_name,
            path="/",
            secure=current_settings.cookie_secure,
            httponly=True,
            samesite="strict",
        )
        set_session_cookie(
            response, raw_token, session_seconds(insurer_identity(request, completed_user.user_id))[1]
        )
        set_device_cookie(request, response)
        return response

    @app.post(f"{API_PREFIX}/auth/mfa/enroll/start")
    async def start_mfa_enrollment(
        request: Request,
        payload: MfaEnrollStartRequest,
        principal=write_dependency,
    ):
        if not verify_admin_password(principal.user.password_hash, payload.password):
            record_event(
                request,
                action="auth.mfa.enroll.start",
                result="DENIED",
                reason_code="AUTH_INVALID_CREDENTIALS",
                actor_hint=principal.user.user_id,
            )
            raise AdminApiError(401, "AUTH_INVALID_CREDENTIALS", "The credentials are invalid.")
        secret = base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")
        run_iam(
            lambda: repo.start_mfa_enrollment(
                actor_id=principal.user.user_id,
                secret=secret,
                at=clock(),
                command=iam_command(
                    request,
                    principal,
                    route_key="iam.mfa.enroll.start",
                    safe_body={"password_reauthenticated": True},
                    reason_code="MFA_ENROLLMENT_STARTED",
                    target_hint=principal.user.user_id,
                ),
            )
        )
        issuer = "华海AI农业物联网管理后台"
        encoded_issuer = quote(issuer, safe="")
        encoded_account = quote(principal.user.login_name, safe="")
        otpauth_uri = (
            f"otpauth://totp/{encoded_issuer}:{encoded_account}"
            f"?secret={secret}&issuer={encoded_issuer}&algorithm=SHA1&digits=6&period=30"
        )
        return _success(
            request,
            {
                "status": "PENDING_CONFIRMATION",
                "secret": secret,
                "algorithm": "SHA1",
                "digits": 6,
                "period_seconds": 30,
                "otpauth_uri": otpauth_uri,
            },
        )

    @app.post(f"{API_PREFIX}/auth/mfa/enroll/confirm")
    async def confirm_mfa_enrollment(
        request: Request,
        payload: MfaEnrollConfirmRequest,
        principal=write_dependency,
    ):
        pending_secret = repo.get_pending_mfa_secret(actor_id=principal.user.user_id)
        if not pending_secret:
            raise AdminApiError(409, "MFA_ENROLLMENT_NOT_PENDING", "No enrollment is pending.")
        checked_at = clock()
        counter = matching_totp_counter(pending_secret, payload.code, at=checked_at)
        if counter is None:
            record_event(
                request,
                action="auth.mfa.enroll.confirm",
                result="DENIED",
                reason_code="AUTH_MFA_CODE_INVALID",
                actor_hint=principal.user.user_id,
            )
            raise AdminApiError(401, "AUTH_MFA_CODE_INVALID", "The MFA code is invalid.")
        recovery_codes = tuple(secrets.token_urlsafe(10) for _ in range(8))
        run_iam(
            lambda: repo.confirm_mfa_enrollment(
                actor_id=principal.user.user_id,
                accepted_counter=counter,
                recovery_code_hashes=tuple(token_hash(value) for value in recovery_codes),
                at=checked_at,
                command=iam_command(
                    request,
                    principal,
                    route_key="iam.mfa.enroll.confirm",
                    safe_body={"counter": counter, "recovery_code_count": len(recovery_codes)},
                    reason_code="MFA_ENROLLMENT_CONFIRMED",
                    target_hint=principal.user.user_id,
                ),
            )
        )
        response = _success(
            request,
            {
                "status": "ENROLLED_SIGN_IN_REQUIRED",
                "recovery_codes": list(recovery_codes),
            },
        )
        response.delete_cookie(
            current_settings.session_cookie_name,
            path="/",
            secure=current_settings.cookie_secure,
            httponly=True,
            samesite="strict",
        )
        return response

    @app.post(f"{API_PREFIX}/auth/mfa/recovery/verify")
    async def verify_mfa_recovery(request: Request, payload: MfaRecoveryVerifyRequest):
        challenge_token = request.cookies.get(current_settings.mfa_cookie_name)
        challenge_hash = token_hash(challenge_token) if challenge_token else ""
        challenge = repo.get_mfa_challenge(challenge_hash)
        checked_at = clock()
        if challenge is None or challenge.consumed_at is not None or challenge.expires_at <= checked_at:
            record_event(
                request,
                action="auth.mfa.recovery.verify",
                result="DENIED",
                reason_code="AUTH_MFA_RECOVERY_INVALID",
            )
            raise AdminApiError(401, "AUTH_MFA_RECOVERY_INVALID", "The recovery code is invalid.")
        throttle_key = mfa_throttle_key(request, challenge.user_id)
        if repo.is_login_throttled(throttle_key, checked_at):
            raise AdminApiError(
                429,
                "AUTH_MFA_TEMPORARILY_LOCKED",
                "MFA verification is temporarily unavailable for this account and client.",
            )
        candidate_user = repo.get_user(challenge.user_id)
        if candidate_user is None:
            result, completed_user = "INVALID", None
            raw_token = ""
            csrf_token = ""
        else:
            recovery_session, raw_token, csrf_token = build_session(
                request, candidate_user, mfa_assurance=True
            )
            result, completed_user = repo.consume_recovery_code(
                challenge_hash,
                token_hash(payload.recovery_code),
                recovery_session,
                checked_at,
            )
        if result != "ACCEPTED" or completed_user is None:
            failure_result = repo.record_mfa_failure(
                challenge_hash,
                checked_at,
                max_attempts=current_settings.mfa_failure_threshold,
            )
            account_locked = repo.record_login_failure(
                throttle_key,
                checked_at,
                window_seconds=current_settings.mfa_failure_window_seconds,
                threshold=current_settings.mfa_failure_threshold,
                lock_seconds=current_settings.mfa_lock_seconds,
            )
            reason = (
                "AUTH_MFA_TEMPORARILY_LOCKED"
                if failure_result == "LOCKED" or account_locked
                else "AUTH_MFA_RECOVERY_INVALID"
            )
            record_event(
                request,
                action="auth.mfa.recovery.verify",
                result="DENIED",
                reason_code=reason,
                actor_hint=challenge.user_id,
            )
            if reason == "AUTH_MFA_TEMPORARILY_LOCKED":
                raise AdminApiError(
                    429,
                    reason,
                    "MFA verification is temporarily unavailable for this account and client.",
                )
            raise AdminApiError(401, reason, "The recovery code is invalid.")
        repo.clear_login_failures(throttle_key)
        record_event(
            request,
            action="auth.mfa.recovery.verify",
            result="SUCCESS",
            reason_code="AUTH_MFA_RECOVERY_ACCEPTED",
            actor_hint=completed_user.user_id,
        )
        record_event(
            request,
            action="auth.session.create",
            result="SUCCESS",
            reason_code="AUTH_SESSION_CREATED",
            actor_hint=completed_user.user_id,
        )
        response = _success(
            request,
            {
                "status": "AUTHENTICATED",
                "csrf_token": csrf_token,
                "user": configured_user_json(completed_user, request),
            },
        )
        response.delete_cookie(
            current_settings.mfa_cookie_name,
            path="/",
            secure=current_settings.cookie_secure,
            httponly=True,
            samesite="strict",
        )
        login_recorder.record(request, raw_token, "PASSWORD")
        set_session_cookie(
            response, raw_token, session_seconds(insurer_identity(request, completed_user.user_id))[1]
        )
        set_device_cookie(request, response)
        return response

    @app.post(f"{API_PREFIX}/auth/refresh")
    def refresh(request: Request):
        principal = require_session(request, csrf=True)
        identity = insurer_identity(request, principal.user.user_id)
        idle_seconds, absolute_seconds = session_seconds(identity)
        if is_insurer_display(identity):
            # 保险公司大屏幕账号一直登录：不换令牌，只顺延空闲到期时间
            # （require_session 已按 10 年 touch_session），换一个新的 CSRF、重写 Cookie。
            # 某次续期响应没到浏览器，浏览器手里的令牌仍然有效，不会被判重用而掉线。
            new_csrf = new_opaque_token()
            updated = repo.replace_session_csrf(principal.session.session_id, token_hash(new_csrf), clock())
            if updated is None:
                raise AdminApiError(401, "AUTH_SESSION_REVOKED", "The session was revoked.")
            record_event(
                request,
                action="auth.session.extend",
                result="SUCCESS",
                reason_code="AUTH_SESSION_EXTENDED",
                actor_hint=principal.user.user_id,
            )
            response = _success(request, {"status": "AUTHENTICATED", "csrf_token": new_csrf})
            set_session_cookie(response, principal.raw_token, absolute_seconds)
            return response
        refreshed_at = clock()
        new_raw_token = new_opaque_token()
        new_csrf = new_opaque_token()
        replacement = replace(
            principal.session,
            token_hash=token_hash(new_raw_token),
            csrf_hash=token_hash(new_csrf),
            last_seen_at=refreshed_at,
            idle_expires_at=min(
                refreshed_at + timedelta(seconds=idle_seconds),
                principal.session.absolute_expires_at,
            ),
            rotated_from_hash=token_hash(principal.raw_token),
        )
        rotation = repo.rotate_session(token_hash(principal.raw_token), replacement, refreshed_at)
        if rotation == "REUSED":
            raise AdminApiError(
                401,
                "AUTH_SESSION_TOKEN_REUSED",
                "The session family has been revoked.",
            )
        if rotation != "ROTATED":
            raise AdminApiError(409, "AUTH_SESSION_ROTATION_CONFLICT", "Session rotation failed.")
        record_event(
            request,
            action="auth.session.rotate",
            result="SUCCESS",
            reason_code="AUTH_SESSION_ROTATED",
            actor_hint=principal.user.user_id,
        )
        response = _success(request, {"status": "AUTHENTICATED", "csrf_token": new_csrf})
        set_session_cookie(response, new_raw_token, absolute_seconds)
        return response

    @app.post(f"{API_PREFIX}/auth/session/bootstrap")
    def bootstrap_session(request: Request):
        principal = require_session(request)
        new_csrf = new_opaque_token()
        updated = repo.replace_session_csrf(
            principal.session.session_id,
            token_hash(new_csrf),
            clock(),
        )
        if updated is None:
            raise AdminApiError(401, "AUTH_SESSION_REVOKED", "The session was revoked.")
        record_event(
            request,
            action="auth.session.bootstrap",
            result="SUCCESS",
            reason_code="AUTH_SESSION_BOOTSTRAPPED",
            actor_hint=principal.user.user_id,
        )
        return _success(
            request,
            {
                "status": "AUTHENTICATED",
                "csrf_token": new_csrf,
                "user": configured_user_json(principal.user, request),
            },
        )

    @app.post(f"{API_PREFIX}/auth/logout")
    def logout(request: Request):
        principal = require_session(request, csrf=True)
        repo.revoke_session(token_hash(principal.raw_token), clock())
        record_event(
            request,
            action="auth.logout",
            result="SUCCESS",
            reason_code="AUTH_SESSION_REVOKED",
            actor_hint=principal.user.user_id,
        )
        response = _success(request, {"status": "SIGNED_OUT"})
        response.delete_cookie(
            current_settings.session_cookie_name,
            path="/",
            secure=current_settings.cookie_secure,
            httponly=True,
            samesite="strict",
        )
        return response

    @app.post(f"{API_PREFIX}/auth/password/change")
    async def change_password(request: Request, payload: PasswordChangeRequest):
        principal = require_session(request, csrf=True)
        if not verify_admin_password(principal.user.password_hash, payload.current_password):
            record_event(
                request,
                action="auth.password.change",
                result="DENIED",
                reason_code="AUTH_INVALID_CREDENTIALS",
                actor_hint=principal.user.user_id,
            )
            raise AdminApiError(401, "AUTH_INVALID_CREDENTIALS", "The credentials are invalid.")
        if verify_admin_password(principal.user.password_hash, payload.new_password):
            raise AdminApiError(422, "AUTH_PASSWORD_REUSE", "The new password must be different.")
        try:
            validate_new_admin_password(payload.new_password)
            new_hash = hash_admin_password(payload.new_password)
        except ValueError as exc:
            raise AdminApiError(
                422, "AUTH_PASSWORD_POLICY", "The new password does not meet policy."
            ) from exc
        changed_at = clock()
        event = SecurityAuditEvent(
            event_id=uuid.uuid4().hex,
            trace_id=_trace_id(request),
            actor_hint=principal.user.user_id,
            action="auth.password.change",
            target_hint=principal.user.user_id,
            result="SUCCESS",
            reason_code="AUTH_PASSWORD_CHANGED",
            occurred_at=changed_at,
            remote_address=request.client.host if request.client else None,
            user_agent_hash=user_agent_hash(request.headers.get("user-agent")),
        )
        try:
            _updated, revoked = repo.change_password(
                user_id=principal.user.user_id,
                expected_password_hash=principal.user.password_hash,
                new_password_hash=new_hash,
                at=changed_at,
                audit_event=event,
            )
        except MetadataRepositoryError as exc:
            raise AdminApiError(exc.status_code, exc.reason_code, exc.message) from exc
        response = _success(
            request,
            {"status": "PASSWORD_CHANGED_SIGN_IN_REQUIRED", "revoked_sessions": revoked},
        )
        response.delete_cookie(
            current_settings.session_cookie_name,
            path="/",
            secure=current_settings.cookie_secure,
            httponly=True,
            samesite="strict",
        )
        return response

    @app.post(f"{API_PREFIX}/auth/sessions/revoke-all")
    async def revoke_all_sessions(request: Request):
        principal = require_session(request, csrf=True)
        count = repo.revoke_user_sessions(principal.user.user_id, clock())
        record_event(
            request,
            action="auth.session.revoke_all",
            result="SUCCESS",
            reason_code="AUTH_SESSIONS_REVOKED",
            actor_hint=principal.user.user_id,
        )
        response = _success(request, {"revoked_sessions": count})
        response.delete_cookie(
            current_settings.session_cookie_name,
            path="/",
            secure=current_settings.cookie_secure,
            httponly=True,
            samesite="strict",
        )
        return response

    @app.get(f"{API_PREFIX}/me")
    def me(request: Request, principal=authenticated_dependency):
        return _success(
            request,
            {
                **configured_user_json(principal.user, request),
                "mfa_assurance": principal.session.mfa_assurance,
                # 短信账号可不输旧密码设置登录密码（不暴露登录名本身）。
                "password_settable": is_sms_login_name(principal.user.login_name),
                # 关联了人的账号显示这个人的脱敏手机号（迁移 020）；平台超管等没有关联的人为 null
                "phone_masked": login_recorder.phone_masked(principal.raw_token),
                "session_absolute_expires_at": principal.session.absolute_expires_at.isoformat(),
            },
        )

    @app.get(f"{API_PREFIX}/users")
    def users(
        request: Request,
        principal=authenticated_dependency,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=8192),
        organization_id: str | None = Query(default=None, max_length=128),
        status: Annotated[UserStatus | None, Query()] = None,
        q: str | None = Query(default=None, max_length=200),
        role_code: str | None = None,
        sort: str | None = None,
    ):
        require_iam_admin(request, principal, action="iam.user.read")
        if organization_id and not can_access_organization(principal.user, organization_id):
            deny_scope(request, principal, organization_id=organization_id)
        if any(value is not None for value in (q, role_code, sort)):
            from .directory_queries import query
            return _success(request, run_iam(lambda: query(repo, principal.user, "users", q=q,
                status=status.value if status else None, role_code=role_code, organization_id=organization_id,
                sort=sort or "name", limit=limit, cursor=cursor)))
        after_user_id: str | None = None
        if cursor:
            try:
                padding = "=" * ((4 - len(cursor) % 4) % 4)
                after_user_id = base64.urlsafe_b64decode(cursor + padding).decode("utf-8")
            except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
                raise AdminApiError(422, "CURSOR_INVALID", "The pagination cursor is invalid.") from exc
        page, next_user_id = run_iam(
            lambda: repo.page_managed_users(
                actor_id=principal.user.user_id,
                after_user_id=after_user_id,
                limit=limit,
                organization_id=organization_id,
                status=status,
            )
        )
        next_cursor = (
            base64.urlsafe_b64encode(next_user_id.encode("utf-8")).decode("ascii").rstrip("=")
            if next_user_id
            else None
        )
        return _page_success(request, [_managed_user_json(item) for item in page], next_cursor)

    @app.get(f"{API_PREFIX}/roles")
    def roles(request: Request, principal=authenticated_dependency):
        return _success(request, run_iam(lambda: repo.list_role_catalog(actor_id=principal.user.user_id)))

    @app.get(f"{API_PREFIX}/permissions")
    def permissions(request: Request, principal=authenticated_dependency):
        return _success(
            request, run_iam(lambda: repo.list_permission_catalog(actor_id=principal.user.user_id))
        )

    # 承保基地 AI 分析报告的平台后台接口：含固定路径 GET /organizations/ai-report-access，
    # 必须在 GET /organizations/{organization_id} 之前登记，否则会被当成公司编号吃掉。
    from .ai_report_admin import install_ai_report_routes

    install_ai_report_routes(
        app, repository=repo, clock=clock,
        authenticated_dependency=authenticated_dependency, write_dependency=write_dependency,
        success=_success, api_error=AdminApiError, record_event=record_event,
    )

    @app.get(f"{API_PREFIX}/organizations")
    def organizations(
        request: Request,
        principal=authenticated_dependency,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=8192),
        status: Annotated[OrganizationStatus | None, Query()] = None,
        management_summary: bool = False,
        q: str | None = Query(default=None, max_length=200),
        sort: str | None = None,
    ):
        if management_summary:
            from .directory_queries import query
            return _success(request, run_iam(lambda: query(repo, principal.user, "companies",
                q=q, status=status.value if status else None, sort=sort or "name", limit=limit, cursor=cursor)))
        visible = [
            item
            for item in repo.list_organizations()
            if can_access_organization(principal.user, item.organization_id)
            and (status is None or item.status == status)
        ]
        page, next_cursor = _cursor_page(
            visible,
            key=lambda item: item.organization_id,
            cursor=cursor,
            limit=limit,
        )
        return _page_success(request, [_organization_json(item) for item in page], next_cursor)

    @app.get(f"{API_PREFIX}/organizations/{{organization_id}}")
    def organization_detail(
        organization_id: str,
        request: Request,
        principal=authenticated_dependency,
    ):
        item = repo.get_organization(organization_id)
        if item is None:
            raise AdminApiError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        if not can_access_organization(principal.user, item.organization_id):
            deny_scope(request, principal, organization_id=item.organization_id)
        return _success(request, _organization_json(item))

    @app.get(f"{API_PREFIX}/stations")
    def stations(
        request: Request,
        principal=authenticated_dependency,
        organization_id: str | None = Query(default=None, max_length=128),
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None, max_length=256),
        status: Annotated[StationStatus | None, Query()] = None,
    ):
        if organization_id and not can_access_organization(principal.user, organization_id):
            deny_scope(request, principal, organization_id=organization_id)
        visible = [
            item
            for item in repo.list_stations()
            if (organization_id is None or item.organization_id == organization_id)
            and (status is None or item.status == status)
            and can_access_station(principal.user, item)
        ]
        page, next_cursor = _cursor_page(
            visible,
            key=lambda item: item.station_id,
            cursor=cursor,
            limit=limit,
        )
        return _page_success(request, [_station_json(item) for item in page], next_cursor)

    @app.get(f"{API_PREFIX}/stations/{{station_id}}")
    def station_detail(
        station_id: str,
        request: Request,
        principal=authenticated_dependency,
    ):
        item = repo.get_station(station_id)
        if item is None:
            raise AdminApiError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        if not can_access_station(principal.user, item):
            deny_scope(
                request,
                principal,
                organization_id=item.organization_id,
                station_id=item.station_id,
            )
        return _success(request, _station_json(item))

    @app.get(f"{API_PREFIX}/overview")
    def overview(
        request: Request,
        principal=authenticated_dependency,
        organization_id: str | None = Query(default=None, max_length=128),
    ):
        if organization_id and not can_access_organization(principal.user, organization_id):
            deny_scope(request, principal, organization_id=organization_id)
        organizations_all = [
            item
            for item in repo.list_organizations()
            if can_access_organization(principal.user, item.organization_id)
            and (organization_id is None or item.organization_id == organization_id)
        ]
        visible_org_ids = {item.organization_id for item in organizations_all}
        stations_all = [
            item
            for item in repo.list_stations()
            if item.organization_id in visible_org_ids and can_access_station(principal.user, item)
        ]
        whole_counts_available = not any(item.selection_only for item in stations_all)
        test_station_count = sum(1 for item in stations_all if item.source_type == "TEST_GENERATOR")
        verified_field_count = sum(1 for item in stations_all if item.field_telemetry_verified)
        return _success(
            request,
            {
                "repository_mode": repo.mode,
                "organization_count": len(organizations_all),
                "station_count": len(stations_all),
                "gateway_count": sum(item.gateway_count for item in stations_all) if whole_counts_available else None,
                "sensor_count": sum(item.sensor_count for item in stations_all) if whole_counts_available else None,
                "batch_count": sum(item.batch_count for item in stations_all) if whole_counts_available else None,
                "data_truth": {
                    "test_generator_station_count": test_station_count,
                    "field_telemetry_verified_station_count": verified_field_count,
                    "test_data_label": "测试数据（非现场传感器事实）",
                    "may_claim_live_field_telemetry": bool(stations_all)
                    and verified_field_count == len(stations_all),
                },
                "control_boundary": {
                    "feeding_dispatch_registered": False,
                    "device_receipt_registered": False,
                    "remote_emergency_stop_registered": False,
                },
            },
        )

    @app.get(f"{API_PREFIX}/audit-logs")
    def audit_logs(
        request: Request,
        principal=authenticated_dependency,
        organization_id: str | None = Query(default=None, max_length=128),
        station_id: str | None = Query(default=None, max_length=128),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0, le=10_000_000),
        action: str | None = Query(default=None, max_length=128),
        result: str | None = Query(default=None, max_length=32),
        actor: str | None = Query(default=None, max_length=128),
        q: str | None = Query(default=None, max_length=64),
        date_from: date | None = None,
        date_to: date | None = None,
        oldest_first: bool = False,
    ):
        # 总数放在响应头 X-Total-Count：正文一直是数组，旧页面和小程序照常读
        require_global_auditor(request, principal)

        def named(event):  # 有些写操作存成“动作|接口地址”：只认前面的动作名，中文名和筛选才对得上
            return event.action.partition("|")[0]

        wanted = (q or "").strip().casefold()
        events = [
            event
            for event in repo.list_audit_events()
            if (organization_id is None or event.organization_id == organization_id)
            and (action is None or named(event) == action)
            and (result is None or event.result == result)
            and (actor is None or event.actor_hint == actor)
            and (date_from is None or event.occurred_at.astimezone(CHINA).date() >= date_from)
            and (date_to is None or event.occurred_at.astimezone(CHINA).date() <= date_to)
            and (not wanted or any(wanted in (text or "").casefold() for text in (
                event.actor_hint, event.action, event.target_hint, event.reason_code, event.trace_id)))
            and (station_id is None or event.station_id == station_id)
            and (
                (event.organization_id is None and principal.user.has_global_read_scope)
                or (event.organization_id is not None and can_access_organization(principal.user, event.organization_id)
                    and (not principal.user.has_station_scope_limit or event.station_id in principal.user.station_scopes))
            )
        ]
        if oldest_first:
            events.reverse()
        response = _success(
            request,
            [
                {
                    **asdict(event),
                    "action": named(event),
                    "occurred_at": event.occurred_at.isoformat(),
                }
                for event in events[offset : offset + limit]
            ],
        )
        response.headers["X-Total-Count"] = str(len(events))
        return response

    install_phase2_routes(
        app,
        repo=repo,
        clock=clock,
        authenticated_dependency=authenticated_dependency,
        write_dependency=write_dependency,
        success=_success,
        api_error=AdminApiError,
        record_event=record_event,
        can_access_organization=can_access_organization,
        can_access_station=can_access_station,
        require_pond_context=farm_service is not None,
    )
    from .farm_batch_access import visible_farm_batches

    install_phase3_routes(
        app,
        repo=repo,
        clock=clock,
        authenticated_dependency=authenticated_dependency,
        write_dependency=write_dependency,
        success=_success,
        api_error=AdminApiError,
        record_event=record_event,
        can_access_station=can_access_station,
        farm_batch_visibility=lambda request, batches, stations: visible_farm_batches(farm_service, request, batches, stations),
    )
    install_phase4_routes(
        app,
        repo=repo,
        clock=clock,
        authenticated_dependency=authenticated_dependency,
        write_dependency=write_dependency,
        success=_success,
        api_error=AdminApiError,
        record_event=record_event,
        can_access_station=can_access_station,
    )
    install_phase5_routes(
        app,
        repo=repo,
        clock=clock,
        authenticated_dependency=authenticated_dependency,
        write_dependency=write_dependency,
        success=_success,
        api_error=AdminApiError,
        record_event=record_event,
        can_access_organization=can_access_organization,
        can_access_station=can_access_station,
        farm_service=farm_service,
    )
    install_aquaculture_routes(
        app,
        repo=repo,
        clock=clock,
        authenticated_dependency=authenticated_dependency,
        write_dependency=write_dependency,
        success=_success,
        api_error=AdminApiError,
        record_event=record_event,
        can_access_station=can_access_station,
    )
    install_aquaculture_real_routes(
        app,
        repo=repo,
        clock=clock,
        authenticated_dependency=authenticated_dependency,
        write_dependency=write_dependency,
        success=_success,
        api_error=AdminApiError,
        record_event=record_event,
        can_access_station=can_access_station,
    )
    if current_settings.disease_demo_enabled:
        install_disease_demo_routes(
            app,
            repo=repo,
            clock=clock,
            authenticated_dependency=authenticated_dependency,
            write_dependency=write_dependency,
            success=_success,
            api_error=AdminApiError,
            can_access_station=can_access_station,
        )
    install_operations_routes(
        app,
        repo=repo,
        clock=clock,
        authenticated_dependency=authenticated_dependency,
        success=_success,
        api_error=AdminApiError,
        record_event=record_event,
        can_access_organization=can_access_organization,
        can_access_station=can_access_station,
        disk_root=getattr(farm_service, "private_storage_root", None),
    )

    if callable(getattr(repo, "_protected_rpc", None)):
        from .channel_calibrations import install_channel_calibration_routes
        install_channel_calibration_routes(
            app, repo=repo, authenticated_dependency=authenticated_dependency,
            write_dependency=write_dependency, success=_success, api_error=AdminApiError,
        )

    if callable(getattr(repo, "_protected_rpc", None)):
        from .device_platform_api import install_device_platform_routes
        install_device_platform_routes(
            app, repository=repo, clock=clock, authenticated_dependency=authenticated_dependency,
            write_dependency=write_dependency, success=_success, api_error=AdminApiError,
            record_event=record_event,
        )

    install_mqtt_admin_routes(
        app,
        repository=MqttAdminRepository(repo),
        authenticated_dependency=authenticated_dependency,
        write_dependency=write_dependency,
        api_error=AdminApiError,
        success=_success,
    )
    if current_settings.gateway_onboarding_enabled:
        from .gateway_onboarding import OnboardingRepository, install_onboarding_routes
        if not callable(getattr(repo, "_protected_rpc", None)):
            raise RuntimeError("gateway onboarding requires protected PostgreSQL repository")
        install_onboarding_routes(app, repository=OnboardingRepository(repo),
                                  delivery_client=gateway_delivery_client,
                                  authenticated_dependency=authenticated_dependency,
                                  write_dependency=write_dependency, api_error=AdminApiError, success=_success,
                                  require_pond_context=farm_service is not None)
    if farm_service is not None and callable(getattr(repo, "_protected_rpc", None)):
        from .pond_context import PondContextRepository, install_pond_context_routes
        install_pond_context_routes(app, repository=PondContextRepository(repo),
                                   authenticated_dependency=authenticated_dependency,
                                   api_error=AdminApiError, success=_success)
    if current_settings.sensor_config_enabled:
        from huahai_iot.sensor_configuration import CapabilityProfile

        from .app_release_api import install_app_release_routes
        from .app_release_repository import AppReleaseRepository
        from .sensor_address_api import install_sensor_address_routes
        from .sensor_address_repository import AdminAddressRepository
        from .sensor_catalog_api import install_sensor_catalog_routes
        from .sensor_catalog_repository import SensorTemplateCatalogRepository
        from .sensor_config_api import install_sensor_config_routes
        from .sensor_config_repository import SensorConfigurationRepository
        from .sensor_diagnostic_api import install_sensor_diagnostic_routes
        from .sensor_diagnostic_repository import AdminDiagnosticRepository
        from .sensor_document_api import install_sensor_document_routes
        from .sensor_document_repository import SensorDocumentRepository
        from .sensor_platform_api import install_sensor_platform_routes
        from .sensor_workspace_api import SensorWorkspaceRepository, install_sensor_workspace_routes

        if not callable(getattr(repo, "_protected_rpc", None)):
            raise RuntimeError("sensor configuration requires the protected PostgreSQL repository")
        catalog = SensorTemplateCatalogRepository(repo)
        workspace = SensorWorkspaceRepository(repo)

        def validate_templates(configuration, gateway_id, unit_id=None):
            if unit_id:
                context = configurations.validation_context(gateway_id, unit_id)
                if context['node_id'] != configuration.node_id or any(
                    device.point_id not in context['point_ids'] for device in configuration.devices
                ):
                    return False
                return catalog.validate_published_templates(configuration, organization_id=context['organization_id'])
            gateway = repo.get_gateway(gateway_id)
            if gateway is None or gateway.node_id != configuration.node_id:
                return False
            station = repo.get_station(gateway.station_id)
            if station is None:
                return False
            points = {point["point_id"] for point in workspace.points(str(station.station_id))}
            if any(device.point_id not in points for device in configuration.devices):
                return False
            return catalog.validate_published_templates(
                configuration, organization_id=station.organization_id
            )

        common = dict(
            authenticated_dependency=authenticated_dependency,
            write_dependency=write_dependency,
            api_error=AdminApiError,
            success=_success,
        )
        # 发布型号、上传和识别说明书只平台超管能做（数据库函数再判一次）
        platform_common = {**common, "write_dependency": platform_write_dependency}
        install_sensor_catalog_routes(app, repository=catalog, **platform_common)
        install_sensor_platform_routes(
            app, repository=repo, clock=clock, record_event=record_event,
            platform_write_dependency=platform_write_dependency, **common,
        )
        install_app_release_routes(app, repository=AppReleaseRepository(repo), **common)
        configurations = SensorConfigurationRepository(
            repo, CapabilityProfile(max_buses=1), require_device_profile=True,
            require_metric_admission=True,
        )
        install_sensor_config_routes(
            app,
            repository=configurations,
            published_template_validator=validate_templates,
            require_pond_context=farm_service is not None,
            **common,
        )
        if farm_service is not None and function_permission_service is not None:
            from .collection_config_adapter import CollectionConfigurationAdapter
            from huahai_iot_farm.repository import fail as farm_fail

            def collection_configuration_factory(request):
                def current_principal():
                    return getattr(request.state, "farm_current_admin_user", None)

                if current_principal() is None:
                    farm_fail("SCOPE_FORBIDDEN", "配置导入须使用当前后台设备配置身份", 403)
                return CollectionConfigurationAdapter(
                    repo, configurations, validate_templates,
                    function_permission_service=function_permission_service,
                    current_principal=current_principal,
                )

            farm_service.collection_configuration_factory = collection_configuration_factory
            from huahai_iot_farm.box_changes import BoxChanges

            from .box_change_repository import BoxChangeRepository

            farm_service.box_changes = BoxChanges(farm_service, BoxChangeRepository(repo))
        install_sensor_workspace_routes(app, repository=workspace,
                                        require_pond_context=farm_service is not None, **common)
        if farm_service is not None:
            from .sensor_initial_api import install_sensor_initial_routes
            from .sensor_initial_repository import SensorInitializationRepository
            install_sensor_initial_routes(app, repository=SensorInitializationRepository(
                repo, profile=CapabilityProfile(max_buses=1)), **common)
        if current_settings.sensor_diagnostic_enabled:
            install_sensor_diagnostic_routes(app, repository=AdminDiagnosticRepository(repo), **common)
        if current_settings.sensor_address_enabled:
            install_sensor_address_routes(app, repository=AdminAddressRepository(repo), **common)
        install_sensor_document_routes(
            app,
            repository=SensorDocumentRepository(repo),
            extraction_provider=sensor_extraction_provider,
            **platform_common,
        )
    from .phone_api import install_phone_routes

    finish_login = install_phone_routes(
        app, service=phone_service, repo=repo, settings=current_settings, clock=clock,
        require_session=require_session, success=_success, api_error=AdminApiError,
        issue_session=issue_session, set_session_cookie=set_session_cookie,
        set_device_cookie=set_device_cookie, set_mfa_cookie=set_mfa_cookie,
        configured_user_json=configured_user_json,
        record_event=record_event, iam_command=iam_command,
    )
    from .qr_login import install_qr_login_routes

    # 电脑后台微信扫码登录（迁移 017）：会话与短信登录同一签发规则（finish_login）
    install_qr_login_routes(
        app, repo=repo, phone_service=phone_service, settings=current_settings, clock=clock,
        success=_success, api_error=AdminApiError, record_event=record_event,
        finish_login=finish_login, code_generator=qr_code_generator,
    )
    from .login_records import install_login_record_routes

    install_login_record_routes(
        app, repo=repo, clock=clock, authenticated_dependency=authenticated_dependency,
        write_dependency=write_dependency, success=_success, api_error=AdminApiError,
        record_event=record_event,
    )
    install_company_opening_routes(
        app, repository=repo, settings=current_settings, phone_secret=phone_secret, clock=clock,
        authenticated_dependency=authenticated_dependency, write_dependency=write_dependency,
        success=_success, api_error=AdminApiError, record_event=record_event,
    )
    from .role_settings import install_role_settings_routes

    install_role_settings_routes(
        app, repository=repo, clock=clock,
        authenticated_dependency=authenticated_dependency, write_dependency=write_dependency,
        success=_success, api_error=AdminApiError, record_event=record_event,
    )
    from .platform_settings import install_platform_settings_routes

    install_platform_settings_routes(
        app, repository=repo, clock=clock,
        authenticated_dependency=authenticated_dependency, write_dependency=write_dependency,
        success=_success, api_error=AdminApiError, record_event=record_event,
    )
    from .insurer_admin import install_insurer_routes

    install_insurer_routes(
        app, repository=repo, clock=clock,
        authenticated_dependency=authenticated_dependency, write_dependency=write_dependency,
        success=_success, api_error=AdminApiError, record_event=record_event,
    )
    from .crop_admin import install_crop_routes

    install_crop_routes(
        app, repository=repo, clock=clock,
        authenticated_dependency=authenticated_dependency, write_dependency=write_dependency,
        success=_success, api_error=AdminApiError, record_event=record_event,
    )
    from .stock_admin import install_stock_routes

    install_stock_routes(
        app, repository=repo, clock=clock,
        authenticated_dependency=authenticated_dependency, write_dependency=write_dependency,
        success=_success, api_error=AdminApiError, record_event=record_event,
    )
    from .billing_admin import install_billing_routes

    # 平台核定 AI 会员面积时读这家公司的生产单元：默认用农事库连接（行级安全按公司）；测试可直接注入
    farm_connect = getattr(getattr(farm_service, "repository", None), "connect_factory", None)
    if billing_company_units is None and farm_connect is not None:
        from functools import partial

        from .billing_units import list_company_units

        billing_company_units = partial(list_company_units, farm_connect)
    # 无条件注册（nginx 路由表逐行对照）；没配置收费服务时接口返回 503。
    install_billing_routes(
        app, billing_client=billing_client, clock=clock,
        authenticated_dependency=authenticated_dependency, write_dependency=write_dependency,
        success=_success, api_error=AdminApiError, record_event=record_event,
        repository=repo, list_company_units=billing_company_units,
    )
    if current_settings.screens_enabled:
        from .screens import install_screen_routes

        install_screen_routes(app, repository=repo, require_session=require_session,
                              success=_success, api_error=AdminApiError, clock=clock, farm_service=farm_service)
    if farm_service is not None:
        from .iam_management import effective_user
        from huahai_iot_farm.api import install_farm_routes

        def farm_iam_authenticator(request: Request, write: bool) -> dict[str, Any]:
            if write and _request_origin(request) not in current_settings.allowed_origins:
                raise AdminApiError(403, "ORIGIN_DENIED", "A trusted admin origin is required.")
            try:
                principal = require_session(request, csrf=write)
            except MetadataRepositoryError as exc:
                raise AdminApiError(exc.status_code, exc.reason_code, exc.message) from exc
            user = effective_user(principal.user, clock())
            request.state.farm_current_admin_user = user
            organization_id = getattr(request.state, "farm_organization_id", None) or request.path_params.get("organization_id")
            if organization_id is None and isinstance(getattr(request, "_json", None), dict):
                organization_id = request._json.get("organization_id")
            company_owner = False
            pond_stations = None
            # 入口已查过的保险身份（不再查库）；大屏幕账号给农事侧一个 insurer_display 标记
            identity = insurer_identity(request, user.user_id)
            if function_permission_service is not None and organization_id is not None:
                try:
                    reuse = ({"insurer_identity": identity}
                             if getattr(repo, "insurer_screen_identity", None) is not None else {})
                    effective = function_permission_service.effective(user, str(organization_id), **reuse)
                    company_owner = effective.get("is_company_permission_owner", False)
                    pond_stations = effective.get("pond_station_ids")
                except MetadataRepositoryError as exc:
                    raise AdminApiError(exc.status_code, exc.reason_code, exc.message) from exc
            return {
                "admin_user_id": user.user_id,
                "admin_session_id": principal.session.session_id,
                "platform_super_admin": SystemRole.PLATFORM_SUPER_ADMIN in user.roles,
                "insurer_display": is_insurer_display(identity),
                # 农事运行账号读不到 iam.insurer_display_accounts：大屏幕账号的名称由这里带过去
                "insurer_display_name": (
                    identity.get("display_name") if is_insurer_display(identity) else None
                ),
                "company_permission_owner": company_owner,
                "organization_ids": None if user.has_global_read_scope else sorted(user.organization_scopes),
                "station_ids": pond_stations if pond_stations is not None else (
                    sorted(user.station_scopes) if user.has_station_scope_limit else None
                ),
            }

        farm_service.iam_authenticator = farm_iam_authenticator
        farm_service.admin_session_cookie_names = frozenset({current_settings.session_cookie_name})
        from huahai_iot_farm.ai_gate import AiGate

        # 拍照识别 / 品相评分提交前的 AI 会员预查；没配置收费服务时放行
        farm_service.ai_gate = AiGate(billing_client)
        install_farm_routes(app, service=farm_service)
    if function_permission_service is not None:
        from .function_permissions_api import install_function_permission_routes

        install_function_permission_routes(app, service=function_permission_service,
            authenticated_dependency=authenticated_dependency, success=_success, api_error=AdminApiError)
    app.middleware("http")(pond_request_boundary)
    return app


__all__ = [
    "API_PREFIX",
    "AdminSettings",
    "MFA_COOKIE",
    "SESSION_COOKIE",
    "create_admin_app",
]
