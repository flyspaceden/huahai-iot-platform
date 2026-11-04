"""Read only an extracted configuration function against synthetic temporary files."""

import argparse
import ast
import json
import os
import stat
import subprocess
import sys
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace

import pytest

from huahai_iot_farm import pond_map_provider

ROOT = Path(__file__).resolve().parents[2]


def options(tmp_path, monkeypatch):
    calls = []

    class Provider:
        def __init__(self, **kwargs):
            calls.append(kwargs)

    monkeypatch.setattr(pond_map_provider, "PondMapVisionProvider", Provider)
    monkeypatch.setattr(pond_map_provider, "build_pond_map_provider_from_env", lambda: None)
    source = ast.parse((ROOT / "scripts/farm/run_local.py").read_text())
    function = next(n for n in source.body if isinstance(n, ast.FunctionDef) and n.name == "pond_map_options")
    namespace = {"PRIVATE": tmp_path, "os": os, "stat": stat}
    exec(compile(ast.Module(body=[function], type_ignores=[]), "<synthetic-config-only>", "exec"), namespace)
    return namespace["pond_map_options"], calls


def test_default_none_and_private_configuration_only_passes_fixed_key_path(tmp_path, monkeypatch):
    load, calls = options(tmp_path, monkeypatch)
    assert load() == {} and calls == []
    path = tmp_path / "pond-map-provider.json"
    values = {
        "api": "responses",
        "endpoint": "https://provider.invalid/v1/responses",
        "allowed_origin": "https://provider.invalid",
        "model": "synthetic",
        "approved": True,
    }
    path.write_text(json.dumps(values))
    path.chmod(0o600)
    assert load()["pond_map_provider"] is not None
    assert calls == [{**values, "key_file": tmp_path / "pond-map-provider-key"}]
    assert not (tmp_path / "pond-map-provider-key").exists()
    assert not (tmp_path / "wechat-login.json").exists()


@pytest.mark.parametrize("mode,extra", [(0o644, False), (0o600, True)])
def test_config_rejects_world_readability_and_unrecognized_keys(tmp_path, monkeypatch, mode, extra):
    load, calls = options(tmp_path, monkeypatch)
    values = {
        "api": "responses",
        "endpoint": "https://provider.invalid/v1/responses",
        "allowed_origin": "https://provider.invalid",
        "model": "synthetic",
        "approved": True,
    }
    if extra:
        values["extra"] = True
    path = tmp_path / "pond-map-provider.json"
    path.write_text(json.dumps(values))
    path.chmod(mode)
    with pytest.raises(RuntimeError):
        load()
    assert calls == []


def test_config_symlink_is_not_followed(tmp_path, monkeypatch):
    load, calls = options(tmp_path, monkeypatch)
    destination = tmp_path / "other.json"
    destination.write_text("{}")
    destination.chmod(0o600)
    (tmp_path / "pond-map-provider.json").symlink_to(destination)
    with pytest.raises(RuntimeError):
        load()
    assert calls == []


def test_missing_private_json_reuses_shared_provider_without_a_second_key_file(tmp_path, monkeypatch):
    load, calls = options(tmp_path, monkeypatch)
    provider = object()
    monkeypatch.setattr(pond_map_provider, "build_pond_map_provider_from_env", lambda: provider)
    assert load() == {"pond_map_provider": provider}
    assert calls == [] and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("content", ["{}", "not-json", None])
def test_existing_private_json_never_falls_back_to_shared_settings(tmp_path, monkeypatch, content):
    load, calls = options(tmp_path, monkeypatch)
    monkeypatch.setattr(
        pond_map_provider, "build_pond_map_provider_from_env", lambda: pytest.fail("JSON has priority")
    )
    path = tmp_path / "pond-map-provider.json"
    values = {
        "api": "responses", "endpoint": "https://provider.invalid/v1/responses",
        "allowed_origin": "https://provider.invalid", "model": "synthetic", "approved": True,
    }
    path.write_text(content if content is not None else json.dumps(values))
    path.chmod(0o600)
    if content is None:
        assert load()["pond_map_provider"] is not None
        assert calls == [{**values, "key_file": tmp_path / "pond-map-provider-key"}]
    else:
        with pytest.raises(RuntimeError):
            load()
        assert calls == []


def test_shared_factory_errors_are_explicit_and_do_not_expose_input(tmp_path, monkeypatch):
    load, calls = options(tmp_path, monkeypatch)

    def invalid():
        raise ValueError("synthetic-private-configuration-detail")

    monkeypatch.setattr(pond_map_provider, "build_pond_map_provider_from_env", invalid)
    with pytest.raises(RuntimeError, match="shared provider settings are invalid") as error:
        load()
    assert "synthetic-private" not in str(error.value) and error.value.__suppress_context__
    assert calls == []


