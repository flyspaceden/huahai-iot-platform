"""受控CONNECT边界的纯测试；供应商传输全部替身，不读取真实凭据。"""

import io
import json
import ssl
from urllib.error import URLError
from urllib.request import HTTPSHandler, ProxyHandler, Request
from uuid import uuid4

import pytest

from huahai_iot.controlled_https_proxy import controlled_https_proxy_handler
from huahai_iot_farm import alert_notifications, pond_map_provider, tencent_weather, wechat_auth
from huahai_iot_farm.repository import FarmError

PROXY = "http://172.17.228.114:18890"
SECRET = "synthetic-never-sent-secret"


@pytest.fixture(autouse=True)
def no_implicit_proxy(monkeypatch):
    monkeypatch.delenv("HUAI_CONTROLLED_HTTPS_PROXY_URL", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://unrelated.invalid:3128")
    monkeypatch.setenv("HTTP_PROXY", "http://unrelated.invalid:3128")
    monkeypatch.setenv("NO_PROXY", "*")


def test_default_direct_mode_ignores_generic_proxy_environment():
    handler = controlled_https_proxy_handler()
    assert isinstance(handler, ProxyHandler) and handler.proxies == {}


def test_new_private_instance_port_is_configuration_not_business_code(monkeypatch):
    monkeypatch.setenv("HUAI_CONTROLLED_HTTPS_PROXY_URL", "http://172.17.228.114:18891")
    handler = controlled_https_proxy_handler()
    request = Request("https://apis.map.qq.com/ws/weather/v1/")
    handler.proxy_open(request, handler.proxies["https"], "https")
    assert request.host == "172.17.228.114:18891" and request._tunnel_host == "apis.map.qq.com"


@pytest.mark.parametrize("value", [
    "http://8.8.8.8:18890", "http://127.0.0.1:18890", "http://169.254.169.254:80",
    "http://0.0.0.0:18890", "http://192.0.2.1:18890", "http://[::1]:18890",
    "http://proxy.internal:18890", "https://172.17.228.114:18890", "socks5://172.17.228.114:18890",
    "http://172.17.228.114", "http://172.17.228.114:0", "http://172.17.228.114:65536",
    "http://user:" + SECRET + "@172.17.228.114:18890", "http://@172.17.228.114:18890",
    PROXY + "/path", PROXY + "?key=" + SECRET, PROXY + "?", PROXY + "#fragment", PROXY + "#",
    PROXY + " ", "\t" + PROXY, PROXY.replace("172.17", "172.017"),
])
def test_invalid_proxy_never_falls_back_or_discloses_input(monkeypatch, value):
    monkeypatch.setenv("HUAI_CONTROLLED_HTTPS_PROXY_URL", value)
    with pytest.raises(ValueError, match="受控HTTPS代理配置无效") as caught:
        controlled_https_proxy_handler()
    assert SECRET not in str(caught.value) and value not in str(caught.value)


@pytest.mark.parametrize("host", ["apis.map.qq.com", "api.weixin.qq.com", "dashscope.aliyuncs.com"])
def test_explicit_proxy_keeps_original_vendor_tunnel_and_ignores_no_proxy(monkeypatch, host):
    monkeypatch.setenv("HUAI_CONTROLLED_HTTPS_PROXY_URL", PROXY + "/")
    handler = controlled_https_proxy_handler()
    original = "https://" + host + "/fixed-api?key=" + SECRET
    request = Request(original, headers={"Authorization": "Bearer " + SECRET})
    assert handler.proxies == {"https": PROXY}
    handler.proxy_open(request, PROXY, "https")
    handler.proxy_open(request, PROXY, "https")
    assert request.full_url == original and request.type == "https"
    assert request._tunnel_host == host and request.host == "172.17.228.114:18890"
    assert request.get_header("Authorization") == "Bearer " + SECRET
    assert not any(name.lower() == "proxy-authorization" for name, _ in request.header_items())


@pytest.mark.parametrize("url", [
    "https://unapproved.invalid/", "https://api.weixin.qq.com.unapproved.invalid/",
    "https://api.weixin.qq.com:444/", "https://" + SECRET + "@api.weixin.qq.com/",
    "http://api.weixin.qq.com/",
])
def test_configured_proxy_cannot_become_general_connect_or_plaintext(monkeypatch, url):
    monkeypatch.setenv("HUAI_CONTROLLED_HTTPS_PROXY_URL", PROXY)
    handler = controlled_https_proxy_handler()
    request = Request(url)
    with pytest.raises(ValueError):
        if request.type == "http":
            handler.http_open(request)
        else:
            handler.proxy_open(request, PROXY, "https")
    assert request._tunnel_host is None


def test_proxy_authentication_header_is_not_sent_to_edge(monkeypatch):
    monkeypatch.setenv("HUAI_CONTROLLED_HTTPS_PROXY_URL", PROXY)
    request = Request("https://api.weixin.qq.com/", headers={"Proxy-Authorization": SECRET})
    with pytest.raises(ValueError) as caught:
        controlled_https_proxy_handler().proxy_open(request, PROXY, "https")
    assert SECRET not in str(caught.value) and request._tunnel_host is None


def fake_opener(monkeypatch, module, reply, calls):
    def build(*handlers):
        proxy = next(handler for handler in handlers if isinstance(handler, ProxyHandler))
        assert proxy.proxies == {"https": PROXY}
        redirect = next(handler for handler in handlers if isinstance(handler, module._NoRedirect))
        assert redirect.redirect_request(None, None, 302, "", {}, "https://unapproved.invalid") is None
        tls = next((handler for handler in handlers if isinstance(handler, HTTPSHandler)), None)
        if tls is not None:
            assert tls._context.verify_mode == ssl.CERT_REQUIRED and tls._context.check_hostname

        class Opener:
            def open(self, request, timeout):
                original = request.full_url
                proxy.proxy_open(request, PROXY, "https")
                assert request.full_url == original and request.type == "https"
                calls.append((original, timeout))
                return io.BytesIO(reply(request))

        return Opener()

    monkeypatch.setattr(module, "build_opener", build)


@pytest.mark.parametrize("module,endpoint", [
    (tencent_weather, "https://apis.map.qq.com/ws/weather/v1/?key=" + SECRET),
    (wechat_auth, "https://api.weixin.qq.com/sns/jscode2session?secret=" + SECRET),
    (alert_notifications, "https://api.weixin.qq.com/cgi-bin/stable_token"),
    (pond_map_provider, "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"),
])
def test_callers_share_controlled_proxy_without_changing_url_guards_or_timeout(monkeypatch, module, endpoint):
    monkeypatch.setenv("HUAI_CONTROLLED_HTTPS_PROXY_URL", PROXY)
    calls = []
    fake_opener(monkeypatch, module, lambda request: b"{}", calls)
    if module is pond_map_provider:
        assert module.bounded_https(endpoint, SECRET, b"{}", 10) == b"{}"
    elif module is alert_notifications:
        assert module._post_json(endpoint, {}) == {}
    else:
        assert module._request_json(endpoint, timeout=8) == {}
    assert calls == [(endpoint, 10 if module is pond_map_provider else 8)]


def test_login_and_model_unknown_requests_are_not_retried_after_proxy_handoff(monkeypatch):
    monkeypatch.setenv("HUAI_CONTROLLED_HTTPS_PROXY_URL", PROXY)

    def fail(_request):
        raise URLError(TimeoutError(SECRET))

    calls = []
    fake_opener(monkeypatch, wechat_auth, fail, calls)
    exchange = wechat_auth.WechatCodeExchange(appid="wx0000000000000000", app_secret=SECRET)
    with pytest.raises(FarmError) as caught:
        exchange("synthetic-code")
    assert len(calls) == 1 and caught.value.code == "WECHAT_AUTH_UNAVAILABLE"
    assert SECRET not in str(caught.value)
    calls.clear()
    fake_opener(monkeypatch, pond_map_provider, fail, calls)
    with pytest.raises(pond_map_provider.PondMapProviderError) as caught:
        pond_map_provider.bounded_https("https://dashscope.aliyuncs.com/api", SECRET, b"{}", 10)
    assert len(calls) == 1 and caught.value.attempt_started
    assert SECRET not in str(caught.value)


def test_notification_unknown_result_does_not_send_again_through_proxy(monkeypatch):
    monkeypatch.setenv("HUAI_CONTROLLED_HTTPS_PROXY_URL", PROXY)
    calls = []

    def reply(request):
        if "stable_token" in request.full_url:
            return json.dumps({"access_token": "synthetic-token", "expires_in": 7200}).encode()
        raise TimeoutError(SECRET)

    fake_opener(monkeypatch, alert_notifications, reply, calls)
    provider = alert_notifications.WechatAlertProvider(
        appid="wx0000000000000000", app_secret=SECRET, template_id="synthetic-template",
        field_map={"location": "thing1", "type_label": "thing2", "value": "thing3", "time": "time4"},
    )
    sample = {"unit_id": str(uuid4()), "organization_id": str(uuid4()), "test_only": False,
              "source_type": "DEVICE", "base_name": "合成基地", "pond_code": "1", "type_label": "合成预警",
              "value": "4", "triggered_at": "2026-11-07T00:00:00+08:00"}
    with pytest.raises(alert_notifications.WechatDeliveryError) as caught:
        provider.send(openid="synthetic-openid", event=sample)
    assert len(calls) == 2 and caught.value.unknown and not caught.value.retryable
    assert SECRET not in str(caught.value)


def test_lab_and_report_reuse_the_same_bounded_transport():
    from huahai_iot_farm import lab_document_provider, quality_report_llm

    assert lab_document_provider.bounded_https is pond_map_provider.bounded_https
    assert quality_report_llm.bounded_https is pond_map_provider.bounded_https
