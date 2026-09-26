"""HTTP boundary for one scoped, CSRF-protected read probe."""

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from huahai_iot_admin.sensor_diagnostic_api import install_sensor_diagnostic_routes

GATEWAY = "b6d154ff-e132-45f9-90fb-1b677f9d6b2d"
REQUEST = "12478ebc-b614-49ed-af1f-b200534c5502"


class Repository:
    calls = []

    def create(self, *args):
        self.calls.append(args)
        return {"request_id": args[1], "status": "PENDING"}

    def get(self, *args):
        self.calls.append(args)
        return {"request_id": args[1], "status": "OK", "raw_frame_hex": "05030803e80117006800331ce7",
                "address": 5, "function": 3, "start": 0, "count": 4,
                "observed_at_ms": 1800000000000}


def client_for(repository):
    app = FastAPI()

    def authenticated(request: Request):
        if request.headers.get("x-test-auth") != "yes":
            raise HTTPException(401)

    def write(request: Request):
        authenticated(request)
        if request.headers.get("x-test-csrf") != "yes":
            raise HTTPException(403)

    install_sensor_diagnostic_routes(
        app, repository=repository, authenticated_dependency=Depends(authenticated),
        write_dependency=Depends(write),
        api_error=lambda status, code, message: HTTPException(
            status, detail={"code": code, "message": message}
        ),
        success=lambda request, value: value,
    )
    return TestClient(app)


def test_probe_write_requires_auth_csrf_and_strict_read_bounds():
    repository = Repository()
    repository.calls = []
    client = client_for(repository)
    path = f"/api/iot/admin/v1/gateways/{GATEWAY}/diagnostic-reads"
    body = {"request_id": REQUEST, "bus_id": "rs485-1", "address": 5, "function": 3, "start": 0, "count": 4}
    assert client.post(path, json=body).status_code == 401
    assert client.post(path, json=body, headers={"x-test-auth": "yes"}).status_code == 403
    headers = {"x-test-auth": "yes", "x-test-csrf": "yes"}
    assert client.post(path, json={**body, "function": 6}, headers=headers).status_code == 422
    assert client.post(path, json={**body, "count": 17}, headers=headers).status_code == 422
    assert client.post(path, json={**body, "start": 65535, "count": 2}, headers=headers).status_code == 422
    assert repository.calls == []
    assert client.post(path, json=body, headers=headers).json()["status"] == "PENDING"
    assert repository.calls == [(GATEWAY, REQUEST, "rs485-1", 5, 3, 0, 4)]
    assert client.get(path + f"/{REQUEST}").status_code == 401
    assert client.get(path + f"/{REQUEST}", headers={"x-test-auth": "yes"}).json()["status"] == "OK"


def test_live_preview_decodes_only_the_correlated_verified_block():
    repository = Repository()
    client = client_for(repository)
    path = f"/api/iot/admin/v1/gateways/{GATEWAY}/diagnostic-reads/{REQUEST}/preview"
    candidate = {
        "template_id": "soil5", "version": 3, "source_ref": "manual",
        "blocks": [{"block_id": "read-1", "function": 3, "start": 0, "count": 4}],
        "outputs": [{"channel_key": "temperature", "metric_code": 41301, "unit": "℃",
                     "block_id": "read-1", "register_offset": 1, "data_type": "s16",
                     "byte_order": "AB", "scale": 0.1, "offset": 0}],
    }
    headers = {"x-test-auth": "yes", "x-test-csrf": "yes"}
    response = client.post(path, json={"block_id": "read-1", "candidate": candidate}, headers=headers)
    assert response.status_code == 200 and response.json()["values"]["temperature"] == 27.9
    wrong = dict(candidate, blocks=[{"block_id": "read-1", "function": 3, "start": 1, "count": 4}])
    invalid = client.post(path, json={"block_id": "read-1", "candidate": wrong}, headers=headers)
    assert invalid.status_code == 422
