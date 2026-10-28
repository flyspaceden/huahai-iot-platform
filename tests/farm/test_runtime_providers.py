"""正式装配只读取合成私密配置；拒绝任何外部请求。"""

import builtins
import json
from uuid import uuid4

import pytest

from huahai_iot_farm import runtime


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    for name in list(runtime.os.environ):
        if name.startswith(("HUAI_FARM_", "HUAI_SENSOR_VISION_", "HUAI_POND_MAP_")):
            monkeypatch.delenv(name)
    monkeypatch.setattr("urllib.request.OpenerDirector.open", lambda *_a, **_k: pytest.fail("不能外呼"))


@pytest.fixture
def configure(tmp_path, monkeypatch):
    def write(name, value):
        path = tmp_path / name
        path.write_text(value if isinstance(value, str) else json.dumps(value))
        path.chmod(0o600)
        monkeypatch.setenv(name, str(path))
        return path
    return write


def login(configure):
    return configure("HUAI_FARM_WECHAT_LOGIN_FILE", {
        "appid": "wx3532523752fe7543", "app_secret": "synthetic-not-live-secret",
    })


def notification(configure, **changes):
    return configure("HUAI_FARM_ALERT_SETTINGS_FILE", {
        "approved": True, "template_id": "synthetic-template", "miniprogram_state": "developer",
        "field_map": {"location": "thing1", "type_label": "thing2"}, **changes,
    })


def proof():
    return {"organization_id": str(uuid4()), "station_id": str(uuid4()),
            "latitude": 21.7, "longitude": 111.9, "coordinate_system": "WGS84"}


def test_absent_providers_stay_disabled():
    assert runtime.provider_options() == {}


def test_evaluation_never_loads_unrelated_supplier_settings(monkeypatch):
    monkeypatch.setenv("HUAI_FARM_WECHAT_LOGIN_FILE", "/bad-login")
    monkeypatch.setenv("HUAI_FARM_ALERT_SETTINGS_FILE", "/bad-template")
    monkeypatch.setenv("HUAI_FARM_TENCENT_WEATHER_KEY_FILE", "/bad-weather")
    monkeypatch.setenv("HUAI_SENSOR_VISION_ENABLED", "true")
    monkeypatch.setenv("HUAI_POND_MAP_EXTERNAL_PROCESSING_APPROVED", "true")
    monkeypatch.setattr(runtime, "protected_file", lambda *_a, **_k: pytest.fail("不可读无关供应商"))
    assert runtime.provider_options(task="evaluate") == {}


def test_invalid_runtime_task_is_rejected():
    with pytest.raises(ValueError, match="任务类型无效"):
        runtime.provider_options(task="unknown")


def test_disabled_farm_does_not_read_settings_or_connect(monkeypatch):
    monkeypatch.setenv("HUAI_FARM_WECHAT_LOGIN_FILE", "/must-not-read")
    monkeypatch.setattr(runtime, "protected_file", lambda *_a, **_k: pytest.fail("不可读配置"))
    monkeypatch.setattr(runtime.psycopg, "connect", lambda *_a, **_k: pytest.fail("不可连库"))
    assert runtime.build_farm_service() is None


def test_login_is_independent_of_notification_template(configure):
    login(configure)
    options = runtime.provider_options()
    assert callable(options["wechat_code_exchange"])
    assert "alert_notification_provider" not in options


def test_approved_notification_uses_same_login_without_sending(configure):
    login(configure)
    notification(configure)
    options = runtime.provider_options()
    assert options["alert_notification_provider"].appid == "wx3532523752fe7543"
    assert options["alert_notification_provider"].miniprogram_state == "developer"


def test_notification_task_does_not_load_broken_weather_or_model(configure, monkeypatch):
    login(configure)
    notification(configure)
    monkeypatch.setenv("HUAI_FARM_TENCENT_WEATHER_KEY_FILE", "/bad-weather")
    monkeypatch.setenv("HUAI_SENSOR_VISION_ENABLED", "true")
    monkeypatch.setenv("HUAI_POND_MAP_EXTERNAL_PROCESSING_APPROVED", "true")
    options = runtime.provider_options(task="notifications")
    assert set(options) == {"wechat_code_exchange", "alert_notification_provider"}


@pytest.mark.parametrize("settings", [{"approved": False}, {"field_map": {"value": "thing1"}},
                                      {"miniprogram_state": "unknown"}, {"extra": True}])
def test_notification_config_cannot_bypass_approval_or_fields(configure, settings):
    login(configure)
    notification(configure, **settings)
    with pytest.raises(RuntimeError, match="通知配置无效"):
        runtime.provider_options()


def test_template_without_login_fails_closed(configure):
    notification(configure)
    with pytest.raises(RuntimeError, match="通知配置无效"):
        runtime.provider_options()


