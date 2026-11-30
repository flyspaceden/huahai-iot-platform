"""预警通知的三个通道：小程序订阅消息 / 服务号模板消息 / 阿里云短信。

每个通道分四步，外部调用不占数据库事务：
- available(tx, user_id, now=)：规划时判断能不能发，不能发返回 (False, 原因)，规划器直接记 SKIPPED。
- reserve(tx, user_id, now=)：发送前在**收件人自己的事务**里取目标（openid / 手机号），
  小程序同时占用一次订阅授权。
  不能发时抛 ChannelUnavailable(原因)。
- send(target, message, key=)：事务外调用供应商；失败抛 ChannelError(原因, retryable=, unknown=)。
- release(tx, target, error)：发送明确失败（非“结果未知”）后，在收件人事务里归还额度。

凭据只来自私密配置文件（环境变量指向的、仅当前用户可读的普通文件）；未配置的通道不出现在 build_channels() 里。
"""

from __future__ import annotations

import json
import os
import re
import stat
from datetime import datetime, time, timedelta
from pathlib import Path
from threading import Lock
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from . import alert_notifications
from .alert_notifications import WechatDeliveryError, _post_json
from .wechat_auth import _text

CHANNELS = ("MINIAPP", "WECHAT_OA", "SMS")
LABELS = {"MINIAPP": "小程序", "WECHAT_OA": "服务号", "SMS": "短信"}
NOT_CONFIGURED = {"MINIAPP": "小程序通知未配置", "WECHAT_OA": "服务号未配置", "SMS": "短信未配置"}
LOCAL_ZONE = ZoneInfo("Asia/Shanghai")
UNKNOWN_RESULT = "发送结果未知"

NO_MINIAPP_IDENTITY = "未用小程序登录"
NO_GRANT = "没有订阅次数"
NO_OA_BINDING = "未绑定服务号"
NO_PHONE = "没有验证手机号"
SMS_CAP_REACHED = "今日短信已达上限"
SMS_UPSTREAM_UNAVAILABLE = "短信服务暂不可用"

_WECHAT_REASONS = {
    "TOKEN_UNAVAILABLE": "微信令牌暂不可用",
    "UPSTREAM_UNAVAILABLE": "微信接口暂不可用",
    "SEND_RESULT_UNKNOWN": UNKNOWN_RESULT,
    "IDENTITY_UNAVAILABLE": NO_MINIAPP_IDENTITY,
    "INVALID_EVENT": "通知内容不符合模板",
    "WECHAT_43101": "用户拒收订阅消息",
    "WECHAT_40003": "微信身份已失效",
    "WECHAT_43004": "用户未关注服务号",
    "WECHAT_45009": "微信接口调用超限",
    "WECHAT_-1": "微信系统繁忙",
}
_WECHAT_RETRYABLE = frozenset({40001, 40014, 42001, 45009, -1})
_WECHAT_TOKEN_EXPIRED = frozenset({40001, 40014, 42001})
# 阿里云短信：限流/系统繁忙可隔 60 秒再试；其余明确拒绝不重试；中转/供应商非 200 或回执无法解析可重试；
# 连接超时等结果不明的一律不重发。
_SMS_RETRYABLE = frozenset(
    {"isv.BUSINESS_LIMIT_CONTROL", "isp.SYSTEM_ERROR", "Throttling.User", "ServiceUnavailable"}
)


class ChannelUnavailable(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class ChannelError(Exception):
    """发送失败。reason 给人看；code 是供应商原始代码；unknown=结果不明（不重发、不归还额度）。"""

    def __init__(self, reason, *, code=None, retryable=False, unknown=False):
        super().__init__(reason)
        self.reason, self.code = reason, code or reason
        self.retryable, self.unknown = retryable and not unknown, unknown


def wechat_reason(code):
    return _WECHAT_REASONS.get(code, f"发送失败（{code}）")


# 通知点开的落地页必须在新旧两版小程序里都存在：旧版（9924479 及更早）没有 pages/alerts/*，
# 点开会“页面不存在”。pages/aiDetection/index 两版都有：新版带 alert_id 时转到预警详情，否则转到预警列表；
# 旧版读 /alert-center 系列得到 410，显示“预警已升级，请更新小程序”。
NOTIFICATION_PAGE = "pages/aiDetection/index"


def detail_page(message):
    """消息点开：pages/aiDetection/index?alert_id=&organization_id=（测试消息只带 organization_id）。

    unit_id 只给旧版小程序用：旧预警页要求通知链接同时带 alert_id、organization_id、unit_id，
    否则显示“通知中的预警信息无效”，看不到升级提示；新版忽略它。
    """
    keys = ("alert_id", "organization_id", "unit_id") if message.get("alert_id") else ("organization_id",)
    query = {k: str(message[k]) for k in keys if message.get(k)}
    return NOTIFICATION_PAGE + ("?" + urlencode(query) if query else "")


def _clip(text, limit):
    text = str(text or "")
    return text if len(text) <= limit else text[: max(1, limit - 1)] + "…"


def _private_json(path, label):
    path = Path(path)
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or path.is_symlink()
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
        or info.st_size > 8192
    ):
        raise ValueError(f"{label}配置必须是当前用户独占的私密普通文件")
    try:
        value = json.loads(path.read_text())
    except Exception:
        raise ValueError(f"{label}配置不可读取") from None
    if not isinstance(value, dict):
        raise ValueError(f"{label}配置格式无效")
    return value


