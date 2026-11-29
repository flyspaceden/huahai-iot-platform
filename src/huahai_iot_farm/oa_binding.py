"""服务号绑定：把一个人在服务号下的 openid 记到 farm.alert_channel_bindings（WECHAT_OA），预警才能发服务号模板消息。

默认关闭。开关与凭据只来自服务器环境（0600 env 文件）：
- WECHAT_OA_ENABLED（默认 false；true/1/yes/on 为开）
- WECHAT_OA_APP_ID / WECHAT_OA_APP_SECRET（服务号 AppID 与 AppSecret；缺一个即视为未开通）
- WECHAT_OA_PUBLIC_ORIGIN（例如 https://iot.example.com，开启时必填）：绑定页 / 回调的对外地址，不从请求头拼。
AppID 须与发送预警用的服务号（HUAI_FARM_ALERT_OA_FILE 的 appid）是同一个，openid 按 AppID 区分。

流程：小程序登录用户在某家公司下 POST .../organizations/{org}/me/alert-channels/wechat-oa/bind-token，
拿到一次性绑定页地址（令牌 HMAC 签名、5 分钟、只能用一次、绑定到本人与这家公司）→
小程序 web-view 打开 GET /oa/bind?token= → 302 到微信网页授权（snsapi_base，state=令牌）→ 微信回调
GET /oa/callback?code=&state= → 用服务号凭据换 openid，查关注状态（查不到记空），写本人在这家公司的绑定行，显示结果页。
令牌是否用过记在 farm.command_receipts（个人范围，不可改），第二次使用一律按“已过期”处理。
绑定按公司（与 alert_channel_bindings 的行级隔离一致）：同一个人在两家公司要各绑一次（v1 约定）。

保险人员（insurer_channels：POST /insurer/me/alert-channels/wechat-oa/bind-token）用 issue_insurer 发令牌：
长度、结构相同，公司那 16 字节放保险公司编号，签名前缀不同。
/oa/bind、/oa/callback 先按原前缀验，验不过再按保险前缀验；
保险这一路在身份级事务里复核“此刻是令牌里那家保险公司的在用人员”，绑定经 farm.insurer_oa_bind
写 farm.insurer_channel_bindings（平台级），不进养殖公司的 alert_channel_bindings。
"""

from __future__ import annotations

import hashlib
import hmac
import html
import logging
import os
import re
import secrets
import time
from datetime import UTC, datetime
from urllib.parse import urlencode
from uuid import UUID

from .models import Command
from .repository import fail

log = logging.getLogger(__name__)

TOKEN_TTL_SECONDS = 300
CHANNEL = "WECHAT_OA"
READ = "iot.alerts.read"
ROUTE = "oa-bind"
_KEY_LABEL = b"huahai-farm-oa-bind-token-v1"
_TOKEN_LABEL = b"v1"  # 养殖公司成员的令牌（原前缀）
_INSURER_TOKEN_LABEL = b"oa-bind-insurer-v1:"  # 保险人员的令牌
_TRUE = {"1", "true", "yes", "on"}


class OaTokenError(Exception):
    """令牌无效 / 过期 / 已用过：结果页一律显示“链接已过期”。"""


class OaExchangeError(Exception):
    """微信换 openid 失败。"""


class _Use(Command):
    """令牌只能用一次：以令牌派生的命令编号写一条个人范围的命令回执。"""


