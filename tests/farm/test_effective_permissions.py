"""农事权限统一按职责默认 + 个人调整计算（第三期 Task 2，只测主流程）。

纯计算用例不连库；真库用例只连本机任务专用测试库（.local/farm-dev/owner-dsn，55811），
每个用例在一个事务里建合成成员、切到 huahai_farm_runtime 角色按正常 RLS 执行，结束回滚。"""

from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from huahai_iot_farm import collection_repository as collection_repo
from huahai_iot_farm import (
    device_board,
    device_facts,
    member_lifecycle,
    pond_board,
    species_alerts,
    structure,
)
from huahai_iot_farm import models as m
from huahai_iot_farm import permission_items as pi
from huahai_iot_farm.effective_permissions import COMPANY_WIDE_MESSAGE, effective_farm_permissions
from huahai_iot_farm.local_fixture import LOCAL_IDS
from huahai_iot_farm.permissions import PERMISSION_CODES
from huahai_iot_farm.repository import FarmError, Tx

ROOT = Path(__file__).resolve().parents[2]
DSN_FILE = ROOT / ".local/farm-dev/owner-dsn"
ORG = LOCAL_IDS["organization_id"]


def calc(role, overrides=None, *, owner=False, all_company=True):
    return effective_farm_permissions(
        role, overrides or {}, is_owner=owner, all_company=all_company, role_items=pi.ROLE_DEFAULT_ITEMS[role]
    )


# ── 纯计算 ──────────────────────────────────────────────────────────────


def test_farmer_defaults_feed_and_handle_alerts_but_not_stock():
    farmer = calc("FARMER")
    assert {"production.feed", "iot.alerts.handle", "repairs.report"} <= farmer
    assert "production.stock" not in farmer


def test_observer_sees_all_view_items_but_cannot_report_repairs():
    observer = calc("OBSERVER")
    view_codes = {code for item in pi.ITEMS if item.category == 1 for code in item.farm_codes}
    assert view_codes <= observer
    assert "repairs.report" not in observer and "production.feed" not in observer


def test_personal_revoke_wins_and_grant_adds_implied_read():
    assert "production.feed" not in calc("FARMER", {"production.feed": False})
    granted = calc("OBSERVER", {"inventory.purchase": True, "inventory.read": False})
    assert "inventory.purchase" in granted and "inventory.read" not in granted


def test_company_wide_codes_only_for_all_company_and_owner_gets_everything():
    grant = {"species.update": True}
    assert "species.update" not in calc("MANAGER", grant, all_company=False)
    assert "species.update" in calc("MANAGER", grant, all_company=True)
    owner = calc("OBSERVER", {"production.feed": False}, owner=True, all_company=False)
    assert owner == frozenset(PERMISSION_CODES)


# ── 真库主流程 ──────────────────────────────────────────────────────────


@contextmanager
def database():
    if not DSN_FILE.exists():
        pytest.skip("未起本机专用测试库")
    dsn = DSN_FILE.read_text().strip()
    info = psycopg.conninfo.conninfo_to_dict(dsn)
    assert info["port"] == "55811" and info["dbname"] == "huahai_farm_local_20261015"
    with psycopg.connect(dsn, row_factory=dict_row) as c:
        try:
            yield c
        finally:
            c.rollback()


def add_member(c, role, scope="ALL_COMPANY", overrides=()):
    user = uuid4()
    c.execute("RESET ROLE")
    c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'职责用例')", (user,))
    member = c.execute(
        "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
        "VALUES(%s,%s,%s,%s) RETURNING membership_id",
        (ORG, user, role, scope),
    ).fetchone()["membership_id"]
    for code, allowed in overrides:
        c.execute(
            "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,"
            "allowed,updated_by) VALUES(%s,%s,%s,%s,%s)",
            (ORG, member, code, allowed, user),
        )
    return user, member


def as_member(c, user):
    """切到运行角色，按正常请求的事务上下文建一个新的请求事务对象。"""
    c.execute("RESET ROLE")
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    c.execute(
        "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true),"
        "set_config('farm.platform_super_admin','false',true)",
        (str(user), ORG),
    )
    return Tx(c, user, ORG)


def test_postgres_farmer_and_observer_defaults():
    with database() as c:
        farmer, _ = add_member(c, "FARMER", "SCOPED")
        observer, _ = add_member(c, "OBSERVER")
        allowed = as_member(c, farmer).permissions()
        assert {"production.feed", "iot.alerts.handle"} <= allowed and "production.stock" not in allowed
        tx = as_member(c, observer)
        assert "repairs.report" not in tx.permissions()
        with pytest.raises(FarmError) as denied:
            tx.require("repairs.report")
        assert denied.value.status == 403


def test_postgres_scoped_manager_cannot_change_species():
    with database() as c:
        manager, _ = add_member(c, "MANAGER", "SCOPED", [("species.update", True)])
        with pytest.raises(FarmError) as denied:
            as_member(c, manager).require("species.update")
        assert denied.value.status == 403 and denied.value.message == COMPANY_WIDE_MESSAGE


