"""Isolated PostgreSQL checks for the bounded multi-photo batch flow."""

# ruff: noqa: F401,F811 -- imported pytest fixture is intentionally injected by name

from __future__ import annotations

import base64
import struct
import zlib
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from pydantic import ValidationError
from test_mqtt_admin_postgres import actor_repo, db  # noqa: F401

from huahai_iot.metric_catalog import legacy_snapshot
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.sensor_document_repository import SensorDocumentRepository
from huahai_iot_admin.sensor_document_worker import SensorDocumentWorkerRepository
from huahai_iot_admin.sensor_documents import (
    BatchExtractionRequest,
    DocumentBatchUploadRequest,
    DocumentUploadRequest,
    ExtractionWorker,
    ProviderExtractionResult,
    SensorDocument,
    SensorDocumentBatch,
    build_reviewable_batch_draft,
)

ROOT = Path(__file__).resolve().parents[2]
PNG_A = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c49444154789c63f8cfc0000003010100c9fe92ef0000000049454e44ae426082"
)
PNG_B = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c49444154789c6360f8cf0000020201007b0981780000000049454e44ae426082"
)


def large_png(size: int, *, seed: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", bytes((seed,)) * size)
        + chunk(b"IEND", b"")
    )


def _migration(path: Path) -> str:
    return "\n".join(
        line for line in path.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("\\")
    )


@pytest.fixture
def batch_repository(db):
    with psycopg.connect(db[0]) as connection:
        connection.execute(_migration(ROOT / "sql/postgresql/sensor_config/006_sensor_documents.sql"))
        connection.execute(_migration(ROOT / "sql/postgresql/sensor_config/012_sensor_document_batches.sql"))
    mqtt, station, gateway = actor_repo(db)
    with psycopg.connect(db[0]) as connection:
        organization = connection.execute(
            "SELECT organization_id FROM iot.stations WHERE station_id=%s", (station,)
        ).fetchone()[0]
    return SensorDocumentRepository(mqtt.repository), UUID(str(organization)), station, gateway, db


def request(
    organization: UUID,
    document_ids: tuple[UUID, ...],
    *,
    template_id: str = "model-a",
) -> DocumentBatchUploadRequest:
    return DocumentBatchUploadRequest(
        organization_id=organization,
        template_id=template_id,
        hardware_revision="rev-a",
        document_ids=document_ids,
    )


def single_request(
    organization: UUID,
    *,
    filename: str,
    content: bytes,
    template_id: str = "model-a",
) -> DocumentUploadRequest:
    return DocumentUploadRequest(
        organization_id=organization,
        template_id=template_id,
        hardware_revision="rev-a",
        filename=filename,
        content_base64=base64.b64encode(content).decode("ascii"),
    )


def service_factory(db):
    def connect():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_sensor_document_worker")
        return connection

    return SensorDocumentWorkerRepository(connect)


def test_real_batch_upload_is_scoped_immutable_and_order_idempotent(batch_repository):
    repository, organization, _station, _gateway, db = batch_repository
    first = repository.upload_document(
        single_request(organization, filename="manual-1.png", content=PNG_A),
        idempotency_key="batch-page-1",
    )
    second = repository.upload_document(
        single_request(organization, filename="manual-2.png", content=PNG_B),
        idempotency_key="batch-page-2",
    )
    document_ids = (UUID(first["document_id"]), UUID(second["document_id"]))
    created = repository.upload_batch(
        request(organization, document_ids), idempotency_key="batch-upload"
    )
    assert created["item_count"] == 2
    assert len(created["documents"]) == 2
    assert all("content" not in item for item in created["documents"])
    replayed = repository.upload_batch(
        request(organization, document_ids), idempotency_key="batch-upload"
    )
    assert replayed["replayed"] is True
    listed = repository.list_batches(organization)
    assert [item["batch_id"] for item in listed] == [created["batch_id"]]
    assert [item["page_index"] for item in listed[0]["documents"]] == [1, 2]
    with pytest.raises(MetadataRepositoryError) as error:
        repository.upload_batch(
            request(organization, tuple(reversed(document_ids))), idempotency_key="batch-upload"
        )
    assert error.value.reason_code == "IDEMPOTENCY_CONFLICT"
    with psycopg.connect(db[0]) as connection:
        assert connection.execute(
            "SELECT count(*) FROM iot.sensor_document_batch_items WHERE batch_id=%s",
            (created["batch_id"],),
        ).fetchone()[0] == 2
        assert connection.execute(
            "SELECT count(*) FROM iot.sensor_documents WHERE organization_id=%s",
            (organization,),
        ).fetchone()[0] == 2
    with psycopg.connect(db[1]) as login_connection, pytest.raises(psycopg.errors.InsufficientPrivilege):
        login_connection.execute(
            "UPDATE iot.sensor_document_batch_items SET page_index=2 WHERE batch_id=%s AND page_index=1",
            (created["batch_id"],),
        )


