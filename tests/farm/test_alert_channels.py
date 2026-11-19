"""预警通知通道：只用合成 HTTP/短信替身，不读真实密钥、不连微信与阿里云。"""

import json
import os
from urllib.parse import parse_qs, urlsplit

import pytest

from huahai_iot_admin.phone_auth import PhoneAuthError
from huahai_iot_farm import alert_channels as ch
from huahai_iot_farm.alert_notifications import WechatAlertProvider

OA_APPID = "wx0123456789abcdef"
MP_APPID = "wxfedcba9876543210"
MESSAGE = {
    "title": "溶解氧严重预警",
    "location": "第一基地·一号塘",
    "state_text": "无人处理",
    "value_text": "2.8mg/L（低于 3 mg/L）",
    "time_text": "2026-11-19 08:00",
    "alert_id": "11111111-1111-4111-8111-111111111111",
    "organization_id": "22222222-2222-4222-8222-222222222222",
    "unit_id": "33333333-3333-4333-8333-333333333333",
    "test": False,
}


class Transport:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def __call__(self, url, payload):
        self.calls.append((url, payload))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


TOKEN = {"access_token": "synthetic-token", "expires_in": 7200}


def official(transport, **kw):
    config = {
        "appid": OA_APPID,
        "secret": "synthetic-secret",
        "template_id": "synthetic-template",
        "field_map": {
            "title": "thing1",
            "location": "thing2",
            "state": "phrase3",
            "value": "character_string4",
            "time": "time5",
        },
        "miniprogram": {"appid": MP_APPID},
    }
    return ch.OfficialAccountChannel(**{**config, **kw}, transport=transport)


def test_official_account_uses_stable_token_and_jumps_to_alert_detail():
    transport = Transport(TOKEN, {"errcode": 0, "msgid": 4242}, {"errcode": 0, "msgid": 4243})
    channel = official(transport)
    receipt = channel.send({"openid": "oa-openid"}, MESSAGE, key="d-1")
    assert receipt == {"provider_message_id": "4242"}
    token_url, token_body = transport.calls[0]
    assert token_url == "https://api.weixin.qq.com/cgi-bin/stable_token"
    assert token_body == {
        "grant_type": "client_credential",
        "appid": OA_APPID,
        "secret": "synthetic-secret",
        "force_refresh": False,
    }
    url, payload = transport.calls[1]
    assert url.startswith("https://api.weixin.qq.com/cgi-bin/message/template/send?")
    assert parse_qs(urlsplit(url).query) == {"access_token": ["synthetic-token"]}
    assert payload["touser"] == "oa-openid" and payload["template_id"] == "synthetic-template"
    assert payload["client_msg_id"] == "d-1"
    # M2：服务号重试沿用同一个 client_msg_id（由分发器按发送行给固定键）；短信每次必须不同
    assert channel.stable_key is True and not getattr(ch.SmsChannel, "stable_key", False)
    page = payload["miniprogram"]["pagepath"]
    # 落地页必须新旧两版小程序都有：pages/aiDetection/index（新版转详情，旧版显示“请更新小程序”）
    assert payload["miniprogram"]["appid"] == MP_APPID and page.startswith("pages/aiDetection/index?")
    assert parse_qs(urlsplit(page).query) == {
        "alert_id": [MESSAGE["alert_id"]],
        "organization_id": [MESSAGE["organization_id"]],
        "unit_id": [MESSAGE["unit_id"]],
    }
    data = payload["data"]
    assert data["thing1"]["value"] == "溶解氧严重预警" and data["time5"]["value"] == "2026-11-19 08:00"
    assert data["phrase3"]["value"] == "无人处理" and len(data["character_string4"]["value"]) <= 32
    # 令牌缓存：第二条不再取令牌
    channel.send({"openid": "oa-openid"}, MESSAGE, key="d-2")
    assert [c[0].split("?")[0] for c in transport.calls].count(
        "https://api.weixin.qq.com/cgi-bin/stable_token"
    ) == 1


def test_official_account_error_classes():
    transport = Transport(TOKEN, {"errcode": 40001}, TOKEN, {"errcode": 43004}, OSError("timeout"))
    channel = official(transport)
    with pytest.raises(ch.ChannelError) as expired:
        channel.send({"openid": "o"}, MESSAGE)
    assert expired.value.retryable and not expired.value.unknown and expired.value.code == "WECHAT_40001"
    with pytest.raises(ch.ChannelError) as unfollowed:
        channel.send({"openid": "o"}, MESSAGE)  # 令牌已失效 → 重新取令牌
    assert unfollowed.value.reason == "用户未关注服务号" and not unfollowed.value.retryable
    with pytest.raises(ch.ChannelError) as unknown:
        channel.send({"openid": "o"}, MESSAGE)
    assert unknown.value.unknown and not unknown.value.retryable and unknown.value.reason == "发送结果未知"
    assert sum(1 for url, _ in transport.calls if url.endswith("/stable_token")) == 2
    broken = official(Transport(OSError("down")))
    with pytest.raises(ch.ChannelError) as no_token:
        broken.send({"openid": "o"}, MESSAGE)
    assert no_token.value.retryable and no_token.value.code == "TOKEN_UNAVAILABLE"


