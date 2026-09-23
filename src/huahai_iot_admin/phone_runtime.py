"""Optional SMS production configuration; no development sender fallback."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .phone_auth import PhoneAuthError, PhoneAuthService, PostgresPhoneStore, normalize_phone
from .phone_iam import PhoneIamService, PostgresPhoneIdentityStore


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise PhoneAuthError("SMS_UNAVAILABLE")


class AliyunSmsSender:
    """Fixed vendor endpoint and bounded single attempt (no ambiguous-timeout resend)."""

    def __init__(self, *, access_key_id, access_key_secret, sign_name, template_code):
        if not all((access_key_id, access_key_secret, sign_name, template_code)):
            raise ValueError("SMS provider configuration is incomplete")
        self.key_id, self.key_secret = access_key_id, access_key_secret
        self.sign_name, self.template_code = sign_name, template_code

    def send(self, *, phone, code, idempotency_key):
        phone = normalize_phone(phone)[3:]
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
            TemplateCode=self.template_code,
            TemplateParam=json.dumps({"code": code}, separators=(",", ":")),
            OutId=idempotency_key,
        )

        def encode(value):
            return quote(str(value), safe="~")

        canonical = "&".join(encode(k) + "=" + encode(params[k]) for k in sorted(params))
        value = "POST&%2F&" + encode(canonical)
        params["Signature"] = base64.b64encode(
            hmac.new((self.key_secret + "&").encode(), value.encode(), hashlib.sha1).digest()
        ).decode()
        request = Request(
            "https://dysmsapi.aliyuncs.com/",
            data=urlencode(params).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with build_opener(_NoRedirect()).open(request, timeout=5) as response:
                result = json.loads(response.read(16384))
            if result.get("Code") != "OK":
                raise PhoneAuthError("SMS_UNAVAILABLE")
        except Exception as exc:
            raise PhoneAuthError("SMS_UNAVAILABLE") from exc


def load_phone_runtime(*, repo, connect_factory, envelope, clock, config_path=None):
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
    return PhoneIamService(repo, identity, otp, clock)
