"""ASGI contract tests for the opt-in document upload/extraction routes."""

from __future__ import annotations

import base64
from types import SimpleNamespace
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from huahai_iot_admin.sensor_document_api import (
    BATCHES_PATH,
    DOCUMENTS_PATH,
    EXTRACTIONS_PATH,
    _safe_message,
    install_sensor_document_routes,
)
from huahai_iot_admin.sensor_documents import (
    BatchExtractionRequest,
    DocumentBatchUploadRequest,
    DocumentUploadRequest,
    ExtractionRequest,
)

ORG = uuid4()
DOCUMENT_ID = uuid4()
JOB_ID = uuid4()
BATCH_ID = uuid4()
ACTOR_ID = uuid4()
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c49444154789c63f8cfc0000003010100c9fe92ef0000000049454e44ae426082"
)
DEFAULT_PROVIDER = object()


class FakeDocumentRepository:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def upload_document(self, payload, **kwargs):
        self.calls.append(("upload", payload, kwargs))
        assert isinstance(payload, DocumentUploadRequest)
        return {
            "document_id": str(DOCUMENT_ID),
            "organization_id": str(ORG),
            "state": "READY",
            "size_bytes": len(PNG),
            "sha256": "a" * 64,
            "content": base64.b64encode(PNG).decode(),
            "replayed": False,
        }

    def get_document(self, identifier):
        self.calls.append(("get", identifier))
        return {
            "document_id": identifier,
            "organization_id": str(ORG),
            "media_type": "image/png",
            "state": "READY",
            "sha256": "a" * 64,
            "content": base64.b64encode(PNG).decode(),
            "token": "must-not-leak",
        }

    def get_document_content(self, identifier):
        self.calls.append(("content", identifier))
        return {"document_id": identifier, "media_type": "image/png", "content": PNG}

    def list_documents(self, organization_id=None):
        self.calls.append(("list", organization_id))
        return [{"document_id": str(DOCUMENT_ID), "organization_id": str(ORG), "state": "READY"}]

    def enqueue_extraction(self, payload, **kwargs):
        self.calls.append(("enqueue", payload, kwargs))
        assert isinstance(payload, ExtractionRequest)
        return {"job_id": str(JOB_ID), "status": "PENDING", "replayed": False}

    def get_extraction_job(self, identifier):
        self.calls.append(("job", identifier))
        return {"job_id": identifier, "status": "PENDING", "secret": "must-not-leak"}

    def upload_batch(self, payload, **kwargs):
        self.calls.append(("batch-upload", payload, kwargs))
        assert isinstance(payload, DocumentBatchUploadRequest)
        return {
            "batch_id": str(BATCH_ID),
            "organization_id": str(ORG),
            "template_id": payload.template_id,
            "revision": 1,
            "item_count": len(payload.document_ids),
            "total_bytes": len(PNG) * len(payload.document_ids),
            "documents": [
                {"document_id": str(document_id), "state": "READY"} for document_id in payload.document_ids
            ],
            "replayed": False,
        }

    def get_batch(self, identifier):
        self.calls.append(("batch-get", identifier))
        return {
            "batch_id": identifier,
            "organization_id": str(ORG),
            "revision": 1,
            "item_count": 2,
            "documents": [],
        }

    def list_batches(self, organization_id=None):
        self.calls.append(("batch-list", organization_id))
        return [{"batch_id": str(BATCH_ID), "organization_id": str(ORG), "revision": 1}]

    def enqueue_batch_extraction(self, payload, **kwargs):
        self.calls.append(("batch-extract", payload, kwargs))
        assert isinstance(payload, BatchExtractionRequest)
        return {"job_id": str(JOB_ID), "batch_id": str(BATCH_ID), "status": "PENDING", "replayed": False}


def body(**overrides):
    value = {
        "organization_id": str(ORG),
        "template_id": "USR-SS010-TH",
        "filename": "manual.png",
        "content_base64": base64.b64encode(PNG).decode("ascii"),
    }
    value.update(overrides)
    return value


def make_client(*, provider=DEFAULT_PROVIDER, repository=None):
    app = FastAPI()
    repo = repository or FakeDocumentRepository()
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

    install_sensor_document_routes(
        app,
        repository=repo,
        authenticated_dependency=Depends(authenticated),
        write_dependency=Depends(write),
        api_error=lambda status, reason, message: HTTPException(
            status, detail={"reason": reason, "message": message}
        ),
        extraction_provider=provider,
        success=lambda request, value, status_code=200: JSONResponse(
            {"data": value}, status_code=status_code
        ),
    )
    return TestClient(app), repo


