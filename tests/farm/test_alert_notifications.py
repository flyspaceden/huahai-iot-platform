"""微信通知仅合成HTTP边界替身；不读取真实密钥、不调用微信。"""

from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

from huahai_iot_farm.alert_notifications import (
    AlertMute,
    SubscriptionSave,
    WechatAlertProvider,
    WechatDeliveryError,
    dispatch_once,
)

APPID = "wx3532523752fe7543"
SECRET = "synthetic-alert-secret"
TOKEN = "synthetic-alert-token"
FIELDS = {"location": "thing1", "type_label": "thing2", "value": "thing3", "time": "time4"}


def event(**updates):
    return {
        "unit_id": str(uuid4()),
        "organization_id": str(uuid4()),
        "test_only": False,
        "source_type": "DEVICE",
        "base_name": "第一基地",
        "pond_code": "34",
        "type_label": "溶氧偏低",
        "value": "2.1",
        "triggered_at": "2026-10-19T00:00:00+08:00",
        **updates,
    }


def provider(transport, **updates):
    return WechatAlertProvider(
        appid=APPID,
        app_secret=SECRET,
        template_id="synthetic-template",
        field_map=FIELDS,
        transport=transport,
        **updates,
    )


def test_location_type_and_company_deep_link_use_official_endpoint_and_cached_token():
    calls = []

    def transport(url, body):
        calls.append((url, body))
        return (
            {"access_token": TOKEN, "expires_in": 7200}
            if "stable_token" in url
            else {"errcode": 0, "msgid": 12}
        )

    adapter, sample = provider(transport), event()
    assert adapter.send(openid="synthetic-openid", event=sample)["status"] == "ACCEPTED"
    adapter.send(openid="synthetic-openid", event=sample)
    assert len(calls) == 3
    assert calls[0] == (
        "https://api.weixin.qq.com/cgi-bin/stable_token",
        {"grant_type": "client_credential", "appid": APPID, "secret": SECRET, "force_refresh": False},
    )
    address, payload = calls[1]
    assert address.startswith("https://api.weixin.qq.com/cgi-bin/message/subscribe/send?")
    assert payload["data"]["thing1"]["value"] == "第一基地 · 34号塘"
    assert payload["data"]["thing2"]["value"] == "溶氧偏低"
    assert payload["data"]["thing3"]["value"] == "2.1"
    assert payload["data"]["time4"]["value"] == "2026-10-19 00:00"
    assert sample["unit_id"] in payload["page"] and sample["organization_id"] in payload["page"]
    assert payload["miniprogram_state"] == "developer"
    assert SECRET not in str(calls[1]) and SECRET not in str(calls[2])


@pytest.mark.parametrize(
    "changes",
    [{"test_only": True}, {"source_type": "TEST_GENERATOR"}, {"source_type": "MANUAL"}, {"test_only": None}],
)
def test_simulation_and_unproved_source_never_reach_network(changes):
    def network(*_):
        pytest.fail("不应外发")

    with pytest.raises(WechatDeliveryError, match="TEST_OR_UNVERIFIED"):
        provider(network).send(openid="synthetic-openid", event=event(**changes))


def test_send_timeout_is_unknown_and_never_automatically_retried():
    calls = []

    def transport(url, body):
        calls.append(url)
        if "stable_token" in url:
            return {"access_token": TOKEN, "expires_in": 7200}
        raise TimeoutError(url + SECRET)

    with pytest.raises(WechatDeliveryError) as caught:
        provider(transport).send(openid="synthetic-openid", event=event())
    assert caught.value.unknown and not caught.value.retryable
    assert SECRET not in str(caught.value) and TOKEN not in str(caught.value)
    assert len(calls) == 2


@pytest.mark.parametrize("code,retryable", [(43101, False), (40003, False), (45009, True), (40001, True)])
def test_provider_rejection_is_not_delivery_or_user_read(code, retryable):
    def transport(url, body):
        return {"access_token": TOKEN, "expires_in": 7200} if "stable_token" in url else {"errcode": code}

    with pytest.raises(WechatDeliveryError) as caught:
        provider(transport).send(openid="synthetic-openid", event=event())
    assert caught.value.reason == "WECHAT_" + str(code)
    assert caught.value.retryable is retryable and not caught.value.unknown


