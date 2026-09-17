"""Pure tests for the bounded source-document and extraction contracts."""

from __future__ import annotations

import base64
import hashlib
import json
import struct
import zlib
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from huahai_iot_admin.sensor_catalog import TemplateDraftInput
from huahai_iot_admin.sensor_documents import (
    MAX_DOCUMENT_BYTES,
    DocumentUploadRequest,
    ExtractionWorker,
    FixedVisionProvider,
    ProviderExtractionResult,
    SensorDocument,
    SensorDocumentError,
    build_reviewable_draft,
    validate_upload,
)

ORG = uuid4()
ACTOR = uuid4()
NOW = datetime(2026, 9, 17, tzinfo=UTC)
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c49444154789c63f8cfc0000003010100c9fe92ef0000000049454e44ae426082"
)


def png(width: int = 1, height: int = 1) -> bytes:
    signature = b"\x89PNG\r\n\x1a\n"

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        return struct.pack(">I", len(data)) + kind + data + crc

    return (
        signature
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00"))
        + chunk(b"IEND", b"")
    )


def upload(
    *, filename: str = "manual.png", content: bytes | None = None, **overrides
) -> DocumentUploadRequest:
    if content is None:
        content = PNG
    value = {
        "organization_id": ORG,
        "template_id": "USR-SS010-TH",
        "filename": filename,
        "content_base64": base64.b64encode(content).decode("ascii"),
    }
    value.update(overrides)
    return DocumentUploadRequest(**value)


def document(*, state: str = "READY", content: bytes | None = None) -> SensorDocument:
    content = content or PNG
    return SensorDocument(
        document_id=uuid4(),
        organization_id=ORG,
        template_id="USR-SS010-TH",
        original_filename="manual.png",
        media_type="image/png",
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        state=state,
        quarantine_reason=None if state == "READY" else "PARSER_UNSUPPORTED",
        uploaded_by=ACTOR,
        original_request_actor=ACTOR,
        created_at=NOW,
        updated_at=NOW,
    )


def job(*, status: str = "RUNNING", document_id: UUID | None = None) -> dict[str, object]:
    document_id = document_id or uuid4()
    return {
        "job_id": str(uuid4()),
        "document_id": str(document_id),
        "organization_id": str(ORG),
        "expected_document_revision": 1,
        "requested_by": str(ACTOR),
        "status": status,
        "attempts": 1,
        "max_attempts": 5,
        "lease_until": None,
        "worker_id": "worker-a",
        "provider_code": "TEST_ONLY",
        "error_code": None,
        "draft_payload": None,
        "draft_id": None,
        "revision": 2,
        "created_at": NOW.isoformat(),
        "updated_at": NOW.isoformat(),
    }


def test_upload_requires_base64_signature_extension_and_eight_mib_bound() -> None:
    validated = validate_upload(upload())
    assert validated.media_type == "image/png"
    assert validated.state == "READY"
    assert validated.sha256 == hashlib.sha256(validated.content).hexdigest()

    for kwargs in ({"filename": "../evil.png"}, {"filename": "evil.txt"}):
        with pytest.raises(ValidationError):
            upload(**kwargs)
    with pytest.raises(SensorDocumentError, match="DOCUMENT_EXTENSION_SIGNATURE_MISMATCH"):
        validate_upload(upload(filename="evil.jpg"))
    with pytest.raises(SensorDocumentError):
        validate_upload(upload(content=b"not-a-png"))
    with pytest.raises(ValidationError):
        upload(content_base64="not base64")

    with pytest.raises(ValidationError, match="DOCUMENT_SIZE_INVALID"):
        upload(content=b"\x89PNG\r\n\x1a\n" + b"x" * MAX_DOCUMENT_BYTES)


def test_pdf_and_docx_are_retained_as_quarantined_unsupported_until_parser_exists() -> None:
    pdf = validate_upload(upload(filename="manual.pdf", content=b"%PDF-1.7 source"))
    assert pdf.media_type == "application/pdf"
    assert pdf.state == "QUARANTINED"
    assert pdf.quarantine_reason == "PARSER_UNSUPPORTED"

    docx = validate_upload(upload(filename="manual.docx", content=b"PK\x03\x04zip-source"))
    assert docx.media_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    assert docx.state == "QUARANTINED"
    assert docx.quarantine_reason == "PARSER_UNSUPPORTED"


