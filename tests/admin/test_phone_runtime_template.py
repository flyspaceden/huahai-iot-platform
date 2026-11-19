"""短信发送器抽出 send_template 后，验证码 send 生成的签名参数必须与改动前逐字相同。"""

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime
from urllib.parse import parse_qs, quote

import pytest

from huahai_iot_admin import phone_runtime
from huahai_iot_admin.phone_auth import PhoneAuthError

FIXED = datetime(2026, 11, 19, 1, 2, 3, tzinfo=UTC)


class _FixedClock:
    @staticmethod
    def now(tz=None):
        return FIXED


def _sender():
    return phone_runtime.AliyunSmsSender(
        access_key_id="test-id",
        access_key_secret="test-secret",
        sign_name="测试签名",
        template_code="SMS_TEST_CODE",
    )


def _legacy_signed(*, key_id, key_secret, sign_name, template_code, phone, code, nonce):
    """改动前 send 的参数与签名算法（逐行照抄），作为对照。"""
    params = dict(
        AccessKeyId=key_id,
        Action="SendSms",
        Format="JSON",
        Version="2017-05-25",
        SignatureMethod="HMAC-SHA1",
        SignatureVersion="1.0",
        SignatureNonce=nonce,
        Timestamp=FIXED.strftime("%Y-%m-%dT%H:%M:%SZ"),
        PhoneNumbers=phone,
        SignName=sign_name,
        TemplateCode=template_code,
        TemplateParam=json.dumps({"code": code}, separators=(",", ":")),
        OutId=nonce,
    )

    def encode(value):
        return quote(str(value), safe="~")

    canonical = "&".join(encode(k) + "=" + encode(params[k]) for k in sorted(params))
    value = "POST&%2F&" + encode(canonical)
    params["Signature"] = base64.b64encode(
        hmac.new((key_secret + "&").encode(), value.encode(), hashlib.sha1).digest()
    ).decode()
    return params


def _capture(monkeypatch, sender, reply=b'{"Code":"OK"}'):
    sent = []
    monkeypatch.setattr(phone_runtime, "datetime", _FixedClock)
    monkeypatch.setattr(sender, "_post", lambda body: sent.append(body) or json.loads(reply))
    return sent


def test_phone_runtime_send_unchanged(monkeypatch):
    sender = _sender()
    sent = _capture(monkeypatch, sender)
    sender.send(phone="+8613800138000", code="123456", idempotency_key="nonce-1")
    got = {k: v[0] for k, v in parse_qs(sent[0].decode()).items()}
    assert got == _legacy_signed(
        key_id="test-id",
        key_secret="test-secret",
        sign_name="测试签名",
        template_code="SMS_TEST_CODE",
        phone="13800138000",
        code="123456",
        nonce="nonce-1",
    )


def test_send_template_uses_given_template_and_params(monkeypatch):
    sender = _sender()
    sent = _capture(monkeypatch, sender)
    sender.send_template(
        phone="13800138000",
        template_code="SMS_ALERT_CODE",
        params={"pond": "一号塘", "metric": "溶解氧"},
        idempotency_key="nonce-2",
    )
    got = {k: v[0] for k, v in parse_qs(sent[0].decode()).items()}
    assert got["TemplateCode"] == "SMS_ALERT_CODE" and got["PhoneNumbers"] == "13800138000"
    assert json.loads(got["TemplateParam"]) == {"pond": "一号塘", "metric": "溶解氧"}
    assert got["SignatureNonce"] == got["OutId"] == "nonce-2" and got["SignName"] == "测试签名"


def test_send_template_vendor_rejection_keeps_error_and_exposes_code(monkeypatch):
    sender = _sender()
    _capture(monkeypatch, sender, b'{"Code":"isv.BUSINESS_LIMIT_CONTROL"}')
    with pytest.raises(PhoneAuthError, match="SMS_UNAVAILABLE") as failed:
        sender.send_template(phone="13800138000", template_code="T", params={}, idempotency_key="n")
    assert failed.value.vendor_code == "isv.BUSINESS_LIMIT_CONTROL"
    monkeypatch.setattr(sender, "_post", lambda body: (_ for _ in ()).throw(OSError("timeout")))
    with pytest.raises(PhoneAuthError, match="SMS_UNAVAILABLE") as unknown:
        sender.send(phone="13800138000", code="1", idempotency_key="n2")
    assert unknown.value.vendor_code is None
