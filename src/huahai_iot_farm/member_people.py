"""人员页新接口（第四期 F1–F8）：我能管谁、按手机号添加人员、改职责和塘、解除微信，以及人员行的展示字段。

所有写入都先过 member_authority 闸门（同一事务、成员行加锁之后）；
跨人写入走迁移 019 的 SECURITY DEFINER 函数。
"""

from __future__ import annotations

from collections import OrderedDict, deque
from threading import Lock
from time import monotonic

from psycopg.errors import RaiseException
from psycopg.types.json import Jsonb

from . import member_authority as gate
from . import member_lifecycle
from . import models as m
from .permission_items import ROLE_DEFINITIONS
from .phone_binding import mask, normalize_phone
from .repository import fail

ROLE_NAMES = {row[0]: row[1] for row in ROLE_DEFINITIONS}

SQL_ERRORS = {
    "SCOPE_FORBIDDEN": gate.NOT_MANAGER,
    "CANNOT_CHANGE_SELF": gate.SELF,
    "SUPER_ADMIN_ROLE_RESERVED": gate.RESERVED,
    "RESOURCE_NOT_FOUND": ("RESOURCE_NOT_FOUND", "资源不存在或当前不可访问", 404),
    "VALIDATION_FAILED": ("VALIDATION_FAILED", "请填写正确的姓名和 11 位手机号", 422),
    "CLAIM_UNAVAILABLE": ("CLAIM_UNAVAILABLE", "暂时无法核对这个手机号，请稍后再试", 503),
    "PHONE_ACTIVE_HERE": ("PHONE_ACTIVE_HERE", "这个手机号已在本公司", 409),
    "PHONE_STOPPED_CHOICE_REQUIRED": (
        "PHONE_STOPPED_CHOICE_REQUIRED",
        "这个手机号是已停用的人，请选择恢复他，或者是另一个人",
        409,
    ),
    "NEW_PERSON_NOT_ALLOWED": (
        "NEW_PERSON_NOT_ALLOWED",
        "这个手机号的主人还在别的公司使用，只能恢复原来的人",
        409,
    ),
    "PHONE_BELONGS_TO_OTHER": ("PHONE_BELONGS_TO_OTHER", "这个手机号已属于另一位用户，请换一个手机号", 409),
    # 071：保险公司的在用人员不能加进养殖公司
    "PHONE_NOT_ADDABLE": ("PHONE_NOT_ADDABLE", "这个手机号不能添加，请联系平台", 409),
    # 用户决定 5：解绑微信作用于整个人，他还在别的公司在用时只有平台超管能解绑
    "PERSON_ACTIVE_ELSEWHERE": ("PERSON_ACTIVE_ELSEWHERE", "这个人还在其他公司，请联系平台处理", 409),
    "MEMBER_NOT_ACTIVE": ("MEMBER_NOT_ACTIVE", "停用的人要先恢复，才能改手机号", 409),
    "VERSION_CONFLICT": ("VERSION_CONFLICT", "这个人的资料刚有变化，请重新读取后再改", 409),
    # 027：登录过的人，手机号只能本人在小程序里换
    "PHONE_LOCKED_AFTER_LOGIN": (
        "PHONE_LOCKED_AFTER_LOGIN",
        "这个人已经登录过（或在别的公司也有账号），手机号只能由本人在小程序「我的」里更换",
        409,
    ),
    # 用户决定 6：号码的旧主人从没在本公司待过，只有公司超管能选“是另一个人”
    "NEW_PERSON_SUPER_ADMIN_ONLY": ("NEW_PERSON_SUPER_ADMIN_ONLY", "请联系公司超级管理员添加", 403),
}


def sql(tx, query, params=()):
    """调用 019 的定义者函数，把 HUAI_REASON 换成中文业务错误。"""
    try:
        return tx.one(query, params)
    except RaiseException as error:
        code = str(error).split("HUAI_REASON:", 1)[-1].split(":", 1)[0].splitlines()[0].strip()
        if code not in SQL_ERRORS:
            raise
        fail(*SQL_ERRORS[code])