def test_explicitly_disabled_notifications_do_not_load_template(configure):
    login(configure)
    configure("HUAI_FARM_ALERT_SETTINGS_FILE", "invalid-template")
    options = runtime.provider_options(load_alert_provider_from_environment=False)
    assert set(options) == {"wechat_code_exchange"}


@pytest.mark.parametrize("kind", ["public", "symlink", "hardlink", "invalid", "extra", "oversize"])
def test_login_file_must_be_private_and_valid(configure, tmp_path, monkeypatch, kind):
    path = login(configure)
    if kind == "public":
        path.chmod(0o644)
    elif kind == "symlink":
        link = tmp_path / "link"
        link.symlink_to(path)
        monkeypatch.setenv("HUAI_FARM_WECHAT_LOGIN_FILE", str(link))
    elif kind == "hardlink":
        (tmp_path / "link").hardlink_to(path)
    else:
        path.write_text({"invalid": "{bad", "extra": '{"appid":"wx3532523752fe7543",'
                         '"app_secret":"synthetic-not-live-secret","extra":true}',
                         "oversize": "x" * 4097}[kind])
    with pytest.raises(RuntimeError, match="微信登录配置无效") as error:
        runtime.provider_options()
    assert "synthetic-not-live-secret" not in str(error.value)
    assert error.value.__suppress_context__


def test_weather_lookup_is_company_and_base_specific(configure):
    one, other = proof(), proof()
    configure("HUAI_FARM_TENCENT_WEATHER_KEY_FILE", "synthetic-weather-key")
    configure("HUAI_FARM_WEATHER_LOCATION_PROOFS_FILE", [one, other])
    options = runtime.provider_options()
    assert options["weather_provider"].configured
    assert options["weather_coordinate_proof"](one) == one
    assert options["weather_coordinate_proof"]({**one, "organization_id": other["organization_id"]}) is None


@pytest.mark.parametrize("bad", [
    "missing-proof", "missing-key", "duplicate", "boolean", "invalid-id", "range",
])
def test_weather_requires_complete_unique_location_evidence(configure, monkeypatch, bad):
    one = proof()
    configure("HUAI_FARM_TENCENT_WEATHER_KEY_FILE", "synthetic-weather-key")
    configure("HUAI_FARM_WEATHER_LOCATION_PROOFS_FILE", [one])
    if bad == "missing-proof":
        monkeypatch.delenv("HUAI_FARM_WEATHER_LOCATION_PROOFS_FILE")
    elif bad == "missing-key":
        monkeypatch.delenv("HUAI_FARM_TENCENT_WEATHER_KEY_FILE")
    else:
        items = [one, one] if bad == "duplicate" else [{**one, **{
            "boolean": {"latitude": True}, "invalid-id": {"station_id": 42},
            "range": {"latitude": 1000},
        }[bad]}]
        configure("HUAI_FARM_WEATHER_LOCATION_PROOFS_FILE", items)
    with pytest.raises(RuntimeError, match="基地坐标依据无效"):
        runtime.provider_options()


def pond_map(configure, monkeypatch, approved="true"):
    key = configure("HUAI_SENSOR_VISION_KEY_FILE", "synthetic-not-live-key")
    for name, value in {
        "HUAI_SENSOR_VISION_ENABLED": "true", "HUAI_SENSOR_VISION_API": "bailian",
        "HUAI_SENSOR_VISION_ENDPOINT": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        "HUAI_SENSOR_VISION_ALLOWED_ORIGIN": "https://dashscope.aliyuncs.com",
        "HUAI_SENSOR_VISION_MODEL": "qwen3.8-flash",
        "HUAI_POND_MAP_EXTERNAL_PROCESSING_APPROVED": approved,
    }.items():
        monkeypatch.setenv(name, value)
    return key


def test_sensor_permission_does_not_enable_maps(configure, monkeypatch):
    key = pond_map(configure, monkeypatch, approved="false")
    key.unlink()
    assert "pond_map_provider" not in runtime.provider_options()


def test_approved_map_validates_existing_key_and_dependency_without_call(configure, monkeypatch):
    key = pond_map(configure, monkeypatch)
    assert runtime.provider_options()["pond_map_provider"].key_file == key
    key.chmod(0o644)
    with pytest.raises(RuntimeError, match="塘图识别配置"):
        runtime.provider_options()


def test_approved_but_incomplete_map_is_not_silently_disabled(configure, monkeypatch):
    pond_map(configure, monkeypatch)
    monkeypatch.delenv("HUAI_SENSOR_VISION_MODEL")
    with pytest.raises(RuntimeError, match="塘图识别配置"):
        runtime.provider_options()


def test_missing_image_dependency_fails_before_any_map_task(configure, monkeypatch):
    pond_map(configure, monkeypatch)
    original = builtins.__import__
    def no_image(name, *args, **kwargs):
        if name == "PIL.Image":
            raise ImportError
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", no_image)
    with pytest.raises(RuntimeError, match="图像依赖不可用"):
        runtime.provider_options()
