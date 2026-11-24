"""手机号证明、受限开通凭据与业务会话之间的 HTTP 边界。"""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta
from typing import Literal
from urllib.parse import quote

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from .metadata_repository import MetadataRepositoryError
from .models import MfaChallenge
from .phone_auth import PhoneAuthError, normalize_phone
from .security import matching_totp_counter, new_opaque_token, token_hash

PREFIX = "/api/iot/admin/v1"


class PhoneChallengeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phone: str = Field(min_length=7, max_length=32)
    purpose: Literal["LOGIN", "CHANGE_PHONE"] = "LOGIN"


class PhoneVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    challenge_id: str = Field(min_length=20, max_length=128)
    code: str = Field(pattern=r"^[0-9]{6}$")
    # 登录时页面带上同一个手机号（与验证码摘要核对一致才用）：还没有短信账号的在用成员据此按需建账号。
    phone: str | None = Field(default=None, min_length=7, max_length=32)


class PhoneMfaRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(pattern=r"^[0-9]{6}$")


class PhoneChangeRequest(PhoneVerifyRequest):
    mfa_code: str | None = Field(default=None, pattern=r"^[0-9]{6}$")


class PhoneInvitationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phone: str = Field(min_length=7, max_length=32)
    display_name: str = Field(min_length=1, max_length=128)
    organization_id: str = Field(min_length=1, max_length=128)
    station_ids: list[str] = Field(default_factory=list, max_length=200)
    role_code: Literal["VIEWER", "STATION_OPERATOR", "ORG_ADMIN"] = "VIEWER"
    reason: str = Field(min_length=1, max_length=500)
    valid_until: datetime | None = None


