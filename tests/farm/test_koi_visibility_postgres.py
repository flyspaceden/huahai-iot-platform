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
