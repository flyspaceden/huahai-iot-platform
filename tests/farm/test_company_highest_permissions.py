"""管理权只来自最高身份，普通职责和旧覆盖项不能授予它。"""

from uuid import uuid4

import pytest

from huahai_iot_farm.effective_permissions import MANAGER_PEOPLE_CODES
from huahai_iot_farm.permission_items import KOI_ONLY_FARM_CODES, ROLE_DEFAULT_ITEMS
from huahai_iot_farm.permissions import OWNER_ONLY, PERMISSION_CATALOG, PERMISSION_CODES
from huahai_iot_farm.repository import FarmError, Tx


def member_tx(role, highest=False):
    tx = Tx(None, uuid4(), uuid4())
    tx.member = {"membership_id": uuid4(), "role_code": role, "scope_mode": "SCOPED"}
    tx._role_default_items = dict(ROLE_DEFAULT_ITEMS)  # 职责默认（事务缓存），假事务不查库
    tx._company_is_koi = False  # 公司类型（事务缓存）：水产养殖，没有锦鲤专用码
    tx.is_company_permission_owner = lambda: highest
    tx.all = lambda *_: [{"permission_code": code, "allowed": True} for code in OWNER_ONLY]
    return tx


@pytest.mark.parametrize("role", ["FARMER", "MANAGER", "PHOTO_MANAGER", "COMPANY_ADMIN"])
def test_business_roles_and_legacy_grants_never_create_member_management_authority(role):
    tx = member_tx(role)
    # 第四期：场长（没有有效任命的 COMPANY_ADMIN 职责按场长算）按职责拿到管本基地的人的几个码，
    # “本基地”由 member_authority 闸门另查；其余只给最高负责人的码照旧拿不到，旧覆盖项也给不了。
    granted = MANAGER_PEOPLE_CODES & OWNER_ONLY if role in {"MANAGER", "COMPANY_ADMIN"} else frozenset()
    assert tx.permissions() & OWNER_ONLY == granted
    for code in OWNER_ONLY - granted:
        with pytest.raises(FarmError) as denied:
            tx.require(code)
        assert denied.value.status == 403
        assert code not in str(denied.value)
    assert all(not row["delegable"] for row in PERMISSION_CATALOG if row["code"] in OWNER_ONLY)


def test_highest_has_every_company_function_despite_old_role_and_denials():
    tx = member_tx("FARMER", highest=True)
    tx.all = lambda *_: [{"permission_code": code, "allowed": False} for code in PERMISSION_CODES]
    assert tx.permissions() == PERMISSION_CODES - KOI_ONLY_FARM_CODES
    assert tx.scope_sql("unit", "u") == ("TRUE", [])


def test_being_highest_in_one_company_does_not_grant_management_in_another():
    tx = member_tx("FARMER")
    company = tx.org
    tx.is_company_permission_owner = lambda: tx.org == company
    assert tx.permissions() == PERMISSION_CODES - KOI_ONLY_FARM_CODES
    tx.org = uuid4()
    assert not tx.permissions() & OWNER_ONLY


@pytest.mark.parametrize(
    "code",
    [
        "members.read",
        "members.permission_manage",
        "company.directory.read",
        "photos.manage_unarchived",
        "audit:read",
    ],
)
def test_legacy_permissions_put_only_accepts_codes_of_catalog_items(code):
    """旧版 PUT …/members/{id}/permissions 只收清单里各项对应的码：
    人员管理、公司名录、停用读项、平台专属码一律 422。"""
    from pydantic import ValidationError

    from huahai_iot_farm import models as m
    from huahai_iot_farm.permission_items import ADJUSTABLE_FARM_CODES

    def body(permission_code):
        return {"client_command_id": str(uuid4()), "expected_version": 1,
                "grants": [{"permission_code": permission_code, "allowed": True}]}

    with pytest.raises(ValidationError):
        m.PermissionsSet.model_validate(body(code))
    for allowed in ("production.stock", "iot.telemetry.read", "gateway:create"):
        m.PermissionsSet.model_validate(body(allowed))
    # 目录里标为可单独授予的，正好是清单各项的农事码
    assert {row["code"] for row in PERMISSION_CATALOG if row["delegable"]} == ADJUSTABLE_FARM_CODES
