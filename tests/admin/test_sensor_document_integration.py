"""Disposable PostgreSQL checks for scoped document storage and job lifecycle."""

# ruff: noqa: F401,F811 -- imported pytest fixture is intentionally injected by name
from __future__ import annotations

import base64
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from huahai_iot.metric_catalog import legacy_snapshot
from test_mqtt_admin_postgres import actor_repo, db  # noqa: F401

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.sensor_document_repository import SensorDocumentRepository
from huahai_iot_admin.sensor_document_worker import SensorDocumentWorkerRepository
from huahai_iot_admin.sensor_documents import (
    DocumentUploadRequest,
    ExtractionRequest,
    ExtractionWorker,
    ProviderExtractionResult,
    SensorDocument,
    build_reviewable_draft,
)

ROOT = Path(__file__).resolve().parents[2]
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c49444154789c63f8cfc0000003010100c9fe92ef0000000049454e44ae426082"
)
OTHER_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c49444154789c6360f8cf0000020201007b0981780000000049454e44ae426082"
)
PDF = b"%PDF-1.7 source"


def test_profiled_requests_reuse_pending_and_success_without_overwriting_draft(document_repository):
    repository, organization, _, _, db = document_repository
    with psycopg.connect(db[0], autocommit=True) as connection:
        connection.execute((ROOT / "sql/postgresql/sensor_config/014_extraction_reuse.sql").read_text())
    created = repository.upload_document(request(organization), idempotency_key="reuse-upload")
    payload = ExtractionRequest(document_id=created["document_id"], expected_document_revision=1)
    options = dict(processing_profile="a" * 64, provider_code="TEST_ONLY", provider_model="model-1")
    first = repository.enqueue_extraction(payload, idempotency_key="reuse-first", **options)
    second = repository.enqueue_extraction(payload, idempotency_key="reuse-second", **options)
    assert second["job_id"] == first["job_id"] and second["reused"] is True

    def service_connection():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_sensor_document_worker")
        return connection

    service = SensorDocumentWorkerRepository(service_connection)
    claimed = service.claim_extraction_job("reuse-worker")
    assert claimed["processing_profile"] == "a" * 64
    service.mark_provider_context(
        claimed["job_id"],
        claimed["attempts"],
        claimed["lease_token"],
        provider_code="TEST_ONLY",
        provider_model="model-1",
    )
    source, _ = service.get_claimed_document(claimed["job_id"], claimed["attempts"], claimed["lease_token"])
    draft = build_reviewable_draft(
        document=SensorDocument.model_validate(source),
        result=ProviderExtractionResult(candidate={"test": True}),
        requested_by=claimed["requested_by"],
    )
    service.complete_claimed_extraction(
        claimed["job_id"], claimed["attempts"], claimed["lease_token"], draft, provider_code="TEST_ONLY"
    )
    third = repository.enqueue_extraction(payload, idempotency_key="reuse-third", **options)
    assert third["job_id"] == first["job_id"] and third["status"] == "SUCCEEDED"
    assert third["draft_payload"] is not None
    changed = repository.enqueue_extraction(
        payload, idempotency_key="reuse-changed", **(options | {"processing_profile": "b" * 64})
    )
    assert changed["job_id"] != first["job_id"]
    failing = service.claim_extraction_job("failed-reuse-worker")
    service.fail_claimed_extraction(
        failing["job_id"], failing["attempts"], failing["lease_token"], "TEST_FAILURE", retryable=False
    )
    retry = repository.enqueue_extraction(
        payload, idempotency_key="failed-new-request", **(options | {"processing_profile": "b" * 64})
    )
    assert retry["job_id"] != changed["job_id"]
    with pytest.raises(MetadataRepositoryError):
        repository.enqueue_extraction(
            payload, idempotency_key="reuse-third", **(options | {"processing_profile": "c" * 64})
        )


