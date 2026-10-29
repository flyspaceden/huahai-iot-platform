"""107仅新增不可变轮次审计表；纯文本合同检查，不执行PostgreSQL。"""

import re
from pathlib import Path


def source():
    return (
        Path(__file__).resolve().parents[2] / "sql/postgresql/farm/107_cycle_lifecycle_events.sql"
    ).read_text()


def test_cycle_lifecycle_migration_only_adds_one_table_without_old_data_or_role_changes():
    sql = source()
    assert re.findall(r"CREATE TABLE\s+([\w.]+)", sql) == ["farm.cycle_lifecycle_events"]
    assert set(re.findall(r"ALTER TABLE\s+([\w.]+)", sql)) == {"farm.cycle_lifecycle_events"}
    for operation in [
        "INSERT INTO",
        "UPDATE farm.",
        "DELETE FROM",
        "CREATE ROLE",
        "ALTER ROLE",
        "SECURITY DEFINER",
    ]:
        assert operation not in sql


def test_cycle_lifecycle_audit_is_forced_company_scoped_append_only_for_existing_runtime():
    sql = source()
    assert "ENABLE ROW LEVEL SECURITY" in sql and "FORCE ROW LEVEL SECURITY" in sql
    assert "USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company())" in sql
    assert "REVOKE ALL ON farm.cycle_lifecycle_events FROM PUBLIC,huahai_farm_runtime" in sql
    assert re.findall(r"GRANT\s+([^;]+);", sql) == [
        "SELECT,INSERT ON farm.cycle_lifecycle_events TO huahai_farm_runtime"
    ]
    assert "BEFORE UPDATE OR DELETE ON farm.cycle_lifecycle_events" in sql
    assert "EXECUTE FUNCTION farm.reject_history_mutation()" in sql


def test_cycle_lifecycle_audit_binds_record_revision_versions_and_explicit_transition():
    sql = source()
    for required in [
        "UNIQUE(organization_id,cycle_id,trigger_revision_id,action)",
        "REFERENCES farm.unit_cycles(organization_id,station_id,cycle_id)",
        "REFERENCES farm.record_revisions(organization_id,revision_id)",
        "version_after>version_before",
        "jsonb_typeof(before_context)='object'",
        "jsonb_typeof(after_context)='object'",
        "actor_id uuid NOT NULL",
        "occurred_at timestamptz NOT NULL",
        "action='AUTO_VOID' AND from_state<>'VOIDED' AND to_state='VOIDED'",
        "action='AUTO_RESTORE' AND from_state='VOIDED' AND to_state='OPEN'",
        "action='RESTORE_CONFLICT' AND from_state='VOIDED' AND to_state='CONFLICT'",
    ]:
        assert required in sql
    table = sql.split("CREATE TABLE farm.cycle_lifecycle_events (", 1)[1].split("\n);", 1)[0]
    assert not re.search(r"\b(?:unit_id|source_record_id)\b", table)
