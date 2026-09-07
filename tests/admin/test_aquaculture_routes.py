from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from huahai_iot.aquaculture import public_unit, replay, seed_units
from huahai_iot_admin.aquaculture import install_aquaculture_routes
from huahai_iot_admin.models import SystemRole


@pytest.fixture
def client():
    app = FastAPI()
    station_id = str(uuid4())
    actor_id = str(uuid4())
    unit = {**seed_units()[0], "station_id": station_id}
    station = SimpleNamespace(station_id=station_id, organization_id=str(uuid4()))
    principal = SimpleNamespace(user=SimpleNamespace(user_id=actor_id, roles={SystemRole.ORG_ADMIN}))

    class Repo:
        def get_station(self, identifier):
            return station if identifier == station_id else None

        def aquaculture_snapshot(self, identifier):
            return {"station_id": identifier, "units": [public_unit(unit)]}

        def aquaculture_unit(self, identifier):
            return deepcopy(unit) if identifier == unit["id"] else None

        def aquaculture_write(self, identifier, operation, payload, version, command, current):
            assert command.idempotency_key_hash and command.request_hash and command.actor_id == actor_id
            result = replay(current, payload["scenario_id"])
            result["version"] = version + 1
            return {"value": result, "replayed": False}

    def authenticated(request: Request):
        if request.headers.get("Authorization") != "test":
            raise HTTPException(401)
        return principal

    def write(request: Request):
        who = authenticated(request)
        if request.headers.get("X-CSRF-Token") != "test-csrf":
            raise HTTPException(403)
        return who

    install_aquaculture_routes(
        app,
        repo=Repo(),
        clock=lambda: datetime.now(UTC),
        authenticated_dependency=Depends(authenticated),
        write_dependency=Depends(write),
        success=lambda request, value, status_code: JSONResponse(value, status_code=status_code),
        api_error=lambda status, reason, message: HTTPException(status, detail={"reason": reason}),
        record_event=lambda *a, **kw: None,
        can_access_station=lambda user, station: True,
    )
    with TestClient(app) as session:
        yield session, unit, principal


def test_auth_csrf_preconditions_and_admin_role(client):
    session, unit, principal = client
    url = f"/api/iot/admin/v1/aquaculture/{unit['id']}/scenario"
    body = {"scenario_id": "critical"}
    assert session.post(url, json=body).status_code == 401
    assert session.post(url, json=body, headers={"Authorization": "test"}).status_code == 403
    headers = {"Authorization": "test", "X-CSRF-Token": "test-csrf"}
    assert session.post(url, json=body, headers=headers).status_code == 428
    headers["If-Match"] = '"1"'
    assert session.post(url, json=body, headers=headers).status_code == 428
    headers["Idempotency-Key"] = "test-key"
    result = session.post(url, json=body, headers=headers)
    assert result.status_code == 200 and result.json()["evaluation"]["status"] == "critical"
    assert result.headers["ETag"] == '"2"'
    assert "fixture_values" not in result.json()
    principal.user.roles = {SystemRole.STATION_OPERATOR}
    assert session.post(url, json=body, headers=headers).status_code == 403


def test_read_contract_and_reject_uneditable_payload(client):
    session, unit, _ = client
    root = "/api/iot/admin/v1/aquaculture"
    assert session.get(root, params={"station_id": unit["station_id"]}).status_code == 401
    assert (
        session.get(
            root, params={"station_id": unit["station_id"]}, headers={"Authorization": "test"}
        ).status_code
        == 200
    )
    headers = {"Authorization": "test", "X-CSRF-Token": "test-csrf", "If-Match": "1", "Idempotency-Key": "a"}
    for body in [{"metric_key": "do"}, {"source_type": "DEVICE"}, {"min": True}, {"status": "normal"}]:
        assert session.patch(root + f"/{unit['id']}/rule", json=body, headers=headers).status_code == 422
