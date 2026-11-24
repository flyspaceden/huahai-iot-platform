"""盒子报废隔离（SQL 026）的权限边界：两个定义者函数的属主不能登录、没有成员，
运行时角色只能调 farm 侧函数，且没有本事务写入的报废变更时一律拒绝。
前提：本地测试库已执行 next/026；事务内执行、结束回滚。"""

import uuid
from pathlib import Path

import psycopg
import pytest
from test_farm_postgres import I

ROOT = Path(__file__).resolve().parents[2]
FARM = "farm.collection_scrap_gateway(uuid,uuid)"
IOT = "iot.quarantine_scrapped_gateway(uuid,uuid)"


def _owner():
    path = ROOT / ".local/farm-dev/owner-dsn"
    if not path.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    return psycopg.connect(path.read_text().strip())


def test_owners_are_nologin_without_members_and_grants_are_minimal():
    with _owner() as c:
        rows = c.execute(
            "SELECT p.oid::regprocedure::text, r.rolname, r.rolcanlogin, r.rolsuper,"
            " EXISTS(SELECT 1 FROM pg_auth_members m WHERE m.roleid=r.oid),"
            " has_function_privilege('public',p.oid,'EXECUTE'),"
            " has_function_privilege('huahai_farm_runtime',p.oid,'EXECUTE'), p.prosecdef, p.proconfig"
            " FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner"
            " WHERE p.oid IN (to_regprocedure(%s),to_regprocedure(%s))"
            " ORDER BY 1",
            (FARM, IOT),
        ).fetchall()
        registered = c.execute(
            "SELECT count(*) FROM farm.history_projection_contract WHERE signature = ANY(%s)", ([FARM, IOT],)
        ).fetchone()[0]
    assert [r[:7] for r in rows] == [
        (FARM, "huahai_farm_iot_read_owner", False, False, False, False, True),
        (IOT, "huahai_admin_rpc_owner", False, False, False, False, False),
    ]
    assert all(r[7] and r[8] == ["search_path=pg_catalog"] for r in rows)
    assert registered == 0


def test_runtime_cannot_quarantine_without_a_scrap_change_from_this_transaction():
    with _owner() as c:
        gateway = c.execute(
            "SELECT gateway_id FROM iot.gateways WHERE auth_status='ACTIVE' LIMIT 1"
        ).fetchone()
        if gateway is None:
            pytest.skip("本地库没有 ACTIVE 盒子")
        c.execute("SET LOCAL ROLE huahai_farm_runtime")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("SELECT iot.quarantine_scrapped_gateway(%s,%s)", (gateway[0], uuid.uuid4()))
        c.rollback()
        c.execute("SET LOCAL ROLE huahai_farm_runtime")
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (I["organization_id"],))
        with pytest.raises(psycopg.errors.RaiseException, match="SCOPE_FORBIDDEN"):
            c.execute("SELECT farm.collection_scrap_gateway(%s,%s)", (gateway[0], uuid.uuid4()))
        c.rollback()
        status = c.execute("SELECT auth_status FROM iot.gateways WHERE gateway_id=%s", gateway).fetchone()[0]
    assert status == "ACTIVE"