def _valid_secret(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and value.isascii() and value.isprintable()


class OaBinding:
    def __init__(
        self,
        *,
        enabled=False,
        app_id=None,
        app_secret=None,
        public_origin=None,
        get_json=None,
        post_json=None,
        clock=time.time,
    ):
        valid = (
            isinstance(app_id, str)
            and re.fullmatch(r"wx[0-9a-f]{16}", app_id) is not None
            and _valid_secret(app_secret)
        )
        if enabled and not valid:
            log.warning("服务号绑定已开启但 AppID / AppSecret 缺失或格式不对，按未开通处理")
        origin = (public_origin or "").strip().rstrip("/")
        if origin and not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d{1,5})?", origin):
            log.warning("WECHAT_OA_PUBLIC_ORIGIN 必须是 https://主机名，按未配置处理")
            origin = ""
        if enabled and valid and not origin:
            # 绑定页 / 回调地址只用配置的对外地址，不从请求头（X-Forwarded-Host / Host）拼
            log.warning("服务号绑定已开启但没有配置 WECHAT_OA_PUBLIC_ORIGIN，按未开通处理")
        self.enabled = bool(enabled and valid and origin)
        self.app_id = app_id if self.enabled else None
        self._secret = app_secret if self.enabled else None
        self.public_origin = origin or None
        self._clock = clock
        self._key = (
            hmac.new(self._secret.encode(), _KEY_LABEL, hashlib.sha256).digest() if self.enabled else None
        )
        if get_json is None:
            from .wechat_auth import _request_json

            get_json = _request_json
        if post_json is None:
            from .alert_notifications import _post_json

            post_json = _post_json
        self._get = get_json
        self._stable = None
        if self.enabled:
            from .alert_channels import _StableToken

            self._stable = _StableToken(self.app_id, self._secret, post_json)

    @classmethod
    def from_environment(cls):
        return cls(
            enabled=os.environ.get("WECHAT_OA_ENABLED", "").strip().lower() in _TRUE,
            app_id=(os.environ.get("WECHAT_OA_APP_ID") or "").strip() or None,
            app_secret=(os.environ.get("WECHAT_OA_APP_SECRET") or "").strip() or None,
            public_origin=os.environ.get("WECHAT_OA_PUBLIC_ORIGIN"),
        )

    @classmethod
    def disabled(cls):
        return cls(enabled=False)

    def reconcile(self, delivery_app_id):
        """只认一个服务号：绑定用的 WECHAT_OA_APP_ID 必须等于发送预警用的服务号（HUAI_FARM_ALERT_OA_FILE）的 appid；
        发送文件缺失，或两者不一样，绑定都按未开通处理（否则绑出来的 openid 发不出去，看着已绑定其实收不到）。
        发送文件存在但内容无效时 API 本身启动失败（见 alert_channels.build_channels），不走这里。"""
        if self.enabled and not delivery_app_id:
            # 没有服务号预警发送文件（或未加载）：绑了也发不出去，界面却显示“已绑定”——按未开通处理
            log.warning("服务号绑定已开启但没有可用的服务号预警发送配置（HUAI_FARM_ALERT_OA_FILE），绑定按未开通处理")
            self._disable()
        elif self.enabled and delivery_app_id != self.app_id:
            log.warning("服务号绑定的 AppID 与预警发送用的服务号 AppID 不一致，绑定按未开通处理")
            self._disable()
        return self

    def _disable(self):
        self.enabled, self.app_id, self._secret, self._key, self._stable = False, None, None, None, None

    # ------------------------------------------------------------ 令牌

    def require_enabled(self):
        if not self.enabled:
            fail("OA_DISABLED", "服务号提醒未开通", 409)

    def _issue(self, user_id, scope_id, label):
        self.require_enabled()
        issued = int(self._clock())
        payload = (
            UUID(str(user_id)).bytes
            + UUID(str(scope_id)).bytes
            + issued.to_bytes(5, "big")
            + secrets.token_bytes(8)
        )
        signature = hmac.new(self._key, label + payload, hashlib.sha256).digest()[:16]
        expires = datetime.fromtimestamp(issued + TOKEN_TTL_SECONDS, UTC)
        return (payload + signature).hex(), expires

    def issue(self, user_id, organization_id):
        """一次性绑定令牌：用户 16 字节 + 公司 16 字节 + 签发秒 5 字节 + 随机 8 字节，HMAC-SHA256 截 16 字节，
        小写十六进制 122 字符——微信网页授权的 state 只允许 a-zA-Z0-9、最多 128 字节。返回 (令牌, 过期时刻)。"""
        return self._issue(user_id, organization_id, _TOKEN_LABEL)

    def issue_insurer(self, user_id, insurer_id):
        """保险人员的绑定令牌：长度、结构同 issue，公司那 16 字节放保险公司编号，签名前缀不同
        （两种令牌互不能冒充）。只返回令牌。"""
        return self._issue(user_id, insurer_id, _INSURER_TOKEN_LABEL)[0]

    def _verify(self, token, label, use_label):
        if not self.enabled:
            raise OaTokenError("disabled")
        text = str(token or "")
        if len(text) != 122 or not all(c in "0123456789abcdef" for c in text):
            raise OaTokenError("format")
        raw = bytes.fromhex(text)
        payload, given = raw[:45], raw[45:]
        expected = hmac.new(self._key, label + payload, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(expected, given):
            raise OaTokenError("signature")
        issued = int.from_bytes(payload[32:37], "big")
        now = int(self._clock())
        if not issued - 60 <= now <= issued + TOKEN_TTL_SECONDS:
            raise OaTokenError("expired")
        use = UUID(bytes=hashlib.sha256(use_label + payload).digest()[:16])
        return str(UUID(bytes=payload[:16])), str(UUID(bytes=payload[16:32])), use

    def verify(self, token):
        """返回 (user_id, organization_id, 令牌的一次性命令编号)；签名不对 / 过期抛 OaTokenError
        （是否用过由调用方查回执）。"""
        return self._verify(token, _TOKEN_LABEL, b"oa-bind-use")

    def verify_insurer(self, token):
        """保险令牌：返回 (user_id, insurer_id, 一次性命令编号)；不是保险令牌 / 过期抛 OaTokenError。"""
        return self._verify(token, _INSURER_TOKEN_LABEL, b"oa-bind-insurer-use")

    # ------------------------------------------------------------ 地址

    # 确认步骤与浏览器绑定（N1）。同一个 Cookie（HttpOnly、Secure、SameSite=Lax、只在 /oa/ 下）分两态：
    # 1) 显示确认页时种下 "n.<随机值>.<签名>"，确认按钮带同一个随机值；每次显示确认页都换新值。
    # 2) 带着一致的随机值点“确认绑定”后改成 "c.<签名>"，回调只认这一态。
    # 别人拿不到这个浏览器的 Cookie：转发“已确认”的链接只会让对方看到确认页；直接转发微信授权地址，回调不认。

    def _mac(self, *parts):
        message = b"\x1f".join(str(p).encode() for p in parts)
        return hmac.new(self._key, b"oa-confirm-v2:" + message, hashlib.sha256).hexdigest()[:32]

    def new_nonce(self, token):
        """返回 (随机值, Cookie 值)。"""
        self.require_enabled()
        nonce = secrets.token_hex(16)
        return nonce, f"n.{nonce}.{self._mac('nonce', token, nonce)}"

    def nonce_matches(self, token, nonce, cookie):
        if not self.enabled or not nonce or not cookie:
            return False
        parts = str(cookie).split(".")
        if len(parts) != 3 or parts[0] != "n":
            return False
        _kind, held, signature = parts
        return hmac.compare_digest(held, str(nonce)) and hmac.compare_digest(
            signature, self._mac("nonce", token, held)
        )

    def confirmed_cookie(self, token):
        self.require_enabled()
        return "c." + self._mac("confirmed", token)

    def confirmed(self, token, cookie):
        return self.enabled and bool(cookie) and hmac.compare_digest(str(cookie), self.confirmed_cookie(token))

    def origin(self, request=None):
        """对外地址只来自配置（开启时必填），不信任请求头。"""
        self.require_enabled()
        return self.public_origin

    def authorize_url(self, redirect_uri, state):
        query = urlencode(
            {
                "appid": self.app_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "snsapi_base",
                "state": state,
            }
        )
        return "https://open.weixin.qq.com/connect/oauth2/authorize?" + query + "#wechat_redirect"

    # ------------------------------------------------------------ 微信接口

    def exchange(self, code):
        """网页授权 code → openid（服务号凭据）。失败抛 OaExchangeError，不带凭据。"""
        if (
            not isinstance(code, str)
            or not 0 < len(code) <= 512
            or not code.isascii()
            or not code.isprintable()
        ):
            raise OaExchangeError("code")
        query = urlencode(
            {
                "appid": self.app_id,
                "secret": self._secret,
                "code": code,
                "grant_type": "authorization_code",
            }
        )
        try:
            value = self._get("https://api.weixin.qq.com/sns/oauth2/access_token?" + query, timeout=8)
        except Exception:
            raise OaExchangeError("transport") from None
        openid = value.get("openid") if isinstance(value, dict) else None
        if not (
            isinstance(openid, str) and 0 < len(openid) <= 200 and openid.isascii() and openid.isprintable()
        ):
            raise OaExchangeError("reply")
        return openid

    def subscribed(self, openid):
        """是否关注服务号：查不到（接口失败、权限不够）返回 None。"""
        try:
            token = self._stable.get()
            value = self._get(
                "https://api.weixin.qq.com/cgi-bin/user/info?"
                + urlencode({"access_token": token, "openid": openid, "lang": "zh_CN"}),
                timeout=8,
            )
        except Exception:
            return None
        flag = value.get("subscribe") if isinstance(value, dict) else None
        return flag == 1 if flag in (0, 1) else None


# ------------------------------------------------------------ 数据库（每个函数一个事务内调用）


def binding_here(tx, app_id, user_id=None):
    """本公司里这个人的服务号绑定（只认当前 AppID 或未记 AppID 的旧行）。"""
    return tx.one(
        """SELECT external_id,subscribed FROM farm.alert_channel_bindings
 WHERE organization_id=%s AND user_id=%s AND channel='WECHAT_OA'
 AND (%s::text IS NULL OR appid IS NULL OR appid=%s)""",
        (tx.org, user_id or tx.actor, app_id, app_id),
    )


def _taken_by_other(tx, openid):
    """这个微信在本公司是否已绑给别人：绝不自动转让（被转走的人不会收到任何提示）。"""
    return tx.one(
        "SELECT 1 AS x FROM farm.alert_channel_bindings WHERE organization_id=%s AND channel='WECHAT_OA'"
        " AND external_id=%s AND user_id<>%s",
        (tx.org, openid, tx.actor),
    )


def _clear_unbind_notice(tx):
    tx.execute(
        "DELETE FROM farm.alert_channel_unbinds WHERE organization_id=%s AND user_id=%s AND channel='WECHAT_OA'",
        (tx.org, tx.actor),
    )


def _write(tx, openid, app_id, subscribed):
    """写本人在本公司的绑定；本人重新绑定（换微信或同一微信）直接覆盖自己的行，并清掉“被管理员解除”提示。"""
    _clear_unbind_notice(tx)
    tx.execute(
        """INSERT INTO farm.alert_channel_bindings(organization_id,user_id,channel,external_id,appid,subscribed,
 checked_at,bound_at) VALUES(%s,%s,'WECHAT_OA',%s,%s,%s,clock_timestamp(),clock_timestamp())
 ON CONFLICT (organization_id,user_id,channel) DO UPDATE SET external_id=excluded.external_id,
 appid=excluded.appid,subscribed=excluded.subscribed,checked_at=excluded.checked_at,bound_at=excluded.bound_at""",
        (tx.org, tx.actor, openid, app_id, subscribed),
    )


def _remove(tx):
    _clear_unbind_notice(tx)  # 自己解绑后不再提示“被管理员解除”
    tx.execute(
        "DELETE FROM farm.alert_channel_bindings WHERE organization_id=%s AND user_id=%s AND channel='WECHAT_OA'",
        (tx.org, tx.actor),
    )


def admin_unbind(tx, user_id, body):
    """管理者在后台解除某人在本公司的服务号绑定（被“抢先占用”的人自己解不了时的出路）。
    与编辑接收人同一权限 iot.alerts.configure；幂等（同一命令编号重放原结果，没有绑定时 removed=false）；
    命令回执（farm.command_receipts，不可改）记下谁、何时、解除了谁，响应不含 openid。"""

    def apply():
        tx.require("iot.alerts.configure")
        removed = tx.one(
            "DELETE FROM farm.alert_channel_bindings WHERE organization_id=%s AND user_id=%s"
            " AND channel='WECHAT_OA' RETURNING user_id",
            (tx.org, user_id),
        )
        if removed:
            # 让本人在小程序看到“已被管理员解除（时间）”；本人重新绑定或自行解绑时清掉（U1）
            tx.execute(
                """INSERT INTO farm.alert_channel_unbinds(organization_id,user_id,channel,unbound_at,unbound_by)
 VALUES(%s,%s,'WECHAT_OA',clock_timestamp(),%s) ON CONFLICT (organization_id,user_id,channel)
 DO UPDATE SET unbound_at=excluded.unbound_at,unbound_by=excluded.unbound_by""",
                (tx.org, user_id, tx.actor),
            )
        log.info("服务号绑定由管理者解除 organization=%s user=%s removed=%s", tx.org, user_id, bool(removed))
        return {"user_id": str(user_id), "removed": bool(removed), "unbound_by": str(tx.actor)}

    return tx.command(f"alert-oa-unbind:{user_id}", body, apply)


def _consume(tx, use):
    """令牌只用一次：个人范围命令回执；已有回执 = 用过了。账号停用也不再绑定。"""
    user = tx.one("SELECT status FROM farm.business_users WHERE user_id=%s", (tx.actor,))
    if not user or user["status"] != "ACTIVE":
        raise OaTokenError("inactive")
    response = tx.command(ROUTE, _Use(client_command_id=use), lambda: {"used": True}, identity=True)
    if response.get("replayed"):
        raise OaTokenError("used")


# ------------------------------------------------------------ 编排（按公司）


def _member(tx):
    return tx.one(
        """SELECT 1 AS x FROM farm.company_memberships m JOIN farm.business_users b ON b.user_id=m.user_id
 JOIN iot.organizations o ON o.organization_id=m.organization_id
 WHERE m.organization_id=%s AND m.user_id=%s AND m.status='ACTIVE' AND b.status='ACTIVE' AND o.status='ACTIVE'""",
        (tx.org, tx.actor),
    )


def status(service, actor, org):
    """这家公司里本人的服务号状态 {enabled, bound, subscribed}。"""
    oa = service.oa_binding

    def read(tx):
        row = binding_here(tx, oa.app_id)
        notice = None if row else tx.one(
            "SELECT unbound_at FROM farm.alert_channel_unbinds WHERE organization_id=%s AND user_id=%s"
            " AND channel='WECHAT_OA'",
            (tx.org, tx.actor),
        )
        return {
            "enabled": oa.enabled,
            "bound": bool(row),
            "subscribed": row["subscribed"] if row else None,
            # 被管理员解除的时间（本人未重新绑定时才有）；ISO 8601 字符串
            "unbound_by_admin_at": notice["unbound_at"].isoformat() if notice else None,
        }

    return service.run(actor, org, read)


def unbind(service, actor, org):
    service.run(actor, org, _remove)
    return status(service, actor, org)


def _blocked(tx, openid=None):
    """不能绑定的原因（结果页状态码）或 None：已离职 / 已没有预警查看权（M13）/ 这个微信已绑给别人。"""
    if not _member(tx):
        return "NO_COMPANY"
    if READ not in tx.permissions():
        return "NO_PERMISSION"
    if openid is not None and _taken_by_other(tx, openid):
        return "TAKEN"
    return None


def _mask_name(name):
    name = (name or "").strip()
    if not name:
        return "未填姓名"
    return name[0] + "*" * min(len(name) - 1, 2) if len(name) > 1 else name + "*"


def _mask_phone(phone):
    digits = "".join(c for c in str(phone or "") if c.isdigit())[-11:]
    return digits[:3] + "****" + digits[-4:] if len(digits) >= 7 else None


def confirmation(service, token):
    """绑定页第一步：给打开链接的人看清要绑到谁（公司名 + 脱敏姓名/手机号），点确认才去微信授权。
    返回 ("CONFIRM", {company, account}) 或 (结果页状态码, None)。不消耗令牌。"""
    oa = service.oa_binding
    if not oa.enabled:
        return "DISABLED", None
    try:
        user_id, org, _use = oa.verify(token)
    except OaTokenError:
        try:
            user_id, insurer_id, _use = oa.verify_insurer(token)
        except OaTokenError:
            return "EXPIRED", None
        return _insurer_confirmation(service, user_id, insurer_id)

    def read(tx):
        blocked = _blocked(tx)
        if blocked:
            return blocked, None
        company = tx.one("SELECT name FROM iot.organizations WHERE organization_id=%s", (tx.org,))
        return "CONFIRM", {"company": company["name"] if company else "", "account": _account(tx)}

    return service.run({"user_id": user_id}, org, read)


def _account(tx):
    """确认页上的“绑到谁”：脱敏姓名 +（脱敏手机号）。"""
    user = tx.one("SELECT display_name,phone FROM farm.business_users WHERE user_id=%s", (tx.actor,))
    phone = _mask_phone(user["phone"])
    return _mask_name(user["display_name"]) + (f"（{phone}）" if phone else "")


def complete(service, token, code, cookie=None):
    """回调：核令牌 → 换 openid → 预检（在职 / 有查看权 / 微信没绑给别人）→ 用掉令牌 → 写本人在令牌那家公司的绑定。
    返回结果页的状态码。"""
    oa = service.oa_binding
    if not oa.enabled:
        return "DISABLED"
    try:
        user_id, org, use = oa.verify(token)
    except OaTokenError:
        try:
            user_id, insurer_id, use = oa.verify_insurer(token)
        except OaTokenError:
            return "EXPIRED"
        return _insurer_complete(service, token, code, cookie, user_id, insurer_id, use)
    if not oa.confirmed(token, cookie):
        # 不是在打开绑定页、点了确认的那个浏览器里回来的（例如有人直接转发了微信授权地址）：不换 code、不绑定
        return "RESTART"
    try:
        openid = oa.exchange(code)
    except OaExchangeError as error:
        log.warning("服务号绑定：换取 openid 失败（%s）", error)
        return "FAILED"
    actor = {"user_id": user_id}
    blocked = service.run(actor, org, lambda tx: _blocked(tx, openid))
    if blocked:
        return blocked  # 不消耗令牌：对方解绑后 5 分钟内仍可用原链接
    try:
        service.run(actor, None, lambda tx: _consume(tx, use))
    except OaTokenError:
        return "EXPIRED"
    subscribed = oa.subscribed(openid)

    def write(tx):
        again = _blocked(tx, openid)  # Serializable 事务内复核，防与预检之间被别人抢先绑定
        if again:
            return again
        _write(tx, openid, oa.app_id, subscribed)
        return "NOT_SUBSCRIBED" if subscribed is False else "BOUND"

    return service.run(actor, org, write)


# ------------------------------------------------------------ 保险人员
# 令牌里是保险公司；绑定存 farm.insurer_channel_bindings


class _Taken(Exception):
    """这个微信已绑在别的保险人员名下：回滚整个事务（令牌不算用过）。"""


def _insurer_here(tx, insurer_id):
    """身份级事务里：本人此刻是不是令牌里那家保险公司的在用人员；是则返回 farm.current_insurer() 的结果。"""
    insurer = tx.one("SELECT farm.current_insurer() AS insurer")["insurer"]
    if not insurer or str(insurer.get("insurer_id")) != str(insurer_id):
        return None
    return insurer


def _insurer_confirmation(service, user_id, insurer_id):
    def read(tx):
        insurer = _insurer_here(tx, insurer_id)
        if not insurer:
            return "INSURER_GONE", None
        return "CONFIRM", {"company": insurer.get("name") or "", "account": _account(tx)}

    return service.run({"user_id": user_id}, None, read)


def _insurer_complete(service, token, code, cookie, user_id, insurer_id, use):
    """保险这一路的回调：核确认 Cookie → 换 openid →
    身份级事务里复核在用人员、用掉令牌、调 farm.insurer_oa_bind。
    微信已绑在别人名下（TAKEN）时整个事务回滚，令牌不消耗（同养殖公司一路）。"""
    oa = service.oa_binding
    if not oa.confirmed(token, cookie):
        return "RESTART"
    try:
        openid = oa.exchange(code)
    except OaExchangeError as error:
        log.warning("服务号绑定（保险）：换取 openid 失败（%s）", error)
        return "FAILED"
    actor = {"user_id": user_id}
    if not service.run(actor, None, lambda tx: _insurer_here(tx, insurer_id)):
        return "INSURER_GONE"
    subscribed = oa.subscribed(openid)

    def write(tx):
        if not _insurer_here(tx, insurer_id):
            return "INSURER_GONE"
        _consume(tx, use)
        # 查不到关注状态时按已关注记（同养殖公司一路：发送不看关注状态，由微信最终校验）
        bound = tx.one(
            "SELECT farm.insurer_oa_bind(%s,%s,%s) AS r", (oa.app_id, openid, subscribed is not False)
        )["r"]
        if (bound or {}).get("error") == "TAKEN":
            raise _Taken()
        return "NOT_SUBSCRIBED" if subscribed is False else "BOUND"

    try:
        return service.run(actor, None, write)
    except OaTokenError:
        return "EXPIRED"
    except _Taken:
        return "INSURER_TAKEN"


def cookie_name(oa, token):
    """确认 Cookie 的名字：__Host- 前缀（Path=/、Secure、无 Domain）+ 由令牌派生的短标识；未开通或令牌不合格时为 None。"""
    if not oa.enabled or len(str(token or "")) != 122:
        return None
    return "__Host-oa_bind_" + oa._mac("cookie-name", token)[:16]


PAGES = {
    "BOUND": ("绑定成功", "服务号已绑定，之后的预警提醒会同时发到服务号。可以返回小程序了。", True),
    "NOT_SUBSCRIBED": (
        "请先关注服务号",
        "已记下你的微信，但你还没有关注服务号，关注后才能收到提醒。关注后回到小程序刷新即可。",
        False,
    ),
    "EXPIRED": ("链接已过期", "绑定链接已过期或已经用过，请回到小程序重新点“绑定服务号”。", False),
    "DISABLED": ("服务号未开通", "服务号提醒暂未开通，请联系管理员。", False),
    "FAILED": ("绑定没有完成", "微信暂时没有返回结果，请回到小程序重新点“绑定服务号”。", False),
    "NO_COMPANY": ("不在这家公司", "你已不是这家公司的在职成员，不能绑定这家公司的服务号提醒。", False),
    "NO_PERMISSION": ("没有预警权限", "这个账号已不能查看这家公司的预警，不能绑定服务号提醒。", False),
    "TAKEN": (
        "这个微信已绑定其他账号",
        "这个微信已绑定其他账号，请先在对方小程序里解绑，或请公司负责人在后台“提醒设置”里解除。",
        False,
    ),
    # 保险人员这一路（养殖公司那一路的 NO_COMPANY / TAKEN 文案说的是公司成员和后台“提醒设置”，不适用）
    "INSURER_GONE": ("不能接收提醒", "你已不能接收这家保险公司的提醒，请联系平台。", False),
    "INSURER_TAKEN": (
        "这个微信已绑定其他账号",
        "这个微信已绑定其他账号，请先在那个账号里解除绑定，或联系平台。",
        False,
    ),
    "RESTART": ("请重新打开绑定链接", "这一步需要在打开绑定链接的同一个微信里完成，请回到小程序重新点“绑定服务号”。", False),
}


_STYLE = (
    "body{margin:0;font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;"
    "background:#f5f7f6;color:#1d2622}main{max-width:420px;margin:18vh auto 0;padding:0 24px;text-align:center}"
    "h1{font-size:22px;margin:0 0 12px}p{font-size:15px;line-height:1.7;margin:0;overflow-wrap:anywhere}"
    ".ok{color:#1f7a4d}.warn{color:#9a5b00}.ask{color:#1d2622}"
    "a.btn{display:inline-block;margin-top:24px;padding:12px 32px;border-radius:8px;background:#1f7a4d;"
    "color:#fff;text-decoration:none;font-size:16px}"
)


def _html(title, message, tone, action=None):
    button = (
        f'<a class="btn" href="{html.escape(action[1], quote=True)}">{html.escape(action[0])}</a>' if action else ""
    )
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{html.escape(title)}</title><style>{_STYLE}</style></head><body><main>"
        f'<h1 class="{tone}">{html.escape(title)}</h1><p>{html.escape(message)}</p>{button}</main></body></html>'
    )


def page(outcome):
    """自包含结果页：不引用任何外部资源，正文全部转义。"""
    title, message, ok = PAGES[outcome]
    return _html(title, message, "ok" if ok else "warn")


def confirm_page(detail, href):
    """确认页：把这个微信绑定到谁；按钮是同一绑定地址加 confirm=1（站内相对地址，不外跳）。"""
    message = f"把这个微信绑定到 {detail['account']} 在「{detail['company']}」的预警提醒？"
    return _html("确认绑定服务号", message, "ask", ("确认绑定", href))