def test_local_fallback_migration_preserves_quarantine_and_job_idempotency(document_repository):
    repository, organization, _station, _gateway, db = document_repository
    migration = (ROOT / "sql/postgresql/sensor_config/013_local_document_fallback.sql").read_text()
    with psycopg.connect(db[0], autocommit=True) as connection:
        connection.execute(migration)
        connection.execute(migration)
    created = repository.upload_document(
        request(organization, filename="manual.pdf", content=PDF), idempotency_key="pdf-migration-upload"
    )
    payload = ExtractionRequest(document_id=created["document_id"], expected_document_revision=1)
    queued = repository.enqueue_extraction(payload, idempotency_key="pdf-migration-queue")
    replay = repository.enqueue_extraction(payload, idempotency_key="pdf-migration-queue")
    assert queued["job_id"] == replay["job_id"]
    assert repository.get_document(created["document_id"])["state"] == "QUARANTINED"

    def service_connection():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_sensor_document_worker")
        return connection

    service = SensorDocumentWorkerRepository(service_connection)
    claimed = service.claim_extraction_job("pdf-test-worker")
    source, content = service.get_claimed_document(
        claimed["job_id"], claimed["attempts"], claimed["lease_token"]
    )
    assert source["document_id"] == created["document_id"]
    assert content == PDF
    # The immutable-source trigger must still protect quarantine metadata.
    with pytest.raises(psycopg.errors.RaiseException, match="immutable"):
        with psycopg.connect(db[0]) as connection:
            connection.execute(
                "UPDATE iot.sensor_documents SET quarantine_reason=NULL WHERE document_id=%s",
                (created["document_id"],),
            )


@pytest.fixture
def document_repository(db):
    with psycopg.connect(db[0]) as connection:
        path = ROOT / "sql/postgresql/sensor_config/006_sensor_documents.sql"
        sql = "\n".join(line for line in path.read_text().splitlines() if not line.lstrip().startswith("\\"))
        connection.execute(sql)
    mqtt, station, gateway = actor_repo(db)
    with psycopg.connect(db[0]) as connection:
        organization = connection.execute(
            "SELECT organization_id FROM iot.stations WHERE station_id=%s", (station,)
        ).fetchone()[0]
    return SensorDocumentRepository(mqtt.repository), UUID(str(organization)), station, gateway, db


def request(organization: UUID, *, filename: str = "manual.png", content: bytes = PNG):
    return DocumentUploadRequest(
        organization_id=organization,
        template_id="USR-SS010-TH",
        filename=filename,
        content_base64=base64.b64encode(content).decode("ascii"),
    )


def test_upload_quarantine_hash_and_idempotency(document_repository):
    repository, organization, _station, _gateway, db = document_repository
    source = request(organization)
    created = repository.upload_document(source, idempotency_key="upload-1")
    document_id = created["document_id"]
    assert created["state"] == "READY"
    assert created["size_bytes"] == len(PNG)
    assert created["sha256"]
    assert created["evidence"][0]["sha256"] == created["sha256"]
    assert "content" not in created

    replay = repository.upload_document(source, idempotency_key="upload-1")
    assert replay["document_id"] == document_id
    assert replay["replayed"] is True
    with pytest.raises(MetadataRepositoryError) as error:
        repository.upload_document(request(organization, content=OTHER_PNG), idempotency_key="upload-1")
    assert error.value.reason_code == "IDEMPOTENCY_CONFLICT"
    listed = repository.list_documents(organization)
    assert listed[0]["document_id"] == document_id

    with psycopg.connect(db[0]) as connection:
        bad_crc = PNG[:-1] + bytes((PNG[-1] ^ 1,))
        assert (
            connection.execute(
                "SELECT count(*) FROM iot.sensor_document_evidence WHERE document_id=%s", (document_id,)
            ).fetchone()[0]
            == 1
        )
        assert connection.execute(
            "SELECT iot.sensor_document_png_structure_valid(%s::bytea), "
            "iot.sensor_document_png_structure_valid(%s::bytea), "
            "iot.sensor_document_png_structure_valid(%s::bytea)",
            (PNG, bad_crc, b"\x89PNG\r\n\x1a\n"),
        ).fetchone() == (True, False, False)


def test_pdf_is_retained_quarantined_and_cannot_be_enqueued(document_repository):
    repository, organization, _station, _gateway, _db = document_repository
    created = repository.upload_document(
        request(organization, filename="manual.pdf", content=PDF), idempotency_key="pdf-1"
    )
    assert created["state"] == "QUARANTINED"
    assert created["quarantine_reason"] == "PARSER_UNSUPPORTED"
    with pytest.raises(MetadataRepositoryError) as error:
        repository.enqueue_extraction(
            ExtractionRequest(document_id=created["document_id"], expected_document_revision=1),
            idempotency_key="pdf-extract",
        )
    assert error.value.reason_code == "DOCUMENT_PARSER_UNSUPPORTED"