def test_real_batch_upload_cross_org_is_denied_and_item_metadata_is_strict(batch_repository):
    repository, organization, _station, _gateway, _db = batch_repository
    first = repository.upload_document(
        single_request(organization, filename="scope-1.png", content=PNG_A),
        idempotency_key="scope-page-1",
    )
    second = repository.upload_document(
        single_request(organization, filename="scope-2.png", content=PNG_B),
        idempotency_key="scope-page-2",
    )
    document_ids = (UUID(first["document_id"]), UUID(second["document_id"]))
    foreign = UUID(int=organization.int + 1)
    with pytest.raises(MetadataRepositoryError) as error:
        repository.upload_batch(
            request(foreign, document_ids), idempotency_key="batch-cross-org"
        )
    assert error.value.reason_code in {"SCOPE_FORBIDDEN", "RESOURCE_NOT_FOUND"}
    second_model = repository.upload_document(
        single_request(
            organization,
            filename="model-b.png",
            content=PNG_B,
            template_id="model-b",
        ),
        idempotency_key="mixed-model-page",
    )
    with pytest.raises(MetadataRepositoryError) as mixed_error:
        repository.upload_batch(
            request(
                organization,
                (document_ids[0], UUID(second_model["document_id"])),
            ),
            idempotency_key="batch-mixed-model",
        )
    assert mixed_error.value.reason_code == "DOCUMENT_BATCH_ITEM_INVALID"


def test_real_batch_upload_rejects_decoded_total_over_eight_mib(batch_repository):
    repository, organization, _station, _gateway, _db = batch_repository
    first = repository.upload_document(
        single_request(
            organization,
            filename="large-1.png",
            content=large_png(4_194_305, seed=0),
        ),
        idempotency_key="large-page-1",
    )
    second = repository.upload_document(
        single_request(
            organization,
            filename="large-2.png",
            content=large_png(4_194_305, seed=1),
        ),
        idempotency_key="large-page-2",
    )
    with pytest.raises(MetadataRepositoryError) as error:
        repository.upload_batch(
            request(
                organization,
                (UUID(first["document_id"]), UUID(second["document_id"])),
            ),
            idempotency_key="batch-oversize",
        )
    assert error.value.reason_code == "DOCUMENT_BATCH_SIZE_INVALID"


def test_service_worker_reads_all_pages_and_completes_batch_with_original_actor(batch_repository):
    repository, organization, _station, _gateway, db = batch_repository
    first = repository.upload_document(
        single_request(organization, filename="worker-1.png", content=PNG_A),
        idempotency_key="worker-page-1",
    )
    second = repository.upload_document(
        single_request(organization, filename="worker-2.png", content=PNG_B),
        idempotency_key="worker-page-2",
    )
    created = repository.upload_batch(
        request(
            organization,
            (UUID(first["document_id"]), UUID(second["document_id"])),
        ),
        idempotency_key="worker-batch-upload",
    )
    queued = repository.enqueue_batch_extraction(
        BatchExtractionRequest(batch_id=created["batch_id"], expected_batch_revision=1),
        idempotency_key="worker-batch-enqueue",
    )
    service = service_factory(db)

    class TestBatchProvider:
        provider_code = "TEST_BATCH"
        model = "batch-model-v1"

        def extract_batch(self, *, documents, contents):
            assert len(documents) == len(contents) == 2
            assert contents == (PNG_A, PNG_B)
            assert documents[0].original_request_actor == documents[1].original_request_actor
            return ProviderExtractionResult(candidate={"batch": True})

    result = ExtractionWorker(
        service, provider=TestBatchProvider(), worker_id="batch-worker", metric_catalog_loader=legacy_snapshot,
    ).run_once()
    assert result["status"] == "SUCCEEDED"
    assert result["batch_id"] == created["batch_id"]
    with psycopg.connect(db[0]) as connection:
        status, draft, requested_by, provider_model = connection.execute(
            "SELECT status,draft_payload,requested_by,provider_model "
            "FROM iot.sensor_extraction_jobs WHERE job_id=%s",
            (queued["job_id"],),
        ).fetchone()
        assert status == "SUCCEEDED"
        assert draft["source_ref"] == f"sensor-document-batch:{created['batch_id']}"
        assert len(draft["evidence"]) == 2
        assert requested_by == UUID(created["created_by"])
        assert provider_model == "batch-model-v1"