def install_phone_routes(
    app,
    *,
    service,
    repo,
    settings,
    clock,
    require_session,
    success,
    api_error,
    issue_session,
    set_session_cookie,
    set_device_cookie,
    set_mfa_cookie,
    configured_user_json,
    record_event,
    iam_command,
):
    if service is not None:
        # 短信登录与密码登录共用同一个“是否要求验证器”开关。
        service.require_mfa = settings.require_login_mfa
    browser_cookie = "__Host-huai_phone_browser" if settings.cookie_secure else "huai_phone_browser"
    onboarding_cookie = "__Host-huai_phone_onboarding" if settings.cookie_secure else "huai_phone_onboarding"

    def available():
        if service is None:
            raise api_error(503, "SMS_UNAVAILABLE", "短信登录尚未配置，请使用已有登录方式或联系平台。")
        return service

    def call(operation, *args, **kwargs):
        try:
            return operation(*args, **kwargs)
        except MetadataRepositoryError as exc:
            raise api_error(exc.status_code, exc.reason_code, "请求未完成，请刷新授权状态后重试。") from exc
        except PhoneAuthError as exc:
            reason = str(exc)
            if reason in {"PHONE_BELONGS_TO_OTHER", "PHONE_IDENTITY_CONFLICT"}:
                raise api_error(
                    409, "PHONE_BELONGS_TO_OTHER", "这个手机号已属于另一位用户，请换一个手机号。"
                ) from exc
            if reason == "PHONE_REQUIRED":
                raise api_error(400, reason, "请填写要换成的新手机号。") from exc
            status = 429 if reason == "RATE_LIMITED" else 400
            if reason in {"SMS_UNAVAILABLE", "MFA_ENVELOPE_UNAVAILABLE"}:
                status = 503
            elif reason in {
                "ROLE_FORBIDDEN",
                "SCOPE_FORBIDDEN",
                "PHONE_NOT_AUTHORIZED",
                "PHONE_ACCOUNT_UNAVAILABLE",
                "PHONE_PLATFORM_REVIEW_REQUIRED",
            }:
                status = 403
            elif reason in {"ONBOARDING_EXPIRED", "INVALID_CODE"}:
                status = 401
            raise api_error(status, reason, "验证码或开通状态无效，请重新登录或联系管理员。") from exc

    def set_cookie(response, name, value, seconds=600):
        response.set_cookie(
            name,
            value,
            max_age=seconds,
            secure=settings.cookie_secure,
            httponly=True,
            samesite="strict",
            path="/",
        )

    def clear_cookie(response, name):
        response.delete_cookie(
            name, path="/", secure=settings.cookie_secure, httponly=True, samesite="strict"
        )

    def credential(request):
        token = request.cookies.get(onboarding_cookie, "")
        binding = request.cookies.get(browser_cookie, "")
        if not token or len(binding) < 32:
            raise api_error(401, "ONBOARDING_EXPIRED", "请重新获取验证码登录。")
        return token, binding

    def client_key(request):
        # 仅使用服务器识别的客户端地址，不信任请求自报的转发头。
        return request.client.host if request.client else "unknown"

    def login_result(request, token, binding):
        user = call(available().complete, token, binding)
        response = finish_login(request, user, method="SMS")
        clear_cookie(response, onboarding_cookie)
        record_event(
            request,
            action="auth.phone.login",
            result="SUCCESS",
            reason_code="PHONE_VERIFIED",
            actor_hint=user.user_id,
        )
        return response

    def finish_login(request, user, *, method):
        """已证明身份的人：按与短信登录相同的规则签发电脑会话（或进入验证器步骤）。扫码登录共用。
        method 写进电脑登录记录（SMS / QR）。"""
        if settings.require_login_mfa and user.requires_mfa:
            if not user.mfa_enabled or not user.totp_secret:
                raise api_error(403, "AUTH_MFA_NOT_ENROLLED", "请先完成二次验证绑定。")
            challenge = new_opaque_token()
            now = clock()
            repo.save_mfa_challenge(
                MfaChallenge(
                    token_hash(challenge),
                    user.user_id,
                    now,
                    now + timedelta(seconds=settings.mfa_challenge_seconds),
                )
            )
            response = success(
                request, {"status": "MFA_REQUIRED", "expires_in_seconds": settings.mfa_challenge_seconds}
            )
            set_mfa_cookie(response, challenge)
            clear_cookie(response, settings.session_cookie_name)
        else:
            _, raw_token, csrf = issue_session(
                request, user, mfa_assurance=not settings.require_login_mfa, method=method
            )
            response = success(
                request, {"status": "AUTHENTICATED", "csrf_token": csrf, "user": configured_user_json(user)}
            )
            set_session_cookie(response, raw_token)
            set_device_cookie(request, response)
        return response

    @app.post(f"{PREFIX}/auth/sms/challenges")
    def sms_challenge(request: Request, payload: PhoneChallengeRequest):
        active = available()
        if payload.purpose == "CHANGE_PHONE":
            principal = require_session(request, csrf=True)
            if clock() - principal.session.auth_time > timedelta(minutes=5):
                raise api_error(403, "REAUTHENTICATION_REQUIRED", "换绑前请重新登录。")
        binding = request.cookies.get(browser_cookie) or secrets.token_urlsafe(32)
        result = call(
            active.otp.request,
            phone=payload.phone,
            purpose=payload.purpose,
            browser_binding=binding,
            client_key=client_key(request),
            now=clock(),
        )
        response = success(request, result)
        set_cookie(response, browser_cookie, binding)
        return response

    @app.post(f"{PREFIX}/auth/sms/verify")
    def sms_verify(request: Request, payload: PhoneVerifyRequest):
        active = available()
        binding = request.cookies.get(browser_cookie, "")
        proof = call(
            active.otp.verify,
            challenge_id=payload.challenge_id,
            code=payload.code,
            browser_binding=binding,
            client_key=client_key(request),
            now=clock(),
            purpose="LOGIN",
        )
        if payload.phone and active.user_for_phone_hash(proof["phone_hash"]) is None:
            # 在用成员第一次用手机号登录电脑：不需要管理员操作，按需建成员影子账号（只认验证码证明过的手机号）
            try:
                proven = active.otp.phone_hash(payload.phone) == proof["phone_hash"]
            except PhoneAuthError:
                proven = False
            if proven:
                call(active.ensure_member_account, payload.phone)
        result = call(active.begin, proof["phone_hash"], binding, proof_id=proof["proof_id"])
        token = result["token"]
        state = call(active.status, token, binding)
        old = request.cookies.get(settings.session_cookie_name)
        if old:
            repo.revoke_session(token_hash(old), clock())
        if state["status"] == "READY" and not state.get("mfa_enrollment_required"):
            response = login_result(request, token, binding)
            return response
        response = success(request, {**state, "status": "ONBOARDING_REQUIRED"})
        clear_cookie(response, settings.session_cookie_name)
        clear_cookie(response, settings.mfa_cookie_name)
        set_cookie(response, onboarding_cookie, token)
        return response

    @app.get(f"{PREFIX}/auth/phone-onboarding/status")
    def onboarding_status(request: Request):
        return success(request, call(available().status, *credential(request)))

    @app.post(f"{PREFIX}/auth/phone-invitations/{{invitation_id}}/accept")
    def accept(request: Request, invitation_id: str):
        if len(invitation_id) > 128:
            raise api_error(404, "INVITATION_UNAVAILABLE", "邀请不可用。")
        return success(request, call(available().accept, *credential(request), invitation_id))

    @app.post(f"{PREFIX}/auth/phone-onboarding/complete")
    def complete(request: Request):
        return login_result(request, *credential(request))

    @app.post(f"{PREFIX}/auth/phone-onboarding/mfa/enroll/start")
    def mfa_start(request: Request):
        result = call(available().mfa_start, *credential(request))
        issuer = quote("华海物联网", safe="")
        # 标签不暴露手机号；具体身份只能从受限凭据解析。
        result["otpauth_uri"] = (
            f"otpauth://totp/{issuer}:phone?secret={result['secret']}"
            f"&issuer={issuer}&algorithm=SHA1&digits=6&period=30"
        )
        return success(request, result)

    @app.post(f"{PREFIX}/auth/phone-onboarding/mfa/enroll/confirm")
    def mfa_confirm(request: Request, payload: PhoneMfaRequest):
        return success(request, call(available().mfa_confirm, *credential(request), payload.code))

    @app.post(f"{PREFIX}/users/phone-invitations")
    def invite(request: Request, payload: PhoneInvitationRequest):
        active = available()
        principal = require_session(request, csrf=True)
        if not request.headers.get("Idempotency-Key"):
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", "请提供幂等请求编号。")

        def command(route_key, safe_body, target_hint):
            return iam_command(
                request,
                principal,
                route_key=route_key,
                safe_body={**payload.model_dump(mode="json", exclude={"phone"}), **safe_body},
                target_hint=target_hint,
                reason_code="PHONE_INVITATION",
                organization_id=payload.organization_id,
                idempotent=True,
            )

        result = call(
            active.invite,
            actor_id=principal.user.user_id,
            phone=payload.phone,
            display_name=payload.display_name,
            organization_id=payload.organization_id,
            station_ids=payload.station_ids,
            role=payload.role_code,
            reason=payload.reason,
            valid_until=payload.valid_until,
            command_factory=command,
        )
        return success(request, result, status_code=201)

    @app.post(f"{PREFIX}/auth/phone/change")
    def change_phone(request: Request, payload: PhoneChangeRequest):
        active = available()
        principal = require_session(request, csrf=True)
        if clock() - principal.session.auth_time > timedelta(minutes=5):
            raise api_error(403, "REAUTHENTICATION_REQUIRED", "换绑前请重新登录。")
        stepup_hash = None
        # 验证器只在全局开关要求时才要（第四期 A2；SQL 侧同样按 iam.mfa_required() 判断）
        if settings.require_login_mfa and principal.user.requires_mfa:
            # 旧密码策略可赋予兼容 assurance，换绑必须单独证明持有身份验证器。
            if not payload.mfa_code or not principal.user.mfa_enabled or not principal.user.totp_secret:
                raise api_error(403, "MFA_CODE_REQUIRED", "换绑前请填写身份验证器的六位验证码。")
            throttle = f"phone-change-mfa:{principal.user.user_id}:{client_key(request)}"
            checked_at = clock()
            if repo.is_login_throttled(throttle, checked_at):
                raise api_error(429, "RATE_LIMITED", "尝试次数过多，请稍后重试。")
            counter = matching_totp_counter(principal.user.totp_secret, payload.mfa_code, at=checked_at)
            accepted = False
            if counter is not None:
                stepup_hash = token_hash(new_opaque_token())
                repo.save_mfa_challenge(
                    MfaChallenge(
                        stepup_hash, principal.user.user_id, checked_at, checked_at + timedelta(seconds=60)
                    )
                )
                outcome, _ = repo.complete_mfa_challenge(stepup_hash, counter, checked_at)
                accepted = outcome == "ACCEPTED"
            if not accepted:
                repo.record_login_failure(
                    throttle,
                    checked_at,
                    window_seconds=settings.mfa_failure_window_seconds,
                    threshold=settings.mfa_failure_threshold,
                    lock_seconds=settings.mfa_lock_seconds,
                )
                raise api_error(400, "AUTH_MFA_CODE_INVALID", "身份验证器代码无效或已使用，请填写新的代码。")
            repo.clear_login_failures(throttle)
        proof = call(
            active.otp.verify,
            challenge_id=payload.challenge_id,
            code=payload.code,
            browser_binding=request.cookies.get(browser_cookie, ""),
            client_key=client_key(request),
            now=clock(),
            purpose="CHANGE_PHONE",
        )
        phone = None
        if payload.phone is not None:
            # 明文手机号只在其摘要与验证码记录一致时才用（同短信登录做法）；用来同步关联人员的农事手机号
            try:
                phone = normalize_phone(payload.phone)
                proven = active.otp.phone_hash(phone) == proof["phone_hash"]
            except PhoneAuthError:
                proven = False
            if not proven:
                raise api_error(400, "PHONE_MISMATCH", "手机号与验证码不一致，请重新获取验证码。")
        result = call(
            active.change_phone,
            user=principal.user,
            session_hash=token_hash(principal.raw_token),
            proof=proof,
            mfa_challenge_hash=stepup_hash,
            phone=phone,
        )
        response = success(request, result)
        for name in (settings.session_cookie_name, settings.mfa_cookie_name, onboarding_cookie):
            clear_cookie(response, name)
        return response

    return finish_login