def test_png_extraction_job_claim_complete_and_original_actor_retained(document_repository):
    repository, organization, _station, _gateway, db = document_repository
    created = repository.upload_document(request(organization), idempotency_key="job-upload")
    queued = repository.enqueue_extraction(
        ExtractionRequest(document_id=created["document_id"], expected_document_revision=1),
        idempotency_key="job-enqueue",
    )
    assert queued["status"] == "PENDING"
    assert repository.get_document(created["document_id"])["latest_job_id"] == queued["job_id"]

    def service_connection():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_sensor_document_worker")
        return connection

    service = SensorDocumentWorkerRepository(service_connection)
    claimed = service.claim_extraction_job("worker-test")
    assert claimed["status"] == "RUNNING"
    assert claimed["requested_by"] == created["uploaded_by"]

    raw_document, _content = service.get_claimed_document(
        claimed["job_id"], claimed["attempts"], claimed["lease_token"]
    )
    document = SensorDocument.model_validate(raw_document)
    draft = build_reviewable_draft(
        document=document,
        result=ProviderExtractionResult(candidate={"untrusted": "candidate"}),
        requested_by=claimed["requested_by"],
    )
    completed = service.complete_claimed_extraction(
        claimed["job_id"],
        claimed["attempts"],
        claimed["lease_token"],
        draft,
    )
    assert completed["status"] == "SUCCEEDED"
    assert completed["draft_payload"]["template_id"] == draft.template_id
    assert completed["draft_id"] is None
    fetched = repository.get_extraction_job(claimed["job_id"])
    assert fetched["status"] == "SUCCEEDED"
    assert fetched["requested_by"] == created["uploaded_by"]

    with psycopg.connect(db[0]) as connection:
        assert connection.execute(
            "SELECT content IS NOT NULL, state FROM iot.sensor_documents WHERE document_id=%s",
            (created["document_id"],),
        ).fetchone() == (True, "READY")


def test_job_fail_retry_then_terminal_failure(document_repository):
    repository, organization, _station, _gateway, db = document_repository
    created = repository.upload_document(request(organization), idempotency_key="retry-upload")
    repository.enqueue_extraction(
        ExtractionRequest(document_id=created["document_id"], expected_document_revision=1),
        idempotency_key="retry-enqueue",
    )

    def service_connection():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_sensor_document_worker")
        return connection

    service = SensorDocumentWorkerRepository(service_connection)
    claimed = service.claim_extraction_job("worker-retry")
    retried = service.fail_claimed_extraction(
        claimed["job_id"],
        claimed["attempts"],
        claimed["lease_token"],
        "PROVIDER_TIMEOUT",
        retryable=True,
    )
    assert retried["status"] == "PENDING"
    claimed_again = service.claim_extraction_job("worker-retry")
    failed = service.fail_claimed_extraction(
        claimed_again["job_id"],
        claimed_again["attempts"],
        claimed_again["lease_token"],
        "PROVIDER_BAD_RESPONSE",
        retryable=False,
    )
    assert failed["status"] == "FAILED"
    assert failed["attempts"] == 2


def test_real_db_worker_uses_explicit_test_only_provider_and_stores_draft_provenance(document_repository):
    repository, organization, _station, _gateway, db = document_repository
    created = repository.upload_document(request(organization), idempotency_key="worker-upload")
    repository.enqueue_extraction(
        ExtractionRequest(document_id=created["document_id"], expected_document_revision=1),
        idempotency_key="worker-enqueue",
    )

    class TestOnlyProvider:
        provider_code = "TEST_ONLY"

        def extract(self, *, document, content):
            assert content == PNG
            return ProviderExtractionResult(candidate={"test_only": True}, excerpts=("page 1",))

    def service_connection():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_sensor_document_worker")
        return connection

    result = ExtractionWorker(
        SensorDocumentWorkerRepository(service_connection),
        provider=TestOnlyProvider(),
        worker_id="test-only-worker",
        metric_catalog_loader=legacy_snapshot,
    ).run_once()
    assert result["status"] == "SUCCEEDED"
    assert result["draft_payload"]["source_ref"].startswith("sensor-document:")
    assert result["draft_payload"]["evidence"][0]["sha256"] == created["sha256"]
    assert result["draft_payload"]["evidence"][0]["locator"] == "provider-extraction-unverified"
    assert result["draft_payload"]["evidence"][0]["excerpt"] == "[MODEL_UNVERIFIED] page 1"
    assert (
        "MODEL_EXCERPTS_UNVERIFIED_REQUIRES_HUMAN_CONFIRMATION"
        in result["draft_payload"]["unresolved_issues"]
    )
    assert result["draft_payload"]["description"].endswith(str(created["uploaded_by"]) + "。")


