"""Static contract checks for the candidate sensor-document migration."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SQL = (ROOT / "sql/postgresql/sensor_config/006_sensor_documents.sql").read_text()


def test_document_migration_has_bounded_scoped_bytes_evidence_and_jobs():
    assert "CREATE TABLE iot.sensor_documents" in SQL
    assert "content BYTEA NOT NULL" in SQL
    assert "validation_label TEXT NOT NULL" in SQL
    assert "octet_length(content) BETWEEN 1 AND 8388608" in SQL
    assert "CREATE TABLE iot.sensor_document_evidence" in SQL
    assert "CREATE TABLE iot.sensor_extraction_jobs" in SQL
    assert "CREATE TABLE iot.sensor_document_writes" in SQL
    assert "sha256 CHAR(64)" in SQL
    assert "expected_document_revision BIGINT" in SQL
    assert "requested_by UUID" in SQL
    assert "original_request_actor UUID" in SQL
    assert "draft_payload JSONB" in SQL
    assert "provider_attempt_started_at TIMESTAMPTZ" in SQL
    assert "provider_model TEXT" in SQL


def test_document_rows_are_force_rls_and_immutable_to_login():
    assert "ALTER TABLE iot.%I FORCE ROW LEVEL SECURITY" in SQL
    assert "USING (iam.capability_allows(organization_id, NULL))" in SQL
    assert "WITH CHECK (iam.capability_allows(organization_id, NULL))" in SQL
    assert "REVOKE ALL ON iot.%I FROM PUBLIC, huahai_admin_login" in SQL
    assert "CREATE TRIGGER sensor_documents_no_update_delete" in SQL
    assert "CREATE TRIGGER sensor_document_evidence_no_update_delete" in SQL
    assert "CREATE TRIGGER sensor_document_writes_no_update_delete" in SQL
    assert "CREATE TRIGGER sensor_extraction_job_transition_guard" in SQL
    assert "GRANT INSERT, UPDATE, DELETE ON" not in SQL


def test_database_upload_boundary_matches_filename_and_png_crc_checks():
    assert "original_filename NOT IN ('.', '..')" in SQL
    assert "original_filename !~ '[/\\\\[:cntrl:]]'" in SQL
    assert "position(chr(8238) IN original_filename) = 0" in SQL
    assert "chunk_crc BIGINT" in SQL
    assert "stored_crc BIGINT" in SQL
    assert "chunk_crc # get_byte(payload, byte_index)" in SQL


def test_document_rpcs_are_protected_idempotent_and_worker_deferred():
    assert "iam.require_capability('sensor.read')" in SQL
    assert "iam.require_capability('sensor.update')" in SQL
    assert "admin_rpc.sensor_document_upload(" in SQL
    assert "admin_rpc.sensor_document_get(" in SQL
    assert "admin_rpc.sensor_document_content_get(" in SQL
    assert "admin_rpc.sensor_document_list(" in SQL
    assert "admin_rpc.sensor_extraction_enqueue(" in SQL
    assert "admin_rpc.sensor_extraction_get(" in SQL
    assert "admin_rpc.sensor_extraction_claim(" in SQL
    assert "admin_rpc.sensor_extraction_complete(" in SQL
    assert "admin_rpc.sensor_extraction_fail(" in SQL
    assert "pg_advisory_xact_lock" in SQL
    assert "IDEMPOTENCY_CONFLICT" in SQL
    assert "SENSOR_DOCUMENT_UPLOADED" in SQL
    assert "SENSOR_EXTRACTION_QUEUED" in SQL


def test_dedicated_worker_rpcs_are_lease_cas_only_and_do_not_publish_catalog_rows():
    assert "huahai_sensor_document_worker NOLOGIN NOINHERIT NOBYPASSRLS" in SQL
    assert "huahai_sensor_document_rpc_owner NOLOGIN NOINHERIT NOBYPASSRLS" in SQL
    assert "service_rpc.sensor_document_extraction_claim(TEXT)" in SQL
    assert "service_rpc.sensor_document_extraction_document(UUID,INTEGER,UUID)" in SQL
    assert "service_rpc.sensor_document_extraction_mark_provider(UUID,INTEGER,UUID,TEXT,TEXT)" in SQL
    assert "service_rpc.sensor_document_extraction_complete(UUID,INTEGER,UUID,JSONB,UUID,TEXT)" in SQL
    assert "service_rpc.sensor_document_extraction_fail(UUID,INTEGER,UUID,TEXT,BOOLEAN)" in SQL
    assert "lease_token UUID" in SQL
    assert "candidate.lease_token = target_lease" in SQL
    assert "job.lease_token IS DISTINCT FROM target_lease" in SQL
    assert "job.attempts <> target_attempt" in SQL
    assert "AI_PROVIDER_RESULT_UNCERTAIN" in SQL
    assert "provider_attempt_started_at IS NOT NULL" in SQL
    assert "draft_id_value IS NOT NULL" in SQL
    assert "GRANT EXECUTE ON FUNCTION" in SQL
    assert "TO huahai_sensor_document_worker" in SQL
    assert "CREATE TABLE iot.sensor_template_drafts" not in SQL
    assert "INSERT INTO iot.sensor_template_drafts" not in SQL


def test_admin_login_cannot_claim_or_complete_background_jobs():
    grant_start = SQL.index("GRANT EXECUTE ON FUNCTION\n  admin_rpc.sensor_document_list")
    admin_grant = SQL[grant_start : SQL.index("\n\nCOMMIT;", grant_start)]
    assert "admin_rpc.sensor_extraction_claim" not in admin_grant
    assert "admin_rpc.sensor_extraction_complete" not in admin_grant
    assert "admin_rpc.sensor_extraction_fail" not in admin_grant


def test_document_migration_does_not_add_network_or_execution_paths():
    lower = SQL.casefold()
    assert "http" not in lower
    assert "provider_url" not in lower
    assert "model_endpoint" not in lower
    assert "password" not in lower
    assert "control_key" not in lower
    assert "dynamicimport" not in lower
    assert "eval(" not in lower
    assert "exec(" not in lower