# ── F1 ──────────────────────────────────────────────────────────────────────────
def my_authority(tx):
    auth = gate.authority(tx)
    if auth.is_super:
        pending = tx.one(
            "SELECT count(*) AS n FROM farm.company_join_requests "
            "WHERE organization_id=%s AND status='PENDING'",
            (tx.org,),
        )["n"]
    elif auth.is_station_manager and auth.station_ids:
        pending = tx.one(
            """SELECT count(*) AS n FROM farm.company_join_requests
            WHERE organization_id=%s AND status='PENDING'
            AND station_id=ANY(%s::uuid[])""",
            (tx.org, sorted(auth.station_ids)),
        )["n"]
    else:
        pending = 0
    return {
        "kind": auth.kind,
        "station_ids": sorted(auth.station_ids) if auth.kind != gate.NONE else [],
        "all_company": auth.all_company,
        "can_adjust": auth.is_super,
        "assignable_roles": auth.assignable_roles,
        "pending_count": pending,
    }


# ── 人员行展示字段（F2 / F3） ─────────────────────────────────────────────────────
def scope_view(tx, member, rows, *, owner):
    stations = gate.company_stations(tx)
    station_ids = sorted({str(row["station_id"]) for row in rows if row["station_id"]})
    unit_ids = sorted({str(row["unit_id"]) for row in rows if row["unit_id"]})
    if owner or member["scope_mode"] == "ALL_COMPANY":
        return {"mode": "ALL_COMPANY", "station_ids": [], "unit_ids": [], "label": "全公司"}
    if not rows:
        return {"mode": "NONE", "station_ids": [], "unit_ids": [], "label": "未设置"}
    if len(station_ids) == len(rows):
        names = [stations.get(value, "已删除的基地") for value in station_ids]
        return {"mode": "STATIONS", "station_ids": station_ids, "unit_ids": [], "label": "、".join(names)}
    if len(unit_ids) == len(rows):
        homes = {str(row["resolved_station"]) for row in rows if row["resolved_station"]}
        prefix = stations.get(next(iter(homes)), "") + " " if len(homes) == 1 else ""
        return {
            "mode": "UNITS",
            "station_ids": [],
            "unit_ids": unit_ids,
            "label": f"{prefix}{len(unit_ids)} 个塘/地块",
        }
    return {
        "mode": "CUSTOM",
        "station_ids": station_ids,
        "unit_ids": unit_ids,
        "label": f"{len(rows)} 处范围",
    }


def enrich(tx, rows):
    """在 member_directory.summarize 的结果上加 phone_masked / phone_verified / wechat_bound / scope /
    can_manage / is_self（不删原字段）。"""
    auth = gate.authority(tx)
    platform = is_platform_admin(tx)
    scopes = gate.scope_rows(tx, [row["membership_id"] for row in rows])
    flags = gate.identity_flags(tx)
    for row in rows:
        if not auth.is_super:
            row.pop("contact_phone", None)  # 场长看不到申请人完整手机号，只看 phone_masked
        phone = row.pop("person_phone", None)
        row["phone_masked"] = mask(phone)
        if platform and phone:
            row["phone"] = phone  # 平台超级管理员看完整手机号（用户决定 2026-11-24）
        row["phone_verified"] = bool(row.pop("person_phone_verified", False))
        row["wechat_bound"] = bool((flags.get(str(row["user_id"])) or {}).get("wechat_bound"))
        member_rows = scopes.get(str(row["membership_id"]), [])
        owner = bool(row.get("is_company_permission_owner"))
        row["scope"] = scope_view(tx, row, member_rows, owner=owner)
        row["is_self"] = str(row["user_id"]) == str(tx.actor)
        row["can_manage"] = auth.kind != gate.NONE and gate.refusal(tx, auth, row, member_rows) is None
    return rows