def _is_self(tx, user_id):
    return str(tx.actor) == str(user_id)


# ---------------------------------------------------------------- 小程序订阅消息


class MiniappChannel:
    """沿用现有订阅模板（WechatAlertProvider）；一次授权发一条，发送明确失败时归还授权。"""

    name = "MINIAPP"

    def __init__(self, provider, appid=None):
        self.provider, self._appid = provider, appid

    @property
    def appid(self):
        # 用到时才读 provider.appid：启动时不对注入的发送器做额外假设。
        return self._appid or self.provider.appid

    def _identity(self, tx):
        return tx.one(
            "SELECT openid FROM farm.wechat_identities WHERE user_id=%s AND appid=%s", (tx.actor, self.appid)
        )

    def remaining(self, tx, user_id):
        # 订阅授权受行级隔离，只能看自己的；看别人时返回 None。
        if not _is_self(tx, user_id):
            return None
        return alert_notifications.count_grants(tx, self.appid, self.provider.template_id)

    def available(self, tx, user_id, *, now=None):
        if not _is_self(tx, user_id):
            return True, None  # 规划器看不到别人的授权，发送前在本人事务里再核
        if not self._identity(tx):
            return False, NO_MINIAPP_IDENTITY
        if not self.remaining(tx, user_id):
            return False, NO_GRANT
        return True, None

    def reserve(self, tx, user_id, *, now=None):
        if not _is_self(tx, user_id):
            raise ValueError("订阅授权只能在收件人本人的事务里占用")
        identity = self._identity(tx)
        if not identity:
            raise ChannelUnavailable(NO_MINIAPP_IDENTITY)
        grant = alert_notifications.take_grant(tx, self.appid, self.provider.template_id)
        if not grant:
            raise ChannelUnavailable(NO_GRANT)
        return {"openid": identity["openid"], "grant_id": str(grant["grant_id"])}

    @property
    def template_id(self):
        return self.provider.template_id

    def send(self, target, message, *, key=None):
        return {"provider_message_id": self.send_to(target["openid"], message, page=detail_page(message))}

    def send_to(self, openid, message, *, page):
        """往一个 openid 发一条订阅消息（点开 page）；返回微信的消息编号。失败抛 ChannelError。"""
        try:
            receipt = self.provider.send_message(
                openid=openid,
                values={
                    "location": message["location"],
                    "type_label": message["title"],
                    "value": message["value_text"],
                    "time": message["time_text"],
                },
                page=page,
            )
        except WechatDeliveryError as error:
            raise ChannelError(
                wechat_reason(error.reason),
                code=error.reason,
                retryable=error.retryable,
                unknown=error.unknown,
            ) from None
        return receipt.get("provider_message_id") or None

    def release(self, tx, target, error):
        alert_notifications.settle_grant(
            tx, tx.actor, target["grant_id"], self.provider.template_id, error.code
        )


# ---------------------------------------------------------------- 服务号模板消息