def test_service_batch_completion_rejects_stale_lease_after_reclaim(batch_repository):
    repository, organization, _station, _gateway, db = batch_repository
    first = repository.upload_document(
        single_request(organization, filename="lease-1.png", content=PNG_A),
        idempotency_key="lease-page-1",
    )
    second = repository.upload_document(
        single_request(organization, filename="lease-2.png", content=PNG_B),
        idempotency_key="lease-page-2",
    )
    created = repository.upload_batch(
        request(
            organization,
            (UUID(first["document_id"]), UUID(second["document_id"])),
        ),
        idempotency_key="lease-batch-upload",
    )
    repository.enqueue_batch_extraction(
        BatchExtractionRequest(batch_id=created["batch_id"], expected_batch_revision=1),
        idempotency_key="lease-batch-enqueue",
    )
    service = service_factory(db)
    first = service.claim_extraction_job("batch-worker-a")
    with psycopg.connect(db[0]) as connection:
        connection.execute(
            "UPDATE iot.sensor_extraction_jobs SET lease_until=now()-interval '1 second', "
            "revision=revision+1, updated_at=now() WHERE job_id=%s",
            (first["job_id"],),
        )
    second = service.claim_extraction_job("batch-worker-b")
    assert second["attempts"] == first["attempts"] + 1
    assert second["lease_token"] != first["lease_token"]
    raw_batch = repository.get_batch(created["batch_id"])
    draft = build_reviewable_batch_draft(
        batch=SensorDocumentBatch.model_validate(raw_batch),
        result=ProviderExtractionResult(candidate={"batch": True}),
        requested_by=UUID(created["created_by"]),
    )
    with pytest.raises(MetadataRepositoryError) as error:
        service.complete_claimed_batch(
            first["job_id"], first["attempts"], first["lease_token"], draft,
            provider_code="TEST_BATCH",
        )
    assert error.value.reason_code == "DOCUMENT_LEASE_INVALID"
    current = service.fail_claimed_extraction(
        second["job_id"], second["attempts"], second["lease_token"],
        "PROVIDER_TIMEOUT", retryable=True,
    )
    assert current["status"] == "PENDING"


def test_started_batch_provider_attempt_expires_terminally_without_auto_resubmit(batch_repository):
    repository, organization, _station, _gateway, db = batch_repository
    first_document = repository.upload_document(
        single_request(organization, filename="started-page-1.png", content=PNG_A),
        idempotency_key="started-batch-page-1",
    )
    second_document = repository.upload_document(
        single_request(organization, filename="started-page-2.png", content=PNG_B),
        idempotency_key="started-batch-page-2",
    )
    created = repository.upload_batch(
        request(
            organization,
            (UUID(first_document["document_id"]), UUID(second_document["document_id"])),
        ),
        idempotency_key="started-batch-upload",
    )
    queued = repository.enqueue_batch_extraction(
        BatchExtractionRequest(batch_id=created["batch_id"], expected_batch_revision=1),
        idempotency_key="started-batch-enqueue",
    )
    service = service_factory(db)
    first = service.claim_extraction_job("batch-crash-before-response")
    marked = service.mark_provider_context(
        first["job_id"], first["attempts"], first["lease_token"], "TEST_BATCH", "batch-model-v1"
    )
    assert marked["provider_attempt_started"] is True
    assert marked["provider_model"] == "batch-model-v1"

    with psycopg.connect(db[0]) as connection:
        connection.execute(
            "UPDATE iot.sensor_extraction_jobs SET lease_until=now()-interval '1 second', "
            "revision=revision+1, updated_at=now() WHERE job_id=%s",
            (first["job_id"],),
        )
    assert service.claim_extraction_job("batch-recovery-worker") is None
    terminal = repository.get_extraction_job(queued["job_id"])
    assert terminal["status"] == "FAILED"
    assert terminal["error_code"] == "AI_PROVIDER_RESULT_UNCERTAIN"
    assert terminal["attempts"] == first["attempts"]
    assert terminal["batch_id"] == created["batch_id"]
    assert terminal["provider_attempt_started"] is True

    retried = repository.enqueue_batch_extraction(
        BatchExtractionRequest(batch_id=created["batch_id"], expected_batch_revision=1),
        idempotency_key="started-batch-manual-retry",
    )
    fresh = service.claim_extraction_job("batch-manual-retry-worker")
    assert fresh["job_id"] == retried["job_id"]
    assert fresh["attempts"] == 1
    assert fresh["provider_attempt_started"] is False
