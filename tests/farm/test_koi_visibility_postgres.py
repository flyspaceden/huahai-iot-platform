"""锦鲤专用权限项在公司侧的可见性（Task 5 修正 1）：水产养殖公司看到的权限清单、职责默认、个人调整、
成员权限、bootstrap 与改动前一致（没有“填手工水质（锦鲤）”/ koi.water.submit）；锦鲤公司照常显示。

Tx 级用例在一个事务里建合成成员、切到 huahai_farm_runtime 执行，结束回滚（同 test_member_adjustments_postgres）。"""

import pytest
from koi_fixtures import koi_clients, koi_company, koi_unit  # noqa: F401
from test_farm_postgres import ORG_PATH, clients, database  # noqa: F401
from test_member_adjustments_postgres import ORG, add_member, add_super_admin, as_member
from test_member_adjustments_postgres import database as tx_database

from huahai_iot_farm import koi_manual, member_access, member_adjustments
from huahai_iot_farm.permission_items import ITEM_KEYS, KOI_ONLY_FARM_CODES, KOI_ONLY_ITEMS
from huahai_iot_farm.permissions import PERMISSION_CATALOG, PERMISSION_CODES
from huahai_iot_farm.repository import FarmError, Tx

BEFORE_ITEMS = ITEM_KEYS - KOI_ONLY_ITEMS  # 改动前的清单
BEFORE_CODES = PERMISSION_CODES - KOI_ONLY_FARM_CODES


def _set_type(c, value):
    c.execute("RESET ROLE")
    c.execute("UPDATE iot.organizations SET business_type=%s WHERE organization_id=%s", (value, ORG))


def _farmer_keys(result):
    return set(next(r for r in result["items"] if r["role_code"] == "FARMER")["item_keys"])


def _identity_tx(c, user):
    c.execute("RESET ROLE")
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    c.execute(
        "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id','',true),"
        "set_config('farm.platform_super_admin','false',true)",
        (str(user),),
    )
    return Tx(c, user, None)


@pytest.mark.parametrize("business_type", ["AQUACULTURE", "KOI"])
def test_company_pages_show_koi_item_only_for_koi(business_type):
    koi = business_type == "KOI"
    with tx_database() as c:
        _set_type(c, business_type)
        owner, _ = add_super_admin(c)
        farmer_user, farmer = add_member(c, "FARMER")
        tx = as_member(c, owner)
        # 个人调整
        keys = {row["key"] for row in member_adjustments.read(tx, farmer)["items"]}
        assert keys == (ITEM_KEYS if koi else BEFORE_ITEMS)
        # 成员权限（旧接口）
        perms = member_access.permissions(tx, farmer)
        assert ("koi.water.submit" in perms["effective_permissions"]) is koi
        assert all(g["permission_code"] not in KOI_ONLY_FARM_CODES for g in perms["grants"]) or koi
        # 农事权限目录
        codes = {p["code"] for p in koi_manual.visible_catalog(tx)}
        assert codes == (PERMISSION_CODES if koi else BEFORE_CODES)
        # 只读职责默认（公司上下文）
        assert ("koi_water" in _farmer_keys(member_adjustments.role_definitions(tx))) is koi
        # 只读职责默认（身份级，无公司上下文）：按本人是否在锦鲤公司在职
        identity = _identity_tx(c, farmer_user)
        assert ("koi_water" in _farmer_keys(member_adjustments.role_definitions(identity))) is koi


def test_aquaculture_adjustment_cannot_name_koi_item():
    with tx_database() as c:
        _set_type(c, "AQUACULTURE")
        owner, _ = add_super_admin(c)
        _, farmer = add_member(c, "FARMER")
        tx = as_member(c, owner)
        version = member_adjustments.read(tx, farmer)["version"]
        body = member_adjustments.AdjustmentsSet(expected_version=version, adjust={"koi_water": False})
        with pytest.raises(FarmError) as error:
            member_adjustments.replace(tx, farmer, body)
        assert error.value.status == 422


def test_bootstrap_hides_koi_code_for_aquaculture(clients):
    data = clients["farmer"].get(ORG_PATH + "/bootstrap").json()["data"]
    assert not set(data["member"]["permissions"]) & KOI_ONLY_FARM_CODES
    assert {p["code"] for p in data["permission_catalog"]} == BEFORE_CODES
    assert len(data["permission_catalog"]) == len(PERMISSION_CATALOG) - len(KOI_ONLY_FARM_CODES)


def test_bootstrap_shows_koi_code_for_koi(koi_clients):
    data = koi_clients.farmer.get(ORG_PATH + "/bootstrap").json()["data"]
    assert "koi.water.submit" in data["member"]["permissions"]
    assert {p["code"] for p in data["permission_catalog"]} == PERMISSION_CODES