class _StableToken:
    """getStableAccessToken：force_refresh=false，不挤掉同一服务号其他系统正在用的令牌。"""

    def __init__(self, appid, secret, transport):
        self.appid, self._secret, self._transport = appid, secret, transport
        self._token, self._expires, self._lock = None, 0.0, Lock()

    def get(self):
        with self._lock:
            if self._token and monotonic() < self._expires:
                return self._token
            try:
                value = self._transport(
                    "https://api.weixin.qq.com/cgi-bin/stable_token",
                    {
                        "grant_type": "client_credential",
                        "appid": self.appid,
                        "secret": self._secret,
                        "force_refresh": False,
                    },
                )
                token, duration = value.get("access_token"), value.get("expires_in")
                if not _text(token, 2048) or type(duration) is not int or not 120 <= duration <= 86400:
                    raise ValueError("无效令牌")
            except Exception:
                raise ChannelError(
                    wechat_reason("TOKEN_UNAVAILABLE"), code="TOKEN_UNAVAILABLE", retryable=True
                ) from None
            self._token, self._expires = token, monotonic() + duration - 60
            return token

    def invalidate(self):
        with self._lock:
            self._token = None


class OfficialAccountChannel:
    """服务号模板消息；点开跳小程序预警详情。需要 alert_channel_bindings(WECHAT_OA) 的 openid。"""

    name = "WECHAT_OA"
    # 同一条发送行每次重试用同一个 client_msg_id（见 alert_delivery.send_key）。
    stable_key = True
    FIELDS = frozenset({"title", "location", "state", "value", "time"})
    CONFIG_KEYS = frozenset({"appid", "secret", "template_id", "field_map", "miniprogram"})

    def __init__(self, appid, secret, template_id, field_map, miniprogram, transport=None):
        if not isinstance(appid, str) or not re.fullmatch(r"wx[0-9a-f]{16}", appid):
            raise ValueError("服务号AppID无效")
        if not _text(secret, 256) or not _text(template_id, 200):
            raise ValueError("服务号凭据或模板无效")
        if (
            not isinstance(field_map, dict)
            or not {"title", "location"} <= set(field_map)
            or not set(field_map) <= self.FIELDS
            or any(
                not isinstance(k, str) or not re.fullmatch(r"[a-z_]{1,32}\d{1,3}", k)
                for k in field_map.values()
            )
            or len(set(field_map.values())) != len(field_map)
        ):
            raise ValueError("服务号模板必须明确映射标题和位置")
        if (
            not isinstance(miniprogram, dict)
            or not set(miniprogram) <= {"appid"}
            or not re.fullmatch(r"wx[0-9a-f]{16}", str(miniprogram.get("appid", "")))
        ):
            raise ValueError("服务号跳转小程序配置无效")
        self.appid, self.template_id = appid, template_id
        self.field_map, self.miniprogram_appid = dict(field_map), miniprogram["appid"]
        self._transport = transport or _post_json
        self._token = _StableToken(appid, secret, self._transport)

    @classmethod
    def from_environment(cls):
        path = os.environ.get("HUAI_FARM_ALERT_OA_FILE")
        if not path:
            return None
        config = _private_json(path, "服务号预警")
        if set(config) != cls.CONFIG_KEYS:
            raise ValueError("服务号预警配置字段不完整")
        return cls(**config)

    def getStableAccessToken(self):  # noqa: N802 —— 与微信接口同名，便于对照文档
        return self._token.get()

    def _binding(self, tx, user_id):
        # 绑定页写入的行带 AppID（迁移 007）：只用本服务号下的 openid；没记 AppID 的旧行照用。
        return tx.one(
            "SELECT external_id FROM farm.alert_channel_bindings WHERE organization_id=%s AND user_id=%s "
            "AND channel='WECHAT_OA' AND (appid IS NULL OR appid=%s)",
            (tx.org, user_id, self.appid),
        )

    def available(self, tx, user_id, *, now=None):
        return (True, None) if self._binding(tx, user_id) else (False, NO_OA_BINDING)

    def reserve(self, tx, user_id, *, now=None):
        found = self._binding(tx, user_id)
        if not found:
            raise ChannelUnavailable(NO_OA_BINDING)
        return {"openid": found["external_id"]}

    def _value(self, key, text):
        if key.startswith("time"):
            return str(text)
        limit = 5 if key.startswith("phrase") else 32 if key.startswith("character_string") else 20
        return _clip(text, limit)

    def send(self, target, message, *, key=None):
        return {
            "provider_message_id": self.send_to(
                target["openid"], message, page=detail_page(message), client_msg_id=key
            )
        }

    def send_to(self, openid, message, *, page, client_msg_id=None):
        """往一个 openid 发一条模板消息（点开小程序 page）；返回微信的消息编号。失败抛 ChannelError。"""
        values = {
            "title": message["title"],
            "location": message["location"],
            "state": message["state_text"],
            "value": message["value_text"],
            "time": message["time_text"],
        }
        payload = {
            "touser": openid,
            "template_id": self.template_id,
            "miniprogram": {"appid": self.miniprogram_appid, "pagepath": page},
            "data": {k: {"value": self._value(k, values[name])} for name, k in self.field_map.items()},
        }
        if client_msg_id:
            payload["client_msg_id"] = str(client_msg_id)[:64]
        token = self.getStableAccessToken()
        try:
            result = self._transport(
                "https://api.weixin.qq.com/cgi-bin/message/template/send?"
                + urlencode({"access_token": token}),
                payload,
            )
            code = result.get("errcode")
            if type(code) is not int:
                raise ValueError("无效回执")
        except (HTTPError, ValueError, AttributeError):
            # 非 200 或回执无法解析：可重试（同一 client_msg_id，微信可去重）。
            raise ChannelError(
                wechat_reason("UPSTREAM_UNAVAILABLE"), code="UPSTREAM_UNAVAILABLE", retryable=True
            ) from None
        except Exception:
            raise ChannelError(UNKNOWN_RESULT, code="SEND_RESULT_UNKNOWN", unknown=True) from None
        if code != 0:
            if code in _WECHAT_TOKEN_EXPIRED:
                self._token.invalidate()
            raw = "WECHAT_" + str(code)
            raise ChannelError(wechat_reason(raw), code=raw, retryable=code in _WECHAT_RETRYABLE)
        return str(result.get("msgid", ""))[:200] or None

    def release(self, tx, target, error):
        if error.code == "WECHAT_43004":
            # 用户取消关注：记下来，“我的 / 通知方式”据此提示先关注服务号（在收件人本人事务里）
            tx.execute(
                "UPDATE farm.alert_channel_bindings SET subscribed=false,checked_at=clock_timestamp()"
                " WHERE organization_id=%s AND user_id=%s AND channel='WECHAT_OA' AND external_id=%s",
                (tx.org, tx.actor, target["openid"]),
            )
        return None


