from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from huahai_iot_admin.aquaculture_real import install_aquaculture_real_routes, prepare_snapshot
from huahai_iot_admin.models import SystemRole


def test_draft_only_routes_permissions_version_and_no_activation():
    app = FastAPI()
    station_id = str(uuid4())
    identifier = str(uuid4())
    state = {"available": True, "document": None}
    principal = SimpleNamespace(user=SimpleNamespace(user_id=str(uuid4()), roles={SystemRole.ORG_ADMIN}))
    station = SimpleNamespace(station_id=station_id, organization_id=str(uuid4()))

    class Repo:
        def aquaculture_real_available(self):
            return state["available"]

        def get_station(self, value):
            return station if value == station_id else None

        def aquaculture_real_get(self, value):
            return state["document"]

        def aquaculture_real_snapshot(self, value):
            return prepare_snapshot(
                {
                    "station_id": value,
                    "configs": [] if state["document"] is None else [state["document"]],
                    "candidates": {"batches": [], "sensors": [], "metrics": []},
                }
            )

        def aquaculture_real_write(self, value, station, payload, version, command):
            assert command.idempotency_key_hash
            state["document"] = {
                **payload,
                "id": identifier,
                "station_id": station_id,
                "version": (version or 0) + 1,
                "status": "DRAFT",
            }
            return {"value": deepcopy(state["document"]), "replayed": False}

    def auth(request: Request):
        if request.headers.get("Authorization") != "test":
            raise HTTPException(401)
        return principal

    def csrf(request: Request):
        who = auth(request)
        if request.headers.get("X-CSRF-Token") != "test":
            raise HTTPException(403)
        return who

    install_aquaculture_real_routes(
        app,
        repo=Repo(),
        clock=lambda: datetime.now(UTC),
        authenticated_dependency=Depends(auth),
        write_dependency=Depends(csrf),
        success=lambda req, value, status_code: JSONResponse(value, status_code=status_code),
        api_error=lambda status, reason, message: HTTPException(status, detail=reason),
        record_event=lambda *a, **kw: None,
        can_access_station=lambda user, st: True,
    )
    with TestClient(app) as client:
        root = "/api/iot/admin/v1/aquaculture-real"
        headers = {"Authorization": "test", "X-CSRF-Token": "test", "Idempotency-Key": "create"}
        body = {"station_id": station_id, "unit_name": "A池", "species_name": "黄鳝", "rules": []}
        assert client.post(root, json=body).status_code == 401
        assert client.post(root, json=body, headers={"Authorization": "test"}).status_code == 403
        assert (
            client.post(
                root, json=body, headers={k: v for k, v in headers.items() if k != "Idempotency-Key"}
            ).status_code
            == 428
        )
        response = client.post(root, json=body, headers=headers)
        assert response.status_code == 201 and response.json()["status"] == "DRAFT"
        assert response.json()["readiness"]["ready"] is False
        patch = {k: v for k, v in body.items() if k != "station_id"}
        assert client.patch(root + "/" + identifier, json=patch, headers=headers).status_code == 428
        headers["If-Match"] = "1"
        assert client.patch(root + "/" + identifier, json=patch, headers=headers).status_code == 200
        assert (
            client.patch(
                root + "/" + identifier, json={**patch, "status": "ACTIVE"}, headers=headers
            ).status_code
            == 422
        )
        assert client.post(root + "/" + identifier + "/activate", headers=headers).status_code == 404
        principal.user.roles = {SystemRole.STATION_OPERATOR}
        assert client.post(root, json=body, headers=headers).status_code == 403
        state["available"] = False
        assert client.get(root, params={"station_id": station_id}, headers=headers).status_code == 503
