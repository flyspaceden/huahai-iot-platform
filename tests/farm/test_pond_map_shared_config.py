"""Reuse synthetic Aliyun settings without opening a key file, DB connection or network socket."""

from pathlib import Path

import pytest

from huahai_iot_farm import pond_map_provider as pm


def shared_settings():
    return {
        "HUAI_SENSOR_VISION_ENABLED": " true ",
        "HUAI_SENSOR_VISION_API": " BAILIAN ",
        "HUAI_SENSOR_VISION_ENDPOINT": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        "HUAI_SENSOR_VISION_ALLOWED_ORIGIN": "https://dashscope.aliyuncs.com",
        "HUAI_SENSOR_VISION_MODEL": "qwen3.8-flash",
        "HUAI_SENSOR_VISION_KEY_FILE": "/synthetic-existing-provider/bailian.key",
        "HUAI_POND_MAP_EXTERNAL_PROCESSING_APPROVED": " TRUE ",
    }


@pytest.fixture(autouse=True)
def no_keys_or_network(monkeypatch):
    monkeypatch.setattr(pm, "protected_model_key", lambda *_: pytest.fail("factory must not read a key"))


def no_transport(*_):
    pytest.fail("factory must not contact a provider")


@pytest.mark.parametrize("model", ["qwen3.8-flash", "qwen3-vl-plus"])
def test_reuses_existing_aliyun_endpoint_model_and_exact_key_path_without_document_approval(model):
    settings = shared_settings()
    settings["HUAI_SENSOR_VISION_MODEL"] = model
    adapter = pm.build_pond_map_provider_from_env(environ=settings, transport=no_transport)
    assert adapter.api == "bailian"
    assert adapter.endpoint == settings["HUAI_SENSOR_VISION_ENDPOINT"]
    assert adapter.model == model
    assert adapter.key_file == Path(settings["HUAI_SENSOR_VISION_KEY_FILE"])
    assert adapter.transport is no_transport


@pytest.mark.parametrize("pond_approval", [None, "", "false", "1"])
def test_sensor_document_approval_cannot_enable_pond_map_processing(pond_approval, monkeypatch):
    settings = shared_settings()
    settings["HUAI_SENSOR_DOCUMENT_EXTERNAL_PROCESSING_APPROVED"] = "true"
    settings.pop("HUAI_POND_MAP_EXTERNAL_PROCESSING_APPROVED")
    if pond_approval is not None:
        settings["HUAI_POND_MAP_EXTERNAL_PROCESSING_APPROVED"] = pond_approval
    monkeypatch.setattr(pm, "PondMapVisionProvider", lambda **_: pytest.fail("map approval is required"))
    assert pm.build_pond_map_provider_from_env(environ=settings, transport=no_transport) is None


@pytest.mark.parametrize("changed,value", [
    ("HUAI_SENSOR_VISION_ENABLED", "false"),
    ("HUAI_SENSOR_VISION_ENABLED", "1"),
    ("HUAI_SENSOR_VISION_API", ""),
    ("HUAI_SENSOR_VISION_API", "responses"),
    ("HUAI_SENSOR_VISION_ENDPOINT", ""),
    ("HUAI_SENSOR_VISION_ALLOWED_ORIGIN", ""),
    ("HUAI_SENSOR_VISION_MODEL", ""),
    ("HUAI_SENSOR_VISION_KEY_FILE", ""),
])
def test_disabled_or_incomplete_settings_never_construct_or_read_credentials(changed, value, monkeypatch):
    settings = shared_settings()
    settings[changed] = value
    monkeypatch.setattr(pm, "PondMapVisionProvider", lambda **_: pytest.fail("provider must remain disabled"))
    assert pm.build_pond_map_provider_from_env(environ=settings, transport=no_transport) is None


@pytest.mark.parametrize("changes", [
    {"HUAI_SENSOR_VISION_MODEL": "unreviewed-model"},
    {"HUAI_SENSOR_VISION_KEY_FILE": "relative.key"},
    {"HUAI_SENSOR_VISION_ENDPOINT": "https://untrusted.invalid/compatible-mode/v1/chat/completions"},
    {"HUAI_SENSOR_VISION_ALLOWED_ORIGIN": "https://untrusted.invalid"},
    {"HUAI_SENSOR_VISION_ENDPOINT": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions?x=1"},
])
def test_invalid_explicit_shared_settings_fail_instead_of_switching_provider(changes):
    with pytest.raises(ValueError, match="explicit supported"):
        pm.build_pond_map_provider_from_env(environ={**shared_settings(), **changes}, transport=no_transport)


def test_default_environment_is_used_only_after_independent_opt_in(monkeypatch):
    monkeypatch.setattr(pm.os, "environ", shared_settings())
    adapter = pm.build_pond_map_provider_from_env(transport=no_transport)
    assert adapter.key_file == Path("/synthetic-existing-provider/bailian.key")