# ---------------------------------------------------------------- 短信


def sms_sent_today(tx, now):
    """本公司当天（北京时间）已占用的短信条数：预警短信除“跳过”以外都算（含待发、发送中、失败），
    加上“发送测试提醒”发出的测试短信（M4，经 006 定义者权限计数函数，只返回条数）。"""
    local = now.astimezone(LOCAL_ZONE)
    start = datetime.combine(local.date(), time.min, LOCAL_ZONE)
    end = start + timedelta(days=1)
    return tx.one(
        "SELECT (SELECT count(*) FROM farm.alert_deliveries WHERE organization_id=%s AND channel='SMS' "
        "AND status<>'SKIPPED' AND created_at>=%s AND created_at<%s)::int"
        "+farm.alert_test_sms_used(%s,%s) AS n",
        (tx.org, start, end, start, end),
    )["n"]


class SmsChannel:
    """复用后台短信发送器（AliyunSmsSender.send_template）；通知类模板号与变量名来自私密配置。"""

    name = "SMS"
    PARAMS = frozenset({"pond", "metric", "value"})
    CONFIG_KEYS = frozenset({"template_code", "param_map", "sign_name", "daily_cap"})

    def __init__(self, sender, template_code, param_map=None, daily_cap=200):
        param_map = param_map or {name: name for name in ("pond", "metric", "value")}
        if not _text(template_code, 100):
            raise ValueError("短信模板号无效")
        if (
            not isinstance(param_map, dict)
            or not param_map
            or not set(param_map) <= self.PARAMS
            or any(
                not isinstance(v, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,31}", v)
                for v in param_map.values()
            )
            or len(set(param_map.values())) != len(param_map)
        ):
            raise ValueError("短信模板变量映射无效")
        if type(daily_cap) is not int or not 1 <= daily_cap <= 10000:
            raise ValueError("短信每日上限无效")
        self.sender, self.template_code = sender, template_code
        self.param_map, self.daily_cap = dict(param_map), daily_cap

    @classmethod
    def from_environment(cls, phone_sender):
        """HUAI_FARM_ALERT_SMS_FILE：{template_code, param_map, sign_name?, daily_cap?}；
        AccessKey 与中转地址复用已开通的后台短信配置（HUAHAI_PHONE_CONFIG_FILE）。"""
        path = os.environ.get("HUAI_FARM_ALERT_SMS_FILE")
        if not path:
            return None
        config = _private_json(path, "短信预警")
        if not {"template_code", "param_map"} <= set(config) or not set(config) <= cls.CONFIG_KEYS:
            raise ValueError("短信预警配置字段不完整")
        from huahai_iot_admin.phone_runtime import AliyunSmsSender

        if not isinstance(phone_sender, AliyunSmsSender):
            raise ValueError("短信预警需要先开通后台短信服务（HUAHAI_PHONE_CONFIG_FILE）")
        sender = phone_sender
        if config.get("sign_name"):
            sender = AliyunSmsSender(
                access_key_id=phone_sender.key_id,
                access_key_secret=phone_sender.key_secret,
                sign_name=config["sign_name"],
                template_code=config["template_code"],
                relay_private_ip=phone_sender.relay_private_ip,
            )
        return cls(sender, config["template_code"], config["param_map"], config.get("daily_cap", 200))

    def _phone(self, tx, user_id):
        row = tx.one(
            "SELECT phone FROM farm.business_users WHERE user_id=%s AND phone IS NOT NULL "
            "AND phone_verified_at IS NOT NULL",
            (user_id,),
        )
        return row["phone"] if row else None

    def available(self, tx, user_id, *, now=None):
        if not self._phone(tx, user_id):
            return False, NO_PHONE
        if sms_sent_today(tx, now or tx.one("SELECT clock_timestamp() AS t")["t"]) >= self.daily_cap:
            return False, SMS_CAP_REACHED
        return True, None

    def reserve(self, tx, user_id, *, now=None):
        phone = self._phone(tx, user_id)
        if not phone:
            raise ChannelUnavailable(NO_PHONE)
        return {"phone": phone}

    def send(self, target, message, *, key=None):
        from huahai_iot_admin.phone_auth import PhoneAuthError

        source = {"pond": message["location"], "metric": message["title"], "value": message["value_text"]}
        params = {var: _clip(source[name], 20) for name, var in self.param_map.items()}
        try:
            self.sender.send_template(
                phone=target["phone"],
                template_code=self.template_code,
                params=params,
                idempotency_key=str(key),
            )
        except PhoneAuthError as error:
            code = getattr(error, "vendor_code", None)
            if code is None and getattr(error, "retryable", False):
                # 中转/供应商非 200 或回执无法解析：可重试（3 次上限由分发器控制）。
                raise ChannelError(
                    SMS_UPSTREAM_UNAVAILABLE, code="SMS_UPSTREAM_UNAVAILABLE", retryable=True
                ) from None
            if code is None:
                raise ChannelError(UNKNOWN_RESULT, code="SMS_RESULT_UNKNOWN", unknown=True) from None
            raise ChannelError(
                f"短信发送失败（{code}）", code=code, retryable=code in _SMS_RETRYABLE
            ) from None
        except Exception:
            raise ChannelError(UNKNOWN_RESULT, code="SMS_RESULT_UNKNOWN", unknown=True) from None
        return {"provider_message_id": None}

    def release(self, tx, target, error):
        return None


