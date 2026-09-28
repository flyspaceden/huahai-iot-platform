from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from huahai_iot_admin import AdminSettings, create_admin_app
from huahai_iot_admin.disease_demo_api import MemoryDiseaseDemoStore, install_disease_demo_routes
from huahai_iot_admin.models import SystemRole


@pytest.fixture
def client():
    app = FastAPI()
    station_id = str(uuid4())
    organization_id = str(uuid4())
    actor_id = str(uuid4())
    station = SimpleNamespace(station_id=station_id, organization_id=organization_id, status="ACTIVE")
    organization = SimpleNamespace(organization_id=organization_id, status="ACTIVE")
    principal = SimpleNamespace(user=SimpleNamespace(user_id=actor_id, roles={SystemRole.ORG_ADMIN}))

    class Repo:
        alerts = []

        def get_station(self, identifier):
            return station if identifier == station_id else None

        def get_organization(self, identifier):
            return organization if identifier == organization_id else None

    def authenticated(request: Request):
        if request.headers.get("Authorization") != "test":
            raise HTTPException(401)
        return principal

    def write(request: Request):
        who = authenticated(request)
        if request.headers.get("X-CSRF-Token") != "test-csrf":
            raise HTTPException(403)
        return who

    store = MemoryDiseaseDemoStore()
    install_disease_demo_routes(
        app,
        repo=Repo(),
        store=store,
        clock=lambda: datetime.now(UTC),
        authenticated_dependency=Depends(authenticated),
        write_dependency=Depends(write),
        success=lambda request, value, status_code: JSONResponse(value, status_code=status_code),
        api_error=lambda status, reason, message: HTTPException(status, detail={"reason": reason}),
        can_access_station=lambda user, current: current.station_id == station_id,
    )
    with TestClient(app) as session:
        yield session, station_id, principal, store, Repo


def headers(version: int, key="demo-key"):
    return {"Authorization": "test", "X-CSRF-Token": "test-csrf", "If-Match": f'"{version}"',
            "Idempotency-Key": key}


def test_read_is_authenticated_station_scoped_and_test_only(client):
    session, station_id, _, _, _ = client
    path = "/api/iot/admin/v1/disease-demo"
    assert session.get(path, params={"station_id": station_id}).status_code == 401
    response = session.get(path, params={"station_id": station_id}, headers={"Authorization": "test"})
    assert response.status_code == 200
    value = response.json()
    assert value["source_type"] == "TEST_GENERATOR"
    assert value["data_truth"] == "TEST_ONLY"
    assert set(value["states"]) == {"aquaculture", "plant"}
    assert value["states"]["plant"]["snapshot"]["scenario"]["id"] == "plant_baseline"
    assert "alerts" not in value


def test_reset_and_advance_are_cas_persisted_and_separate_from_alerts(client):
    session, station_id, _, store, repo_factory = client
    prefix = f"/api/iot/admin/v1/disease-demo/{station_id}/plant"
    reset = session.post(prefix + "/reset", json={"scenario_id": "plant_irrigation", "seed": 42},
                         headers=headers(0, "plant-reset"))
    assert reset.status_code == 200
    first = reset.json()
    assert first["version"] == 1
    assert first["snapshot"]["scenario"]["id"] == "plant_irrigation"
    assert first["snapshot"]["source_type"] == "TEST_GENERATOR"
    assert first["snapshot"]["data_truth"] == "TEST_ONLY"

    replayed = session.post(prefix + "/reset", json={"scenario_id": "plant_irrigation", "seed": 42},
                            headers=headers(0, "plant-reset"))
    assert replayed.status_code == 200
    assert replayed.json() == first

    advanced = session.post(prefix + "/advance", json={"steps": 1}, headers=headers(1, "plant-step"))
    assert advanced.status_code == 200
    assert advanced.json()["version"] == 2
    assert advanced.json()["snapshot"]["step"] == 1
    assert [(entry["sector"], entry["operation"], entry["version"]) for entry in store.audit] == [
        ("plant", "reset", 1), ("plant", "advance", 2)
    ]
    assert repo_factory.alerts == []


def test_controls_require_csrf_and_manager_role_and_reject_cross_sector_scenario(client):
    session, station_id, principal, _, _ = client
    prefix = f"/api/iot/admin/v1/disease-demo/{station_id}/plant/reset"
    body = {"scenario_id": "plant_baseline", "seed": 42}
    assert session.post(prefix, json=body, headers={"Authorization": "test"}).status_code == 403
    invalid = session.post(prefix, json={**body, "data_truth": "DEVICE"}, headers=headers(0))
    assert invalid.status_code == 422
    principal.user.roles = {SystemRole.STATION_OPERATOR}
    forbidden = session.post(prefix, json=body, headers=headers(0, "operator"))
    assert forbidden.status_code == 403


def test_controls_require_version_and_reject_station_outside_scope(client):
    session, station_id, _, _, _ = client
    prefix = f"/api/iot/admin/v1/disease-demo/{station_id}/aquaculture/reset"
    assert session.post(prefix, json={"scenario_id": "water_baseline", "seed": 42},
                        headers={"Authorization": "test", "X-CSRF-Token": "test-csrf",
                                 "Idempotency-Key": "missing-version"}).status_code == 428
    assert session.get("/api/iot/admin/v1/disease-demo", params={"station_id": str(uuid4())},
                       headers={"Authorization": "test"}).status_code == 404


def test_api_routes_remain_off_until_disease_demo_feature_flag_is_enabled():
    path = "/api/iot/admin/v1/disease-demo"
    disabled = create_admin_app()
    enabled = create_admin_app(settings=AdminSettings(disease_demo_enabled=True))
    assert not any(route.path == path for route in disabled.routes)
    assert any(route.path == path for route in enabled.routes)
