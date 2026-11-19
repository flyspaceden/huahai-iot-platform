"""生产工厂 build_farm_service 必须真的启用已配置的服务号/短信通道（合成配置，不连数据库、不连外网）。"""

import base64
import json
import os
from types import SimpleNamespace

import pytest

from huahai_iot_farm import runtime

OA_APPID = "wx0123456789abcdef"
MP_APPID = "wxfedcba9876543210"


def _private(path, value):
    path.write_text(json.dumps(value))
    os.chmod(path, 0o600)
    return str(path)


@pytest.fixture
def production(monkeypatch, tmp_path):
    for key in (
        "PGSERVICE",
        "PGHOSTADDR",
        "PGOPTIONS",
        "HUAI_FARM_LAB_ACCEPTANCE_AUTHORITY",
        "HUAI_FARM_LAB_DISPATCH_CONNECTED",
        "HUAI_FARM_ALERT_OA_FILE",
        "HUAI_FARM_ALERT_SMS_FILE",
        "HUAHAI_PHONE_CONFIG_FILE",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HUAI_FARM_ENABLED", "true")
    storage = tmp_path / "storage"
    storage.mkdir(mode=0o700)
    monkeypatch.setenv("HUAI_FARM_PRIVATE_STORAGE_ROOT", str(storage))
    monkeypatch.setattr(
        runtime,
        "protected_file",
        lambda key, **kw: (
            b"host=127.0.0.1 port=1 dbname=farm_synthetic user=huahai_farm_runtime"
            if key.endswith("DSN_FILE")
            else b"synthetic-not-live"
        ),
    )
    monkeypatch.setattr(runtime, "provider_options", lambda **kw: {})

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params=()):
            if "SELECT current_user,session_user" in query:
                value = (
                    "huahai_farm_runtime",
                    "huahai_farm_runtime",
                    "farm_synthetic",
                    False,
                    False,
                    False,
                    False,
                    False,
                    "on",
                    False,
                    False,
                )
            else:
                value = (True,)
            return SimpleNamespace(fetchone=lambda: value)

    monkeypatch.setattr(runtime.psycopg, "connect", lambda *a, **kw: Connection())
    return tmp_path


def configure(monkeypatch, tmp_path):
    monkeypatch.setenv(
        "HUAI_FARM_ALERT_OA_FILE",
        _private(
            tmp_path / "oa.json",
            {
                "appid": OA_APPID,
                "secret": "synthetic-secret",
                "template_id": "synthetic-template",
                "field_map": {"title": "thing1", "location": "thing2"},
                "miniprogram": {"appid": MP_APPID},
            },
        ),
    )
    monkeypatch.setenv(
        "HUAI_FARM_ALERT_SMS_FILE",
        _private(
            tmp_path / "sms.json",
            {
                "template_code": "SMS_SYNTHETIC",
                "param_map": {"pond": "p", "metric": "m", "value": "v"},
            },
        ),
    )
    monkeypatch.setenv(
        "HUAHAI_PHONE_CONFIG_FILE",
        _private(
            tmp_path / "phone.json",
            {
                "provider": "aliyun",
                "hmac_secret_base64": base64.b64encode(b"s" * 32).decode(),
                "aliyun": {
                    "access_key_id": "synthetic-id",
                    "access_key_secret": "synthetic-secret",
                    "sign_name": "合成签名",
                    "template_code": "SMS_LOGIN_SYNTHETIC",
                },
            },
        ),
    )


@pytest.mark.parametrize("task", [None, "notifications"])
def test_production_factory_builds_configured_oa_and_sms(production, monkeypatch, task):
    configure(monkeypatch, production)
    service = runtime.build_farm_service(task=task)
    assert set(service.alert_channels) == {"WECHAT_OA", "SMS"}  # 小程序发送器未配置
    assert service.alert_channels["SMS"].template_code == "SMS_SYNTHETIC"
    assert service.alert_channels["SMS"].sender.key_id == "synthetic-id"


def test_production_factory_without_config_has_no_channels(production):
    assert runtime.build_farm_service().alert_channels == {}


def test_other_tasks_do_not_read_alert_channel_files(production, monkeypatch):
    configure(monkeypatch, production)
    assert runtime.build_farm_service(task="evaluate").alert_channels == {}


def test_sms_file_without_phone_config_fails_startup(production, monkeypatch):
    configure(monkeypatch, production)
    monkeypatch.delenv("HUAHAI_PHONE_CONFIG_FILE")
    with pytest.raises(ValueError, match="短信"):
        runtime.build_farm_service(task="notifications")
