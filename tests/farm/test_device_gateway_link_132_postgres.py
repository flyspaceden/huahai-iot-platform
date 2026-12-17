"""132 盒子接入阶段和最近联系时间：读得到、只给本公司、权限最小、可重复执行、可回退再升级。

只在显式指定的本机审计库运行；每条用例都在一个不提交的事务里做完再整体回滚。
"""
# ruff: noqa: F401,F811

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from test_gateway_hardware_130_postgres import NEXT, begin, run_file, scene
from test_pond_maps_postgres import isolated_scene, maps_scene

UP = NEXT / "132_device_gateway_link.sql"
DOWN = NEXT / "rollback/132_device_gateway_link_down.sql"
DOWN_138 = NEXT / "rollback/138_gateway_install_restart_down.sql"  # 138 给同一个角色补过列，要先退
FUNCTION = "farm.device_gateway_link(uuid[])"
OWNER, RUNTIME = "huahai_farm_iot_read_owner", "huahai_farm_runtime"


def read(s, gateways, organization):
    """用农事运行角色读，走真实的行级安全和授权。"""
    with s.conn.transaction():
        s.conn.execute("SET LOCAL ROLE " + RUNTIME)
        s.conn.execute("SELECT set_config('farm.organization_id',%s,true)", (organization,))
        rows = s.conn.execute(
            "SELECT gateway_id::text,onboarding_phase,last_contact_at "
            "FROM farm.device_gateway_link(%s::uuid[])",
            (gateways,),
        ).fetchall()
        s.conn.execute("RESET ROLE")
    return {row[0]: row[1:] for row in rows}


def access(s):
    """(函数契约, 属主在两张表上能读的列, 为它建的策略数)"""
    function = s.conn.execute(
        "SELECT r.rolname,p.prosecdef,p.provolatile,p.proconfig,has_function_privilege(%s,p.oid,'EXECUTE'),"
        "has_function_privilege('public',p.oid,'EXECUTE') FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner "
        "WHERE p.oid=to_regprocedure(%s)",
        (RUNTIME, FUNCTION),
    ).fetchone()
    columns = s.conn.execute(
        "SELECT attrelid::regclass::text,attname FROM pg_attribute WHERE attnum>0 AND NOT attisdropped "
        "AND attrelid IN ('iot.gateway_onboardings'::regclass,'iot.sensor_control_state'::regclass) "
        "AND attname IN ('gateway_id','phase','created_at','last_hello_at') "  # 134 另授了几列
        "AND has_column_privilege(%s,attrelid,attnum,'SELECT') ORDER BY 1,2",
        (OWNER,),
    ).fetchall()
    policies = s.conn.execute(
        "SELECT count(*) FROM pg_policy WHERE polname='farm_device_link_read'"
    ).fetchone()[0]
    return function, columns, policies


def test_reads_latest_phase_and_contact_for_own_company_only(scene):
    s = scene
    draft, online, legacy = begin(s)["gateway_id"], begin(s)["gateway_id"], str(uuid4())
    s.conn.execute(  # 没有接入会话的老盒子
        "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,auth_status) "
        "VALUES(%s,%s,%s,%s,'PENDING')",
        (legacy, s.ids["a"], "L132-" + legacy, "l132-" + legacy),
    )
    # online：旧的一次取消了，最近一次 READY
    s.conn.execute(
        "UPDATE iot.gateway_onboardings SET phase='CANCELLED',created_at=now()-interval '2 days' "
        "WHERE gateway_id=%s",
        (online,),
    )
    s.conn.execute(
        "INSERT INTO iot.gateway_onboardings(gateway_id,station_id,actor_id,key_hash,phase) "
        "VALUES(%s,%s,%s,%s,'READY')",
        (online, s.ids["a"], s.actor, "a" * 64),
    )
    contact = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=30)
    s.conn.execute(
        "INSERT INTO iot.sensor_control_state(gateway_id,node_id,control_epoch,current_boot_nonce,boot_id,"
        "last_hello_at) VALUES(%s,%s,1,'nonce','boot',%s)",
        (online, "hw130-" + online, contact),
    )
    boxes = [draft, online, legacy]
    assert read(s, boxes, s.ids["org"]) == {
        draft: ("DRAFT", None), online: ("READY", contact), legacy: (None, None),
    }
    other = s.conn.execute(
        "SELECT organization_id::text FROM iot.organizations WHERE organization_id<>%s LIMIT 1",
        (s.ids["org"],),
    ).fetchone()[0]
    assert read(s, boxes, other) == {} and read(s, boxes, "") == {}


def test_least_privilege_reapply_rollback_and_upgrade_again(scene):
    s = scene
    run_file(s, DOWN_138)
    installed = (
        (OWNER, True, "s", ["search_path=pg_catalog"], True, False),
        [
            ("iot.gateway_onboardings", "created_at"),
            ("iot.gateway_onboardings", "gateway_id"),
            ("iot.gateway_onboardings", "phase"),
            ("iot.sensor_control_state", "gateway_id"),
            ("iot.sensor_control_state", "last_hello_at"),
        ],
        2,
    )
    run_file(s, UP)
    run_file(s, UP)
    assert access(s) == installed
    run_file(s, DOWN)
    run_file(s, DOWN)
    assert access(s) == (None, [], 0)
    run_file(s, UP)
    assert access(s) == installed
