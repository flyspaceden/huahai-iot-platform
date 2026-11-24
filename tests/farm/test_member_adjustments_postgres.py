"""个人调整接口与只读职责清单（第三期 Task 4，只测主流程与权限）。

只连本机任务专用测试库（.local/farm-dev/owner-dsn）；每个用例在一个事务里建合成成员、
切到 huahai_farm_runtime 角色按正常 RLS 执行，结束回滚。"""

from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from huahai_iot_farm import create_farm_app, member_adjustments, member_directory
from huahai_iot_farm.local_fixture import LOCAL_IDS, seed_local_fixture
from huahai_iot_farm.repository import FarmError, Tx

ROOT = Path(__file__).resolve().parents[2]
DSN_FILE = ROOT / ".local/farm-dev/owner-dsn"
RUNTIME_DSN_FILE = ROOT / ".local/farm-dev/runtime-dsn"
ORG = LOCAL_IDS["organization_id"]
OTHER_ORG = LOCAL_IDS["other_organization_id"]
PREFIX = "/api/iot/farm/v1"


@contextmanager
def database():
    if not DSN_FILE.exists():
        pytest.skip("未起本机专用测试库")
    dsn = DSN_FILE.read_text().strip()
    info = psycopg.conninfo.conninfo_to_dict(dsn)
    assert info["host"] == "127.0.0.1" and info["dbname"] == "huahai_farm_local_20261015"
    with psycopg.connect(dsn) as owner:
        seed_local_fixture(owner)  # 本地演练公司与成员（可重复执行）
    with psycopg.connect(dsn, row_factory=dict_row) as c:
        try:
            yield c
        finally:
            c.rollback()


def add_member(c, role, scope="ALL_COMPANY", org=ORG):
    user = uuid4()
    c.execute("RESET ROLE")
    c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'个人调整用例')", (user,))
    member = c.execute(
        "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
        "VALUES(%s,%s,%s,%s) RETURNING membership_id",
        (org, user, role, scope),
    ).fetchone()["membership_id"]
    return user, member


def add_super_admin(c, org=ORG):
    """微信侧有效任命的公司超级管理员。"""
    user, member = add_member(c, "COMPANY_ADMIN", org=org)
    c.execute(
        "INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,'wx-adjust-test',%s)",
        (user, str(user)),
    )
    c.execute(
        "INSERT INTO farm.company_permission_owners(organization_id,user_id,membership_id,state,version,"
        "appointed_by) VALUES(%s,%s,%s,'ACTIVE',1,%s)",
        (org, user, member, user),
    )
    return user, member


def as_member(c, user, org=ORG):
    c.execute("RESET ROLE")
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    c.execute(
        "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true),"
        "set_config('farm.platform_super_admin','false',true)",
        (str(user), org),
    )
    return Tx(c, user, org)


def put(tx, member, adjust, version, command=None):
    """与接口 PUT 同一调用：带 client_command_id 时经命令回执重放。"""
    body = member_adjustments.AdjustmentsSet(
        client_command_id=command, expected_version=version, adjust=adjust
    )
    member_adjustments.require_manager(tx)
    if command is None:
        return member_adjustments.replace(tx, member, body)
    return tx.command(f"adjustments:{member}", body, lambda: member_adjustments.replace(tx, member, body))


def state(result, key):
    return next(item for item in result["items"] if item["key"] == key)


def overrides(c, member):
    c.execute("RESET ROLE")
    rows = c.execute(
        "SELECT permission_code,allowed FROM farm.member_permission_overrides WHERE membership_id=%s",
        (member,),
    ).fetchall()
    return {row["permission_code"]: row["allowed"] for row in rows}


def test_manager_cannot_read_or_change_adjustments():
    with database() as c:
        _, farmer = add_member(c, "FARMER")
        manager, _ = add_member(c, "MANAGER")
        tx = as_member(c, manager)
        for call in (
            lambda: member_adjustments.read(tx, farmer),
            lambda: put(tx, farmer, {"harvest": True}, 1),
        ):
            with pytest.raises(FarmError) as denied:
                call()
            assert denied.value.status == 403