def test_upload_request_rejects_arbitrary_paths_and_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        DocumentUploadRequest(
            **upload().model_dump(),
            path="/tmp/secret",
        )
    for filename in ("a/b.png", "a\\b.png", ".", "..", "x.exe"):
        with pytest.raises(ValidationError):
            upload(filename=filename)
    assert upload(filename="土壤传感器说明书.png").filename == "土壤传感器说明书.png"
    with pytest.raises(ValidationError):
        upload(filename="a\u202e.png")


def test_image_structure_is_bounded_beyond_magic_bytes():
    with pytest.raises(SensorDocumentError, match="DOCUMENT_IMAGE_STRUCTURE_INVALID"):
        validate_upload(upload(content=b"\x89PNG\r\n\x1a\n"))
    with pytest.raises(SensorDocumentError, match="DOCUMENT_IMAGE_DIMENSIONS_INVALID"):
        validate_upload(upload(content=png(20_000, 1)))

    jpeg = (
        b"\xff\xd8\xff\xe0\x00\x10"
        + b"\x00" * 14
        + bytes.fromhex("ffc00011080001000103011100021100031100ffd9")
    )
    validated = validate_upload(upload(filename="传感器.jpg", content=jpeg))
    assert validated.media_type == "image/jpeg"
    assert validated.validation_label == "STRUCTURE_VALIDATED_NOT_SCANNED"


def test_provider_result_is_strict_bounded_and_extra_fields_are_untrusted() -> None:
    result = ProviderExtractionResult(candidate={"blocks": []}, unresolved_issues=("待核对",))
    assert result.candidate == {"blocks": []}
    with pytest.raises(ValidationError):
        ProviderExtractionResult(candidate={"eval": "raw"})
    with pytest.raises(ValidationError):
        ProviderExtractionResult(candidate={"nested": object()})
    with pytest.raises(ValidationError):
        ProviderExtractionResult(candidate={"control_key": "must-reject"})
    with pytest.raises(ValidationError):
        ProviderExtractionResult(candidate={"api-key": "must-reject"})
    with pytest.raises(ValidationError):
        ProviderExtractionResult(candidate={"x": "y"}, unexpected="ignore")
    with pytest.raises(ValidationError):
        ProviderExtractionResult(unresolved_issues=tuple("x" for _ in range(65)))
    with pytest.raises(ValidationError, match="EXTRACTION_CANDIDATE_OR_ISSUE_REQUIRED"):
        ProviderExtractionResult()


def test_fixed_vision_provider_uses_only_injected_transport_and_server_document_hash() -> None:
    content = PNG
    item = document(content=content)
    calls: list[tuple] = []

    def transport(origin, token, request_body, timeout):
        calls.append((origin, token, json.loads(request_body), timeout))
        return b'{"candidate":{"template_id":"USR-SS010-TH"},"unresolved_issues":["manual"]}'

    provider = FixedVisionProvider(
        origin="https://vision.example.test",
        allowlisted_origins=frozenset({"https://vision.example.test"}),
        token_file=Path("/configured/token"),
        token_loader=lambda path: "test-token",
        transport=transport,
    )
    result = provider.extract(document=item, content=content)
    assert result.unresolved_issues == ("manual",)
    assert calls[0][0:2] == ("https://vision.example.test", "test-token")
    assert calls[0][2]["sha256"] == item.sha256
    assert calls[0][2]["document_id"] == str(item.document_id)
    assert "source_ref" not in calls[0][2]

    with pytest.raises(ValueError, match="VISION_ORIGIN_NOT_ALLOWLISTED"):
        FixedVisionProvider(
            origin="https://evil.example.test",
            allowlisted_origins=frozenset({"https://vision.example.test"}),
            token_file=Path("/configured/token"),
            transport=transport,
        )


