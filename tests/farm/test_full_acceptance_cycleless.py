"""本轮专库复用空塘观察整链断言，不读取旧empty-observation专库配置。"""

import os
from pathlib import Path

import psycopg
import pytest
import test_cycleless_observations_postgres as original
from psycopg.conninfo import conninfo_to_dict

scene = original.scene
test_full_empty_pond_observation_review_read_void = (
    original.test_empty_pond_http_observation_idempotency_review_read_paths_and_void
)
test_full_later_stock_does_not_reassign_existing_observation = (
    original.test_later_backdated_stock_does_not_bind_existing_observation_or_note_correction
)
test_full_late_observation_resolves_closed_cycle_and_keeps_gap_cycleless = (
    original.test_late_observation_matches_closed_cycle_by_actual_time_but_gap_stays_cycleless
)
test_full_cycleless_original_permission_and_replay_guards = (
    original.test_cycleless_observation_permission_scope_replay_and_other_operations_keep_guards
)
test_full_cycleless_historical_group_and_current_scope = (
    original.test_cycleless_group_snapshot_statistics_and_current_pond_authorization
)
test_full_cycleless_rls_and_observation_only_constraint = (
    original.test_cycleless_view_rls_and_schema_only_allow_observation_without_cycle
)
test_full_cycleless_attachment_correction_preserves_history = (
    original.test_cycleless_observation_attachment_only_correction_keeps_unit_group_and_history
)
test_full_corrected_pond_or_time_resolves_existing_round = (
    original.test_correcting_observation_pond_or_time_uses_corrected_context_without_new_cycles
)


def fixed_connection_file(role):
    assert role in {"owner", "runtime"}
    path = Path(os.environ["HUAI_FARM_REHEARSAL_" + role.upper() + "_DSN_FILE"])
    assert path.is_file() and not path.is_symlink() and path.stat().st_mode & 0o077 == 0
    value = path.read_text().strip()
    settings = conninfo_to_dict(value)
    assert settings["host"] == "127.0.0.1" and settings["port"] == "55492"
    assert settings["dbname"] == "huahai_farm_audit_logic_20261108"
    assert not settings.get("service") and not settings.get("options")
    assert settings.get("hostaddr") in {None, "", "127.0.0.1"}
    if role == "runtime":
        assert settings["user"] == "huahai_farm_runtime"
    return value


@pytest.fixture(scope="module", autouse=True)
def explicit_logic_database():
    if not all(os.environ.get("HUAI_FARM_REHEARSAL_" + key + "_DSN_FILE") for key in ("OWNER", "RUNTIME")):
        pytest.skip("本轮空塘验收须明确新逻辑库，不回落旧库")
    assert not any(os.environ.get(key) for key in ("PGSERVICE", "PGHOSTADDR", "PGOPTIONS"))
    with psycopg.connect(fixed_connection_file("runtime")) as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        proof = connection.execute(
            "SELECT session_user,current_user,rolsuper,rolbypassrls,"
            "(SELECT oid FROM pg_database WHERE datname=current_database()) "
            "FROM pg_roles WHERE rolname=current_user"
        ).fetchone()
        assert proof == ("huahai_farm_runtime", "huahai_farm_runtime", False, False, 26239)
    patch = pytest.MonkeyPatch()
    patch.setattr(original, "dsn", fixed_connection_file)
    try:
        yield
    finally:
        patch.undo()
