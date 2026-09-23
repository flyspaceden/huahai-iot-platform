"""The private relay keeps TLS identity and SMS destination fixed."""

from urllib.parse import parse_qs

import pytest

from huahai_iot_admin import phone_runtime
from huahai_iot_admin.phone_auth import PhoneAuthError


def test_private_relay_uses_website_certificate_hostname(monkeypatch):
    calls = {}

    class RawSocket:
        def close(self):
            calls["closed"] = True

    raw = RawSocket()

    class Context:
        def wrap_socket(self, sock, *, server_hostname):
            calls["tls_name"] = server_hostname
            calls["raw_socket"] = sock
            return sock

    monkeypatch.setattr(phone_runtime.ssl, "create_default_context", Context)
    monkeypatch.setattr(
        phone_runtime.socket,
        "create_connection",
        lambda address, timeout: calls.update(address=address, timeout=timeout) or raw,
    )
    connection = phone_runtime._PrivateSmsRelayConnection("172.17.228.114")
    connection.connect()
    assert calls["address"] == ("172.17.228.114", 443)
    assert calls["tls_name"] == "huahainongke.com"
    assert calls["raw_socket"] is raw
    assert calls["timeout"] == 5


def test_send_uses_only_the_fixed_relay_path_and_preserves_vendor_signature(monkeypatch):
    calls = []

    class Response:
        status = 200

        def read(self, size):
            assert size == 16385
            return b'{"Code":"OK"}'

    class Connection:
        def __init__(self, address):
            assert address == "172.17.228.114"

        def request(self, method, path, *, body, headers):
            calls.append((method, path, parse_qs(body.decode()), headers))

        def getresponse(self):
            return Response()

        def close(self):
            calls.append("closed")

    monkeypatch.setattr(phone_runtime, "_PrivateSmsRelayConnection", Connection)
    sender = phone_runtime.AliyunSmsSender(
        access_key_id="test-id",
        access_key_secret="test-secret",
        sign_name="深圳华海农业科技集团",
        template_code="SMS_512630113",
        relay_private_ip="172.17.228.114",
    )
    sender.send(phone="+8613800138000", code="123456", idempotency_key="test-nonce")
    method, path, fields, headers = calls[0]
    assert (method, path) == ("POST", "/internal/huahai-sms/send")
    assert fields["Action"] == ["SendSms"]
    assert fields["PhoneNumbers"] == ["13800138000"]
    assert fields["TemplateCode"] == ["SMS_512630113"]
    assert fields["SignatureNonce"] == ["test-nonce"]
    assert len(fields["Signature"][0]) > 20
    assert headers == {"Content-Type": "application/x-www-form-urlencoded"}
    assert calls == [calls[0], "closed"]


def test_relay_rejects_public_target_and_does_not_retry_bad_gateway(monkeypatch):
    with pytest.raises(ValueError, match="private ECS network"):
        phone_runtime.AliyunSmsSender(
            access_key_id="id", access_key_secret="secret", sign_name="sign",
            template_code="template", relay_private_ip="8.8.8.8",
        )

    calls = []

    class Response:
        status = 502

        def read(self, _size):
            return b"upstream unavailable"

    class Connection:
        def __init__(self, _address):
            calls.append("opened")

        def request(self, *_args, **_kwargs):
            calls.append("sent")

        def getresponse(self):
            return Response()

        def close(self):
            calls.append("closed")

    monkeypatch.setattr(phone_runtime, "_PrivateSmsRelayConnection", Connection)
    sender = phone_runtime.AliyunSmsSender(
        access_key_id="id", access_key_secret="secret", sign_name="sign",
        template_code="template", relay_private_ip="172.17.228.114",
    )
    with pytest.raises(PhoneAuthError, match="SMS_UNAVAILABLE"):
        sender.send(phone="13800138000", code="123456", idempotency_key="one-attempt")
    assert calls == ["opened", "sent", "closed"]