def test_dedicated_service_worker_claims_content_and_completes_without_admin_session(
    document_repository,
):
    """The deferred runtime uses only the fixed NOLOGIN service-RPC seam."""

    repository, organization, _station, _gateway, db = document_repository
    created = repository.upload_document(request(organization), idempotency_key="service-upload")
    queued = repository.enqueue_extraction(
        ExtractionRequest(document_id=created["document_id"], expected_document_revision=1),
        idempotency_key="service-enqueue",
    )

    def service_connection():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_sensor_document_worker")
        return connection

    service = SensorDocumentWorkerRepository(service_connection)

    class TestOnlyProvider:
        provider_code = "TEST_ONLY"

        def extract(self, *, document, content):
            assert document.original_request_actor == UUID(created["uploaded_by"])
            assert content == PNG
            return ProviderExtractionResult(candidate={"service_only": True}, excerpts=("page 1",))

    result = ExtractionWorker(
        service,
        provider=TestOnlyProvider(),
        worker_id="service-worker",
        metric_catalog_loader=legacy_snapshot,
    ).run_once()
    assert result["status"] == "SUCCEEDED"
    assert result["draft_id"] is None
    assert result["draft_payload"]["organization_id"] == str(organization)
    assert result["draft_payload"]["evidence"][0]["sha256"] == created["sha256"]
    assert result["requested_by"] == created["uploaded_by"]

    # The worker cannot read the table directly and has no catalog/publish
    # privilege; all bytes and state crossed the four fixed service RPCs.
    with psycopg.connect(db[0]) as connection:
        assert (
            connection.execute(
                "SELECT has_table_privilege('huahai_sensor_document_worker', "
                "'iot.sensor_documents', 'SELECT')"
            ).fetchone()[0]
            is False
        )
        assert connection.execute(
            "SELECT status, draft_id, requested_by FROM iot.sensor_extraction_jobs WHERE job_id=%s",
            (queued["job_id"],),
        ).fetchone() == ("SUCCEEDED", None, UUID(created["uploaded_by"]))


def test_dedicated_service_worker_rejects_late_completion_after_reclaim(document_repository):
    repository, organization, _station, _gateway, db = document_repository
    created = repository.upload_document(request(organization), idempotency_key="late-upload")
    repository.enqueue_extraction(
        ExtractionRequest(document_id=created["document_id"], expected_document_revision=1),
        idempotency_key="late-enqueue",
    )

    def service_connection():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_sensor_document_worker")
        return connection

    service = SensorDocumentWorkerRepository(service_connection)
    first = service.claim_extraction_job("late-worker-a")
    with psycopg.connect(db[0]) as connection:
        connection.execute(
            "UPDATE iot.sensor_extraction_jobs SET lease_until=now()-interval '1 second', "
            "revision=revision+1, updated_at=now() "
            "WHERE job_id=%s",
            (first["job_id"],),
        )
    second = service.claim_extraction_job("late-worker-b")
    assert second["attempts"] == first["attempts"] + 1
    assert second["lease_token"] != first["lease_token"]
    draft = build_reviewable_draft(
        document=SensorDocument.model_validate(repository.get_document(created["document_id"])),
        result=ProviderExtractionResult(candidate={"late": True}),
        requested_by=UUID(created["uploaded_by"]),
    )
    with pytest.raises(MetadataRepositoryError) as error:
        service.complete_claimed_extraction(
            first["job_id"],
            first["attempts"],
            first["lease_token"],
            draft,
            provider_code="TEST_ONLY",
        )
    assert error.value.reason_code == "DOCUMENT_LEASE_INVALID"
    current = service.fail_claimed_extraction(
        second["job_id"],
        second["attempts"],
        second["lease_token"],
        "PROVIDER_TIMEOUT",
        retryable=True,
    )
    assert current["status"] == "PENDING"


