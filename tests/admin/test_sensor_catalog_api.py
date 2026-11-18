"""ASGI boundary tests for the opt-in template catalog factory."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from test_sensor_catalog import draft

from huahai_iot_admin.sensor_catalog import TemplateDraftInput
from huahai_iot_admin.sensor_catalog_api import (
    TEMPLATE_CATALOG_PATH,
    install_sensor_catalog_routes,
)
from huahai_iot_admin.sensor_catalog_repository import SensorTemplateCatalogRepository

ORG = uuid4()
DRAFT_ID = uuid4()
ACTOR_ID = uuid4()


class FakeCatalogRepository:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.draft = {
            **draft().model_dump(mode="json"),
            "draft_id": str(DRAFT_ID),
            "created_by": str(ACTOR_ID),
            "revision": 1,
            "status": "DRAFT",
            "published_version": None,
            "published_at": None,
            "published_by": None,
        }

    def list_templates(self, organization_id=None):
        self.calls.append(("list", organization_id))
        return {
            "published": [],
            "drafts": [self.draft],
            "password": "must-not-leak",
        }

    def list_summary(self, organization_id):
        self.calls.append(("summary", organization_id))
        return {"published": [], "drafts": [{"draft_id": str(DRAFT_ID), "status": "DRAFT"}]}

    def get_draft(self, draft_id):
        self.calls.append(("get_draft", draft_id))
        return self.draft | {"control_key": "must-not-leak"}

    def get_template(self, template_id, version, *, organization_id):
        self.calls.append(("get_template", template_id, version, organization_id))
        return {"template_id": template_id, "version": version, "organization_id": organization_id}

    def create_draft(self, payload, **kwargs):
        self.calls.append(("create", payload, kwargs))
        assert isinstance(payload, TemplateDraftInput)
        return {"draft_id": str(DRAFT_ID), "revision": 1, "replayed": False}

    def update_draft(self, draft_id, payload, **kwargs):
        self.calls.append(("update", draft_id, payload, kwargs))
        assert isinstance(payload, TemplateDraftInput)
        return {"draft_id": draft_id, "revision": 2, "replayed": False}

    def publish_draft(self, draft_id, **kwargs):
        self.calls.append(("publish", draft_id, kwargs))
        return {
            "template_id": "USR-SS010-TH",
            "version": 1,
            "template_hash": "a" * 64,
            "replayed": False,
            "secret": "must-not-leak",
        }


def make_client(repository=None):
    app = FastAPI()
    repo = repository or FakeCatalogRepository()
    principal = SimpleNamespace(user=SimpleNamespace(user_id=str(ACTOR_ID)))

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

    install_sensor_catalog_routes(
        app,
        repository=repo,
        authenticated_dependency=Depends(authenticated),
        write_dependency=Depends(write),
        api_error=api_error,
        success=success,
    )
    return TestClient(app), repo


def headers(*, write=False, key=None):
    value = {"Authorization": "test"}
    if write:
        value["X-CSRF-Token"] = "csrf"
    if key is not None:
        value["Idempotency-Key"] = key
    return value


def test_catalog_list_get_and_published_get_require_auth_and_redact_secrets():
    client, repo = make_client()
    assert client.get(TEMPLATE_CATALOG_PATH).status_code == 401
    listed = client.get(TEMPLATE_CATALOG_PATH, headers=headers())
    assert listed.status_code == 200
    assert "password" not in listed.text
    assert listed.json()["data"]["drafts"][0]["template_id"] == "USR-SS010-TH"

    fetched = client.get(f"{TEMPLATE_CATALOG_PATH}/drafts/{DRAFT_ID}", headers=headers())
    assert fetched.status_code == 200
    assert "control_key" not in fetched.text

    version = client.get(
        f"{TEMPLATE_CATALOG_PATH}/USR-SS010-TH/versions/1",
        params={"organization_id": str(ORG)},
        headers=headers(),
    )
    assert version.status_code == 200
    assert repo.calls[-1] == ("get_template", "USR-SS010-TH", 1, str(ORG))


def test_catalog_summary_is_opt_in_and_requires_an_organization():
    client, repo = make_client()
    assert client.get(TEMPLATE_CATALOG_PATH, params={"summary": "true"}, headers=headers()).status_code == 422
    result = client.get(
        TEMPLATE_CATALOG_PATH,
        params={"summary": "true", "organization_id": str(ORG)},
        headers=headers(),
    )
    assert result.status_code == 200
    assert result.json()["data"]["drafts"] == [{"draft_id": str(DRAFT_ID), "status": "DRAFT"}]
    assert repo.calls[-1] == ("summary", ORG)


def test_create_draft_requires_write_dependency_and_idempotency_key():
    client, repo = make_client()
    body = draft().model_dump(mode="json")
    path = f"{TEMPLATE_CATALOG_PATH}/drafts"
    assert client.post(path, json=body, headers=headers()).status_code == 403
    missing_key = client.post(path, json=body, headers=headers(write=True))
    assert missing_key.status_code == 428
    assert missing_key.json()["detail"]["reason"] == "IDEMPOTENCY_KEY_REQUIRED"
    created = client.post(path, json=body, headers=headers(write=True, key="create-1"))
    assert created.status_code == 201
    assert created.json()["data"]["draft_id"] == str(DRAFT_ID)
    assert repo.calls[-1][0] == "create"


def test_saved_draft_exposes_decode_preview_not_a_live_sensor_reading():
    client, repo = make_client()
    path = f"{TEMPLATE_CATALOG_PATH}/drafts/{DRAFT_ID}"
    response = client.get(path, headers=headers())
    preview = response.json()["data"]["sample_preview"]
    assert preview and preview[0]["status"] == "DECODED"
    assert preview[0]["values"]
    repo.draft["sample_frames"][0]["raw_hex"] = "010304000000000000"
    broken = client.get(path, headers=headers()).json()["data"]["sample_preview"][0]
    assert broken["status"] == "INVALID" and broken["reason_code"] == "SAMPLE_FRAME_CRC_INVALID"


def test_publish_requires_strict_confirmation_and_does_not_echo_secrets():
    client, repo = make_client()
    path = f"{TEMPLATE_CATALOG_PATH}/drafts/{DRAFT_ID}/publish"
    invalid = client.post(
        path,
        json={"expected_revision": 1, "confirmed": "true"},
        headers=headers(write=True, key="publish-invalid"),
    )
    assert invalid.status_code == 422
    assert repo.calls == []

    published = client.post(
        path,
        json={"expected_revision": 1, "confirmed": True},
        headers=headers(write=True, key="publish-1"),
    )
    assert published.status_code == 200
    assert published.json()["data"]["version"] == 1
    assert "secret" not in published.text
    assert repo.calls[0][0] == "publish"


def test_update_draft_is_csrf_and_idempotency_protected_with_expected_revision():
    client, repo = make_client()
    path = f"{TEMPLATE_CATALOG_PATH}/drafts/{DRAFT_ID}"
    body = draft().model_dump(mode="json") | {"expected_revision": 1}
    assert client.patch(path, json=body, headers=headers()).status_code == 403
    missing_key = client.patch(path, json=body, headers=headers(write=True))
    assert missing_key.status_code == 428
    response = client.patch(path, json=body, headers=headers(write=True, key="update-1"))
    assert response.status_code == 200
    assert response.json()["data"]["revision"] == 2
    assert repo.calls[-1][0] == "update"
    assert repo.calls[-1][3]["expected_revision"] == 1


def test_repository_dependency_shape_is_explicitly_protected_rpc_only():
    repository = SensorTemplateCatalogRepository(object())
    try:
        repository.list_templates()
    except Exception as error:
        assert getattr(error, "reason_code", None) == "CATALOG_REPOSITORY_UNAVAILABLE"
    else:  # pragma: no cover
        raise AssertionError("a direct table adapter must not be accepted")
