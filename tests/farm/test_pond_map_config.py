"""Read only an extracted configuration function against synthetic temporary files."""

import ast
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from huahai_iot_farm import pond_map_provider

ROOT = Path(__file__).resolve().parents[2]


def options(tmp_path, monkeypatch):
    calls = []

    class Provider:
        def __init__(self, **kwargs):
            calls.append(kwargs)

    monkeypatch.setattr(pond_map_provider, "PondMapVisionProvider", Provider)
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


@pytest.mark.parametrize("other", ["--admin", "--prepare"])
def test_explicit_worker_cannot_be_combined_with_server_or_prepare_before_any_connection(other):
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/farm/run_local.py"), "--pond-map-worker-once", other],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert "cannot be combined" in result.stderr
