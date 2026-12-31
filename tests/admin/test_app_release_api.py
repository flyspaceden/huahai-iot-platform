"""ASGI boundary tests for the opt-in application-release selection API."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from huahai_iot_admin.app_release_api import (
    DEPLOYMENTS_PATH,
    RELEASES_PATH,
    install_app_release_routes,
)
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.permission_routes import route_permission

GATEWAY = uuid4()
DEPLOYMENT = uuid4()


class FakeReleaseRepository:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    def list_releases(self):
        self.calls.append(("list", ()))
        return {"releases": [{"version": "1.2.0", "package_sha256": "a" * 64}], "token": "redact"}

    def get_deployment(self, deployment_id):
        self.calls.append(("get", (deployment_id,)))
        return {"deployment_id": deployment_id, "status": "PENDING_RELEASE", "control_key": "redact"}

    def get_release(self, version):
        self.calls.append(("release", (version,)))
        return {"version": version, "manifest_raw": "metadata-only"}

    def get_release_files(self, version):
        self.calls.append(("files", (version,)))
        return {"version": version, "files": [{"path": "a.py", "content_b64": "eA=="}]}

    def create_deployment(self, *args, **options):
        self.calls.append(("create", args) if not options else ("create", args, options))
        return {
            "deployment_id": str(DEPLOYMENT),
            "status": "PENDING_RELEASE",
            "device_applied": False,
            "cloud_confirmed": False,
            "secret": "redact",
        }

    def rollback_deployment(self, *args):
        self.calls.append(("rollback", args))
        return {"deployment_id": str(DEPLOYMENT), "status": "PENDING_RELEASE", "device_applied": False}


def make_client(repository: FakeReleaseRepository | None = None):
    app = FastAPI()
    repo = repository or FakeReleaseRepository()
    principal = SimpleNamespace(user=SimpleNamespace(user_id=str(uuid4())))

    def authenticated(request: Request):
        if request.headers.get("Authorization") != "test":
            raise HTTPException(401, "AUTH")
        return principal

    def write(request: Request):
        who = authenticated(request)
        if request.headers.get("X-CSRF-Token") != "csrf":
            raise HTTPException(403, "CSRF")
        return who

    def api_error(status: int, reason: str, message: str):
        return HTTPException(status, detail={"reason": reason, "message": message})

    def success(request: Request, value, *, status_code=200):
        return JSONResponse({"data": value}, status_code=status_code)

    install_app_release_routes(
        app,
        repository=repo,
        authenticated_dependency=Depends(authenticated),
        write_dependency=Depends(write),
        api_error=api_error,
        success=success,
    )
    return TestClient(app), repo


def read_headers() -> dict[str, str]:
    return {"Authorization": "test"}


def write_headers(key: str = "release-once") -> dict[str, str]:
    return read_headers() | {"X-CSRF-Token": "csrf", "Idempotency-Key": key}


def deployment_body(expected_version: int = 0) -> dict[str, object]:
    return {"gateway_id": str(GATEWAY), "release_version": "1.2.0", "expected_version": expected_version}


def test_read_requires_auth_and_redacts_sensitive_values():
    client, repo = make_client()
    assert client.get(RELEASES_PATH).status_code == 401
    response = client.get(RELEASES_PATH, headers=read_headers())
    assert response.status_code == 200
    assert response.json()["data"]["releases"][0]["version"] == "1.2.0"
    assert "token" not in response.text
    release = client.get(f"{RELEASES_PATH}/1.2.0", headers=read_headers())
    assert release.status_code == 200 and release.json()["data"]["version"] == "1.2.0"
    deployment = client.get(f"{DEPLOYMENTS_PATH}/{DEPLOYMENT}", headers=read_headers())
    assert deployment.status_code == 200
    assert "control_key" not in deployment.text
    assert repo.calls[:3] == [("list", ()), ("release", ("1.2.0",)), ("get", (str(DEPLOYMENT),))]


def test_files_only_when_asked_and_both_permissions_are_checked():
    client, repo = make_client()
    path = f"{RELEASES_PATH}/1.2.0"
    assert client.get(path + "?files=true").status_code == 401
    got = client.get(path + "?files=true", headers=read_headers()).json()["data"]
    assert got["files"] == [{"path": "a.py", "content_b64": "eA=="}]  # 内容没被当成敏感字段删掉
    client.get(path + "?files=false", headers=read_headers())
    assert repo.calls == [("files", ("1.2.0",)), ("release", ("1.2.0",))]

    route = RELEASES_PATH + "/{release_version}"
    asked = route_permission(route, "GET", query={"files": "true"})
    assert (asked.code, asked.also) == ("gateway:create", ("gateway:update",))
    for query in (None, {}, {"files": "false"}):
        plain = route_permission(route, "GET", query=query)
        assert (plain.code, plain.also) == ("gateway:read", ())
    assert route_permission(RELEASES_PATH, "GET", query={"files": "true"}).code == "gateway:read"


def test_write_requires_auth_csrf_and_idempotency_and_returns_pending():
    client, repo = make_client()
    path = DEPLOYMENTS_PATH
    assert client.post(path, json=deployment_body()).status_code == 401
    assert client.post(path, json=deployment_body(), headers={"Authorization": "test"}).status_code == 403
    missing = client.post(
        path,
        json=deployment_body(),
        headers={"Authorization": "test", "X-CSRF-Token": "csrf"},
    )
    assert missing.status_code == 428
    response = client.post(path, json=deployment_body(), headers=write_headers())
    assert response.status_code == 202
    assert response.json()["data"]["status"] == "PENDING_RELEASE"
    assert response.json()["data"]["device_applied"] is False
    assert "secret" not in response.text
    assert repo.calls[-1][0] == "create"
    assert repo.calls[-1][1][0] == str(GATEWAY)


def test_replace_pending_is_explicit_and_needs_both_permissions():
    client, repo = make_client()
    for body in ({}, {"replace_pending": False}):  # 不带时和原来一模一样
        assert (
            client.post(DEPLOYMENTS_PATH, json=deployment_body() | body, headers=write_headers()).status_code
            == 202
        )
        assert len(repo.calls[-1]) == 2
    asked = deployment_body() | {"replace_pending": True}
    assert client.post(DEPLOYMENTS_PATH, json=asked, headers=write_headers()).status_code == 202
    assert repo.calls[-1][2] == {"replace_pending": True}
    loose = deployment_body() | {"replace_pending": "true"}
    assert client.post(DEPLOYMENTS_PATH, json=loose, headers=write_headers()).status_code == 422

    need = route_permission(DEPLOYMENTS_PATH, "POST", body=asked)
    assert (need.code, need.also) == ("gateway:update", ("gateway:create",))
    for body in (None, deployment_body(), deployment_body() | {"replace_pending": False}):
        plain = route_permission(DEPLOYMENTS_PATH, "POST", body=body)
        assert (plain.code, plain.also) == ("gateway:update", ())


def test_rollback_uses_same_csrf_and_idempotency_boundary():
    client, repo = make_client()
    path = f"{DEPLOYMENTS_PATH}/{DEPLOYMENT}/rollback"
    assert client.post(path, json={"expected_version": 1}, headers=read_headers()).status_code == 403
    response = client.post(path, json={"expected_version": 1}, headers=write_headers("rollback-once"))
    assert response.status_code == 202
    assert response.json()["data"]["device_applied"] is False
    assert repo.calls[-1][0] == "rollback"


def test_unknown_upload_or_secret_fields_are_not_an_api_surface():
    client, repo = make_client()
    response = client.post(
        DEPLOYMENTS_PATH,
        json=deployment_body() | {"python_file": "print(1)", "control_key": "secret"},
        headers=write_headers(),
    )
    assert response.status_code == 422
    assert repo.calls == []
    assert client.post(RELEASES_PATH + "/upload/file", headers=write_headers()).status_code == 404


def test_stable_domain_error_does_not_echo_database_message():
    class ErrorRepository(FakeReleaseRepository):
        def create_deployment(self, *args):
            raise MetadataRepositoryError(409, "VERSION_CONFLICT", "raw database detail with secret")

    client, _ = make_client(ErrorRepository())
    response = client.post(DEPLOYMENTS_PATH, json=deployment_body(), headers=write_headers("conflict"))
    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "VERSION_CONFLICT"
    assert "raw database" not in response.text