def test_postgres_platform_default_change_applies_next_request_and_keeps_personal_revoke():
    with database() as c:
        farmer, _ = add_member(c, "FARMER", "SCOPED", [("production.feed", False)])
        before = as_member(c, farmer).permissions()
        assert "production.supplement" not in before and "production.feed" not in before
        c.execute("RESET ROLE")
        c.execute("INSERT INTO farm.role_default_items(role_code,item_key) VALUES('FARMER','supplement')")
        after = as_member(c, farmer).permissions()
        assert "production.supplement" in after
        assert "production.feed" not in after


def test_postgres_manager_with_review_confirms_without_designated_reviewer():
    with database() as c:
        manager, _ = add_member(c, "MANAGER")
        tx = as_member(c, manager)
        assert not tx.membership()["is_reviewer"] and "records.review" in tx.permissions()
        assert "items" in pond_board.review_days(tx)


def add_super_admin(c):
    """微信侧有效任命的公司超级管理员（停用别人要由超管办理，清理函数在库里核验）。"""
    user, member = add_member(c, "COMPANY_ADMIN")
    c.execute(
        "INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,'wx-role-test',%s)",
        (user, str(user)),
    )
    c.execute(
        "INSERT INTO farm.company_permission_owners(organization_id,user_id,membership_id,state,version,"
        "appointed_by) VALUES(%s,%s,%s,'ACTIVE',1,%s)",
        (ORG, user, member, user),
    )
    return user


def active_scope_units(c, member):
    rows = c.execute(
        "SELECT unit_id FROM farm.member_scopes WHERE membership_id=%s AND valid_from<=now() "
        "AND (valid_until IS NULL OR valid_until>now())",
        (member,),
    ).fetchall()
    return {str(row["unit_id"]) for row in rows}


def test_postgres_stop_then_restore_keeps_role_and_scopes_clears_adjustments():
    with database() as c:
        boss = add_super_admin(c)
        user, member = add_member(c, "TECHNICIAN", "SCOPED", [("production.stock", True)])
        units = {LOCAL_IDS["unit_a_id"], LOCAL_IDS["unit_b_id"]}
        for unit in units:
            c.execute(
                "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
                "VALUES(%s,%s,%s,%s)",
                (ORG, member, unit, boss),
            )
        tx = as_member(c, boss)
        assert tx.is_company_permission_owner()
        # 停用时请求里带的职责被忽略
        stopped = member_lifecycle.patch(tx, member, m.MemberPatch(
            client_command_id=uuid4(), expected_version=1, status="SUSPENDED", role_code="OBSERVER"))
        assert stopped["status"] == "SUSPENDED" and stopped["role_code"] == "TECHNICIAN"
        resumed = member_lifecycle.patch(
            tx, member, m.MemberPatch(client_command_id=uuid4(), expected_version=2, status="ACTIVE")
        )
        assert resumed["status"] == "ACTIVE" and resumed["role_code"] == "TECHNICIAN"
        assert resumed["scope_mode"] == "SCOPED"
        assert active_scope_units(c, member) == units
        left = c.execute("SELECT 1 FROM farm.member_permission_overrides WHERE membership_id=%s", (member,))
        assert left.fetchall() == []
        # 普通改职责不能改成公司超级管理员
        with pytest.raises(FarmError) as reserved:
            member_lifecycle.patch(
                tx,
                member,
                m.MemberPatch(client_command_id=uuid4(), expected_version=3, role_code="COMPANY_ADMIN"),
            )
        assert reserved.value.status == 409 and reserved.value.message == "公司超级管理员请在‘公司设置’里添加"


def test_postgres_company_admin_role_without_appointment_counts_as_manager():
    with database() as c:
        unappointed, _ = add_member(c, "COMPANY_ADMIN")
        allowed = as_member(c, unappointed).permissions()
        # 演练公司是水产养殖：锦鲤专用码按公司类型去掉（effective_permissions.member_permissions）
        assert allowed == calc("MANAGER") - pi.KOI_ONLY_FARM_CODES
        # 第四期：按场长算，也就带上场长管本基地的人的码（“本基地”另由 member_authority 闸门查）
        assert "inventory.purchase" not in allowed and "members.read" in allowed


def test_postgres_sql_readers_use_role_defaults():
    with database() as c:
        manager, _ = add_member(c, "MANAGER", "SCOPED")
        farmer, _ = add_member(c, "FARMER", "SCOPED")
        equipment, _ = add_member(c, "EQUIPMENT")
        as_member(c, manager)
        rows = c.execute("SELECT farm.alert_company_managers()").fetchall()
        managers = {row["alert_company_managers"] for row in rows}
        assert manager in managers and farmer not in managers
        pending = (
            "SELECT * FROM farm.collection_pending_readings_page("
            "NULL,now()-interval '1 day',now(),NULL,NULL,10)"
        )
        # 设备员（类别 10 带全公司设备读）：权限这一关通过，落到“探头不存在”
        as_member(c, equipment)
        with pytest.raises(psycopg.errors.RaiseException, match="RESOURCE_NOT_FOUND"), c.transaction():
            c.execute(pending)
        # 养殖员只看自己塘里的设备，没有全公司设备读
        as_member(c, farmer)
        with pytest.raises(psycopg.errors.RaiseException, match="SCOPE_FORBIDDEN"), c.transaction():
            c.execute(pending)


