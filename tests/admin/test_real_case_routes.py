from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from huahai_iot_admin.models import SystemRole
from huahai_iot_admin.real_cases import install_real_case_routes


def test_real_routes_fail_closed_scope_csrf_roles_and_preconditions():
    sid, pid, cid = (str(uuid4()) for _ in range(3))
    station = SimpleNamespace(
        station_id=sid,
        organization_id=str(uuid4()),
        status="ACTIVE",
        source_type="ADMIN_MANAGED",
        data_truth="FIELD_UNVERIFIED",
    )
    org = SimpleNamespace(status="ACTIVE")
    user = SimpleNamespace(user_id=str(uuid4()), roles={SystemRole.ORG_ADMIN})
    access = {"allowed": True}
    writes = []

    class Repo:
        def get_station(self, id):
            return station if id == sid else None

        def get_organization(self, id):
            return org

    class Store:
        def profiles(self, s):
            return {"station_id": sid, "source_type": "DEVICE", "purpose": "REAL_CASE_CHAIN"}

        def cases(self, s, id=None):
            return [] if id is None else {"case_id": id}

        def configure(self, s, id, version, body, cmd):
            writes.append((version, body, cmd))
            return {"profile_id": id}

        def note(self, s, id, version, body, cmd):
            return {"case_id": id}

        def pause(self, s, id, version, cmd):
            return {"profile_id": id, "enabled": False}

    def auth(req: Request):
        if req.headers.get("Authorization") != "test":
            raise HTTPException(401)
        return SimpleNamespace(user=user)

    def write(req: Request):
        p = auth(req)
        if req.headers.get("X-CSRF-Token") != "test":
            raise HTTPException(403)
        return p

    app = FastAPI()
    install_real_case_routes(
        app,
        repo=Repo(),
        store=Store(),
        clock=lambda: datetime.now(UTC),
        authenticated_dependency=Depends(auth),
        write_dependency=Depends(write),
        success=lambda req, data, status_code: JSONResponse(data, status_code=status_code),
        api_error=lambda status, reason, message: HTTPException(status, detail=reason),
        can_access_station=lambda u, s: access["allowed"],
    )
    path = "/api/iot/admin/v1/real-cases"
    body = {
        "pond_id": str(uuid4()),
        "pond_name": "实际一塘",
        "batch_id": str(uuid4()),
        "species_name": "草鱼",
        "growth_stage": "幼鱼",
        "confirmed_same_pond": True,
        "channels": [{"gateway_id": str(uuid4()), "channel_id": "do"}],
    }
    headers = {
        "Authorization": "test",
        "X-CSRF-Token": "test",
        "If-Match": "0",
        "Idempotency-Key": "actual-create",
    }
    with TestClient(app) as web:
        route = path + "/profiles/" + pid + "?station_id=" + sid
        assert web.get(path, params={"station_id": sid}).status_code == 401
        assert web.post(route, json=body, headers={"Authorization": "test"}).status_code == 403
        assert (
            web.post(
                route, json=body, headers={k: v for k, v in headers.items() if k != "If-Match"}
            ).status_code
            == 428
        )
        assert web.post(route, json={**body, "source_type": "DEVICE"}, headers=headers).status_code == 422
        assert (
            web.post(route, json={**body, "confirmed_same_pond": False}, headers=headers).status_code == 422
        )
        assert web.post(route, json={**body, "average_weight_g": 100}, headers=headers).status_code == 422
        assert web.post(route, json=body, headers=headers).status_code == 200
        assert writes[0][0] == 0 and writes[0][2].actor_id == user.user_id
        assert writes[0][1]["channels"] == body["channels"]
        for role, allowed in [
            (SystemRole.REVIEWER, False),
            (SystemRole.CONTROL_OPERATOR, True),
            (SystemRole.STATION_OPERATOR, True),
        ]:
            user.roles = {role}
            r = web.get(path, params={"station_id": sid}, headers=headers)
            assert r.json()["can_note"] == allowed
            assert web.post(
                path + "/cases/" + cid + "/notes?station_id=" + sid,
                json={"note": "核对水样"},
                headers=headers,
            ).status_code == (200 if allowed else 403)
            assert web.post(route, json=body, headers=headers).status_code == 403
        user.roles = {SystemRole.ORG_ADMIN}
        assert (
            web.post(path + "/profiles/" + pid + "/pause?station_id=" + sid, headers=headers).status_code
            == 200
        )
        access["allowed"] = False
        assert web.get(path, params={"station_id": sid}, headers=headers).status_code == 404
        access["allowed"] = True
        station.source_type = "TEST_GENERATOR"
        assert web.get(path, params={"station_id": sid}, headers=headers).status_code == 404
        station.source_type = "ADMIN_MANAGED"
        station.data_truth = "TEST_ONLY"
        assert web.get(path, params={"station_id": sid}, headers=headers).status_code == 404
