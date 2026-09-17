"""Static contract checks for the candidate template-catalog migration."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SQL = (ROOT / "sql/postgresql/sensor_config/002_template_catalog.sql").read_text()


def test_catalog_migration_is_separate_and_has_immutable_source_tables():
    assert "CREATE TABLE iot.sensor_template_drafts" in SQL
    assert "CREATE TABLE iot.sensor_template_evidence" in SQL
    assert "CREATE TABLE iot.sensor_template_versions" in SQL
    assert "CREATE TABLE iot.sensor_template_writes" in SQL
    assert "PRIMARY KEY (organization_id, template_id, version)" in SQL
    assert "template_hash CHAR(64)" in SQL
    assert "canonical_template JSONB NOT NULL" in SQL
    assert "CREATE TRIGGER sensor_template_versions_no_update_delete" in SQL
    assert "CREATE TRIGGER sensor_template_evidence_no_update_delete" in SQL
    assert "CREATE TRIGGER sensor_template_writes_no_update_delete" in SQL
    assert "CREATE TRIGGER sensor_template_draft_publish_guard" in SQL
    assert "sensor_template_draft_update(UUID,BIGINT,JSONB,TEXT,TEXT,UUID)" in SQL
    assert "FOREIGN KEY (draft_id, organization_id)" in SQL
    assert "002_template_catalog requires" in SQL


def test_catalog_tables_are_force_rls_and_login_has_no_table_dml():
    assert "ALTER TABLE iot.%I FORCE ROW LEVEL SECURITY" in SQL
    assert "USING (iam.capability_allows(organization_id, NULL))" in SQL
    assert "WITH CHECK (iam.capability_allows(organization_id, NULL))" in SQL
    assert "REVOKE ALL ON iot.%I FROM PUBLIC, huahai_admin_login" in SQL
    assert "GRANT EXECUTE ON FUNCTION" in SQL
    assert "TO huahai_admin_login" in SQL
    assert "GRANT INSERT, UPDATE, DELETE ON" not in SQL


def test_catalog_rpc_contracts_use_existing_scoped_sensor_capabilities():
    assert "iam.require_capability('sensor.read')" in SQL
    assert "iam.require_capability('sensor.update')" in SQL
    assert "admin_rpc.sensor_template_list(target_organization UUID DEFAULT NULL)" in SQL
    assert "admin_rpc.sensor_template_draft_get(UUID)" in SQL
    assert "admin_rpc.sensor_template_version_get(" in SQL
    assert "admin_rpc.sensor_template_validate(" in SQL
    assert "admin_rpc.sensor_template_draft_create(" in SQL
    assert "admin_rpc.sensor_template_draft_update(" in SQL
    assert "admin_rpc.sensor_template_draft_publish(" in SQL
    assert "admin_rpc.write_success_audit(" in SQL
    assert "pg_advisory_xact_lock" in SQL
    assert "IDEMPOTENCY_CONFLICT" in SQL
    assert "TEMPLATE_PUBLISH_SAME_USER_REQUIRED" in SQL
    assert "DRAFT_UNRESOLVED_ISSUES" in SQL


def test_catalog_does_not_add_credentials_or_arbitrary_code_execution_paths():
    lower = SQL.casefold()
    assert "password" not in lower
    assert "control_key" not in lower
    assert "dynamicimport" not in lower
    assert "eval(" not in lower
    assert "exec(" not in lower
    assert "sensor_configuration_versions" in lower  # reviewed 001 precondition only
    assert "mqtt_publish" not in lower
