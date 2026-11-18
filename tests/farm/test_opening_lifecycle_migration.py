"""152候选的安装目录与约束正反例；不执行PostgreSQL迁移。"""

import importlib.util
import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "sql/postgresql/farm/152_opening_cycle_corrections.sql"


def test_152_discovered_once_after_existing_opening_tables():
    spec = importlib.util.spec_from_file_location(
        "opening_migration_runner", ROOT / "scripts/farm/run_local.py",
    )
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    base = ROOT / "sql/postgresql"
    plan = runner.local_migration_plan(base)
    assert plan.count(MIGRATION) == 1
    assert plan.index(base / "farm/028_cycle_start_corrections.sql") < plan.index(MIGRATION)
    assert plan.index(base / "farm/107_cycle_lifecycle_events.sql") < plan.index(MIGRATION)
    installed = {str(path.relative_to(base)) for path in plan[:plan.index(MIGRATION)]}
    assert runner.local_migration_plan(base, installed)[0] == MIGRATION


def test_152_only_replaces_opening_checks_and_unique_without_touching_151_semantics():
    sql = MIGRATION.read_text()
    body = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))
    assert body.startswith("BEGIN;") and body.rstrip().endswith("COMMIT;")
    for forbidden in ("site_settings", "CREATE TABLE", "GRANT ", "REVOKE ", "UPDATE ", "DELETE "):
        assert forbidden not in body
    assert "cardinality(checks) IS DISTINCT FROM 2" in body
    assert "cardinality(constraints) IS DISTINCT FROM 1" in body
    assert "UNIQUE(cycle_id,trigger_revision_id)" in body


@pytest.mark.parametrize("kind", ["STOCK", "TRANSFER"])
@pytest.mark.parametrize("action,before,after,suffix", [
    ("AUTO_VOID", "OPEN", "VOIDED", "SOURCE_REMOVED"),
    ("AUTO_RESTORE", "VOIDED", "OPEN", "SOURCE_RESTORED"),
    ("RESTORE_CONFLICT", "VOIDED", "CONFLICT", "RESTORE_NEW_CYCLE_CONFLICT"),
])
def test_152_actual_check_accepts_valid_transition_and_rejects_wrong_state_or_reason(
    kind, action, before, after, suffix,
):
    sql = MIGRATION.read_text()
    expression = sql.split("ADD CONSTRAINT cycle_lifecycle_opening_transition_check CHECK(", 1)[1]
    expression = expression.split("\n);", 1)[0]
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE events(action TEXT,from_state TEXT,to_state TEXT,reason_code TEXT,"
                   f"CHECK({expression}))")
        values = (action, before, after, f"INITIAL_{kind}_{suffix}")
        db.execute("INSERT INTO events VALUES(?,?,?,?)", values)
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO events VALUES(?,?,?,?)", (action, before, "CLOSED", values[-1]))
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO events VALUES(?,?,?,?)", (action, before, after, "UNPROVEN"))
