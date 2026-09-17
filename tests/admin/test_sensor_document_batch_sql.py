"""Static checks for the additive multi-photo batch migration contract."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SQL = (ROOT / "sql/postgresql/sensor_config/012_sensor_document_batches.sql").read_text()


def test_batch_migration_is_additive_bounded_and_immutable():
    assert "CREATE TABLE iot.sensor_document_batches" in SQL
    assert "CREATE TABLE iot.sensor_document_batch_items" in SQL
    assert "item_count INTEGER NOT NULL CHECK (item_count BETWEEN 2 AND 8)" in SQL
    assert "total_bytes BIGINT NOT NULL CHECK (total_bytes BETWEEN 1 AND 8388608)" in SQL
    assert "media_type TEXT NOT NULL CHECK (media_type IN ('image/png', 'image/jpeg'))" in SQL
    assert "sensor_document_batch_no_update_delete" in SQL
    assert "sensor_document_batch_item_no_update_delete" in SQL
    assert "FOREIGN KEY (document_id, organization_id)" in SQL
    assert "ALTER TABLE iot.sensor_extraction_jobs" in SQL
    assert "ADD COLUMN batch_id UUID" in SQL
    assert "ADD COLUMN IF NOT EXISTS provider_model TEXT" in SQL


def test_batch_migration_exposes_scoped_admin_and_lease_bound_worker_rpcs():
    assert "admin_rpc.sensor_document_batch_create" in SQL
    assert "admin_rpc.sensor_document_batch_list" in SQL
    assert "admin_rpc.sensor_document_batch_extraction_enqueue" in SQL
    assert "service_rpc.sensor_document_extraction_batch" in SQL
    assert "service_rpc.sensor_document_extraction_batch_complete" in SQL
    assert "sensor_document_extraction_mark_provider" in SQL
    assert "provider_attempt_started_at" in SQL
    assert "target_attempt" in SQL and "target_lease" in SQL
    assert "TO huahai_sensor_document_worker" in SQL
    assert "TO huahai_admin_login" in SQL