def test_reviewable_draft_uses_deterministic_server_evidence_and_original_actor() -> None:
    item = document()
    result = ProviderExtractionResult(candidate={"candidate": "untrusted"}, excerpts=("page 2",))
    first = build_reviewable_draft(document=item, result=result, requested_by=ACTOR)
    second = build_reviewable_draft(document=item, result=result, requested_by=ACTOR)
    assert first.source_ref == f"sensor-document:{item.document_id}"
    assert first.evidence[0].sha256 == item.sha256
    assert first.evidence[0].source_ref == first.source_ref
    assert first.evidence[0].evidence_id == second.evidence[0].evidence_id
    assert first.evidence[0].locator == "provider-extraction-unverified"
    assert first.evidence[0].excerpt == "[MODEL_UNVERIFIED] page 2"
    assert first.unresolved_issues == ("MODEL_EXCERPTS_UNVERIFIED_REQUIRES_HUMAN_CONFIRMATION",)
    assert first.description.endswith(str(ACTOR) + "。")
    assert first.candidate == result.candidate
    assert first.sample_frames == ()


class FakeWorkerRepository:
    def __init__(self, item: SensorDocument, queued_job: dict[str, object]):
        self.item = item
        self.queued_job = queued_job
        self.failed: list[tuple] = []
        self.completed: list[tuple] = []

    def claim_extraction_job(self, worker_id):
        self.queued_job["worker_id"] = worker_id
        return self.queued_job

    def get_document(self, document_id):
        return self.item.model_dump(mode="json")

    def fail_extraction_job(self, *args, **kwargs):
        self.failed.append((args, kwargs))

    def complete_extraction_job(self, job_id, draft, *, draft_id=None, provider_code=None):
        self.completed.append((job_id, draft, draft_id, provider_code))
        return {"status": "SUCCEEDED", "draft_payload": draft.model_dump(mode="json")}


class FakeProvider:
    provider_code = "TEST_ONLY"

    def __init__(self, result):
        self.result = result
        self.calls = 0

    def extract(self, *, document, content):
        self.calls += 1
        return self.result


def test_worker_claims_async_job_validates_hash_and_creates_draft_only() -> None:
    item = document()
    queued = job(document_id=item.document_id)
    repository = FakeWorkerRepository(item, queued)
    sink_calls: list[tuple[TemplateDraftInput, UUID]] = []
    worker = ExtractionWorker(
        repository,
        provider=FakeProvider(ProviderExtractionResult(candidate={"candidate": "value"})),
        content_reader=lambda identifier: PNG,
        draft_sink=lambda draft, actor: sink_calls.append((draft, actor)) or {"draft_id": str(uuid4())},
        worker_id="test-worker",
    )
    result = worker.run_once()
    assert result["status"] == "SUCCEEDED"
    assert sink_calls[0][1] == ACTOR
    assert sink_calls[0][0].evidence[0].sha256 == item.sha256
    assert repository.failed == []
    assert len(repository.completed) == 1


def test_worker_no_provider_fails_job_without_making_ai_call() -> None:
    item = document()
    repository = FakeWorkerRepository(item, job(document_id=item.document_id))
    with pytest.raises(SensorDocumentError, match="AI_NOT_CONFIGURED"):
        ExtractionWorker(
            repository,
            provider=None,
            content_reader=lambda identifier: b"unused",
        ).run_once()
    assert repository.failed[0][0][1] == "AI_NOT_CONFIGURED"
    assert repository.failed[0][1]["retryable"] is False


def test_worker_rejects_unsupported_document_and_content_integrity_mismatch() -> None:
    quarantined = document(state="QUARANTINED", content=b"%PDF-1.7 source")
    repository = FakeWorkerRepository(quarantined, job(document_id=quarantined.document_id))
    with pytest.raises(SensorDocumentError, match="DOCUMENT_PARSER_UNSUPPORTED"):
        ExtractionWorker(
            repository,
            provider=FakeProvider(
                ProviderExtractionResult(unresolved_issues=("document unsupported",))
            ),
            content_reader=lambda identifier: b"%PDF-1.7 source",
        ).run_once()
    assert repository.failed[0][0][1] == "DOCUMENT_PARSER_UNSUPPORTED"

    ready = document()
    repository = FakeWorkerRepository(ready, job(document_id=ready.document_id))
    with pytest.raises(SensorDocumentError, match="DOCUMENT_CONTENT_INTEGRITY_FAILED"):
        ExtractionWorker(
            repository,
            provider=FakeProvider(
                ProviderExtractionResult(unresolved_issues=("content mismatch",))
            ),
            content_reader=lambda identifier: b"different",
        ).run_once()
    assert repository.failed[0][0][1] == "DOCUMENT_CONTENT_INTEGRITY_FAILED"
