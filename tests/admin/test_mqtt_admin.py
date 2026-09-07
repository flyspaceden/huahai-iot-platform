from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import SystemRole
from huahai_iot_admin.mqtt_admin import MqttRequest, install_mqtt_admin_routes
from huahai_iot_admin.mqtt_admin_repository import MqttAdminRepository


def client(role=SystemRole.STATION_OPERATOR):
    app = FastAPI()
    calls = []

    def auth():
        return SimpleNamespace(user=SimpleNamespace(roles={role}))

    def write(request: Request):
        if request.headers.get("X-CSRF-Token") != "valid":
            raise HTTPException(403, "CSRF")
        return auth()

    class Repo:
        def station(self, station_id):
            return {"identities": [], "requests": []}

        def request(self, payload, key_hash, trace):
            calls.append((payload, key_hash, trace))
            return {"status": "PENDING_REVIEW", "id": str(uuid4())}

        def review(self, *args):
            calls.append(args)
            return {"status": "APPROVED"}

        def cancel(self, *args):
            calls.append(args)
            return {"status": "CANCELLED"}

    install_mqtt_admin_routes(
        app,
        repository=Repo(),
        authenticated_dependency=Depends(auth),
        write_dependency=Depends(write),
        api_error=lambda status, code, message: HTTPException(status, code),
    )
    return TestClient(app), calls


def body():
    return {
        "station_id": str(uuid4()),
        "gateway_id": str(uuid4()),
        "action": "ENROLL",
        "expected_version": 0,
        "reason": "验证设备接入",
    }


def test_read_is_explicitly_not_deployed():
    c, _ = client(SystemRole.VIEWER)
    value = c.get(f"/api/iot/admin/v1/mqtt/stations/{uuid4()}").json()
    assert value == {
        "identities": [],
        "requests": [],
        "actions": {"request": False},
        "deployment_ready": False,
        "endpoint": None,
    }


def test_request_requires_csrf_role_key_and_returns_pending_only():
    c, calls = client()
    path = "/api/iot/admin/v1/mqtt/requests"
    assert c.post(path, json=body()).status_code == 403
    assert c.post(path, json=body(), headers={"X-CSRF-Token": "valid"}).status_code == 428
    headers = {"X-CSRF-Token": "valid", "Idempotency-Key": "sample-key"}
    response = c.post(path, json=body(), headers=headers)
    assert response.status_code == 202 and response.json()["status"] == "PENDING_REVIEW"
    assert len(calls) == 1 and len(calls[0][1]) == 64
    viewer, _ = client(SystemRole.VIEWER)
    assert viewer.post(path, json=body(), headers=headers).status_code == 403


@pytest.mark.parametrize(
    "patch",
    [
        {"expected_version": True},
        {"expected_version": -1},
        {"expected_version": "1"},
        {"action": "APPROVE"},
        {"reason": "   "},
        {"source_policy": "DEVICE"},
        {"password": "forbidden"},
        {"station_id": "not-a-uuid"},
    ],
)
def test_invalid_request_fields(patch):
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        MqttRequest.model_validate(body() | patch)


def test_memory_repository_cannot_silently_provision():
    with pytest.raises(MetadataRepositoryError) as error:
        MqttAdminRepository(object()).station(str(uuid4()))
    assert error.value.status_code == 503
    assert error.value.reason_code == "MQTT_ADMIN_DISABLED"


def test_review_requires_role_csrf_version_and_idempotency():
    c, calls = client(SystemRole.ORG_ADMIN)
    path = f"/api/iot/admin/v1/mqtt/requests/{uuid4()}/review"
    payload = {"decision": "APPROVE", "version": 1, "note": "独立核验"}
    headers = {"X-CSRF-Token": "valid", "If-Match": "1", "Idempotency-Key": "review-once"}
    assert c.post(path, json=payload).status_code == 403
    assert c.post(path, json=payload, headers={"X-CSRF-Token": "valid"}).status_code == 428
    assert c.post(path, json=payload, headers=headers | {"If-Match": "2"}).status_code == 409
    assert c.post(path, json=payload, headers=headers).status_code == 200
    assert len(calls) == 1
    operator, _ = client()
    assert operator.post(path, json=payload, headers=headers).status_code == 403
    assert c.post(path, json=payload | {"password": "not-allowed"}, headers=headers).status_code == 422


def test_cancel_uses_same_write_guards():
    c, calls = client()
    path = f"/api/iot/admin/v1/mqtt/requests/{uuid4()}/cancel"
    headers = {"X-CSRF-Token": "valid", "If-Match": "1", "Idempotency-Key": "cancel-once"}
    assert c.post(path, json={"version": 1}, headers=headers).status_code == 200
    assert len(calls) == 1


def test_integrated_admin_routes_require_existing_session():
    from huahai_iot_admin.api import AdminSettings, create_admin_app

    integrated = TestClient(create_admin_app(settings=AdminSettings(require_login_mfa=False)))
    assert integrated.get(f"/api/iot/admin/v1/mqtt/stations/{uuid4()}").status_code == 401
    assert integrated.post("/api/iot/admin/v1/mqtt/requests", json=body()).status_code == 403
    assert (
        integrated.post(
            "/api/iot/admin/v1/mqtt/requests",
            json=body(),
            headers={"Origin": "https://iot-admin.huahainongke.com"},
        ).status_code
        == 401
    )


def test_repository_forwards_organization_and_station_capability():
    station_id, org_id = str(uuid4()), str(uuid4())

    class Repo:
        def get_station(self, identifier):
            return SimpleNamespace(organization_id=org_id)

        def _protected_rpc(self, action, statement, params, **kw):
            assert action == "gateway.read"
            assert kw["station_id"] == station_id and kw["organization_id"] == org_id
            return {}

    assert MqttAdminRepository(Repo()).station(station_id) == {}
