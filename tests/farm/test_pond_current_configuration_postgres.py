"""097真实目录/ACL只读检查，仅显式专用clone；不创建任何设备或配置。"""

import pytest
from test_pond_maps_postgres import guarded_connections


def test_current_pond_configuration_private_cores_are_not_login_or_runtime_entrypoints():
    owner, _ = guarded_connections()
    private = [
        "farm.pond_configuration_identity(uuid,uuid)",
        "admin_rpc.pond_configuration_allowed(uuid,boolean)",
        "admin_rpc.pond_configuration_begin(uuid,uuid,text)",
        "admin_rpc.pond_configuration_technical_station(uuid)",
        "admin_rpc.sensor_configuration_get_pond_core_097(uuid)",
        "admin_rpc.sensor_configuration_replay_pond_core_097(uuid,text,text)",
        "admin_rpc.sensor_configuration_save_pond_core_097(uuid,bigint,text,text,text,text,uuid)",
        "iot.sensor_configuration_metric_check_pond_core_097(uuid,jsonb)",
        "farm.collection_reconcile_saved_configuration_pond_core_097(uuid,bigint)",
    ]
    public = [
        "admin_rpc.pond_configuration_context(uuid,uuid)",
        "admin_rpc.sensor_configuration_metric_preview_for_pond(uuid,uuid,jsonb)",
        "admin_rpc.sensor_app_gateway_baseline_for_pond(uuid,uuid)",
        "admin_rpc.sensor_configuration_get_for_pond(uuid,uuid)",
        "admin_rpc.sensor_configuration_replay_for_pond(uuid,uuid,text,text)",
        "admin_rpc.sensor_configuration_save_for_pond(uuid,uuid,bigint,text,text,text,text,uuid)",
    ]
    with owner() as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        location = connection.execute("SELECT current_database()").fetchone()[0]
        assert location.startswith("huahai_farm_audit_pond_context_") and connection.info.port == 55461
        if connection.execute("SELECT to_regprocedure(%s)", (private[0],)).fetchone()[0] is None:
            pytest.skip("显式clone尚未安装097")
        for signature in private + public:
            row = connection.execute(
                "SELECT p.prosecdef,r.rolname,"
                "has_function_privilege('huahai_admin_login',p.oid,'EXECUTE'),"
                "has_function_privilege('huahai_farm_runtime',p.oid,'EXECUTE'),"
                "EXISTS(SELECT 1 FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a "
                "WHERE a.grantee=0 AND a.privilege_type='EXECUTE') "
                "FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner WHERE p.oid=to_regprocedure(%s)",
                (signature,),
            ).fetchone()
            assert row is not None and row[0] is True
            assert row[1] == (
                "huahai_farm_iot_read_owner" if signature == private[0] else "huahai_admin_data_rpc_owner"
            )
            assert row[2] is (signature in public) and row[3] is False and row[4] is False
        connection.rollback()
