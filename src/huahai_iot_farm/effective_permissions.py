"""农事侧有效权限：职责默认 + 个人调整，所有计算点统一走这里。

- 职责默认：平台“职责设置”改的是 farm.role_default_items（按项存）；每个事务读一次并缓存在事务上，
  平台改了默认，下一个请求就按新默认算，已有人员立刻生效。公司超级管理员职责（COMPANY_ADMIN）恒为全部项，
  与 SQL farm.role_allows_farm 同口径；所有已知职责都带基础读码（结构 / 物种 / 模板读）。
- 个人调整：farm.member_permission_overrides（按码存）。多给的码连带同组读码；收回的码最后扣掉，收回优先。
  后台码也存在这张表里（Task 3 用），农事侧只认农事码。
- “只看大屏”（SCREEN_VIEWER）不做个人调整：表里留着的调整读的时候也不算，只按职责（农事侧只有基础结构读取）。
- 公司最高负责人（公司超级管理员任命）恒为全部农事码，不受职责默认和个人调整影响。
- “全公司共用配置”的写码只对范围为全公司（scope_mode='ALL_COMPANY'）的人生效，其他人勾了也只读；
  要求这些码时提示“需要全公司范围才能修改”。公司级仓库（不属于任何基地的仓库）的写在仓库写路由里另查。
- 人员与公开申请（members.* / company.directory.*）不在清单里：只跟职责走（公司超管职责带读），
  仅限最高负责人的码（OWNER_ONLY）只给最高负责人。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from .permission_items import (
    BASE_FARM_CODES,
    ITEM_KEYS,
    KOI_ONLY_FARM_CODES,
    ROLE_CODES,
    SCREEN_VIEWER,
    expand,
    implied_farm_reads,
)
from .permissions import DERIVED_REPORT_PERMISSIONS, OWNER_ONLY, PERMISSION_CODES

COMPANY_WIDE_CODES = frozenset(
    {
        "species.create",
        "species.update",
        "templates.create",
        "templates.publish",
        "formulas.configure",
        "overview.configure",
        "iot.alert_rules.edit",
        "iot.alert_rules.activate",
        "iot.alerts.standard_configure",
    }
)
COMPANY_WIDE_MESSAGE = "需要全公司范围才能修改"
# 不在清单里、只跟职责走的码
ROLE_ONLY_CODES = {"COMPANY_ADMIN": frozenset({"members.read", "company.directory.read"})}
# 场长管本基地的人（第四期）：这几个码属于 OWNER_ONLY，在扣掉 OWNER_ONLY 之后按职责加回；
# “本基地 / 能管谁”由 member_authority 闸门在同一事务内另查，个人调整不能收回也不能转授。
MANAGER_PEOPLE_CODES = frozenset(
    {"members.read", "members.update", "members.scope_manage", "members.join_review"}
)


def effective_farm_permissions(
    role_code: str,
    overrides: Mapping[str, bool],
    *,
    is_owner: bool,
    all_company: bool,
    role_items: Iterable[str],
) -> frozenset[str]:
    if is_owner:
        return frozenset(PERMISSION_CODES)
    allowed: set[str] = set()
    if role_code == SCREEN_VIEWER:
        overrides = {}
    if role_code in ROLE_CODES:
        farm, _ = expand(set(role_items) & ITEM_KEYS)
        allowed |= farm | BASE_FARM_CODES | ROLE_ONLY_CODES.get(role_code, frozenset())
    for code, granted in overrides.items():
        if granted and code in PERMISSION_CODES:
            allowed.add(code)
            allowed.update(implied_farm_reads(code))
    allowed.difference_update(code for code, granted in overrides.items() if not granted)
    allowed.difference_update(OWNER_ONLY | DERIVED_REPORT_PERMISSIONS)
    if role_code == "MANAGER":
        allowed |= MANAGER_PEOPLE_CODES
    if not all_company:
        allowed.difference_update(COMPANY_WIDE_CODES)
    return frozenset(allowed)


def role_items(tx, role_code: str) -> frozenset[str]:
    """职责默认项；整张表每个事务读一次（不到 200 行），缓存到事务上。"""
    if role_code == "COMPANY_ADMIN":
        return ITEM_KEYS
    cache = tx.__dict__.get("_role_default_items")
    if cache is None:
        cache = {}
        for row in tx.all("SELECT role_code,item_key FROM farm.role_default_items"):
            cache.setdefault(row["role_code"], set()).add(row["item_key"])
        cache = {role: frozenset(keys) for role, keys in cache.items()}
        tx.__dict__["_role_default_items"] = cache
    return cache.get(role_code, frozenset())


def overrides_of(rows) -> dict[str, bool]:
    return {row["permission_code"]: bool(row["allowed"]) for row in rows}


def company_is_koi(tx, organization_id) -> bool:
    """这家公司是不是锦鲤养殖场；每个事务按公司缓存一次（假事务可直接设成 True / False，不查库）。"""
    cache = tx.__dict__.setdefault("_company_is_koi", {})
    if isinstance(cache, bool):
        return cache
    key = str(organization_id)
    if key not in cache:
        row = tx.one("SELECT business_type FROM iot.organizations WHERE organization_id=%s", (organization_id,))
        cache[key] = bool(row) and row["business_type"] == "KOI"
    return cache[key]


def member_permissions(tx, member, overrides, *, is_owner, all_company=None) -> frozenset[str]:
    """一位成员（成员关系行）的有效农事权限；all_company 默认按成员范围。
    锦鲤专用码（koi.water.submit）只在这位成员所在公司是锦鲤时有效：水产养殖公司的成员（含公司超管、
    成员名单 / 详情 / 预览 / 跨公司管理名单 / bootstrap 等所有消费方）与改动前一致。"""
    if is_owner:
        allowed = effective_farm_permissions("", {}, is_owner=True, all_company=True, role_items=())
    else:
        role = acting_role(member["role_code"], is_owner=False)
        allowed = effective_farm_permissions(
            role,
            overrides if isinstance(overrides, Mapping) else overrides_of(overrides),
            is_owner=is_owner,
            all_company=member.get("scope_mode") == "ALL_COMPANY" if all_company is None else all_company,
            role_items=role_items(tx, role),
        )
    if allowed & KOI_ONLY_FARM_CODES:
        organization_id = (member or {}).get("organization_id") or tx.org
        if organization_id is None or not company_is_koi(tx, organization_id):
            allowed = allowed - KOI_ONLY_FARM_CODES
    return allowed


def acting_role(role_code: str, *, is_owner: bool) -> str:
    """没有有效超管任命的 COMPANY_ADMIN 职责按场长算（不白拿全部项）；与 SQL 读者同一口径。"""
    return "MANAGER" if role_code == "COMPANY_ADMIN" and not is_owner else role_code


def is_company_wide(tx) -> bool:
    return tx.is_company_permission_owner() or tx.membership()["scope_mode"] == "ALL_COMPANY"


def require_company_wide(tx):
    """公司级配置（如公司级仓库）的写：只有全公司范围的人可以。"""
    if not is_company_wide(tx):
        from .repository import fail

        fail("SCOPE_FORBIDDEN", COMPANY_WIDE_MESSAGE, 403)
