"""Address writes require authenticated scoped mutation and a fixed profile."""

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from huahai_iot_admin.sensor_address_api import install_sensor_address_routes

GATEWAY = "b6d154ff-e132-45f9-90fb-1b677f9d6b2d"
REQUEST = "12478ebc-b614-49ed-af1f-b200534c5502"


class Repository:
    def __init__(self):
        self.calls = []

    def create(self, *args):
        self.calls.append(args)
        return {"request_id": args[1], "status": "PENDING"}

    def get(self, *args):
        return {"request_id": args[1], "status": "APPLIED", "new_address": 3}

    def latest(self, gateway_id):
        return {"request_id": REQUEST, "status": "UNCERTAIN", "new_address": 3}

    def reconcile(self, *args):
        self.calls.append(args)
        return {"request_id": args[1], "status": "UNCERTAIN", "reconciled_address": 3}


def client_for(repository):
    app = FastAPI()

    def authenticated(request: Request):
        if request.headers.get("x-test-auth") != "yes":
            raise HTTPException(401)

    def write(request: Request):
        authenticated(request)
        if request.headers.get("x-test-csrf") != "yes":
            raise HTTPException(403)

    install_sensor_address_routes(
        app, repository=repository, authenticated_dependency=Depends(authenticated),
        write_dependency=Depends(write),
        api_error=lambda status, code, message: HTTPException(
            status, detail={"code": code, "message": message},
        ),
        success=lambda request, value: value,
    )
    return TestClient(app)


def test_address_request_rejects_unreviewed_profiles_and_missing_isolation():
    repository = Repository()
    client = client_for(repository)
    path = f"/api/iot/admin/v1/gateways/{GATEWAY}/address-changes"
    body = {
        "request_id": REQUEST, "bus_id": "rs485-1", "profile_id": "LD758C_ID_0064_V1",
        "old_address": 1, "new_address": 3, "isolation_confirmed": True,
    }
    headers = {"x-test-auth": "yes", "x-test-csrf": "yes"}
    assert client.post(path, json=body).status_code == 401
    assert client.post(path, json=body, headers={"x-test-auth": "yes"}).status_code == 403
    for change in (
        {"profile_id": "FC06_ANY_REGISTER"}, {"isolation_confirmed": False},
        {"new_address": 1}, {"new_address": 248}, {"old_address": True},
    ):
        assert client.post(path, json=body | change, headers=headers).status_code == 422
    assert repository.calls == []
    assert client.post(path, json=body, headers=headers).json()["status"] == "PENDING"
    assert repository.calls == [(GATEWAY, REQUEST, "rs485-1", "LD758C_ID_0064_V1", 1, 3, True)]
    assert client.get(path + "/" + REQUEST).status_code == 401
    assert client.get(path + "/" + REQUEST, headers={"x-test-auth": "yes"}).json()["status"] == "APPLIED"
    assert client.get(path, headers={"x-test-auth": "yes"}).json()["status"] == "UNCERTAIN"


def test_reconciliation_requires_two_distinct_probe_ids_and_write_scope():
    repository = Repository()
    client = client_for(repository)
    path = f"/api/iot/admin/v1/gateways/{GATEWAY}/address-changes/{REQUEST}/reconcile"
    old_probe = "33bd8807-8527-4641-8872-79a4c72bd6a3"
    new_probe = "d4b82b53-e68b-4a5c-9a26-1a5c16ecafbb"
    body = {"old_probe_id": old_probe, "new_probe_id": new_probe, "isolation_confirmed": True}
    assert client.post(path, json=body).status_code == 401
    assert client.post(path, json=body, headers={"x-test-auth": "yes"}).status_code == 403
    headers = {"x-test-auth": "yes", "x-test-csrf": "yes"}
    assert client.post(path, json={**body, "new_probe_id": old_probe}, headers=headers).status_code == 422
    assert client.post(path, json={**body, "isolation_confirmed": False}, headers=headers).status_code == 422
    assert repository.calls == []
    assert client.post(path, json=body, headers=headers).json()["reconciled_address"] == 3
    assert repository.calls == [(GATEWAY, REQUEST, old_probe, new_probe, True)]