def test_postgres_view_devices_stays_in_own_ponds(monkeypatch):
    """看设备状态只看自己管的塘：养殖员（只管 A 塘）只看到 A 塘盒子、只能给它报修；设备员看全公司。"""
    with database() as c:
        deployed = {}
        for unit in ("unit_a_id", "unit_b_id"):
            gateway = str(uuid4())
            deployed[gateway] = LOCAL_IDS[unit]
            c.execute(
                "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,serial_no,auth_status) "
                "VALUES(%s,%s,%s,%s,%s,'PENDING')",
                (gateway, LOCAL_IDS["station_id"], "T-" + gateway, "n-" + gateway, "S-" + gateway),
            )
        original = collection_repo.current

        def current(tx, kind, identifier, when=None):
            # 只替换“盒子当前装在哪口塘”（真实换塘登记链路太长）；范围判定仍走真实 tx.resource
            if kind == "GATEWAY" and str(identifier) in deployed:
                unit = deployed[str(identifier)]
                return {"gateway_id": str(identifier), "unit_id": unit, "station_id": LOCAL_IDS["station_id"]}
            return original(tx, kind, identifier, when)

        monkeypatch.setattr(collection_repo, "current", current)
        monkeypatch.setattr(  # 设备清单成批取位置，同样只替换这一步
            device_facts, "deployments", lambda tx, ids: {i: current(tx, "GATEWAY", i) for i in ids}
        )
        mine, other = list(deployed)
        farmer, membership = add_member(c, "FARMER", "SCOPED")
        c.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
            "VALUES(%s,%s,%s,%s)",
            (ORG, membership, LOCAL_IDS["unit_a_id"], farmer),
        )
        equipment, _ = add_member(c, "EQUIPMENT")

        def gateways(board):
            items = board["items"]
            return {i["device_id"] for i in items if i["kind"] == "GATEWAY" and i["device_id"] in deployed}

        tx = as_member(c, farmer)
        assert "collection.read" not in tx.permissions()
        shown = device_board.devices(tx)
        assert shown["scope"] == "PONDS" and gateways(shown) == {mine}
        order = device_board.create_order_row(tx, "GATEWAY", mine, "盒子不亮灯", None)
        assert str(order["unit_id"]) == LOCAL_IDS["unit_a_id"]
        with pytest.raises(FarmError) as not_mine:
            device_board.create_order_row(tx, "GATEWAY", other, "盒子不亮灯", None)
        assert not_mine.value.status == 403 and not_mine.value.message == device_board.POND_ONLY
        board = device_board.devices(as_member(c, equipment))
        assert board["scope"] == "COMPANY" and gateways(board) == {mine, other}


# ── 去掉“指定复核负责人”后的按类权限 ─────────────────────────────────────────


def fake_tx(permissions, row=None, *, owner=False, role="MANAGER"):
    tx = object.__new__(Tx)
    tx.org, tx.actor = uuid4(), uuid4()
    tx.permissions = lambda: set(permissions)
    tx.is_company_permission_owner = lambda: owner
    tx.membership = lambda: {"role_code": role, "scope_mode": "ALL_COMPANY", "is_reviewer": False}
    tx.one = lambda *args: row
    tx.photo = lambda **kwargs: {}  # 照片范围另有用例；这里只看“改别人的照片”要哪个码
    return tx


def test_others_photo_needs_photos_correct_not_records_correct():
    row = {"record_id": uuid4(), "record_kind": "PHOTO", "original_author_id": uuid4()}
    with pytest.raises(FarmError) as denied:
        fake_tx({"photos.read", "records.correct"}, row).record(row["record_id"], edit="correct")
    assert denied.value.status == 403
    assert fake_tx({"photos.read", "photos.correct"}, row).record(row["record_id"], edit="correct") == row
    with pytest.raises(FarmError):  # 撤销照片要 photos.void，有更正不够
        fake_tx({"photos.read", "photos.correct"}, row).record(row["record_id"], edit="void")


def test_unappointed_company_admin_cannot_apply_others_structure_preview():
    row = {"created_by": uuid4(), "version": 1, "state": "PREVIEW"}
    tx = fake_tx({"structure.unit.create"}, row, role="COMPANY_ADMIN")
    tx.command = lambda route, body, callback: callback()
    body = m.StructureApply(client_command_id=uuid4(), preview_id=uuid4(), expected_version=1)
    with pytest.raises(FarmError) as denied:
        structure.apply(tx, body)
    assert denied.value.status == 403


def test_postgres_manager_may_edit_pond_species_settings_without_designated_reviewer():
    with database() as c:
        manager, _ = add_member(c, "MANAGER")
        observer, _ = add_member(c, "OBSERVER")
        someone_elses = {"record_id": uuid4()}
        tx = as_member(c, manager)
        assert not tx.membership()["is_reviewer"]
        assert species_alerts._may_edit(tx, someone_elses) is True
        assert species_alerts._may_edit(as_member(c, observer), someone_elses) is False
