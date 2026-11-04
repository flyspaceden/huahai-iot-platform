"""受限RPC与真实ASGI/Pydantic顺序；不连接数据库或服务。"""

import asyncio
import threading
from types import SimpleNamespace
from uuid import uuid4

import httpx2 as httpx
import pytest
from fastapi import FastAPI

from huahai_iot.metric_catalog import active_snapshot, build_snapshot, catalog_scope, legacy_snapshot
from huahai_iot.sensor_configuration import Output
from huahai_iot_admin.runtime_metric_catalog import (
    SOURCE_FAMILIES,
    catalog_surface,
    install_runtime_metric_catalog,
    load_admin_metric_catalog,
    load_farm_metric_catalog,
)

CODE = 47951
PATH = "/api/iot/admin/v1/gateways/synthetic/configuration/preview"
FARM_PATH = "/api/iot/farm/v1/organizations/synthetic/alert-rules"


def row(**changes):
    return {
        "code": CODE, "name": "合成目录指标", "unit": "合成单位", "value_type": "NUMBER",
        "registry_status": "ACTIVE", "version_id": str(uuid4()), "version_no": 1,
        "metadata": {"execution_contract": {
            "measurement_object": "合成对象", "measurement_basis": "仅本地演练",
            "source_family": "WEATHER_OBSERVED", "wire_schema": "HH-MQTT-v2",
            "decoder": "MODBUS_RTU_NUMERIC_V1",
        }}, **changes,
    }


def snapshot(**changes):
    return build_snapshot([row(**changes)], supported_source_families=SOURCE_FAMILIES)


def output():
    return {"channel_key": "synthetic", "metric_code": CODE, "unit": "合成单位",
            "block_id": "read", "register_offset": 0, "data_type": "u16", "byte_order": "AB"}


def call(app, method, path, **kwargs):
    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture"
        ) as client:
            return await client.request(method, path, **kwargs)
    return asyncio.run(run())


def test_both_restricted_readers_build_identical_weather_enabled_snapshot():
    rows, queries = [row()], []
    connection = SimpleNamespace(
        execute=lambda sql: queries.append(sql) or SimpleNamespace(fetchone=lambda: (rows,))
    )
    repo = SimpleNamespace(_rpc=lambda sql: queries.append(sql) or rows)
    farm, admin = load_farm_metric_catalog(connection), load_admin_metric_catalog(repo)
    assert queries == ["SELECT iot.runtime_metric_catalog()", "SELECT admin_rpc.runtime_metric_catalog()"]
    assert farm.catalog_hash == admin.catalog_hash
    assert farm.get(CODE).rule_sources == ("WEATHER_OBSERVED",)
    assert farm.get_metric(CODE).unit == "合成单位"


def test_farm_loader_accepts_dict_row_without_changing_projection():
    rows = [row()]
    connection = SimpleNamespace(
        execute=lambda _: SimpleNamespace(fetchone=lambda: {"runtime_metric_catalog": rows})
    )
    assert load_farm_metric_catalog(connection).get_metric(CODE)


@pytest.mark.parametrize("bad", [None, {}, "[]", [{"code": CODE}]])
def test_invalid_or_missing_canonical_rows_do_not_fallback(bad):
    with pytest.raises(ValueError):
        load_admin_metric_catalog(SimpleNamespace(_rpc=lambda _: bad))