def headers(*, write=False, key=None):
    value = {"Authorization": "test"}
    if write:
        value["X-CSRF-Token"] = "csrf"
    if key is not None:
        value["Idempotency-Key"] = key
    return value


def reason(response):
    return response.json()["detail"]["reason"]


def test_provider_uncertain_error_message_warns_without_automatic_retry():
    assert "未自动重试" in _safe_message("AI_PROVIDER_RESULT_UNCERTAIN")
    assert "重复计费" in _safe_message("AI_PROVIDER_RESULT_UNCERTAIN")
    assert "人工核实" in _safe_message("MODEL_EXCERPTS_UNVERIFIED_REQUIRES_HUMAN_CONFIRMATION")


def test_upload_and_get_require_auth_csrf_idempotency_and_redaction():
    client, repo = make_client()
    assert client.post(DOCUMENTS_PATH, json=body()).status_code == 401
    assert client.post(DOCUMENTS_PATH, json=body(), headers=headers()).status_code == 403
    missing_key = client.post(DOCUMENTS_PATH, json=body(), headers=headers(write=True))
    assert missing_key.status_code == 428
    response = client.post(
        DOCUMENTS_PATH,
        json=body(),
        headers=headers(write=True, key="upload-1"),
    )
    assert response.status_code == 201
    assert response.json()["data"]["document_id"] == str(DOCUMENT_ID)
    assert "content" not in response.text
    assert repo.calls[-1][0] == "upload"

    fetched = client.get(f"{DOCUMENTS_PATH}/{DOCUMENT_ID}", headers=headers())
    assert fetched.status_code == 200
    assert "token" not in fetched.text
    assert "content" not in fetched.text

    listed = client.get(DOCUMENTS_PATH, params={"organization_id": str(ORG)}, headers=headers())
    assert listed.status_code == 200
    assert repo.calls[-1] == ("list", str(ORG))

    content = client.get(f"{DOCUMENTS_PATH}/{DOCUMENT_ID}/content", headers=headers())
    assert content.status_code == 200
    assert content.content == PNG
    assert content.headers["cache-control"] == "private, no-store"
    assert content.headers["x-content-type-options"] == "nosniff"
    assert "inline" in content.headers["content-disposition"]


def test_upload_unknown_fields_and_bad_base64_are_rejected_before_repository():
    client, repo = make_client()
    response = client.post(
        DOCUMENTS_PATH,
        json=body(unknown="x"),
        headers=headers(write=True, key="bad-extra"),
    )
    assert response.status_code == 422
    assert repo.calls == []

    response = client.post(
        DOCUMENTS_PATH,
        json=body(content_base64="not base64"),
        headers=headers(write=True, key="bad-base64"),
    )
    assert response.status_code == 422
    assert repo.calls == []


def test_extract_without_provider_returns_explicit_503_and_does_not_enqueue():
    client, repo = make_client(provider=None)
    response = client.post(
        f"{DOCUMENTS_PATH}/{DOCUMENT_ID}/extract",
        json={"expected_document_revision": 1},
        headers=headers(write=True, key="extract-no-provider"),
    )
    assert response.status_code == 503
    assert reason(response) == "AI_NOT_CONFIGURED"
    assert repo.calls == []


def test_extract_is_queued_without_waiting_and_job_get_is_authenticated():
    client, repo = make_client(provider=object())
    response = client.post(
        f"{DOCUMENTS_PATH}/{DOCUMENT_ID}/extract",
        json={"expected_document_revision": 1},
        headers=headers(write=True, key="extract-1"),
    )
    assert response.status_code == 202
    assert response.json()["data"]["status"] == "PENDING"
    assert repo.calls[-1][0] == "enqueue"
    assert repo.calls[-1][1].document_id == DOCUMENT_ID

    fetched = client.get(f"{EXTRACTIONS_PATH}/{JOB_ID}", headers=headers())
    assert fetched.status_code == 200
    assert "secret" not in fetched.text


