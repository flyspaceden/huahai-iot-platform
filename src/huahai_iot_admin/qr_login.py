"""电脑后台微信扫码登录：挑战创建 / 轮询（匿名）与小程序码生成器（迁移 017）。

浏览器发起挑战时拿到一次性 Cookie（库里只存摘要），二维码只对这个浏览器有效；小程序扫码确认后，
浏览器下一次轮询时，服务端按确认人的手机号确保电脑账号（与短信登录同一个 ensure_member_shadow_account），
再按与短信登录相同的规则签发电脑会话。挑战 2 分钟过期、只能用一次。
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import secrets
import threading
import time
from uuid import UUID

from fastapi import Request

from .iam_management import effective_user
from .metadata_repository import MetadataRepositoryError
from .models import SystemRole, UserStatus
from .phone_auth import PhoneAuthError, is_sms_login_name
from .security import token_hash

log = logging.getLogger(__name__)

PREFIX = "/api/iot/admin/v1"
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # 去掉易混的 I / L / O / 0 / 1
CODE_LENGTH = 8
TEXT_PREFIX = "HUAHAI-LOGIN:"
MINIPROGRAM_PAGE = "pages/qrLogin/index"
POLL_AFTER_MS = 1500
CREATE_LIMIT_PER_MINUTE = 20


def new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


class PostgresQrLoginStore:
    """只经 admin_rpc.qr_login_*（huahai_admin_login）读写挑战表。"""

    def __init__(self, repo):
        self.repo = repo

    def create(self, code, browser_hash):
        return self.repo._rpc("SELECT admin_rpc.qr_login_create(%s,%s)", (code, browser_hash))

    def poll(self, challenge_id, browser_hash):
        return self.repo._rpc("SELECT admin_rpc.qr_login_poll(%s,%s)", (challenge_id, browser_hash))

    def refuse(self, challenge_id, browser_hash):
        return bool(self.repo._rpc("SELECT admin_rpc.qr_login_refuse(%s,%s)", (challenge_id, browser_hash)))

    def consume(self, challenge_id, browser_hash, admin_user_id):
        return bool(
            self.repo._rpc(
                "SELECT admin_rpc.qr_login_consume(%s,%s,%s)", (challenge_id, browser_hash, admin_user_id)
            )
        )


# ── 小程序码 ─────────────────────────────────────────────────────────────────


def _default_transport(url, *, body=None, timeout=5):
    """返回 (content_type, bytes)；只走受控出口、不跟随跳转、限长 1MB。"""
    from urllib.request import HTTPRedirectHandler, build_opener
    from urllib.request import Request as UrlRequest

    from huahai_iot.controlled_https_proxy import controlled_https_proxy_handler

    class _NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    data = None if body is None else json.dumps(body).encode()
    request = UrlRequest(
        url,
        data=data,
        headers={"Content-Type": "application/json"} if data else {},
        method="POST" if data else "GET",
    )
    with build_opener(controlled_https_proxy_handler(), _NoRedirect()).open(
        request, timeout=timeout
    ) as response:
        raw = response.read(1_048_577)
        kind = response.headers.get("Content-Type", "")
    if len(raw) > 1_048_576:
        raise ValueError("微信响应过大")
    return kind, raw


class WxaCodeGenerator:
    """微信 getwxacodeunlimit 生成小程序码（page=pages/qrLogin/index，scene=短码）。
    任何失败都返回 None（调用方改用文本二维码），不把异常 / 凭据带进响应或日志。"""

    TOKEN_URL = "https://api.weixin.qq.com/cgi-bin/token"
    CODE_URL = "https://api.weixin.qq.com/wxa/getwxacodeunlimit"

    def __init__(self, *, appid, app_secret, transport=None, clock=time.monotonic, env_version="release"):
        if not isinstance(appid, str) or not re.fullmatch(r"wx[0-9a-f]{16}", appid):
            raise ValueError("微信 AppID 配置无效")
        if not isinstance(app_secret, str) or not app_secret or len(app_secret) > 256:
            raise ValueError("微信服务端凭据配置无效")
        self._appid, self._secret = appid, app_secret
        self._transport = transport or _default_transport
        self._clock = clock
        self._env_version = env_version
        self._lock = threading.Lock()
        self._token, self._token_until = None, 0.0

    def _access_token(self):
        with self._lock:
            if self._token and self._clock() < self._token_until:
                return self._token
            from urllib.parse import urlencode

            query = urlencode(
                {"grant_type": "client_credential", "appid": self._appid, "secret": self._secret}
            )
            _, raw = self._transport(self.TOKEN_URL + "?" + query, timeout=5)
            payload = json.loads(raw)
            token, expires = payload.get("access_token"), payload.get("expires_in")
            if (
                not isinstance(token, str)
                or not token
                or not isinstance(expires, int)
                or isinstance(expires, bool)
            ):
                raise ValueError("微信 access_token 响应无效")
            self._token, self._token_until = token, self._clock() + max(60, expires - 300)
            return token

    def __call__(self, scene):
        try:
            token = self._access_token()
            kind, raw = self._transport(
                self.CODE_URL + "?access_token=" + token,
                body={
                    "scene": scene,
                    "page": MINIPROGRAM_PAGE,
                    "check_path": False,
                    "env_version": self._env_version,
                    "width": 280,
                },
                timeout=5,
            )
            if raw[:8] == b"\x89PNG\r\n\x1a\n" or kind.startswith("image/"):
                return raw
            payload = json.loads(raw)
            if isinstance(payload, dict) and payload.get("errcode") in {40001, 40014, 42001}:
                with self._lock:
                    self._token, self._token_until = None, 0.0
            log.warning(
                "小程序码生成失败，改用普通二维码（errcode=%s）",
                payload.get("errcode") if isinstance(payload, dict) else "?",
            )
        except Exception:
            # 外部异常可能含请求地址及凭据，不进入日志或异常链
            log.warning("小程序码生成失败，改用普通二维码")
        return None


def wxacode_from_environment():
    """读 HUAI_FARM_WECHAT_LOGIN_FILE（小程序 appid / app_secret）；未配置或无效 → None（文本二维码）。"""
    if not os.getenv("HUAI_FARM_WECHAT_LOGIN_FILE"):
        return None
    try:
        from huahai_iot_farm.runtime import protected_file

        login = json.loads(protected_file("HUAI_FARM_WECHAT_LOGIN_FILE", maximum_bytes=4096))
        if not isinstance(login, dict) or set(login) != {"appid", "app_secret"}:
            raise ValueError
        return WxaCodeGenerator(**login)
    except (ValueError, TypeError, OSError, RuntimeError):
        log.warning("小程序码配置无效，扫码登录改用普通二维码")
        return None


# ── 路由 ─────────────────────────────────────────────────────────────────────


def install_qr_login_routes(
    app,
    *,
    repo,
    phone_service,
    settings,
    clock,
    success,
    api_error,
    record_event,
    finish_login,
    code_generator=None,
):
    store = PostgresQrLoginStore(repo) if hasattr(repo, "_rpc") else None
    cookie_name = "__Host-huai_qr" if settings.cookie_secure else "huai_qr"

    def available():
        if store is None:
            raise api_error(503, "QR_LOGIN_UNAVAILABLE", "扫码登录暂未开通，请使用短信或密码登录。")
        return store

    def client_key(request):
        # 仅使用服务器识别的客户端地址，不信任请求自报的转发头。
        return request.client.host if request.client else "unknown"

    def rpc(operation, *args):
        try:
            return operation(*args)
        except MetadataRepositoryError as exc:
            raise api_error(
                503 if exc.status_code >= 500 else exc.status_code,
                exc.reason_code,
                "扫码登录暂时不可用，请稍后重试。",
            ) from exc

    def not_found():
        return api_error(404, "QR_NOT_FOUND", "二维码已失效，请刷新。")

    @app.post(f"{PREFIX}/auth/qr/challenges")
    def create_challenge(request: Request):
        active = available()
        throttle = "qr-create:" + client_key(request)
        now = clock()
        if repo.is_login_throttled(throttle, now):
            record_event(
                request,
                action="auth.qr.challenge",
                result="RATE_LIMITED",
                reason_code="RATE_LIMITED",
                target_hint=request.url.path,
            )
            raise api_error(429, "RATE_LIMITED", "刷新太频繁了，请稍后再试。")
        # 借用登录限流计数：每 IP 每分钟最多 20 次创建（第 20 次后锁 1 分钟）
        repo.record_login_failure(
            throttle, now, window_seconds=60, threshold=CREATE_LIMIT_PER_MINUTE, lock_seconds=60
        )
        raw = secrets.token_urlsafe(32)
        created = None
        for _ in range(5):
            code = new_code()
            created = rpc(active.create, code, token_hash(raw))
            if created:
                break
        if not created:
            raise api_error(503, "QR_LOGIN_UNAVAILABLE", "二维码生成失败，请稍后重试。")
        image = code_generator(code) if code_generator is not None else None
        qr = (
            {"kind": "wxacode", "image_base64": base64.b64encode(image).decode()}
            if image
            else {"kind": "text", "text": TEXT_PREFIX + code}
        )
        response = success(
            request,
            {
                "challenge_id": str(created["challenge_id"]),
                "expires_at": created["expires_at"],
                "poll_after_ms": POLL_AFTER_MS,
                "qr": qr,
            },
        )
        response.set_cookie(
            cookie_name,
            raw,
            max_age=180,
            secure=settings.cookie_secure,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return response

    def account_for(confirmed):
        """确认人的电脑账号：手机号能算摘要时先确保成员影子账号（与短信登录同一函数），不是成员再试保险电脑账号，
        都找不到再用关联账号（保险在用人员不回落）。"""
        phone, linked = confirmed.get("phone"), confirmed.get("linked_admin_user_id")
        user_id, insurer = None, False
        if phone_service is not None and phone:
            try:
                user_id = phone_service.ensure_member_account(phone)
                ensure_insurer = getattr(phone_service, "ensure_insurer_account", None)
                if user_id is None and ensure_insurer is not None:
                    # 保险在用人员：专用电脑账号，不挂公司范围，请求入口只放行保险接口（api.require_session）
                    user_id = ensure_insurer(phone)
                    insurer = user_id is not None
                if user_id is None:
                    found = phone_service.user_for_phone_hash(phone_service.otp.phone_hash(phone))
                    user_id = found.user_id if found else None
            except PhoneAuthError:
                user_id, insurer = None, False
        if confirmed.get("insurer") is True and not insurer:
            # 保险在用人员（075 qr_login_poll）拿不到保险电脑账号：直接拒绝，不回落到旧的后台账号
            return None
        user_id = user_id or linked
        user = repo.get_user(str(user_id)) if user_id else None
        if user is None:
            return None
        user = effective_user(user, clock())
        # 平台超管不走扫码；只认短信账号（sms_<摘要>），与短信登录 / 手机号密码登录同一范围
        if (
            user.status is not UserStatus.ACTIVE
            or not is_sms_login_name(user.login_name)
            or SystemRole.PLATFORM_SUPER_ADMIN in user.roles
            or not user.roles
            or not (insurer or user.organization_scopes or user.has_global_read_scope)
        ):
            return None
        return user

    @app.get(f"{PREFIX}/auth/qr/challenges/{{challenge_id}}")
    def poll_challenge(request: Request, challenge_id: str):
        active = available()
        raw = request.cookies.get(cookie_name, "")
        try:
            challenge = str(UUID(challenge_id))
        except ValueError:
            raise not_found() from None
        if len(raw) < 32:
            raise not_found()
        browser = token_hash(raw)
        state = rpc(active.poll, challenge, browser) or {}
        status = state.get("status")
        if status == "NOT_FOUND":
            raise not_found()
        if status == "SCANNED":
            return success(request, {"status": "SCANNED", "display_name": state.get("display_name")})
        if status != "CONFIRMED":
            return success(request, {"status": status if status in {"PENDING", "CANCELLED"} else "EXPIRED"})
        try:
            user = account_for(state)
        except MetadataRepositoryError as exc:
            raise api_error(503, exc.reason_code, "扫码登录暂时不可用，请稍后重试。") from exc
        if user is None:
            # 永久拒绝：挑战当下结束，之后再轮询只得到 EXPIRED，不再反复尝试建账号
            rpc(active.refuse, challenge, browser)
            record_event(
                request,
                action="auth.qr.login",
                result="DENIED",
                reason_code="QR_ACCOUNT_UNAVAILABLE",
                target_hint=request.url.path,
            )
            raise api_error(
                403, "QR_ACCOUNT_UNAVAILABLE", "这个微信暂时不能登录电脑后台，请用短信验证码登录。"
            )
        # 原子地从 CONFIRMED 改为 CONSUMED：并发的两次轮询只有一次能拿到会话
        if not rpc(active.consume, challenge, browser, user.user_id):
            return success(request, {"status": "EXPIRED"})
        old = request.cookies.get(settings.session_cookie_name)
        if old:
            repo.revoke_session(token_hash(old), clock())
        # 挑战 Cookie 留到自然过期：同一挑战再查返回 EXPIRED（接口约定），已用的挑战不会再发会话
        response = finish_login(request, user, method="QR")
        record_event(
            request,
            action="auth.qr.login",
            result="SUCCESS",
            reason_code="QR_CONFIRMED",
            actor_hint=user.user_id,
        )
        return response