@pytest.mark.parametrize("path,surface", [
    (PATH, "admin"), ("/api/iot/admin/v1/sensor-model-templates/drafts", "admin"),
    ("/api/iot/admin/v1/sensor-document-extractions/fixture", "admin"),
    ("/api/iot/admin/v1/measurement-points", "admin"),
    (FARM_PATH, "farm"), ("/api/iot/farm/v1/organizations/x/production/events", "farm"),
    ("/api/iot/farm/v1/organizations/x/units/y/species-stage-changes", "farm"),
    ("/api/iot/farm/v1/organizations/x/units/y/point-bindings", "farm"),
    ("/api/iot/farm/v1/organizations/x/collection/changes/y/configuration-plan/imports", "farm"),
    ("/api/iot/admin/v1/auth/login", None), ("/api/iot/admin/v1/me", None),
    ("/api/iot/admin/v1/metric-definitions", None), ("/api/iot/admin/v1/overview", None),
    ("/api/iot/farm/v1/auth/company-context", None),
    ("/api/iot/farm/v1/organizations/x/bootstrap", None),
    ("/api/iot/farm/v1/organizations/x/stations", None),
    ("/api/iot/farm/v1/organizations/x/media/upload-tickets", None),
])
def test_only_metric_interpreting_business_paths_load_catalog(path, surface):
    assert catalog_surface(path) == surface


def test_request_pins_before_pydantic_runs_loader_off_event_loop_and_resets():
    app, approved, threads = FastAPI(), snapshot(), []

    @app.post(PATH)
    async def endpoint(body: Output):
        assert active_snapshot() is approved
        return {"metric": body.metric_code, "hash": active_snapshot().catalog_hash,
                "event_thread": threading.get_ident()}

    def load():
        threads.append(threading.get_ident())
        return approved

    install_runtime_metric_catalog(app, admin_loader=load)
    # 即使调用方继承了其它快照，也必须使用本请求重新读取的版本。
    with catalog_scope(legacy_snapshot()):
        response = call(app, "POST", PATH, json=output())
        assert active_snapshot() is legacy_snapshot()
    assert response.status_code == 200
    assert response.json()["hash"] == approved.catalog_hash
    assert threads and threads[0] != response.json()["event_thread"]
    assert active_snapshot() is None


def test_unavailable_new_metric_cannot_bypass_pydantic_through_body_metadata():
    app, disabled = FastAPI(), snapshot(registry_status="DEPRECATED")

    @app.post(PATH)
    async def endpoint(body: Output):
        pytest.fail("disabled metric must not reach service")

    install_runtime_metric_catalog(app, admin_loader=lambda: disabled)
    response = call(app, "POST", PATH, json=output())
    assert response.status_code == 422
    assert active_snapshot() is None


@pytest.mark.parametrize(
    "loader", [lambda: (_ for _ in ()).throw(RuntimeError("PRIVATE_DATABASE_DETAIL")), lambda: None]
)
def test_failed_loader_returns_safe_503_without_legacy_or_service(loader):
    app = FastAPI()

    @app.post(PATH)
    async def endpoint(body: Output):
        pytest.fail("no execution without canonical snapshot")

    install_runtime_metric_catalog(app, admin_loader=loader)
    response = call(app, "POST", PATH, json=output())
    assert response.status_code == 503
    assert response.json()["error"]["reason_code"] == "METRIC_CATALOG_UNAVAILABLE"
    assert "PRIVATE_DATABASE_DETAIL" not in response.text
    assert active_snapshot() is None


def test_auth_and_shell_continue_when_catalog_is_unavailable_and_not_installed_is_legacy():
    app = FastAPI()
    for path in ["/api/iot/admin/v1/auth/login", "/api/iot/farm/v1/organizations/x/bootstrap"]:
        app.get(path)(lambda: {"ok": True})
    install_runtime_metric_catalog(app, admin_loader=lambda: pytest.fail("auth catalog dependency"),
                                   farm_loader=lambda: pytest.fail("bootstrap catalog dependency"))
    assert call(app, "GET", "/api/iot/admin/v1/auth/login").status_code == 200
    assert call(app, "GET", "/api/iot/farm/v1/organizations/x/bootstrap").status_code == 200
    assert active_snapshot() is None


def test_installer_rejects_missing_loaders_and_duplicate_installation():
    app = FastAPI()
    with pytest.raises(ValueError):
        install_runtime_metric_catalog(app)
    install_runtime_metric_catalog(app, admin_loader=snapshot)
    with pytest.raises(RuntimeError):
        install_runtime_metric_catalog(app, admin_loader=snapshot)
