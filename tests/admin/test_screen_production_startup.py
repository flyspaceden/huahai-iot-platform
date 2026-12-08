"""迁移组合后的生产工厂装配；仅接受临时测试数据库，不发送短信。"""

import base64
import json
import os

import pytest


def test_production_factory_loads_complete_screen_and_phone_contract(tmp_path, monkeypatch):
    dsn = os.environ.get("HUAI_SCREEN_COMBINED_TEST_DSN")
    if not dsn:
        pytest.skip("set isolated HUAI_SCREEN_COMBINED_TEST_DSN with all candidate migrations")
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    from huahai_iot import vision_provider
    from huahai_iot_admin.production import create_production_admin_app

    assert conninfo_to_dict(dsn)["dbname"].startswith("huahai_admin_adapter_test_")

    def secret(name, value):
        path = tmp_path / name
        path.write_text(value)
        path.chmod(0o600)
        return str(path)

    monkeypatch.setenv("HUAI_ADMIN_REPOSITORY", "postgresql")
    monkeypatch.setenv("HUAI_ADMIN_POSTGRES_DSN_FILE",
                       secret("database.dsn", make_conninfo(dsn, user="huahai_admin_login")))
    monkeypatch.setenv("HUAI_ADMIN_POSTGRES_PASSWORD_FILE", secret("database.password", "test-only"))
    monkeypatch.setenv("HUAI_ADMIN_TOTP_KEYS_FILE", secret("totp.keys", json.dumps({"test": "fixture"})))
    monkeypatch.setenv("HUAI_SCREENS_ENABLED", "true")
    monkeypatch.setenv("HUAI_SENSOR_CONFIG_ENABLED", "false")
    monkeypatch.delenv("HUAI_ADMIN_READ_PROXY_URL", raising=False)
    monkeypatch.delenv("HUAI_ADMIN_READ_PROXY_TOKEN_FILE", raising=False)
    monkeypatch.delenv("HUAI_ADMIN_BILLING_URL", raising=False)
    monkeypatch.delenv("HUAI_ADMIN_BILLING_TOKEN_FILE", raising=False)
    monkeypatch.setenv(
        "HUAHAI_PHONE_CONFIG_FILE",
        secret(
            "phone.json",
            json.dumps(
                {
                    "provider": "aliyun",
                    "hmac_secret_base64": base64.b64encode(b"test-only-key-" * 4).decode(),
                    "aliyun": {
                        "access_key_id": "test-only",
                        "access_key_secret": "test-only",
                        "sign_name": "test-only",
                        "template_code": "test-only",
                    },
                }
            ),
        ),
    )
    monkeypatch.setattr(vision_provider, "build_vision_provider_from_env", lambda: None)
    app = create_production_admin_app()
    paths = app.openapi()["paths"]
    assert "/api/iot/admin/v1/screens/{slug}/bootstrap" in paths
    assert "/api/iot/admin/v1/auth/sms/verify" in paths
    assert app.state.admin_settings.screens_enabled
