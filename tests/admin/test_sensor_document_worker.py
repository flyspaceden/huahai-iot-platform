"""Pure contract checks for the standalone sensor-document worker runtime."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from huahai_iot_admin.sensor_document_worker import (
    HttpsJsonTransport,
    NoRedirectHandler,
    SensorDocumentWorkerRepository,
    build_document_worker,
    build_provider_from_environment,
)
from huahai_iot_admin.sensor_documents import (
    MAX_PROVIDER_RESPONSE_BYTES,
    DocumentState,
    ExtractionWorker,
    FixedVisionProvider,
    ProviderExtractionResult,
    SensorDocument,
    SensorDocumentError,
    build_reviewable_draft,
)

ORG = uuid4()
ACTOR = uuid4()
NOW = datetime(2026, 9, 17, tzinfo=UTC)
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c49444154789c63f8cfc0000003010100c9fe92ef0000000049454e44ae426082"
)


def document() -> SensorDocument:
    return SensorDocument(
        document_id=uuid4(),
        organization_id=ORG,
        template_id="USR-SS010-TH",
        original_filename="manual.png",
        media_type="image/png",
        size_bytes=len(PNG),
        sha256=hashlib.sha256(PNG).hexdigest(),
        state=DocumentState.READY,
        uploaded_by=ACTOR,
        original_request_actor=ACTOR,
        created_at=NOW,
        updated_at=NOW,
    )


def running_job(item: SensorDocument) -> dict[str, object]:
    return {
        "job_id": str(uuid4()),
        "document_id": str(item.document_id),
        "organization_id": str(ORG),
        "expected_document_revision": 1,
        "requested_by": str(ACTOR),
        "status": "RUNNING",
        "attempts": 1,
        "max_attempts": 5,
        "lease_until": NOW.isoformat(),
        "lease_token": str(uuid4()),
        "worker_id": "worker-a",
        "provider_code": None,
        "error_code": None,
        "draft_payload": None,
        "draft_id": None,
        "revision": 2,
        "created_at": NOW.isoformat(),
        "updated_at": NOW.isoformat(),
    }


class FakeCursor:
    def __init__(self, value):
        self.value = value

    def fetchone(self):
        return None if self.value is None else (self.value,)


class FakeConnection:
    def __init__(self, calls, value):
        self.calls = calls
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, statement, params):
        self.calls.append((statement, params))
        return FakeCursor(self.value)


def test_worker_repository_uses_only_fixed_service_rpc_and_lease_arguments():
    calls = []
    response = {"status": "RUNNING", "lease_token": str(uuid4())}
    repository = SensorDocumentWorkerRepository(lambda: FakeConnection(calls, response))
    assert repository.claim_extraction_job("worker-a") == response
    item = document()
    job = running_job(item)
    calls.clear()
    repository = SensorDocumentWorkerRepository(
        lambda: FakeConnection(
            calls,
            {
                "document": item.model_dump(mode="json"),
                "content_base64": base64.b64encode(PNG).decode("ascii"),
            },
        )
    )
    parsed_document, content = repository.get_claimed_document(
        job["job_id"], job["attempts"], job["lease_token"]
    )
    assert parsed_document["document_id"] == str(item.document_id)
    assert content == PNG
    assert "service_rpc.sensor_document_extraction_document" in calls[0][0]
    assert "admin_rpc" not in calls[0][0]
    assert calls[0][1][1:] == (1, UUID(job["lease_token"]))


def test_worker_repository_rejects_non_strict_attempt_or_draft_identity():
    repository = SensorDocumentWorkerRepository(lambda: FakeConnection([], None))
    with pytest.raises(SensorDocumentError, match="DOCUMENT_ATTEMPT_INVALID"):
        repository.get_claimed_document(uuid4(), True, uuid4())
    item = document()
    draft = build_reviewable_draft(
        document=item,
        result=ProviderExtractionResult(candidate={"untrusted": True}),
        requested_by=ACTOR,
    )
    with pytest.raises(SensorDocumentError, match="DRAFT_ID_NOT_ALLOWED"):
        repository.complete_claimed_extraction(uuid4(), 1, uuid4(), draft, draft_id=uuid4())


@pytest.mark.parametrize("batch", [False, True])
def test_completion_omits_null_candidate_but_preserves_review_issues(batch):
    calls = []
    repository = SensorDocumentWorkerRepository(lambda: FakeConnection(calls, {"status": "SUCCEEDED"}))
    draft = build_reviewable_draft(
        document=document(),
        result=ProviderExtractionResult(candidate=None, unresolved_issues=("缺少单位，待核对",)),
        requested_by=ACTOR,
    )
    complete = repository.complete_claimed_batch if batch else repository.complete_claimed_extraction
    complete(uuid4(), 1, uuid4(), draft)
    payload = calls[0][1][3].obj
    assert "candidate" not in payload
    assert payload["unresolved_issues"] == ["缺少单位，待核对"]
    assert payload["evidence"]


def test_provider_environment_is_explicit_and_reads_token_only_in_worker(tmp_path: Path):
    token_file = tmp_path / "provider.token"
    token_file.write_text("test-token\n", encoding="utf-8")
    token_file.chmod(0o600)
    calls = []

    def transport(origin, token, body, timeout):
        calls.append((origin, token, json.loads(body), timeout))
        return b'{"candidate":{"from":"test-only"},"excerpts":["page 1"]}'

    environment = {
        "HUAI_DOCUMENT_EXTERNAL_PROCESSING": "1",
        "HUAI_DOCUMENT_PROVIDER_ORIGIN": "https://vision.example.test",
        "HUAI_DOCUMENT_PROVIDER_ALLOWLIST": "https://vision.example.test",
        "HUAI_DOCUMENT_PROVIDER_MODEL": "vision-v1",
        "HUAI_DOCUMENT_PROVIDER_TOKEN_FILE": str(token_file),
    }
    provider = build_provider_from_environment(environ=environment, transport=transport)
    result = provider.extract(document=document(), content=PNG)
    assert result.candidate == {"from": "test-only"}
    assert calls[0][0:2] == ("https://vision.example.test", "test-token")
    assert calls[0][2]["model"] == "vision-v1"

    with pytest.raises(SensorDocumentError, match="AI_NOT_CONFIGURED"):
        build_provider_from_environment(environ={}, transport=transport)
    with pytest.raises(ValueError, match="VISION_ORIGIN_INVALID"):
        build_provider_from_environment(
            environ=environment
            | {
                "HUAI_DOCUMENT_PROVIDER_ORIGIN": "http://vision.example.test",
                "HUAI_DOCUMENT_PROVIDER_ALLOWLIST": "http://vision.example.test",
            },
            transport=transport,
        )


def test_provider_environment_can_select_approved_responses_adapter_without_reading_key(
    tmp_path: Path,
):
    key_file = tmp_path / "responses.key"
    key_file.write_text("test-token", encoding="ascii")
    key_file.chmod(0o600)
    calls = []

    def transport(endpoint, token, body, timeout):
        calls.append((endpoint, token, json.loads(body), timeout))
        result = {"candidate": None, "unresolved_issues": ["待人工核对"], "excerpts": []}
        return json.dumps(
            {
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": json.dumps(result)}],
                    }
                ],
            }
        ).encode("utf-8")

    provider = build_provider_from_environment(
        environ={
            "HUAI_SENSOR_VISION_API": "responses",
            "HUAI_SENSOR_VISION_ENABLED": "true",
            "HUAI_SENSOR_DOCUMENT_EXTERNAL_PROCESSING_APPROVED": "true",
            "HUAI_SENSOR_VISION_ENDPOINT": "https://vision.example.test/v1/responses",
            "HUAI_SENSOR_VISION_ALLOWED_ORIGIN": "https://vision.example.test",
            "HUAI_SENSOR_VISION_MODEL": "vision-v1",
            "HUAI_SENSOR_VISION_KEY_FILE": str(key_file),
        },
        transport=transport,
    )
    result = provider.extract(document=document(), content=PNG)
    assert result.candidate is None
    assert calls[0][0:2] == ("https://vision.example.test/v1/responses", "test-token")

    with pytest.raises(SensorDocumentError, match="AI_NOT_CONFIGURED"):
        build_provider_from_environment(environ={"HUAI_SENSOR_VISION_API": "responses"}, transport=transport)


def test_provider_preserves_bounded_transport_error_and_redirects_are_denied():
    item = document()
    with pytest.raises(SensorDocumentError, match="AI_PROVIDER_RESPONSE_TOO_LARGE"):
        FixedVisionProvider(
            origin="https://vision.example.test",
            allowlisted_origins=frozenset({"https://vision.example.test"}),
            token_file=Path("/configured/token"),
            token_loader=lambda _: "test-token",
            transport=lambda *_: b"x" * (MAX_PROVIDER_RESPONSE_BYTES + 1),
        ).extract(document=item, content=PNG)
    with pytest.raises(SensorDocumentError, match="AI_PROVIDER_REDIRECT_DENIED"):
        NoRedirectHandler().redirect_request(None, None, 302, "redirect", {}, "https://other.test")
    assert HttpsJsonTransport(path="/v1/extract").path == "/v1/extract"


def test_provider_rejects_duplicate_json_keys_from_untrusted_response():
    item = document()
    with pytest.raises(SensorDocumentError, match="AI_PROVIDER_RESPONSE_INVALID"):
        FixedVisionProvider(
            origin="https://vision.example.test",
            allowlisted_origins=frozenset({"https://vision.example.test"}),
            token_file=Path("/configured/token"),
            token_loader=lambda _: "test-token",
            transport=lambda *_: b'{"candidate":null,"candidate":null}',
        ).extract(document=item, content=PNG)


class DedicatedFakeRepository:
    def __init__(self, item: SensorDocument):
        self.item = item
        self.job = running_job(item)
        self.completed = []
        self.failed = []

    def claim_extraction_job(self, worker_id):
        self.job["worker_id"] = worker_id
        return self.job

    def get_claimed_document(self, job_id, attempt, lease_token):
        assert attempt == self.job["attempts"]
        assert lease_token == UUID(self.job["lease_token"])
        return self.item.model_dump(mode="json"), PNG

    def complete_claimed_extraction(self, *args, **kwargs):
        self.completed.append((args, kwargs))
        return {"status": "SUCCEEDED", "draft_id": None}

    def fail_claimed_extraction(self, *args, **kwargs):
        self.failed.append((args, kwargs))


def test_dedicated_worker_persists_payload_and_never_calls_catalog_draft_sink():
    item = document()
    repository = DedicatedFakeRepository(item)

    class TestOnlyProvider:
        provider_code = "TEST_ONLY"

        def extract(self, *, document, content):
            return ProviderExtractionResult(candidate={"ok": True})

    def forbidden_sink(*_):
        raise AssertionError("service worker must not create a catalog draft")

    result = ExtractionWorker(
        repository,
        provider=TestOnlyProvider(),
        draft_sink=forbidden_sink,
        worker_id="worker-a",
    ).run_once()
    assert result["status"] == "SUCCEEDED"
    assert repository.failed == []
    assert len(repository.completed) == 1
    assert repository.completed[0][1]["draft_id"] is None


def test_processing_profile_mismatch_fails_before_provider_call():
    repository = DedicatedFakeRepository(document())
    repository.job["processing_profile"] = "a" * 64

    class Provider:
        cache_profile = "b" * 64

        def extract(self, **kwargs):
            pytest.fail("mismatched worker must not charge a provider call")

    with pytest.raises(SensorDocumentError, match="EXTRACTION_PROFILE_MISMATCH"):
        ExtractionWorker(repository, provider=Provider(), worker_id="mismatch-worker").run_once()
    assert repository.completed == []
    assert repository.failed[0][1]["retryable"] is False


def test_build_document_worker_requires_provider_configuration():
    with pytest.raises(SensorDocumentError, match="AI_NOT_CONFIGURED"):
        build_document_worker(lambda: None, worker_id="worker-a", environ={})