def test_started_provider_attempt_expires_terminally_without_auto_resubmit(document_repository):
    repository, organization, _station, _gateway, db = document_repository
    created = repository.upload_document(request(organization), idempotency_key="started-upload")
    queued = repository.enqueue_extraction(
        ExtractionRequest(document_id=created["document_id"], expected_document_revision=1),
        idempotency_key="started-enqueue",
    )

    def service_connection():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_sensor_document_worker")
        return connection

    service = SensorDocumentWorkerRepository(service_connection)
    first = service.claim_extraction_job("crash-before-response")
    marked = service.mark_provider_context(
        first["job_id"], first["attempts"], first["lease_token"], "TEST_ONLY", "model-v1"
    )
    assert marked["provider_attempt_started"] is True
    assert marked["provider_model"] == "model-v1"

    # Simulate a worker process dying after the durable marker but before the
    # provider result/completion write.  The DB trigger requires the revision
    # increment, just as a real lease heartbeat/state write would.
    with psycopg.connect(db[0]) as connection:
        connection.execute(
            "UPDATE iot.sensor_extraction_jobs SET lease_until=now()-interval '1 second', "
            "revision=revision+1, updated_at=now() WHERE job_id=%s",
            (first["job_id"],),
        )
    assert service.claim_extraction_job("recovery-worker") is None
    terminal = repository.get_extraction_job(queued["job_id"])
    assert terminal["status"] == "FAILED"
    assert terminal["error_code"] == "AI_PROVIDER_RESULT_UNCERTAIN"
    assert terminal["attempts"] == first["attempts"]
    assert terminal["provider_attempt_started"] is True

    # A human-triggered enqueue is a new job and is allowed; the expired
    # provider attempt itself is never silently submitted again.
    retried = repository.enqueue_extraction(
        ExtractionRequest(document_id=created["document_id"], expected_document_revision=1),
        idempotency_key="started-manual-retry",
    )
    fresh = service.claim_extraction_job("manual-retry-worker")
    assert fresh["job_id"] == retried["job_id"]
    assert fresh["attempts"] == 1
    assert fresh["provider_attempt_started"] is False


def test_dedicated_service_completion_is_exact_noop_only_for_same_payload(document_repository):
    repository, organization, _station, _gateway, db = document_repository
    created = repository.upload_document(request(organization), idempotency_key="noop-upload")
    repository.enqueue_extraction(
        ExtractionRequest(document_id=created["document_id"], expected_document_revision=1),
        idempotency_key="noop-enqueue",
    )

    def service_connection():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_sensor_document_worker")
        return connection

    service = SensorDocumentWorkerRepository(service_connection)
    claimed = service.claim_extraction_job("noop-worker")
    raw_document, _content = service.get_claimed_document(
        claimed["job_id"], claimed["attempts"], claimed["lease_token"]
    )
    draft = build_reviewable_draft(
        document=SensorDocument.model_validate(raw_document),
        result=ProviderExtractionResult(candidate={"same": True}),
        requested_by=UUID(created["uploaded_by"]),
    )
    completed = service.complete_claimed_extraction(
        claimed["job_id"],
        claimed["attempts"],
        claimed["lease_token"],
        draft,
        provider_code="TEST_ONLY",
    )
    replayed = service.complete_claimed_extraction(
        claimed["job_id"],
        claimed["attempts"],
        claimed["lease_token"],
        draft,
        provider_code="TEST_ONLY",
    )
    assert replayed["status"] == "SUCCEEDED"
    assert replayed["revision"] == completed["revision"]
    changed = build_reviewable_draft(
        document=SensorDocument.model_validate(raw_document),
        result=ProviderExtractionResult(candidate={"same": False}),
        requested_by=UUID(created["uploaded_by"]),
    )
    with pytest.raises(MetadataRepositoryError) as error:
        service.complete_claimed_extraction(
            claimed["job_id"],
            claimed["attempts"],
            claimed["lease_token"],
            changed,
            provider_code="TEST_ONLY",
        )
    assert error.value.reason_code == "EXTRACTION_JOB_STATE_CONFLICT"


def test_document_scope_and_direct_login_table_access_are_denied(document_repository):
    repository, organization, _station, _gateway, db = document_repository
    repository.upload_document(request(organization), idempotency_key="scope-upload")
    foreign = UUID(int=organization.int + 1)
    with pytest.raises(MetadataRepositoryError) as error:
        repository.list_documents(foreign)
    assert error.value.reason_code in {"SCOPE_FORBIDDEN", "RESOURCE_NOT_FOUND"}
    with psycopg.connect(db[1]) as connection, pytest.raises(psycopg.errors.InsufficientPrivilege):
        connection.execute("SELECT content FROM iot.sensor_documents")
    with psycopg.connect(db[0]) as connection:
        for signature in (
            "admin_rpc.sensor_extraction_claim(text)",
            "admin_rpc.sensor_extraction_complete(uuid,jsonb,uuid,text)",
            "admin_rpc.sensor_extraction_fail(uuid,text,boolean)",
        ):
            assert (
                connection.execute(
                    "SELECT has_function_privilege('huahai_admin_login', %s, 'EXECUTE')",
                    (signature,),
                ).fetchone()[0]
                is False
            )
