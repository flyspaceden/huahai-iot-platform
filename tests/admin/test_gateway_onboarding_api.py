from types import SimpleNamespace
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from huahai_iot_admin.gateway_onboarding import install_onboarding_routes
from huahai_iot_admin.models import SystemRole


def client(role=SystemRole.STATION_OPERATOR):
    calls = []
    principal = SimpleNamespace(user=SimpleNamespace(roles={role}))

    def auth():
        return principal

    def write(request: Request):
        if request.headers.get("X-CSRF-Token") != "valid":
            raise HTTPException(403)
        return principal

    class Repo:
        def create(self, *args):
            calls.append(("create", args))
            return {"phase": "DRAFT"}

        def mutate(self, *args):
            calls.append(("mutate", args))
            return {"phase": "INSTALLING"}

        def get(self, *args):
            return {"phase": "WAITING_DEVICE"}

        def list(self, *args):
            return []

        def bundles(self):
            return []

    class Delivery:
        def deliver(self, *args):
            calls.append(("delivery", args))
            return {"device_config_b64": "private-test-only"}

    app = FastAPI()
    install_onboarding_routes(
        app,
        repository=Repo(),
        delivery_client=Delivery(),
        authenticated_dependency=Depends(auth),
        write_dependency=Depends(write),
        api_error=lambda s, c, m: HTTPException(s, c),
        success=lambda request, data, status_code=200: JSONResponse(data, status_code=status_code),
    )
    return TestClient(app), calls


def test_create_requires_role_csrf_idempotency_and_strict_target():
    c, calls = client()
    path = "/api/iot/admin/v1/gateway-onboardings"
    body = {"station_id": str(uuid4()), "name": "新盒子"}
    assert c.post(path, json=body).status_code == 403
    assert c.post(path, json=body, headers={"X-CSRF-Token": "valid"}).status_code == 428
    headers = {"X-CSRF-Token": "valid", "Idempotency-Key": "once"}
    assert c.post(path, json=body, headers=headers).status_code == 201
    viewer, _ = client(SystemRole.VIEWER)
    assert viewer.post(path, json=body, headers=headers).status_code == 403
    assert c.post(path, json=body | {"gateway_id": str(uuid4())}, headers=headers).status_code == 422
    assert len(calls) == 1


def test_delivery_is_post_versioned_and_never_cacheable():
    c, calls = client()
    path = f"/api/iot/admin/v1/gateway-onboardings/{uuid4()}/delivery"
    body = {"expected_version": 3, "delivery_token": "x" * 64}
    h = {"X-CSRF-Token": "valid", "Idempotency-Key": "install", "If-Match": '"3"'}
    assert c.post(path, json=body, headers=h | {"If-Match": '"2"'}).status_code == 409
    r = c.post(path, json=body, headers=h)
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store, private"
    assert r.headers["Pragma"] == "no-cache"
    assert [x[0] for x in calls] == ["mutate", "delivery"]


def test_browser_cannot_submit_ready_or_control_secrets_as_probe():
    c, _ = client()
    path = f"/api/iot/admin/v1/gateway-onboardings/{uuid4()}/installation-report"
    h = {"X-CSRF-Token": "valid", "Idempotency-Key": "report", "If-Match": '"1"'}
    assert (
        c.post(path, json={"expected_version": 1, "success": True, "phase": "READY"}, headers=h).status_code
        == 422
    )


def test_probe_without_uname_submits_the_same_body_as_before():
    c, calls = client()
    path = f"/api/iot/admin/v1/gateway-onboardings/{uuid4()}/probe"
    h = {"X-CSRF-Token": "valid", "Idempotency-Key": "probe", "If-Match": '"1"'}
    body = dict(
        hardware="ED1-V2", vendor_firmware="2.1.6", uid="0" * 12, free_bytes=1, existing_identity=False
    )
    assert c.post(path, json=body | {"expected_version": 1}, headers=h).status_code == 200
    assert calls[-1][1][3] == body | {"previous_session_id": None}
    assert (
        c.post(path, json=body | {"expected_version": 1, "uname_machine": "box"}, headers=h).status_code
        == 200
    )
    assert calls[-1][1][3]["uname_machine"] == "box"