@pytest.mark.parametrize("modes", list(combinations(
    ["--pond-map-worker-once", "--pond-map-worker", "--admin", "--prepare"], 2
)))
def test_explicit_modes_cannot_be_combined_before_any_connection(modes):
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/farm/run_local.py"), *modes],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert "not allowed with argument" in result.stderr


def main_namespace(tmp_path, monkeypatch, arguments):
    """Run the actual CLI function with all configuration, connection and service boundaries replaced."""
    calls = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def execute(self, _sql):
            return SimpleNamespace(fetchone=lambda: (False, False))

    def connect(_dsn):
        calls.append("connect")
        return Connection()

    def dsn(role):
        calls.append("dsn:" + role)
        return "synthetic-test-dsn"

    def unexpected(*_args, **_kwargs):
        pytest.fail("unexpected live/service boundary")

    namespace = {
        "__doc__": "Synthetic CLI test",
        "argparse": argparse,
        "PRIVATE": tmp_path,
        "local_dsn": dsn,
        "psycopg": SimpleNamespace(connect=connect),
        "prepare": unexpected,
        "pond_map_options": lambda: {},
        "weather_options": lambda: {},
        "wechat_options": lambda: {},
        "FarmIotReader": lambda connect: "synthetic-iot-reader",
        "create_farm_app": unexpected,
        "uvicorn": SimpleNamespace(run=unexpected),
    }
    source = ast.parse((ROOT / "scripts/farm/run_local.py").read_text())
    function = next(n for n in source.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    exec(compile(ast.Module(body=[function], type_ignores=[]), "<synthetic-cli-only>", "exec"), namespace)
    monkeypatch.setattr(sys, "argv", ["run_local.py", *arguments])
    return namespace, calls


def test_continuous_worker_requires_provider_before_dsn_read_or_database_connection(
    tmp_path, monkeypatch, capsys
):
    namespace, calls = main_namespace(tmp_path, monkeypatch, ["--pond-map-worker"])
    with pytest.raises(SystemExit) as error:
        namespace["main"]()
    assert error.value.code == 2
    assert "塘图识别服务未配置" in capsys.readouterr().err
    assert calls == []


def test_unapproved_shared_provider_cannot_start_continuous_worker_or_read_dsn(tmp_path, monkeypatch):
    load, provider_calls = options(tmp_path, monkeypatch)
    namespace, calls = main_namespace(tmp_path, monkeypatch, ["--pond-map-worker"])
    namespace["pond_map_options"] = load
    with pytest.raises(SystemExit) as error:
        namespace["main"]()
    assert error.value.code == 2 and calls == provider_calls == []


@pytest.mark.parametrize("continuous", [False, True])
def test_worker_modes_call_only_the_requested_worker_without_starting_api(
    tmp_path, monkeypatch, continuous, capsys
):
    import huahai_iot_farm
    from huahai_iot_farm import pond_map_worker

    namespace, calls = main_namespace(
        tmp_path, monkeypatch, ["--pond-map-worker" if continuous else "--pond-map-worker-once"]
    )
    provider = object() if continuous else None
    namespace["pond_map_options"] = lambda: {"pond_map_provider": provider}
    services = []
    monkeypatch.setattr(huahai_iot_farm, "PostgresFarmRepository", lambda connect: "synthetic-repository")
    monkeypatch.setattr(
        huahai_iot_farm, "FarmService", lambda repository, **kwargs: services.append(kwargs) or kwargs
    )
    monkeypatch.setattr(pond_map_worker, "run_forever", lambda service: calls.append("continuous"))
    monkeypatch.setattr(pond_map_worker, "run_once", lambda service: calls.append("once") or True)
    namespace["main"]()
    assert calls == ["dsn:runtime", "connect", "continuous" if continuous else "once"]
    assert services == [{"private_storage_root": tmp_path / "media", "pond_map_provider": provider}]
    output = capsys.readouterr().out
    assert "识别成功" not in output
    assert bool(output) is not continuous


def test_default_api_does_not_start_a_worker(tmp_path, monkeypatch):
    from huahai_iot_farm import pond_map_worker

    namespace, calls = main_namespace(tmp_path, monkeypatch, [])
    namespace["create_farm_app"] = lambda connect, **kwargs: "synthetic-api"
    namespace["uvicorn"] = SimpleNamespace(run=lambda app, **kwargs: calls.append((app, kwargs)))
    monkeypatch.setattr(
        pond_map_worker, "run_forever", lambda *_: pytest.fail("unexpected continuous worker")
    )
    monkeypatch.setattr(pond_map_worker, "run_once", lambda *_: pytest.fail("unexpected single worker"))
    namespace["main"]()
    assert calls == ["dsn:runtime", "connect", ("synthetic-api", {
        "host": "127.0.0.1", "port": 8941, "access_log": False,
    })]
