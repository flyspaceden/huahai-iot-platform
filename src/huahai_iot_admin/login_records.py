"""电脑登录记录与“退出其他电脑”（迁移 020）。

每次电脑登录成功（扫码 QR / 短信 SMS / 密码 PASSWORD）后写一条记录：设备说明只存服务端解析出的
“浏览器 · 系统”，不存浏览器信息原文；IP 存为 inet，读出时遮掩；“哪台电脑”由长期设备 Cookie
（随机 32 字节，库里只存摘要）认定。记录与退出都经 admin_rpc.*，以当前会话令牌摘要证明本人。
"""

from __future__ import annotations

import ipaddress
import logging
import re
import secrets

from fastapi import Request

from .metadata_repository import MetadataRepositoryError
from .security import token_hash

log = logging.getLogger(__name__)

PREFIX = "/api/iot/admin/v1"
METHODS = frozenset({"QR", "SMS", "PASSWORD"})
DEVICE_COOKIE_SECONDS = 365 * 24 * 3600

_BROWSERS = (
    (re.compile(r"MicroMessenger", re.I), "微信"),
    (re.compile(r"\bEdg(?:e|A|iOS)?/", re.I), "Edge"),
    (re.compile(r"\b(?:OPR|Opera)/", re.I), "Opera"),
    (re.compile(r"\b(?:QQBrowser|MQQBrowser)/", re.I), "QQ浏览器"),
    (re.compile(r"\bUCBrowser/", re.I), "UC浏览器"),
    (re.compile(r"\b360SE\b|\b360EE\b", re.I), "360浏览器"),
    (re.compile(r"\b(?:Firefox|FxiOS)/", re.I), "Firefox"),
    (re.compile(r"\b(?:Chrome|CriOS|Chromium)/", re.I), "Chrome"),
    (re.compile(r"\bVersion/[\d.]+.*Safari/", re.I), "Safari"),
)
_SYSTEMS = (
    (re.compile(r"Windows", re.I), "Windows"),
    (re.compile(r"Android", re.I), "Android"),
    (re.compile(r"iPhone|iPad|iPod", re.I), "iOS"),
    (re.compile(r"Mac OS X|Macintosh", re.I), "macOS"),
    (re.compile(r"HarmonyOS|OpenHarmony", re.I), "鸿蒙"),
    (re.compile(r"CrOS", re.I), "ChromeOS"),
    (re.compile(r"Linux", re.I), "Linux"),
)


def device_label(user_agent: str | None) -> str:
    """浏览器信息 → “Chrome · Windows”这类说明；认不出的部分写“其他”。原文不保留。"""
    text = (user_agent or "")[:512]
    browser = next((name for pattern, name in _BROWSERS if pattern.search(text)), None)
    system = next((name for pattern, name in _SYSTEMS if pattern.search(text)), None)
    if browser is None and system is None:
        return "未知设备"
    return f"{browser or '其他浏览器'} · {system or '其他系统'}"


def client_ip(request: Request) -> str | None:
    """只用服务器识别的客户端地址（不信任请求自报的转发头）；不是合法 IP 时不记。"""
    host = request.client.host if request.client else None
    try:
        address = ipaddress.ip_address(host or "")
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return str(address)


class LoginRecorder:
    """签发电脑会话后写登录记录，并在没有设备 Cookie 时发一个。只在 PostgreSQL 仓库上生效（内存演示不记）。"""

    def __init__(self, repo, settings):
        self.repo = repo if hasattr(repo, "_rpc") else None
        self.settings = settings
        self.cookie_name = "__Host-huai_dev" if settings.cookie_secure else "huai_dev"

    def record(self, request: Request, raw_session_token: str, method: str) -> None:
        if self.repo is None:
            return
        if method not in METHODS:
            raise ValueError("unknown login method")
        device = request.cookies.get(self.cookie_name, "")
        if len(device) < 32 or len(device) > 128:
            device = secrets.token_urlsafe(32)
            request.state.admin_device_cookie = device
        try:
            self.repo._rpc(
                "SELECT admin_rpc.login_record_create(%s,%s,%s,%s::inet,%s)",
                (
                    token_hash(raw_session_token),
                    method,
                    device_label(request.headers.get("user-agent")),
                    client_ip(request),
                    token_hash(device),
                ),
                write=True,
            )
        except MetadataRepositoryError:
            # 登录本身已成功：记录失败不挡登录（会话照常可用），只留日志
            log.warning("电脑登录记录写入失败")

    def phone_masked(self, raw_session_token: str) -> str | None:
        """电脑“我的账号”手机号行：关联了人的账号显示这个人的脱敏手机号；平台超管等没有关联的人为 None。"""
        if self.repo is None:
            return None
        try:
            return self.repo._rpc("SELECT admin_rpc.my_phone_masked(%s)", (token_hash(raw_session_token),))
        except MetadataRepositoryError:
            log.warning("读取脱敏手机号失败")
            return None

    def set_cookie(self, request: Request, response) -> None:
        device = getattr(request.state, "admin_device_cookie", None)
        if not device:
            return
        response.set_cookie(
            self.cookie_name,
            device,
            max_age=DEVICE_COOKIE_SECONDS,
            secure=self.settings.cookie_secure,
            httponly=True,
            samesite="lax",
            path="/",
        )


def install_login_record_routes(
    app, *, repo, clock, authenticated_dependency, write_dependency, success, api_error, record_event
):
    store = repo if hasattr(repo, "_rpc") else None

    def rpc(statement, params, *, write=False):
        try:
            return store._rpc(statement, params, write=write)
        except MetadataRepositoryError as exc:
            raise api_error(exc.status_code, exc.reason_code, "请求未完成，请刷新后重试。") from exc

    @app.get(f"{PREFIX}/me/logins")
    def my_logins(request: Request, principal=authenticated_dependency):
        if store is None:
            return success(request, {"items": []})
        value = rpc("SELECT admin_rpc.my_login_records(%s)", (token_hash(principal.raw_token),))
        return success(request, {"items": (value or {}).get("items", [])})

    @app.post(f"{PREFIX}/auth/sessions/revoke-others")
    def revoke_others(request: Request, principal=write_dependency):
        if store is None:
            raise api_error(503, "LOGIN_RECORDS_UNAVAILABLE", "暂不能退出其他电脑，请稍后重试。")
        revoked = rpc(
            "SELECT admin_rpc.revoke_my_other_sessions(%s)", (token_hash(principal.raw_token),), write=True
        )
        record_event(
            request,
            action="auth.session.revoke_others",
            result="SUCCESS",
            reason_code="AUTH_OTHER_SESSIONS_REVOKED",
            actor_hint=principal.user.user_id,
        )
        return success(request, {"revoked": int(revoked or 0)})