def _expected(koi, codes):
    """锦鲤专用码只在锦鲤公司出现；其余码与改动前一致。"""
    return ("koi.water.submit" in codes) is koi


@pytest.mark.parametrize("business_type", ["AQUACULTURE", "KOI"])
def test_member_effective_permissions_follow_company_type(business_type):
    """有效权限在源头（member_permissions）按成员所在公司类型去掉锦鲤专用码：成员名单 / 详情 / 配置预览 /
    跨公司管理名单 / 当前事务权限都一致；水产养殖公司的码集合等于改动前（全部码去掉锦鲤码）。"""
    from huahai_iot_farm import managed_directory, member_directory, member_preview
    from huahai_iot_farm.effective_permissions import effective_farm_permissions, member_permissions, role_items

    koi = business_type == "KOI"
    with tx_database() as c:
        _set_type(c, business_type)
        owner, owner_member = add_super_admin(c)
        farmer_user, farmer = add_member(c, "FARMER")
        tx = as_member(c, owner)
        # 当前事务权限：公司超管恒为全部码（水产养殖去掉锦鲤码）
        assert tx.permissions() == (PERMISSION_CODES if koi else BEFORE_CODES)
        # 成员名单与详情
        rows = {str(r["membership_id"]): r for r in member_directory.list_members(tx)["items"]}
        for member in (str(farmer), str(owner_member)):
            assert _expected(koi, rows[member]["farm_access_summary"]["effective_permissions"]), member
        detail = member_directory.get(tx, farmer)
        assert _expected(koi, detail["farm_access_summary"]["effective_permissions"])
        # 配置预览（顶层与 farm_access_summary）
        version = c.execute(
            "SELECT version FROM farm.company_memberships WHERE membership_id=%s", (farmer,)
        ).fetchone()["version"]
        preview = member_preview.read(tx, member_preview.Preview(membership_id=farmer, expected_version=version))
        assert _expected(koi, preview["effective_permissions"])
        assert _expected(koi, preview["farm_access_summary"]["effective_permissions"])
        # 跨公司管理名单（身份级，每行按自己公司算）
        identity = _identity_tx(c, owner)
        identity.pagination = (b"koi-visibility-test-key-0123456789", None, "200", {})
        managed = managed_directory.members(identity, organization_id=ORG)["items"]
        row = next(r for r in managed if str(r["membership_id"]) == str(farmer))
        assert _expected(koi, row["farm_access_summary"]["effective_permissions"])
        # 水产养殖公司：成员的码集合与改动前逐码一致（只少锦鲤码）
        farmer_tx = as_member(c, farmer_user)
        member = c.execute("SELECT * FROM farm.company_memberships WHERE membership_id=%s", (farmer,)).fetchone()
        codes = member_permissions(farmer_tx, member, [], is_owner=False)
        before = effective_farm_permissions(
            "FARMER", {}, is_owner=False, all_company=False, role_items=role_items(farmer_tx, "FARMER") - KOI_ONLY_ITEMS
        )
        assert codes == (before | KOI_ONLY_FARM_CODES if koi else before)
        # 当前事务权限（养殖员本人）同口径
        assert ("koi.water.submit" in farmer_tx.permissions()) is koi


def test_replace_permissions_audit_keeps_hidden_koi_override():
    """水产养殖公司成员权限页不显示锦鲤码，但整体替换时审计的 previous_grants 记原始个人调整（随后被删掉的那条也在）；
    新授权里带锦鲤码回 422。"""
    from uuid import uuid4

    from huahai_iot_farm import models as m

    with tx_database() as c:
        _set_type(c, "AQUACULTURE")
        owner, _ = add_super_admin(c)
        _, farmer = add_member(c, "FARMER")
        c.execute(
            "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,"
            "updated_by) VALUES(%s,%s,'koi.water.submit',false,%s)",
            (ORG, farmer, owner),
        )
        version = c.execute(
            "SELECT version FROM farm.company_memberships WHERE membership_id=%s", (farmer,)
        ).fetchone()["version"]
        tx = as_member(c, owner)
        assert member_access.permissions(tx, farmer)["grants"] == []
        bad = m.PermissionsSet(
            client_command_id=uuid4(),
            expected_version=version,
            grants=[{"permission_code": "koi.water.submit", "allowed": True}],
        )
        with pytest.raises(FarmError) as error:
            member_access.replace_permissions(tx, farmer, bad)
        assert error.value.status == 422
        body = m.PermissionsSet(client_command_id=uuid4(), expected_version=version, grants=[])
        member_access.replace_permissions(tx, farmer, body)
        c.execute("RESET ROLE")
        audit = c.execute(
            "SELECT previous_grants FROM farm.member_permission_audits WHERE membership_id=%s "
            "ORDER BY member_version DESC LIMIT 1",
            (farmer,),
        ).fetchone()["previous_grants"]
        assert {"permission_code": "koi.water.submit", "allowed": False} in audit
