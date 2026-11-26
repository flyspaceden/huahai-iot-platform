"""个人调整：公司超级管理员（或进入公司的平台超级管理员）给某个人在职责默认之外多给 / 收回清单里的项。

- 只能按清单项调整（不收码，不收 members.* / company.directory.* 等只跟职责走的码）；
  背后的码被另一项完全包含的项（如“查看接入消息与拒绝”跟随“看读数和曲线”）不能单独调整，跟随那一项。
- 存储仍是 farm.member_permission_overrides（按码）。
  保存时按“这个人最终应有的项”整体重算该成员的全部覆盖码：
  多给的项 → 该项的码与隐含读码中职责默认没有的码记为允许；
  收回的项 → 该项的码中不被其他仍开着的项用到的码记为收回。
  某项的码全被其他开着的项用到（例如“看仓库库存”被“采购入库”带上）时不能单独收回，返回 422 说明。
  空调整 = 全部恢复按职责（覆盖码清空，含旧的非清单覆盖码）。
- 职责默认按事务读 farm.role_default_items（effective_permissions.role_items），
  平台改了默认对显示与计算立即生效。
- 显示（on / by_role）都按码判定：一项的全部码都在才算有；by_role 用职责默认展开的码，on 再叠加个人调整。
- “只看大屏”（SCREEN_VIEWER）不能做个人调整：保存返回 403 ROLE_NOT_ADJUSTABLE；读的时候表里留着的调整也不算。
"""

from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from pydantic import Field, StrictBool, model_validator

from . import member_lifecycle
from .effective_permissions import acting_role, overrides_of, role_items
from .koi_manual import actor_in_koi_company, hide_koi_items
from .models import Input
from .permission_items import (
    BASE_BACKEND_CODES,
    BASE_FARM_CODES,
    ITEM_KEYS,
    ITEMS,
    KOI_ONLY_ITEMS,
    SCREEN_VIEWER,
    base_backend_codes,
    expand,
    implied_backend_reads,
    implied_farm_reads,
)
from .repository import fail

BASE_CODES = BASE_FARM_CODES | BASE_BACKEND_CODES
NOT_ADJUSTABLE = ("ROLE_NOT_ADJUSTABLE", "“只看大屏”只能看大屏，不能做个人调整", 403)
_CODES = {item.key: frozenset(item.farm_codes) | frozenset(item.backend_codes) for item in ITEMS}
_LABELS = {item.key: item.label for item in ITEMS}
_ORDER = {item.key: index for index, item in enumerate(ITEMS)}


def _followers() -> dict[str, str]:
    """背后的码被另一项包含（或完全相同、排在后面）的项 → 它跟随的项。"""
    result: dict[str, str] = {}
    for item in ITEMS:
        mine = _CODES[item.key]
        for other in ITEMS:
            theirs = _CODES[other.key]
            if other.key != item.key and (
                mine < theirs or (mine == theirs and _ORDER[other.key] < _ORDER[item.key])
            ):
                result[item.key] = other.key
                break
    return result


FOLLOWS = _followers()
ADJUST_FORBIDDEN = "只有公司超级管理员可以查看和调整个人权限"


class AdjustmentsSet(Input):
    client_command_id: UUID | None = None
    expected_version: int = Field(strict=True, ge=1)
    adjust: dict[str, StrictBool] = Field(default_factory=dict)

    @model_validator(mode="after")
    def bounded(self):
        if len(self.adjust) > len(ITEMS):
            raise ValueError("调整项过多")
        return self


def sort_keys(keys) -> list[str]:
    return sorted(keys, key=lambda key: (_ORDER.get(key, len(_ORDER)), key))


def _flat(keys) -> frozenset[str]:
    farm, backend = expand(keys)
    return farm | backend


def baseline(keys, role: str | None = None) -> frozenset[str]:
    """职责默认展开后的全部码（农事 + 后台 + 隐含读码 + 所有在用成员都有的基础码）。"""
    return _flat(set(keys) & ITEM_KEYS) | BASE_FARM_CODES | base_backend_codes(role or "")