def test_wechat_rejected_or_unparseable_reply_is_retryable():
    """M6：微信返回非 200 或回执无法解析 → 可重试（服务号、小程序订阅都一样）；超时等仍按结果不明。"""
    from urllib.error import HTTPError

    rejected = HTTPError("https://api.weixin.qq.com/", 502, "bad gateway", {}, None)
    channel = official(Transport(TOKEN, rejected, ["not", "dict"], {"msgid": 1}, TimeoutError("t")))
    for _ in range(3):
        with pytest.raises(ch.ChannelError) as caught:
            channel.send({"openid": "o"}, MESSAGE, key="d")
        assert caught.value.retryable and not caught.value.unknown
        assert caught.value.code == "UPSTREAM_UNAVAILABLE" and caught.value.reason == "微信接口暂不可用"
    with pytest.raises(ch.ChannelError) as lost:
        channel.send({"openid": "o"}, MESSAGE, key="d")
    assert lost.value.unknown and not lost.value.retryable
    provider = WechatAlertProvider(
        appid=MP_APPID,
        app_secret="synthetic-secret",
        template_id="synthetic-template",
        field_map={"location": "thing1", "type_label": "thing2", "value": "thing3", "time": "time4"},
        transport=Transport(TOKEN, rejected, ValueError("bad json"), OSError("reset")),
    )
    mini = ch.MiniappChannel(provider)
    for _ in range(2):
        with pytest.raises(ch.ChannelError) as caught:
            mini.send({"openid": "mp", "grant_id": "g"}, MESSAGE)
        assert caught.value.retryable and caught.value.code == "UPSTREAM_UNAVAILABLE"
    with pytest.raises(ch.ChannelError) as lost:
        mini.send({"openid": "mp", "grant_id": "g"}, MESSAGE)
    assert lost.value.unknown


def test_official_account_config_is_validated():
    with pytest.raises(ValueError):
        official(Transport(), appid="not-an-appid")
    with pytest.raises(ValueError):
        official(Transport(), field_map={"value": "thing1"})  # 必须有标题和位置
    with pytest.raises(ValueError):
        official(Transport(), miniprogram={"appid": "bad"})