# ---------------------------------------------------------------- 本机演练


class LocalTestChannel:
    """本地测试模式用：不连外网，记住发出的消息。"""

    def __init__(self, name):
        self.name, self.sent = name, []

    def remaining(self, tx, user_id):
        return 10 if _is_self(tx, user_id) else None

    def available(self, tx, user_id, *, now=None):
        return True, None

    def reserve(self, tx, user_id, *, now=None):
        return {"user_id": str(user_id)}

    def send(self, target, message, *, key=None):
        self.sent.append({"target": target, "message": dict(message), "key": key})
        return {"provider_message_id": f"local-{len(self.sent)}"}

    def release(self, tx, target, error):
        return None


def local_test_channels():
    return {name: LocalTestChannel(name) for name in CHANNELS}


def build_channels(service, *, environment=True):
    """已配置的通道；未配置的不在字典里（规划器会记“未配置”）。"""
    channels = {}
    provider = getattr(service, "alert_notification_provider", None)
    if provider is not None:
        channels["MINIAPP"] = MiniappChannel(provider)
    if environment:
        official = OfficialAccountChannel.from_environment()
        if official is not None:
            channels["WECHAT_OA"] = official
        binding = getattr(service, "phone_binding", None)
        sms = SmsChannel.from_environment(getattr(binding, "sender", None))
        if sms is not None:
            channels["SMS"] = sms
    return channels