def test_token_failure_is_sanitized_and_does_not_send():
    def transport(url, body):
        raise ValueError(SECRET)

    with pytest.raises(WechatDeliveryError) as caught:
        provider(transport).send(openid="synthetic-openid", event=event())
    assert caught.value.reason == "TOKEN_UNAVAILABLE" and caught.value.retryable
    assert SECRET not in str(caught.value)


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"base_name": "thing1"},
        {"base_name": [], "pond_code": "thing2", "type_label": "thing3"},
        {"base_name": "thing1", "pond_code": "thing1", "type_label": "thing3"},
        {"base_name": "time1", "pond_code": "thing2", "type_label": "thing3"},
    ],
)
def test_unconfigured_or_wrong_template_is_rejected(fields):
    with pytest.raises(ValueError):
        WechatAlertProvider(appid=APPID, app_secret=SECRET, template_id="synthetic", field_map=fields)


def test_missing_configuration_never_runs_worker_or_network():
    class Service:
        alert_notification_provider = None

        def run(self, *_):
            pytest.fail("没有渠道配置时不应处理发件箱")

    assert dispatch_once(Service(), {}, str(uuid4()), now=datetime.now(UTC)) == {
        "state": "NOT_CONFIGURED",
        "attempted": 0,
        "sent": 0,
    }


def test_public_inputs_do_not_accept_openid_other_user_or_event_resolution():
    for extra in ({"user_id": str(uuid4())}, {"openid": "someone-else"}, {"status": "RECOVERED"}):
        with pytest.raises(ValueError):
            AlertMute(client_command_id=uuid4(), notification_generation=1, **extra)
    with pytest.raises(ValueError):
        SubscriptionSave(client_command_id=uuid4(), template_results={"synthetic": "acceptWithAudio"})
    assert AlertMute(client_command_id=uuid4(), notification_generation=2).notification_generation == 2


def test_long_location_preserves_pond_code_and_recovery_suffix():
    calls = []

    def transport(url, body):
        calls.append(body)
        return {"access_token": TOKEN, "expires_in": 7200} if "stable_token" in url else {"errcode": 0}

    sample = event(
        base_name="很长的第一基地名称" * 4, type_label="曾发生溶解氧指标持续低于下限的严重异常，现已恢复"
    )
    provider(transport).send(openid="synthetic-openid", event=sample)
    assert calls[1]["data"]["thing1"]["value"].endswith("34号塘")
    assert calls[1]["data"]["thing2"]["value"].endswith("现已恢复")
    assert len(calls[1]["data"]["thing1"]["value"]) <= 20
    assert len(calls[1]["data"]["thing2"]["value"]) <= 20


def test_recovered_notification_opens_pond_history_instead_of_empty_active_list():
    calls = []

    def transport(url, body):
        calls.append(body)
        return {"access_token": TOKEN, "expires_in": 7200} if "stable_token" in url else {"errcode": 0}

    provider(transport).send(openid="synthetic-openid", event=event(status="RECOVERED"))
    assert "alert_status=ALL" in calls[1]["page"]


@pytest.mark.parametrize("status", ["ACTIVE", "RECOVERED"])
def test_notification_link_identifies_one_event_even_if_it_recovers_after_send(status):
    calls = []

    def transport(url, body):
        calls.append(body)
        return {"access_token": TOKEN, "expires_in": 7200} if "stable_token" in url else {"errcode": 0}

    sample = event(alert_id=str(uuid4()), status=status)
    provider(transport).send(openid="synthetic-openid", event=sample)
    link = urlsplit(calls[1]["page"])
    assert link.path == "pages/aiDetection/index"
    assert parse_qs(link.query) == {
        "unit_id": [sample["unit_id"]], "organization_id": [sample["organization_id"]],
        "alert_id": [sample["alert_id"]], "alert_status": ["ALL"],
    }