def test_other_company_super_admin_cannot_read_or_change_adjustments():
    """别家公司的超级管理员读改不了本公司成员的个人调整，也不写任何覆盖。

    进本公司上下文：不是本公司超管 → 403；在自家公司上下文里拿本公司成员号：读 404，
    改按“成员已有新版本”409（member_for_update 把不在本公司的成员与版本不符同样处理）。"""
    with database() as c:
        _, farmer = add_member(c, "FARMER")
        outsider, _ = add_super_admin(c, org=OTHER_ORG)
        for org, read_status, put_status in ((ORG, 403, 403), (OTHER_ORG, 404, 409)):
            with pytest.raises(FarmError) as denied:
                member_adjustments.read(as_member(c, outsider, org), farmer)
            assert denied.value.status == read_status
            with pytest.raises(FarmError) as denied:
                put(as_member(c, outsider, org), farmer, {"harvest": True}, 1)
            assert denied.value.status == put_status
        assert overrides(c, farmer) == {}


def test_grant_harvest_shows_adjusted_and_farmer_can_harvest_then_restore_clears():
    with database() as c:
        boss, _ = add_super_admin(c)
        farmer_user, farmer = add_member(c, "FARMER", "SCOPED")
        assert "production.harvest" not in as_member(c, farmer_user).permissions()

        command = uuid4()
        saved = put(as_member(c, boss), farmer, {"harvest": True}, 1, command)
        assert saved["role_code"] == "FARMER" and saved["version"] == 2
        assert state(saved, "harvest") == {"key": "harvest", "on": True, "by_role": False, "adjusted": True}
        assert state(saved, "feed") == {"key": "feed", "on": True, "by_role": True, "adjusted": False}
        # 同一命令重放：返回第一次结果，不再写一次（版本不变）
        again = put(as_member(c, boss), farmer, {"harvest": True}, 1, command)
        assert again["replayed"] is True and again["version"] == 2
        # 农事侧立即能捕捞；人员列表显示另加 1 项
        assert "production.harvest" in as_member(c, farmer_user).permissions()
        row = member_directory.get(as_member(c, boss), farmer)
        assert row["adjusted_count"] == 1

        # 收回后恢复按职责：覆盖码清空
        restored = put(as_member(c, boss), farmer, {}, 2)
        assert not state(restored, "harvest")["on"] and not any(
            item["adjusted"] for item in restored["items"]
        )
        assert overrides(c, farmer) == {}
        assert "production.harvest" not in as_member(c, farmer_user).permissions()


def test_revoke_feed_and_reject_bad_keys_and_super_admin_target():
    with database() as c:
        boss, boss_member = add_super_admin(c)
        farmer_user, farmer = add_member(c, "FARMER")
        saved = put(as_member(c, boss), farmer, {"feed": False}, 1)
        assert state(saved, "feed") == {"key": "feed", "on": False, "by_role": True, "adjusted": True}
        assert overrides(c, farmer) == {"production.feed": False}
        assert "production.feed" not in as_member(c, farmer_user).permissions()

        for adjust in ({"members.read": True}, {"production.harvest": True}, {"ingest_messages": False}):
            with pytest.raises(FarmError) as invalid:
                put(as_member(c, boss), farmer, adjust, 2)
            assert invalid.value.status == 422
        with pytest.raises(FarmError) as reserved:
            put(as_member(c, boss), boss_member, {"harvest": True}, 1)
        assert reserved.value.status == 409


def test_read_only_role_definitions_route(tmp_path):
    if not DSN_FILE.exists() or not RUNTIME_DSN_FILE.exists():
        pytest.skip("未起本机专用测试库")
    with psycopg.connect(DSN_FILE.read_text().strip()) as owner:
        seed_local_fixture(owner)

    def connect():
        connection = psycopg.connect(RUNTIME_DSN_FILE.read_text().strip())
        assert connection.info.dbname == "huahai_farm_local_20261015"
        return connection

    app = create_farm_app(connect, private_storage_root=tmp_path, local_test_mode=True)
    client = TestClient(app)
    assert client.get(PREFIX + "/role-definitions").status_code == 401
    token = client.post(PREFIX + "/auth/local-session", json={"profile": "farmer"}).json()["data"][
        "access_token"
    ]
    response = client.get(PREFIX + "/role-definitions", headers={"Authorization": "Bearer " + token})
    assert response.status_code == 200, response.text
    items = response.json()["data"]["items"]
    assert [row["role_code"] for row in items][:2] == ["COMPANY_ADMIN", "MANAGER"] and len(items) == 8
    farmer = next(row for row in items if row["role_code"] == "FARMER")
    assert {"feed", "handle_alert"} <= set(farmer["item_keys"]) and "people_count" not in farmer
    assert not next(row for row in items if row["role_code"] == "COMPANY_ADMIN")["editable"]
    screen = next(row for row in items if row["role_code"] == "SCREEN_VIEWER")
    assert screen["editable"] is False and screen["item_keys"] == ["view_screen"]