def adjustable(role_code) -> bool:
    return role_code != SCREEN_VIEWER


def member_overrides(member, overrides: Mapping[str, bool]) -> Mapping[str, bool]:
    """读的时候生效的个人调整：只看大屏一律不算。"""
    return overrides if adjustable(member["role_code"]) else {}


def effective_codes(base: frozenset[str], overrides: Mapping[str, bool]) -> set[str]:
    codes = set(base)
    for code, granted in overrides.items():
        if granted:
            codes.add(code)
            codes.update(implied_farm_reads(code))
            codes.update(implied_backend_reads(code))
    codes.difference_update(code for code, granted in overrides.items() if not granted)
    return codes


def states(base: frozenset[str], overrides: Mapping[str, bool]) -> list[dict]:
    on_codes = effective_codes(base, overrides)
    rows = []
    for item in ITEMS:
        on, by_role = _CODES[item.key] <= on_codes, _CODES[item.key] <= base
        rows.append({"key": item.key, "on": on, "by_role": by_role, "adjusted": on != by_role})
    return rows


def adjusted_count(base: frozenset[str], overrides: Mapping[str, bool]) -> int:
    """个人调整了几项（跟随项不单独计）。"""
    return sum(1 for row in states(base, overrides) if row["adjusted"] and row["key"] not in FOLLOWS)


def plan_overrides(base: frozenset[str], adjust: Mapping[str, bool]) -> dict[str, bool]:
    """把“与职责默认不同的项”换算成覆盖码（整体替换）。"""
    for key in adjust:
        if key not in ITEM_KEYS:
            fail("VALIDATION_FAILED", "只能按清单里的项调整", 422)
        if key in FOLLOWS:
            fail("VALIDATION_FAILED", f"“{_LABELS[key]}”跟随“{_LABELS[FOLLOWS[key]]}”，不能单独调整", 422)
    by_role = {key for key in ITEM_KEYS if _CODES[key] <= base}
    granted = {key for key, on in adjust.items() if on and key not in by_role}
    revoked = {key for key, on in adjust.items() if not on and key in by_role}
    desired = (by_role - revoked) | granted
    for follower, leader in FOLLOWS.items():
        if leader in desired:
            desired.add(follower)
        else:
            desired.discard(follower)
    needed = _flat(desired) | BASE_CODES
    overrides = {code: True for code in needed - base}
    for key in sort_keys(by_role - desired):
        cut = _CODES[key] - needed
        if not cut:
            fail("VALIDATION_FAILED", f"“{_LABELS[key]}”被其他开着的项用到，不能单独收回", 422)
        overrides.update({code: False for code in cut})
    mismatched = [row["key"] for row in states(base, overrides) if row["on"] != (row["key"] in desired)]
    if mismatched:
        names = "、".join(_LABELS[key] for key in sort_keys(mismatched))
        fail("VALIDATION_FAILED", f"这几项不能这样组合：{names}", 422)
    return overrides


def require_manager(tx):
    if not tx.is_company_permission_owner():
        fail("SCOPE_FORBIDDEN", ADJUST_FORBIDDEN, 403)


def _target_is_owner(tx, membership_id) -> bool:
    return bool(
        tx.one("SELECT farm.current_company_member_is_permission_owner(%s) AS owner", (membership_id,))[
            "owner"
        ]
    )


def _member(tx, membership_id):
    member = tx.one(
        "SELECT * FROM farm.company_memberships WHERE organization_id=%s AND membership_id=%s",
        (tx.org, membership_id),
    )
    if not member:
        fail()
    return member


def _overrides(tx, membership_id):
    return tx.all(
        """SELECT permission_code,allowed FROM farm.member_permission_overrides
        WHERE organization_id=%s AND membership_id=%s ORDER BY permission_code""",
        (tx.org, membership_id),
    )


