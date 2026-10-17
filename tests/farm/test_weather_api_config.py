"""天气外呼不占数据库事务，回包前重查身份/范围；配置只读私有文件。"""

import ast
import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI

from huahai_iot_farm import weather
from huahai_iot_farm.api import PREFIX, install_farm_routes
from huahai_iot_farm.repository import FarmError


@pytest.mark.parametrize("change", [None, "session", "scope", "position"])
def test_weather_request_is_outside_transaction_and_rechecks_before_return(monkeypatch, change):
    state = {"transaction": False, "context": 0, "target": 0, "external": 0}
    station = {
        "organization_id": "company",
        "station_id": "base",
        "latitude": 30,
        "longitude": 120,
        "version": 1,
        "name": "基地",
    }

    def context(*_):
        state["context"] += 1
        if change == "session" and state["context"] == 2:
            raise FarmError("AUTH_REQUIRED", "会话已失效", 401)
        return {"user_id": "member"}

    def run(actor, company, callback):
        assert not state["transaction"]
        state["transaction"] = True
        try:
            return callback(None)
        finally:
            state["transaction"] = False

    def target(tx, selected):
        assert state["transaction"]
        state["target"] += 1
        if change == "scope" and state["target"] == 2:
            raise FarmError("RESOURCE_NOT_FOUND", "范围已撤销", 404)
        return {**station, "version": 2 if change == "position" and state["target"] == 2 else 1}

    def external(base, provider, proof):
        assert not state["transaction"]
        state["external"] += 1
        return {"state": "AVAILABLE", "current": {"temperature_c": 0, "humidity_pct": 0}}

    monkeypatch.setattr(weather, "target", target)
    monkeypatch.setattr(weather, "current", external)
    service = SimpleNamespace(
        context=context,
        run=run,
        weather_provider=object(),
        weather_coordinate_proof=lambda base: {"coordinate_system": "WGS84"},
    )
    app = FastAPI()
    routers = []
    app.include_router = routers.append
    install_farm_routes(app, service=service)
    endpoint = next(
        route.endpoint
        for route in routers[0].routes
        if route.path == PREFIX + "/organizations/{organization_id}/stations/{station_id}/weather"
    )
    request = SimpleNamespace(state=SimpleNamespace(trace_id="weather-test"))
    if change:
        with pytest.raises(FarmError) as denied:
            endpoint(request, "company", "base")
        assert denied.value.status == {"session": 401, "scope": 404, "position": 409}[change]
    else:
        response = endpoint(request, "company", "base")
        assert json.loads(response.body)["data"]["current"] == {"temperature_c": 0, "humidity_pct": 0}
    assert state["external"] == 1 and state["context"] == 2
    assert not state["transaction"]


def loader(tmp_path):
    source = Path(__file__).parents[2] / "scripts/farm/run_local.py"
    node = next(
        item
        for item in ast.parse(source.read_text()).body
        if isinstance(item, ast.FunctionDef) and item.name == "weather_options"
    )
    namespace = {"PRIVATE": tmp_path, "os": os, "stat": stat}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), "exec"), namespace)
    return namespace["weather_options"]


def test_absent_weather_settings_do_not_enable_external_requests(tmp_path):
    options = loader(tmp_path)()
    assert not options["weather_provider"].configured
    assert options["weather_coordinate_proof"]({"organization_id": "a", "station_id": "b"}) is None


def test_private_weather_settings_are_base_specific_and_do_not_expose_key(tmp_path):
    key = tmp_path / "tencent-weather-key"
    key.write_text("SYNTHETIC-LOCAL-TEST-KEY")
    key.chmod(0o600)
    proof = {
        "organization_id": "a",
        "station_id": "b",
        "latitude": 30,
        "longitude": 120,
        "coordinate_system": "WGS84",
    }
    path = tmp_path / "weather-location-proofs.json"
    path.write_text(json.dumps([proof]))
    path.chmod(0o600)
    options = loader(tmp_path)()
    assert options["weather_provider"].configured
    assert options["weather_coordinate_proof"]({"organization_id": "a", "station_id": "b"}) == proof
    assert options["weather_coordinate_proof"]({"organization_id": "other", "station_id": "b"}) is None
    key.chmod(0o644)
    with pytest.raises(RuntimeError, match="private"):
        loader(tmp_path)()


def test_weather_settings_refuse_symlink_or_duplicate_base_proofs(tmp_path):
    outside = tmp_path / "other-key"
    outside.write_text("SYNTHETIC-LOCAL-TEST-KEY")
    outside.chmod(0o600)
    key = tmp_path / "tencent-weather-key"
    key.symlink_to(outside)
    with pytest.raises(RuntimeError, match="private"):
        loader(tmp_path)()
    key.unlink()
    path = tmp_path / "weather-location-proofs.json"
    path.write_text(json.dumps([{"organization_id": "a", "station_id": "b"}] * 2))
    path.chmod(0o600)
    with pytest.raises(RuntimeError, match="unique"):
        loader(tmp_path)()
