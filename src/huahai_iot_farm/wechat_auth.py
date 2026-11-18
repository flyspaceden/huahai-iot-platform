"""服务端微信登录交换；仅接收临时 code，不保留微信会话密钥。"""

import json
import re
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from huahai_iot.controlled_https_proxy import controlled_https_proxy_handler

from .repository import FarmError

ENDPOINT = "https://api.weixin.qq.com/sns/jscode2session"
MAX_BYTES = 65536


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request_json(url, *, timeout):
    request = Request(url, headers={"Accept": "application/json"})
    with build_opener(controlled_https_proxy_handler(), _NoRedirect()).open(request, timeout=timeout) as response:
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("微信响应过大")
    return json.loads(raw)


def _text(value, limit):
    return (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and value.isascii()
        and value.isprintable()
        and not any(character.isspace() for character in value)
    )


class WechatCodeExchange:
    def __init__(self, *, appid, app_secret, transport=None):
        if not isinstance(appid, str) or not re.fullmatch(r"wx[0-9a-f]{16}", appid):
            raise ValueError("微信 AppID 配置无效")
        if not _text(app_secret, 256):
            raise ValueError("微信服务端凭据配置无效")
        self._appid, self._secret = appid, app_secret
        self._transport = transport or _request_json

    def __call__(self, code):
        if not _text(code, 512):
            raise FarmError("AUTH_REQUIRED", "微信登录凭据无效，请重新点击微信登录", 401)
        query = urlencode(
            {
                "appid": self._appid,
                "secret": self._secret,
                "js_code": code,
                "grant_type": "authorization_code",
            }
        )
        try:
            payload = self._transport(ENDPOINT + "?" + query, timeout=8)
        except Exception:
            # 外部异常可能含完整请求地址及凭据，不能进入响应、日志或异常链。
            raise FarmError(
                "WECHAT_AUTH_UNAVAILABLE", "微信登录服务暂不可用，请稍后重新点击微信登录", 503
            ) from None
        if not isinstance(payload, dict):
            raise FarmError("WECHAT_AUTH_UNAVAILABLE", "微信登录响应无效，请重新点击微信登录", 503)
        error = payload.get("errcode", 0)
        if isinstance(error, bool) or not isinstance(error, int):
            raise FarmError("WECHAT_AUTH_UNAVAILABLE", "微信登录响应无效，请重新点击微信登录", 503)
        if error in {40029, 40163}:
            raise FarmError("AUTH_REQUIRED", "微信登录凭据已失效，请重新点击微信登录", 401)
        if error == 45011:
            raise FarmError("WECHAT_RATE_LIMITED", "微信登录过于频繁，请稍后重新点击微信登录", 429)
        if error:
            raise FarmError("WECHAT_AUTH_UNAVAILABLE", "微信登录暂不可用，请联系管理员核对登录配置", 503)
        if (
            not _text(payload.get("openid"), 200)
            or not _text(payload.get("session_key"), 512)
            or ("unionid" in payload and not _text(payload["unionid"], 200))
        ):
            raise FarmError("WECHAT_AUTH_UNAVAILABLE", "微信登录响应无效，请重新点击微信登录", 503)
        return {
            "appid": self._appid,
            "openid": payload["openid"],
            **({"unionid": payload["unionid"]} if "unionid" in payload else {}),
        }
