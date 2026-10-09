from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.network_settings import AdminNetworkRepository, install_network_routes


class Error(Exception):
    def __init__(self, status, reason, message):
        self.status, self.reason, self.message = status, reason, message


class Repository:
    def __init__(self):
        self.created = []

    def get(self, g):
        return dict(version=0, supported=True, online=True, ready=True, current_mode="LTE")

    def create(self, g, body):
        self.created.append(body.copy())
        return dict(request_id=body["request_id"], status="PENDING", version=1)


def client():
    app = FastAPI()
    repo = Repository()

    async def auth(request: Request):
        if request.headers.get("X-Test-Login") != "authenticated":
            raise HTTPException(401)
        return "test-principal"

    auth_dependency = Depends(auth)

    async def write(request: Request, p=auth_dependency):
        if request.headers.get("X-Test-Csrf") != "test-csrf":
            raise HTTPException(403)
        return p

    @app.exception_handler(Error)
    async def error(request, exception):
        return JSONResponse(
            status_code=exception.status,
            content=dict(reason_code=exception.reason, message=exception.message),
        )

    install_network_routes(
        app,
        repository=repo,
        authenticated_dependency=Depends(auth),
        write_dependency=Depends(write),
        api_error=Error,
        success=lambda req, data: data,
    )
    return TestClient(app), repo


HEADERS = {"X-Test-Login": "authenticated", "X-Test-Csrf": "test-csrf"}


def test_routes_require_authenticated_write_and_do_not_echo_password():
    c, r = client()
    path = f"/api/iot/admin/v1/gateways/{uuid4()}/network-settings"
    assert c.get(path).status_code == 401
    body = dict(
        request_id=str(uuid4()),
        expected_version=0,
        mode="WIFI",
        ssid="field",
        password="test-network-password",
    )
    assert c.post(path, json=body, headers={"X-Test-Login": "authenticated"}).status_code == 403
    response = c.post(path, json=body, headers=HEADERS)
    assert response.status_code == 200 and response.json()["status"] == "PENDING"
    assert (
        "test-network-password" not in response.text and r.created[0]["password"] == "test-network-password"
    )
    body["password"] = "short"
    rejected = c.post(path, json=body, headers=HEADERS)
    assert rejected.status_code == 422 and "short" not in rejected.text
    assert len(r.created) == 1


def test_strict_invalid_fields_and_oversized_input_never_write():
    c, r = client()
    path = f"/api/iot/admin/v1/gateways/{uuid4()}/network-settings"
    for payload in [
        dict(request_id=str(uuid4()), expected_version=True, mode="LTE", ssid="", password=""),
        dict(request_id=str(uuid4()), expected_version=0, mode="AUTO", ssid="", password=""),
        {"password": "private-test-value" * 200},
        [],
    ]:
        response = c.post(path, json=payload, headers=HEADERS)
        assert response.status_code == 422 and "private-test-value" not in response.text
    assert not r.created


@pytest.mark.parametrize("sqlstate", ["40001", "40P01"])
def test_rolled_back_transaction_retry_preserves_exact_request(sqlstate, monkeypatch):
    calls = []

    def rpc(capability, sql, params, **kwargs):
        calls.append((capability, sql, params, kwargs))
        if len(calls) < 3:
            cause = RuntimeError("isolated database rollback")
            cause.sqlstate = sqlstate
            raise MetadataRepositoryError(503, "DB_UNAVAILABLE", "retry test") from cause
        return {"status": "PENDING"}

    repository = SimpleNamespace(
        get_gateway=lambda _: SimpleNamespace(station_id="station"),
        get_station=lambda _: SimpleNamespace(organization_id="organization", station_id="station"),
        _protected_rpc=rpc,
    )
    monkeypatch.setattr("huahai_iot_admin.network_settings.time.sleep", lambda _: None)
    assert AdminNetworkRepository(repository).create(
        str(uuid4()),
        dict(request_id=str(uuid4()), expected_version=0, mode="LTE", ssid="", password=""),
    ) == {"status": "PENDING"}
    assert len(calls) == 3 and calls[0] == calls[1] == calls[2]
    assert calls[0][0] == "gateway.update"


@pytest.mark.parametrize("sqlstate,expected_calls", [("40001", 3), ("08006", 1), (None, 1)])
def test_retries_are_bounded_and_uncertain_connection_is_not_replayed(sqlstate, expected_calls, monkeypatch):
    calls = []

    def rpc(*args, **kwargs):
        calls.append(args)
        cause = RuntimeError("isolated connection failure")
        cause.sqlstate = sqlstate
        raise MetadataRepositoryError(503, "DB_UNAVAILABLE", "retry test") from cause

    repository = SimpleNamespace(
        get_gateway=lambda _: SimpleNamespace(station_id="station"),
        get_station=lambda _: SimpleNamespace(organization_id="organization", station_id="station"),
        _protected_rpc=rpc,
    )
    monkeypatch.setattr("huahai_iot_admin.network_settings.time.sleep", lambda _: None)
    with pytest.raises(MetadataRepositoryError):
        AdminNetworkRepository(repository).create(
            str(uuid4()),
            dict(request_id=str(uuid4()), expected_version=0, mode="LTE", ssid="", password=""),
        )
    assert len(calls) == expected_calls