class Sender:
    def __init__(self, error=None):
        self.error, self.calls = error, []

    def send_template(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error


def vendor_error(code):
    error = PhoneAuthError("SMS_UNAVAILABLE")
    error.vendor_code = code
    return error


def test_sms_maps_params_by_configured_names_and_classifies_errors():
    sender = Sender()
    sms = ch.SmsChannel(sender, "SMS_ALERT", {"pond": "pond_name", "metric": "what", "value": "reading"})
    sms.send({"phone": "+8613800138000"}, MESSAGE, key="d-1-1")
    call = sender.calls[0]
    assert call["template_code"] == "SMS_ALERT" and call["idempotency_key"] == "d-1-1"
    assert call["params"] == {
        "pond_name": "第一基地·一号塘",
        "what": "溶解氧严重预警",
        "reading": "2.8mg/L（低于 3 mg/L）",
    }
    assert all(len(v) <= 20 for v in call["params"].values())
    throttled = ch.SmsChannel(Sender(vendor_error("isv.BUSINESS_LIMIT_CONTROL")), "SMS_ALERT")
    with pytest.raises(ch.ChannelError) as retry:
        throttled.send({"phone": "+8613800138000"}, MESSAGE, key="k")
    assert retry.value.retryable and "isv.BUSINESS_LIMIT_CONTROL" in retry.value.reason
    rejected = ch.SmsChannel(Sender(vendor_error("isv.MOBILE_NUMBER_ILLEGAL")), "SMS_ALERT")
    with pytest.raises(ch.ChannelError) as final:
        rejected.send({"phone": "+8613800138000"}, MESSAGE, key="k")
    assert not final.value.retryable and not final.value.unknown
    transient = vendor_error(None)
    transient.retryable = True  # 中转/供应商非 200 或回执无法解析
    upstream = ch.SmsChannel(Sender(transient), "SMS_ALERT")
    with pytest.raises(ch.ChannelError) as again:
        upstream.send({"phone": "+8613800138000"}, MESSAGE, key="k")
    assert again.value.retryable and not again.value.unknown and again.value.reason == "短信服务暂不可用"
    unknown = ch.SmsChannel(Sender(vendor_error(None)), "SMS_ALERT")
    with pytest.raises(ch.ChannelError) as ambiguous:
        unknown.send({"phone": "+8613800138000"}, MESSAGE, key="k")
    assert ambiguous.value.unknown and not ambiguous.value.retryable
    with pytest.raises(ValueError):
        ch.SmsChannel(Sender(), "SMS_ALERT", {"unknown": "x"})
    with pytest.raises(ValueError):
        ch.SmsChannel(Sender(), "SMS_ALERT", daily_cap=0)


def test_miniapp_reuses_subscription_provider_and_clips_fields():
    transport = Transport(TOKEN, {"errcode": 0, "msgid": 7}, {"errcode": 43101})
    provider = WechatAlertProvider(
        appid=MP_APPID,
        app_secret="synthetic-secret",
        template_id="synthetic-template",
        field_map={"location": "thing1", "type_label": "thing2", "value": "thing3", "time": "time4"},
        transport=transport,
    )
    channel = ch.MiniappChannel(provider)
    long = {**MESSAGE, "location": "很长很长很长很长很长的基地名字·非常长的塘名字"}
    assert channel.send({"openid": "mp-openid", "grant_id": "g"}, long) == {"provider_message_id": "7"}
    payload = transport.calls[1][1]
    assert payload["page"].startswith("pages/aiDetection/index?alert_id=")
    assert (
        payload["data"]["thing2"]["value"] == "溶解氧严重预警"
        and payload["data"]["time4"]["value"] == "2026-11-19 08:00"
    )
    assert len(payload["data"]["thing1"]["value"]) == 20 and payload["data"]["thing1"]["value"].endswith("…")
    with pytest.raises(ch.ChannelError) as refused:
        channel.send({"openid": "mp-openid", "grant_id": "g"}, MESSAGE)
    assert refused.value.code == "WECHAT_43101" and refused.value.reason == "用户拒收订阅消息"
    test_page = ch.detail_page({**MESSAGE, "alert_id": None})
    assert test_page == "pages/aiDetection/index?organization_id=" + MESSAGE["organization_id"]


def test_notification_page_exists_in_old_and_new_miniapp():
    # 旧版小程序（9924479）没有 pages/alerts/*；两版都有的只有 pages/aiDetection/index
    assert ch.NOTIFICATION_PAGE == "pages/aiDetection/index"
    # 设备预警没有塘口：不带 unit_id（新版只需要 alert_id + organization_id）
    page = ch.detail_page({**MESSAGE, "unit_id": None})
    assert parse_qs(urlsplit(page).query) == {
        "alert_id": [MESSAGE["alert_id"]],
        "organization_id": [MESSAGE["organization_id"]],
    }


def test_unconfigured_channels_are_absent(monkeypatch, tmp_path):
    monkeypatch.delenv("HUAI_FARM_ALERT_OA_FILE", raising=False)
    monkeypatch.delenv("HUAI_FARM_ALERT_SMS_FILE", raising=False)

    class Service:
        alert_notification_provider = None
        phone_binding = None

    assert ch.build_channels(Service()) == {}
    assert ch.OfficialAccountChannel.from_environment() is None
    assert ch.SmsChannel.from_environment(None) is None
    # 配置了文件却没有私密权限：直接报错，不悄悄降级
    loose = tmp_path / "oa.json"
    loose.write_text(json.dumps({"appid": OA_APPID}))
    os.chmod(loose, 0o644)
    monkeypatch.setenv("HUAI_FARM_ALERT_OA_FILE", str(loose))
    with pytest.raises(ValueError, match="私密"):
        ch.OfficialAccountChannel.from_environment()
    # 短信预警必须复用已开通的后台短信配置
    sms_file = tmp_path / "sms.json"
    sms_file.write_text(json.dumps({"template_code": "SMS_X", "param_map": {"pond": "p"}}))
    os.chmod(sms_file, 0o600)
    monkeypatch.setenv("HUAI_FARM_ALERT_SMS_FILE", str(sms_file))
    with pytest.raises(ValueError, match="短信"):
        ch.SmsChannel.from_environment(None)


def test_configured_files_build_channels(monkeypatch, tmp_path):
    from huahai_iot_admin.phone_runtime import AliyunSmsSender

    oa = tmp_path / "oa.json"
    oa.write_text(
        json.dumps(
            {
                "appid": OA_APPID,
                "secret": "synthetic-secret",
                "template_id": "synthetic-template",
                "field_map": {"title": "thing1", "location": "thing2"},
                "miniprogram": {"appid": MP_APPID},
            }
        )
    )
    sms = tmp_path / "sms.json"
    sms.write_text(
        json.dumps(
            {
                "template_code": "SMS_X",
                "param_map": {"pond": "p", "value": "v"},
                "sign_name": "合成签名",
                "daily_cap": 50,
            }
        )
    )
    for path in (oa, sms):
        os.chmod(path, 0o600)
    monkeypatch.setenv("HUAI_FARM_ALERT_OA_FILE", str(oa))
    monkeypatch.setenv("HUAI_FARM_ALERT_SMS_FILE", str(sms))

    class Binding:
        sender = AliyunSmsSender(
            access_key_id="id", access_key_secret="secret", sign_name="登录签名", template_code="SMS_LOGIN"
        )

    class Service:
        alert_notification_provider = None
        phone_binding = Binding()

    built = ch.build_channels(Service())
    assert set(built) == {"WECHAT_OA", "SMS"}
    assert built["SMS"].daily_cap == 50 and built["SMS"].sender.sign_name == "合成签名"
    assert built["SMS"].sender.key_id == "id" and built["SMS"].template_code == "SMS_X"
    assert ch.build_channels(Service(), environment=False) == {}