def is_platform_admin(tx):
    row = tx.one(
        "SELECT current_setting('farm.platform_super_admin',true)='true'"
        " AND nullif(current_setting('farm.admin_id',true),'') IS NOT NULL AS allowed"
    )
    return bool(row and row["allowed"] is True)


def visible_to(tx, membership_id):
    """场长看不到的人（没有一条范围行在本基地）当作不存在。"""
    auth = gate.authority(tx)
    if auth.is_super:
        return True
    rows = gate.scope_rows(tx, [membership_id])[str(membership_id)]
    return gate.visible(auth, rows)


def item(tx, membership_id):
    from .member_directory import get

    return get(tx, membership_id)


# ── 范围写入（ScopeInput → 范围方式 + 范围行） ─────────────────────────────────────
def apply_scope(tx, membership_id, resolved, command_id):
    """范围方式写在成员行上；范围行整体替换（复用 member_access.replace_scopes 的写法与审计）。
    全公司 = 结束全部范围行。"""
    from .member_access import replace_scopes

    member = tx.one(
        """UPDATE farm.company_memberships SET scope_mode=%s,version=version+1
        WHERE organization_id=%s AND membership_id=%s RETURNING version""",
        (resolved["scope_mode"], tx.org, membership_id),
    )
    if resolved["mode"] == "STATIONS":
        scopes = [m.Scope(station_id=value) for value in resolved["station_ids"]]
    elif resolved["mode"] == "UNITS":
        scopes = [m.Scope(unit_id=value) for value in resolved["unit_ids"]]
    else:
        scopes = []
    return replace_scopes(
        tx,
        membership_id,
        m.ScopesSet(
            client_command_id=command_id,
            expected_version=member["version"],
            scopes=scopes,
        ),
    )


def clear_overrides(tx, member):
    """恢复（§5.9）：个人调整清空，并记一条权限审计。"""
    previous = tx.all(
        """DELETE FROM farm.member_permission_overrides WHERE organization_id=%s AND membership_id=%s
        RETURNING permission_code,allowed""",
        (tx.org, member["membership_id"]),
    )
    if previous:
        tx.insert(
            "member_permission_audits",
            {
                "organization_id": tx.org,
                "membership_id": member["membership_id"],
                "actor_id": tx.actor,
                "member_version": member["version"],
                "previous_grants": Jsonb(sorted(previous, key=lambda grant: grant["permission_code"])),
                "new_grants": Jsonb([]),
                "access_before": Jsonb({key: member[key] for key in ("status", "role_code", "scope_mode")}),
            },
        )


# ── F4 ──────────────────────────────────────────────────────────────────────────
# 查手机号限频（单进程内，按当前人）：每分钟 30 次，防止借“添加人员”批量探号
PHONE_CHECK_LIMIT, PHONE_CHECK_WINDOW = 30, 60.0
_phone_checks: OrderedDict[str, deque] = OrderedDict()
_phone_checks_lock = Lock()


def limit_phone_checks(actor):
    key, now = str(actor), monotonic()
    with _phone_checks_lock:
        recent = _phone_checks.setdefault(key, deque())
        while recent and now - recent[0] >= PHONE_CHECK_WINDOW:
            recent.popleft()
        if len(recent) >= PHONE_CHECK_LIMIT:
            fail("PHONE_CHECK_TOO_FREQUENT", "查手机号太频繁了，请一分钟后再试", 429)
        recent.append(now)
        _phone_checks.move_to_end(key)
        while len(_phone_checks) > 1024:
            _phone_checks.popitem(last=False)