def member_baseline(tx, member, *, is_owner) -> frozenset[str]:
    role = acting_role(member["role_code"], is_owner=is_owner)
    return baseline(role_items(tx, role), role)


def read(tx, membership_id):
    require_manager(tx)
    member = _member(tx, membership_id)
    owner = _target_is_owner(tx, membership_id)
    if owner:
        base, overrides = baseline(ITEM_KEYS), {}
    else:
        base, overrides = (
            member_baseline(tx, member, is_owner=False),
            member_overrides(member, overrides_of(_overrides(tx, membership_id))),
        )
    rows = states(base, overrides)
    if hide_koi_items(tx):
        # 非锦鲤公司：个人调整里不显示锦鲤专用项（与改动前一致）
        rows = [row for row in rows if row["key"] not in KOI_ONLY_ITEMS]
    return {"role_code": member["role_code"], "items": rows, "version": member["version"]}


def replace(tx, membership_id, body: AdjustmentsSet):
    require_manager(tx)
    prior = member_lifecycle.member_for_update(tx, membership_id, body.expected_version)
    if not adjustable(prior["role_code"]):
        fail(*NOT_ADJUSTABLE)
    if _target_is_owner(tx, membership_id):
        fail("SUPER_ADMIN_NOT_ADJUSTABLE", "公司超级管理员恒有全部功能，不能做个人调整", 409)
    if set(body.adjust) & KOI_ONLY_ITEMS and hide_koi_items(tx):
        fail("VALIDATION_FAILED", "只能按清单里的项调整", 422)
    member_lifecycle.prepare_inactive_preset(tx, prior, body.client_command_id or uuid4())
    # 先算（不合法的调整在任何写入前拒绝），再写
    overrides = plan_overrides(member_baseline(tx, _member(tx, membership_id), is_owner=False), body.adjust)
    previous = _overrides(tx, membership_id)
    member = tx.one(
        """UPDATE farm.company_memberships SET version=version+1 WHERE organization_id=%s AND
        membership_id=%s AND version=%s RETURNING *""",
        (tx.org, membership_id, body.expected_version),
    )
    if not member:
        fail("VERSION_CONFLICT", "成员已有新版本，请重新读取后操作", 409)
    tx.execute(
        "DELETE FROM farm.member_permission_overrides WHERE organization_id=%s AND membership_id=%s",
        (tx.org, membership_id),
    )
    grants = [{"permission_code": code, "allowed": overrides[code]} for code in sorted(overrides)]
    for grant in grants:
        tx.insert(
            "member_permission_overrides",
            {"organization_id": tx.org, "membership_id": membership_id, "updated_by": tx.actor, **grant},
        )
    tx.insert(
        "member_permission_audits",
        {
            "organization_id": tx.org,
            "membership_id": membership_id,
            "actor_id": tx.actor,
            "member_version": member["version"],
            "previous_grants": Jsonb(previous),
            "new_grants": Jsonb(grants),
        },
    )
    return read(tx, membership_id)


def role_definitions(tx):
    """8 个职责与各自默认项（只读；小程序与电脑后台的成员都可读，不含人数）。"""
    rows = tx.all(
        """SELECT d.role_code,d.name,d.who,d.device,d.editable,d.version,
        coalesce(array_agg(r.item_key) FILTER (WHERE r.item_key IS NOT NULL),'{}') AS item_keys
        FROM farm.role_definitions d LEFT JOIN farm.role_default_items r ON r.role_code=d.role_code
        GROUP BY d.role_code ORDER BY d.sort,d.role_code"""
    )
    # 锦鲤专用项：有公司上下文按当前公司类型，否则按本人是否在锦鲤公司在职（水产养殖的人看到的与改动前一致）
    hide = hide_koi_items(tx) if tx.org else not actor_in_koi_company(tx)
    for row in rows:
        keys = ITEM_KEYS if row["role_code"] == "COMPANY_ADMIN" else row["item_keys"]
        row["item_keys"] = sort_keys(set(keys) - KOI_ONLY_ITEMS if hide else keys)
    return {"items": rows}