def test_extract_expected_revision_is_strict_integer():
    client, repo = make_client(provider=object())
    response = client.post(
        f"{DOCUMENTS_PATH}/{DOCUMENT_ID}/extract",
        json={"expected_document_revision": True},
        headers=headers(write=True, key="extract-bool"),
    )
    assert response.status_code == 422
    assert repo.calls == []


def test_batch_routes_reuse_ordered_document_ids_and_require_auth_csrf_idempotency():
    client, repo = make_client()
    payload = {
        "organization_id": str(ORG),
        "template_id": "USR-SS010-TH",
        "hardware_revision": "rev-a",
        "document_ids": [str(DOCUMENT_ID), str(uuid4())],
    }
    assert client.post(BATCHES_PATH, json=payload).status_code == 401
    assert client.post(BATCHES_PATH, json=payload, headers=headers()).status_code == 403
    assert client.post(BATCHES_PATH, json=payload, headers=headers(write=True)).status_code == 428
    created = client.post(
        BATCHES_PATH,
        json=payload,
        headers=headers(write=True, key="batch-1"),
    )
    assert created.status_code == 201
    assert created.json()["data"]["batch_id"] == str(BATCH_ID)
    assert repo.calls[-1][0] == "batch-upload"

    listed = client.get(BATCHES_PATH, params={"organization_id": str(ORG)}, headers=headers())
    assert listed.status_code == 200
    assert repo.calls[-1] == ("batch-list", str(ORG))
    fetched = client.get(f"{BATCHES_PATH}/{BATCH_ID}", headers=headers())
    assert fetched.status_code == 200
    assert repo.calls[-1] == ("batch-get", str(BATCH_ID))

    extracted = client.post(
        f"{BATCHES_PATH}/{BATCH_ID}/extract",
        json={"expected_batch_revision": 1},
        headers=headers(write=True, key="batch-extract-1"),
    )
    assert extracted.status_code == 202
    assert extracted.json()["data"]["batch_id"] == str(BATCH_ID)
    assert repo.calls[-1][0] == "batch-extract"


def test_batch_extract_without_provider_returns_explicit_503():
    client, repo = make_client(provider=None)
    response = client.post(
        f"{BATCHES_PATH}/{BATCH_ID}/extract",
        json={"expected_batch_revision": 1},
        headers=headers(write=True, key="batch-no-provider"),
    )
    assert response.status_code == 503
    assert reason(response) == "AI_NOT_CONFIGURED"
    assert repo.calls == []


def test_pdf_content_is_attachment_with_fixed_server_filename():
    class PdfRepository(FakeDocumentRepository):
        def get_document_content(self, identifier):
            return {"document_id": identifier, "media_type": "application/pdf", "content": b"%PDF-1.7"}

    client, _ = make_client(repository=PdfRepository())
    response = client.get(f"{DOCUMENTS_PATH}/{DOCUMENT_ID}/content", headers=headers())
    assert response.status_code == 200
    assert response.content == b"%PDF-1.7"
    assert "attachment" in response.headers["content-disposition"]
    assert f"sensor-document-{DOCUMENT_ID}.pdf" in response.headers["content-disposition"]


def test_pdf_page_preview_is_authenticated_bounded_local_jpeg(monkeypatch):
    from huahai_iot_admin import local_manual_isolation

    class PdfRepository(FakeDocumentRepository):
        def get_document_content(self, identifier):
            return {"document_id": identifier, "media_type": "application/pdf", "content": b"%PDF-1.7"}

    calls = []

    def render(content, media_type, *, render_pages):
        calls.append((content, media_type, render_pages))
        return {
            "images": [
                {"number": 5, "media_type": "image/jpeg", "data": base64.b64encode(b"\xff\xd8safe").decode()}
            ]
        }

    monkeypatch.setattr(local_manual_isolation, "parse_isolated", render)
    client, _ = make_client(repository=PdfRepository())
    url = f"{DOCUMENTS_PATH}/{DOCUMENT_ID}/preview-page/5"
    assert client.get(url).status_code == 401
    assert client.get(f"{DOCUMENTS_PATH}/{DOCUMENT_ID}/preview-page/65", headers=headers()).status_code == 422
    response = client.get(url, headers=headers())
    assert response.status_code == 200
    assert response.content == b"\xff\xd8safe"
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["cache-control"] == "private, no-store"
    assert calls == [(b"%PDF-1.7", "application/pdf", (5,))]