def phone_check(tx, body):
    gate.require_manager(tx)
    limit_phone_checks(tx.actor)
    phone = normalize_phone(body.phone)
    judged = sql(tx, "SELECT farm.member_phone_check(%s) AS v", (phone,))["v"]
    outcome = judged["outcome"]
    if outcome == "INSURER":
        # 库里的 INSURER 不透给养殖公司一侧：只说“不能添加”，不能借此探出谁是保险公司的人
        return {"outcome": "NOT_ADDABLE"}
    result = {"outcome": outcome}
    if outcome in {"ACTIVE_HERE", "STOPPED"} and judged.get("display_name"):
        # 只有在本公司有（过）成员关系的人才带姓名（SQL 已按此返回）
        result["display_name"] = judged["display_name"]
        if judged.get("membership_id") and visible_to(tx, judged["membership_id"]):
            result["member"] = item(tx, judged["membership_id"])
    if outcome == "STOPPED":
        result["stopped_here"] = bool(judged["stopped_here"])
        result["can_be_new_person"] = bool(judged["can_be_new_person"])
        # 当前人能不能选“是另一个人”：旧主人从没在本公司待过时只有公司超管 / 平台超管能选（用户决定 6，SQL 同样拦）
        result["new_person_allowed"] = result["can_be_new_person"] and (
            bool(judged.get("membership_id")) or gate.authority(tx).is_super
        )
    return result


# ── F5 ──────────────────────────────────────────────────────────────────────────
def add(tx, body):
    tx.require("members.update")

    def apply():
        resolved = gate.check_assignment(tx, body.role_code, body.scope)
        phone = normalize_phone(body.phone)
        # 与 019 / 011 号码写入同一把手机号锁，且同 011 先手机号后公司：判定到写入之间号码归属不会变
        # （加锁可重入，SQL 里再取不冲突）
        member_lifecycle.lock_phone(tx, phone)
        member_lifecycle.lock_company(tx)
        judged = sql(tx, "SELECT farm.member_phone_check(%s) AS v", (phone,))["v"]
        if judged["outcome"] == "ACTIVE_HERE":
            role = ROLE_NAMES.get(judged.get("role_code"), "")
            fail("PHONE_ACTIVE_HERE", f"这个手机号已在本公司：{judged['display_name']}、{role}", 409)
        if judged["outcome"] == "STOPPED" and body.if_stopped is None:
            who = (
                f"这个手机号是已停用的 {judged['display_name']}"
                if judged.get("display_name")
                else "这个手机号以前在别的公司用过"
            )
            fail("PHONE_STOPPED_CHOICE_REQUIRED", f"{who}，请选择恢复他，或者是另一个人", 409)
        if judged["outcome"] == "STOPPED" and judged.get("membership_id"):
            # 本公司停用的人（恢复他，或清掉他的号码给新的人）：场长也只能处理本基地的人
            member_lifecycle.lock_person(tx, judged["user_id"])  # 加锁顺序：手机号 → 公司 → 人 → 成员关系
            target = tx.one(
                "SELECT * FROM farm.company_memberships "
                "WHERE organization_id=%s AND membership_id=%s FOR UPDATE",
                (tx.org, judged["membership_id"]),
            )
            gate.check_target(tx, target)
        added = sql(
            tx,
            "SELECT farm.add_member_by_phone(%s,%s,%s,%s,%s) AS v",
            (body.display_name, phone, body.role_code, resolved["scope_mode"], body.if_stopped),
        )["v"]
        membership_id = added["membership_id"]
        gated = judged.get("membership_id") if judged["outcome"] == "STOPPED" else None
        if added["outcome"] == "RESTORED" and gated and str(membership_id) != str(gated):
            # 恢复的必须是上面闸门查过的那条成员关系
            fail("VERSION_CONFLICT", "这个手机号的情况刚有变化，请重新查一次手机号", 409)
        gate.clear(tx, membership_id)
        if added["outcome"] == "RESTORED":
            member = tx.one(
                "SELECT * FROM farm.company_memberships WHERE organization_id=%s AND membership_id=%s",
                (tx.org, membership_id),
            )
            clear_overrides(tx, member)
        apply_scope(tx, membership_id, resolved, body.client_command_id)
        return {"outcome": added["outcome"], "member": item(tx, membership_id)}

    return tx.command("member-add", body, apply)


