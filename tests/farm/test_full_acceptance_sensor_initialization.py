"""本轮独立逻辑库首次配置软件链；签名ACK/采集写入仍为明确合成夹具。"""

import os
from pathlib import Path

import psycopg
import pytest
import test_sensor_initialization_postgres as initial
from psycopg.conninfo import conninfo_to_dict

isolated_scene = initial.isolated_scene
maps_scene = initial.maps_scene
initial_scene = initial.initial_scene
test_full_initial_create_edit_complete_and_replay = (
    initial.test_sensor_create_only_pending_edits_completion_and_frozen_replay
)
test_full_only_sample_waits_for_gateway_lock = (
    initial.test_single_stored_input_waits_for_gateway_lock_and_completes_without_next_sample
)
test_full_sample_and_ack_compete_without_lost_completion = (
    initial.test_only_one_sample_and_ack_compete_for_gateway_lock_without_losing_completion
)
test_full_first_probe_wrong_scope_and_cas_leave_no_orphan = (
    initial.test_wrong_scope_cas_and_full_payload_never_create_orphan_probe
)
test_full_sample_before_ack_remains_editable_until_exact_ack = (
    initial.test_stored_before_ack_stays_editable_then_exact_accepted_ack_completes
)
test_full_old_probe_sample_does_not_complete_new_probe = (
    initial.test_valid_old_probe_and_old_own_configuration_stored_do_not_complete_new_task
)


def test_full_private_completion_core_has_no_login_entry():
    owner, _ = initial.guarded_connections()
    private = [
        "admin_rpc.sensor_initial_begin(uuid,uuid,uuid,boolean)",
        "admin_rpc.sensor_initial_allowed(uuid,boolean)",
        "admin_rpc.sensor_initial_technical_station(uuid)",
        "admin_rpc.sensor_initial_job(uuid)",
        "admin_rpc.sensor_initial_get_core(uuid)",
        "admin_rpc.sensor_initial_replay_core(uuid,text,text)",
        "admin_rpc.sensor_initial_save_core(uuid,bigint,text,text,text,text,uuid)",
        "iot.sensor_initial_metric_core(uuid,jsonb)",
        "farm.sensor_initial_lineage_core(uuid,bigint)",
        "farm.sensor_initial_lock_gateway(uuid)",
        "farm.sensor_initial_ack(uuid,bigint,text)",
        "farm.sensor_initial_complete_gateway(uuid)",
    ]
    with owner() as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        assert connection.execute(
            "SELECT current_database(),(SELECT oid FROM pg_database WHERE datname=current_database())"
        ).fetchone() == ("huahai_farm_audit_logic_20261108", 26239)
        for signature in private:
            row = connection.execute(
                "SELECT p.prosecdef,has_function_privilege('huahai_admin_login',p.oid,'EXECUTE'),"
                "has_function_privilege('huahai_farm_runtime',p.oid,'EXECUTE'),EXISTS(SELECT 1 FROM "
                "aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a WHERE a.grantee=0 "
                "AND a.privilege_type='EXECUTE') FROM pg_proc p WHERE p.oid=to_regprocedure(%s)",
                (signature,),
            ).fetchone()
            assert row == (True, False, False, False), signature
        for table in (
            "farm.sensor_initializations",
            "farm.sensor_initial_submissions",
            "farm.sensor_initial_completions",
        ):
            assert connection.execute(
                "SELECT has_table_privilege('huahai_admin_login',%s,'SELECT'),"
                "has_table_privilege('huahai_farm_runtime',%s,'SELECT')",
                (table, table),
            ).fetchone() == (False, False)


def fixed_admin_connection():
    initial.guarded_connections()
    path = Path(os.environ["HUAI_FARM_REHEARSAL_ADMIN_DSN_FILE"])
    assert path.is_file() and not path.is_symlink() and path.stat().st_mode & 0o077 == 0
    dsn = path.read_text().strip()
    settings = conninfo_to_dict(dsn)
    assert settings["host"] == "127.0.0.1" and settings["port"] == "55492"
    assert settings["dbname"] == "huahai_farm_audit_logic_20261108"
    assert settings["user"] == "huahai_admin_login"
    assert not settings.get("service") and not settings.get("options")
    assert settings.get("hostaddr") in {None, "", "127.0.0.1"}
    with psycopg.connect(dsn) as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        proof = connection.execute(
            "SELECT session_user,current_user,rolsuper,rolbypassrls,"
            "(SELECT oid FROM pg_database WHERE datname=current_database()) "
            "FROM pg_roles WHERE rolname=current_user"
        ).fetchone()
        assert proof == ("huahai_admin_login", "huahai_admin_login", False, False, 26239)
    return dsn


@pytest.fixture(scope="module", autouse=True)
def current_logic_database_only():
    if not os.environ.get("HUAI_FARM_REHEARSAL_ADMIN_DSN_FILE"):
        pytest.skip("本轮首次配置验收须明确新逻辑库，不回落旧库")
    patch = pytest.MonkeyPatch()
    patch.setattr(initial, "admin_connection_file", fixed_admin_connection)
    try:
        yield
    finally:
        patch.undo()
