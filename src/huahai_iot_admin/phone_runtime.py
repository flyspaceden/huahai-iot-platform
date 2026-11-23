"""Optional SMS production configuration; no development sender fallback."""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import socket
import ssl
import stat
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .phone_auth import PhoneAuthError, PhoneAuthService, PostgresPhoneStore, normalize_phone
from .phone_iam import PhoneIamService, PostgresPhoneIdentityStore

_SMS_RELAY_HOST = "huahainongke.com"
_SMS_RELAY_PATH = "/internal/huahai-sms/send"
_SMS_RELAY_NETWORK = ipaddress.ip_network("172.17.228.0/24")


class _UpstreamRejected(PhoneAuthError):
    """短信中转/供应商返回非 200：请求被挡在发送之前，可确定没有送达。"""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise PhoneAuthError("SMS_UNAVAILABLE")


class _PrivateSmsRelayConnection(http.client.HTTPSConnection):
    """Pin the private ECS address while verifying the website TLS hostname."""

    def __init__(self, private_ip: str):
        super().__init__(_SMS_RELAY_HOST, timeout=5, context=ssl.create_default_context())
        self.private_ip = private_ip

    def connect(self):
        raw = socket.create_connection((self.private_ip, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


class AliyunSmsSender:
    """Fixed vendor endpoint and bounded single attempt (no ambiguous-timeout resend)."""

    def __init__(
        self, *, access_key_id, access_key_secret, sign_name, template_code, relay_private_ip=None
    ):
        if not all((access_key_id, access_key_secret, sign_name, template_code)):
            raise ValueError("SMS provider configuration is incomplete")
        if relay_private_ip is not None:
            if not isinstance(relay_private_ip, str):
                raise ValueError("SMS relay address is invalid")
            try:
                address = ipaddress.ip_address(relay_private_ip)
            except ValueError as exc:
                raise ValueError("SMS relay address is invalid") from exc
            if address not in _SMS_RELAY_NETWORK:
                raise ValueError("SMS relay address is outside the private ECS network")
        self.key_id, self.key_secret = access_key_id, access_key_secret
        self.sign_name, self.template_code = sign_name, template_code
        self.relay_private_ip = relay_private_ip

    def _post(self, body: bytes) -> dict:
        if self.relay_private_ip is not None:
            connection = _PrivateSmsRelayConnection(self.relay_private_ip)
            try:
                connection.request(
                    "POST",
                    _SMS_RELAY_PATH,
                    body=body,
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
                response = connection.getresponse()
                payload = response.read(16385)
                if response.status != 200 or len(payload) > 16384:
                    raise _UpstreamRejected("SMS_UNAVAILABLE")
                return json.loads(payload)
            finally:
                connection.close()
        request = Request(
            "https://dysmsapi.aliyuncs.com/",
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with build_opener(_NoRedirect()).open(request, timeout=5) as response:
            return json.loads(response.read(16384))

    def send(self, *, phone, code, idempotency_key):
        self.send_template(
            phone=phone, template_code=self.template_code, params={"code": code}, idempotency_key=idempotency_key
        )

    def send_template(self, *, phone, template_code, params, idempotency_key):
        """按指定模板发送；供应商明确拒绝时异常带 vendor_code。
        vendor_code 为 None 时再看 retryable：中转/供应商返回非 200 或回执无法解析 → True
        （调用方可在次数上限内重试）；连接超时等其余网络错误 → False（结果不明，不重发）。
        异常类型与消息对登录验证码路径不变。"""
        phone = normalize_phone(phone)[3:]
        template_params = params
        params = dict(
            AccessKeyId=self.key_id,
            Action="SendSms",
            Format="JSON",
            Version="2017-05-25",
            SignatureMethod="HMAC-SHA1",
            SignatureVersion="1.0",
            SignatureNonce=idempotency_key,
            Timestamp=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            PhoneNumbers=phone,
            SignName=self.sign_name,
            TemplateCode=template_code,
            TemplateParam=json.dumps(template_params, separators=(",", ":")),
            OutId=idempotency_key,
        )

        def encode(value):
            return quote(str(value), safe="~")

        canonical = "&".join(encode(k) + "=" + encode(params[k]) for k in sorted(params))
        value = "POST&%2F&" + encode(canonical)
        params["Signature"] = base64.b64encode(
            hmac.new((self.key_secret + "&").encode(), value.encode(), hashlib.sha1).digest()
        ).decode()
        vendor_code = None
        try:
            result = self._post(urlencode(params).encode())
            if not isinstance(result, dict):
                raise ValueError("invalid SMS response")
            if result.get("Code") != "OK":
                code = result.get("Code")
                vendor_code = code[:100] if isinstance(code, str) and code else "UNKNOWN"
                raise PhoneAuthError("SMS_UNAVAILABLE")
        except Exception as exc:
            error = PhoneAuthError("SMS_UNAVAILABLE")
            error.vendor_code = vendor_code
            rejected = isinstance(exc, (_UpstreamRejected, HTTPError, ValueError))
            error.retryable = vendor_code is None and rejected
            raise error from exc


def load_phone_runtime(*, repo, connect_factory, envelope, clock, config_path=None, require_mfa=True):
    """Explicit protected file opt-in. Return None when provider is not configured."""
    path = config_path or os.environ.get("HUAHAI_PHONE_CONFIG_FILE")
    if not path:
        return None
    fd = os.open(Path(path), os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise ValueError("SMS configuration requires owner-only regular file")
        with os.fdopen(fd, "r") as stream:
            fd = -1
            config = json.load(stream)
    finally:
        if fd >= 0:
            os.close(fd)
    if config.get("provider") != "aliyun":
        raise ValueError("unsupported SMS provider")
    secret = base64.b64decode(config["hmac_secret_base64"], validate=True)
    sender = AliyunSmsSender(**config["aliyun"])
    otp = PhoneAuthService(PostgresPhoneStore(connect_factory), sender, secret)
    identity = PostgresPhoneIdentityStore(connect_factory, envelope, repo)
    return PhoneIamService(repo, identity, otp, clock, require_mfa=require_mfa)