# ── F6 ──────────────────────────────────────────────────────────────────────────
def assign(tx, membership_id, body):
    tx.require("members.update")

    def apply():
        member = member_lifecycle.member_for_update(tx, membership_id, body.expected_version)
        gate.check_target(tx, member)
        resolved = gate.check_assignment(tx, body.role_code, body.scope)
        member_lifecycle.prepare_inactive_preset(tx, member, body.client_command_id)
        if body.role_code == gate.SCREEN_VIEWER and member["role_code"] != gate.SCREEN_VIEWER:
            # 只看大屏不能做个人调整：改成它时清掉原来的个人调整（记权限审计）
            clear_overrides(tx, member)
        with member_lifecycle.super_admin_guard():  # 原职责 COMPANY_ADMIN 的改动由成员表触发器守住
            tx.execute(
                """UPDATE farm.company_memberships SET role_code=%s,version=version+1
                WHERE organization_id=%s AND membership_id=%s""",
                (body.role_code, tx.org, membership_id),
            )
        apply_scope(tx, membership_id, resolved, body.client_command_id)
        return {"member": item(tx, membership_id)}

    return tx.command(f"assignment:{membership_id}", body, apply)


# ── F8 ──────────────────────────────────────────────────────────────────────────
def unbind(tx, membership_id, body):
    tx.require("members.update")

    def apply():
        member = member_lifecycle.member_for_update(tx, membership_id, body.expected_version)
        gate.check_target(tx, member)
        sql(tx, "SELECT farm.unbind_member_wechat(%s) AS v", (membership_id,))
        tx.__dict__.pop("_identity_flags", None)
        return {"member": item(tx, membership_id)}

    return tx.command(f"wechat-unbind:{membership_id}", body, apply)


# ── 027：改姓名 / 改没登录过的人的手机号 ─────────────────────────────────────────────
def edit_profile(tx, membership_id, body):
    tx.require("members.update")

    def apply():
        phone = normalize_phone(body.phone) if body.phone is not None else None
        # 加锁顺序：手机号 → 公司 → 人 → 成员关系（与 member_lifecycle.patch 一致）
        current = tx.one(
            "SELECT b.user_id,b.phone FROM farm.company_memberships m "
            "JOIN farm.business_users b USING (user_id) WHERE m.organization_id=%s AND m.membership_id=%s",
            (tx.org, membership_id),
        )
        if not current:
            fail(*SQL_ERRORS["RESOURCE_NOT_FOUND"])
        if phone:
            for number in sorted({phone, current["phone"]} - {None}):
                member_lifecycle.lock_phone(tx, number)
        member_lifecycle.lock_company(tx)
        member_lifecycle.lock_person(tx, current["user_id"])
        member = member_lifecycle.member_for_update(tx, membership_id, body.expected_version)
        gate.check_target(tx, member)
        changed = sql(
            tx,
            "SELECT farm.edit_member_profile(%s,%s,%s) AS v",
            (membership_id, body.display_name.strip() if body.display_name else None, phone),
        )["v"]
        if changed["name_changed"] or changed["phone_changed"]:
            tx.execute(
                "UPDATE farm.company_memberships SET version=version+1 "
                "WHERE organization_id=%s AND membership_id=%s",
                (tx.org, membership_id),
            )
        tx.__dict__.pop("_identity_flags", None)
        return {"member": item(tx, membership_id), **changed}

    return tx.command(f"profile:{membership_id}", body, apply)


# ── F7：恢复时补手机号 ──────────────────────────────────────────────────────────────
def ensure_restore_phone(tx, member, body):
    """只针对号码已让给新的人（曾选“是另一个人”/ 新机主验证时 RETIRE）的人；
    从没填过手机号的旧成员照旧恢复。"""
    flags = gate.identity_flags(tx).get(str(member["user_id"]))
    if not flags or not flags["phone_released"]:
        return
    if not body.phone:
        fail("PHONE_REQUIRED_FOR_RESTORE", "原手机号已给了别人，请填一个新手机号", 409)
    sql(
        tx,
        "SELECT farm.restore_member_phone(%s,%s) AS v",
        (member["membership_id"], normalize_phone(body.phone)),
    )
