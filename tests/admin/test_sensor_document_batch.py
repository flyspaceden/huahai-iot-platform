"""Pure bounded multi-photo document-batch contracts."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from huahai_iot.vision_provider import ResponsesVisionProvider
from huahai_iot_admin.sensor_documents import (
    MODEL_EXCERPTS_UNVERIFIED,
    BatchExtractionRequest,
    DocumentBatchUploadRequest,
    DocumentState,
    ExtractionWorker,
    FixedVisionProvider,
    ProviderExtractionResult,
    SensorDocument,
    SensorDocumentBatch,
    build_reviewable_batch_draft,
)

ORG = uuid4()
ACTOR = uuid4()
NOW = datetime(2026, 9, 17, tzinfo=UTC)


def document(*, document_id=None, content=b"page-a", filename="manual-a.png"):
    document_id = document_id or uuid4()
    return SensorDocument(
        document_id=document_id,
        organization_id=ORG,
        template_id="model-a",
        hardware_revision="rev-a",
        original_filename=filename,
        media_type="image/png",
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        state=DocumentState.READY,
        quarantine_reason=None,
        uploaded_by=ACTOR,
        original_request_actor=ACTOR,
        created_at=NOW,
        updated_at=NOW,
    )


def batch(*, documents=None):
    documents = tuple(documents or (document(), document(content=b"page-b", filename="manual-b.png")))
    return SensorDocumentBatch(
        batch_id=uuid4(),
        organization_id=ORG,
        template_id="model-a",
        hardware_revision="rev-a",
        item_count=len(documents),
        total_bytes=sum(item.size_bytes for item in documents),
        created_by=ACTOR,
        original_request_actor=ACTOR,
        documents=documents,
        created_at=NOW,
        updated_at=NOW,
    )


def request(*, document_ids=None, organization_id=ORG, template_id="model-a"):
    return DocumentBatchUploadRequest(
        organization_id=organization_id,
        template_id=template_id,
        hardware_revision="rev-a",
        document_ids=tuple(document_ids or (uuid4(), uuid4())),
    )


def running_job(batch_id):
    return {
        "job_id": str(uuid4()),
        "document_id": str(uuid4()),
        "batch_id": str(batch_id),
        "organization_id": str(ORG),
        "expected_document_revision": 1,
        "requested_by": str(ACTOR),
        "status": "RUNNING",
        "attempts": 1,
        "max_attempts": 5,
        "lease_until": NOW.isoformat(),
        "lease_token": str(uuid4()),
        "worker_id": "batch-worker",
        "provider_code": None,
        "error_code": None,
        "draft_payload": None,
        "draft_id": None,
        "revision": 2,
        "created_at": NOW.isoformat(),
        "updated_at": NOW.isoformat(),
    }


def test_batch_request_is_ordered_id_only_and_bounded():
    ids = (uuid4(), uuid4())
    value = request(document_ids=ids)
    assert value.document_ids == ids
    with pytest.raises(ValidationError):
        request(document_ids=(ids[0],))
    with pytest.raises(ValidationError, match="DOCUMENT_BATCH_DOCUMENT_DUPLICATE"):
        request(document_ids=(ids[0], ids[0]))
    with pytest.raises(ValidationError):
        DocumentBatchUploadRequest(
            organization_id=ORG,
            template_id="model-a",
            hardware_revision="rev-a",
            document_ids=(ids[0], ids[1], uuid4()),
            unexpected="mixed-model",
        )


def test_batch_draft_retains_each_document_hash_and_blocks_publish_on_model_excerpt():
    source = batch()
    draft = build_reviewable_batch_draft(
        batch=source,
        result=ProviderExtractionResult(candidate={"blocks": []}, excerpts=("page text",)),
        requested_by=ACTOR,
    )
    assert draft.source_ref == f"sensor-document-batch:{source.batch_id}"
    assert [item.source_ref for item in draft.evidence] == [
        f"sensor-document:{item.document_id}" for item in source.documents
    ]
    assert [item.sha256 for item in draft.evidence] == [item.sha256 for item in source.documents]
    assert draft.evidence[0].locator == "provider-extraction-unverified-page-1"
    assert draft.evidence[0].excerpt == "[MODEL_UNVERIFIED][PAGE 1] page text"
    assert draft.unresolved_issues == (MODEL_EXCERPTS_UNVERIFIED,)


def test_fixed_provider_receives_ordered_multi_image_payload():
    source = batch()
    calls = []

    def transport(origin, token, body, timeout):
        calls.append((origin, token, json.loads(body), timeout))
        return b'{"candidate":{"batch":true}}'

    provider = FixedVisionProvider(
        origin="https://vision.example.test",
        allowlisted_origins=frozenset({"https://vision.example.test"}),
        token_file=Path("/configured/token"),
        token_loader=lambda _path: "test-token",
        transport=transport,
    )
    result = provider.extract_batch(
        documents=source.documents,
        contents=(b"page-a", b"page-b"),
    )
    assert result.candidate == {"batch": True}
    assert calls[0][2]["schema"] == "HH-SENSOR-DOCUMENT-BATCH-V1"
    assert [item["document_id"] for item in calls[0][2]["documents"]] == [
        str(item.document_id) for item in source.documents
    ]


def test_responses_provider_receives_each_page_as_an_input_image(tmp_path):
    source = batch()
    key_file = tmp_path / "responses.key"
    key_file.write_text("test-token", encoding="ascii")
    key_file.chmod(0o600)
    calls = []

    def transport(endpoint, token, body, timeout):
        calls.append((endpoint, token, json.loads(body), timeout))
        return (
            b'{"status":"completed","output":[{"type":"message",'
            b'"content":[{"type":"output_text","text":"{\\"candidate\\":{\\"batch\\":true}}"}]}]}'
        )

    provider = ResponsesVisionProvider(
        endpoint="https://vision.example.test/v1/responses",
        allowed_origin="https://vision.example.test",
        model="vision-v1",
        key_file=key_file,
        approved=True,
        transport=transport,
    )
    result = provider.extract_batch(
        documents=source.documents,
        contents=(b"page-a", b"page-b"),
    )
    assert result.candidate == {"batch": True}
    content = calls[0][2]["input"][0]["content"]
    assert [part["type"] for part in content] == ["input_text", "input_image", "input_image"]


class BatchRepository:
    def __init__(self, source):
        self.source = source
        self.job = running_job(source.batch_id)
        self.failed = []
        self.completed = []

    def claim_extraction_job(self, worker_id):
        self.job["worker_id"] = worker_id
        return self.job

    def get_claimed_batch(self, job_id, attempt, lease_token):
        assert attempt == 1
        assert str(lease_token) == self.job["lease_token"]
        return self.source, (b"page-a", b"page-b")

    def complete_claimed_batch(self, *args, **kwargs):
        self.completed.append((args, kwargs))
        return {"status": "SUCCEEDED", "batch_id": str(self.source.batch_id)}

    def fail_claimed_extraction(self, *args, **kwargs):
        self.failed.append((args, kwargs))


class BatchProvider:
    provider_code = "TEST_BATCH"

    def extract_batch(self, *, documents, contents):
        assert len(documents) == len(contents) == 2
        assert contents == (b"page-a", b"page-b")
        return ProviderExtractionResult(candidate={"batch": True})


def test_batch_worker_uses_lease_bound_batch_and_never_single_page_fallback():
    source = batch()
    repository = BatchRepository(source)
    result = ExtractionWorker(
        repository,
        provider=BatchProvider(),
        worker_id="batch-worker",
    ).run_once()
    assert result["status"] == "SUCCEEDED"
    assert len(repository.completed) == 1
    assert repository.failed == []
    assert repository.completed[0][1]["provider_code"] == "TEST_BATCH"


def test_batch_provider_scope_is_immutable_and_request_is_strict():
    first, second = document(), document(content=b"page-b", filename="manual-b.png")
    mismatched = document(content=b"page-c", filename="manual-c.png")
    mismatched = mismatched.model_copy(update={"template_id": "model-b"})
    source = batch(documents=(first, second))
    with pytest.raises(ValidationError):
        SensorDocumentBatch.model_validate({**source.model_dump(mode="json"), "documents": [
            first.model_dump(mode="json"), mismatched.model_dump(mode="json")
        ]})
    assert (
        BatchExtractionRequest(batch_id=source.batch_id, expected_batch_revision=1).batch_id
        == source.batch_id
    )
    with pytest.raises(ValidationError):
        BatchExtractionRequest(batch_id=source.batch_id, expected_batch_revision=True)
