"""公司成员在停用和恢复时只保留本次明确配置。"""

from contextlib import contextmanager

from psycopg.errors import RaiseException
from psycopg.types.json import Jsonb

from .phone_binding import normalize_phone
from .repository import FarmError, fail

# 公司超级管理员守卫（SQL 011：admin_rpc.assert_super_admin_change_allowed 与成员表触发器）的拒绝原因
SUPER_ADMIN_GUARD_ERRORS = {
    "CANNOT_CHANGE_SELF": (403, "不能停用自己或修改自己的职责，请由另一位超级管理员操作"),
    "LAST_SUPER_ADMIN": (409, "公司至少要保留一位超级管理员，请先添加另一位超级管理员再操作"),
    # 071 成员表触发器 guard_insurer_membership：保险公司的在用人员不能成为养殖公司在用成员（批准申请 / 恢复）
    "PHONE_NOT_ADDABLE": (409, "这个手机号不能添加，请联系平台"),
}


@contextmanager
def super_admin_guard():
    """把守卫抛出的 HUAI_REASON 换成中文业务错误；其他数据库错误原样抛出。"""
    try:
        yield
    except RaiseException as error:
        code = str(error).split("HUAI_REASON:", 1)[-1].split(":", 1)[0].splitlines()[0].strip()
        if code not in SUPER_ADMIN_GUARD_ERRORS:
            raise
        status, message = SUPER_ADMIN_GUARD_ERRORS[code]
        fail(code, message, status)


def assert_super_admin_change(tx, member, role, status):
    """停用 / 改职责前先过统一检查（先于任何权限清理），平台代办也不例外。"""
    with super_admin_guard():
        tx.one(
            "SELECT farm.assert_super_admin_change_allowed(%s,%s,%s,%s) AS checked",
            (tx.org, member["user_id"], role, status),
        )


def lock_company(tx):
    tx.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
        (f"company-permission-owner:{tx.org}",),
    )


def lock_phone(tx, phone):
    """与 011 / 019 号码写入同一把手机号咨询锁（键串必须一致）。全链路加锁顺序：手机号 → 公司 → 人 → 成员关系。"""
    tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("company-super-admin-phone:" + phone,))


def lock_person(tx, user_id):
    """让人重新在用（恢复 / 通过申请）时锁住这个人，与 019 release_person_phone 的 FOR UPDATE 串行：
    号码让给新的人和“重新在用”不会交错成“在用却没有手机号”。"""
    return tx.one("SELECT user_id,phone FROM farm.business_users WHERE user_id=%s FOR UPDATE", (user_id,))


def member_for_update(tx, member_id, expected):
    lock_company(tx)
    member = tx.one(
        "SELECT * FROM farm.company_memberships WHERE organization_id=%s AND membership_id=%s FOR UPDATE",
        (tx.org, member_id),
    )
    if not member or member["version"] != expected:
        fail("VERSION_CONFLICT", "成员已有新版本，请重新读取后操作", 409)
    return member


def reset_access(tx, member, command_id, *, keep_scopes=False):
    from .company_owners import revoke_stopping

    # 场长停用 / 恢复本基地的人，且这个成员本事务里已过闸门 check_target（对方不是场长 / 超管、
    # 没有旧后台账号、原范围全在本基地）：电脑侧没有要撤的任命，成员影子账号的公司范围由成员表触发器
    # （015 sync_member_shadow_scope）随状态结束；只清农事侧。
    # 没经过闸门的调用照旧走只给超管的 SQL（场长会被拒绝）。
    state = getattr(tx, "__dict__", {})
    authority = state.get("_member_authority")
    station_manager = bool(
        authority and authority.is_station_manager
        and str(member["membership_id"]) in state.get("_member_gate_cleared", set())
    )
    result = {"error": None} if station_manager else tx.one(
        "SELECT farm.reset_linked_member_access(%s,%s,%s,%s) AS error",
        (
            member["membership_id"],
            member["version"],
            command_id,
            getattr(tx, "member_admin_session_id", None),
        ),
    )
    if result["error"] == "LAST_COMPANY_PERMISSION_OWNER":
        # 与 011 守卫 LAST_SUPER_ADMIN 同一说法（不再出现“最高负责人”）
        fail(result["error"], SUPER_ADMIN_GUARD_ERRORS["LAST_SUPER_ADMIN"][1], 409)
    if result["error"] == "COMPANY_OWNER_ADMIN_AUTH_REQUIRED":
        fail(result["error"], "该成员仍是公司超级管理员，请先由已完成安全验证的管理员处理", 403)
    if result["error"]:
        fail(result["error"], "当前账号不能清理这名成员在本公司的权限", 403)
    bindings = (tx.org, member["membership_id"])
    previous = tx.all(
        """DELETE FROM farm.member_permission_overrides WHERE organization_id=%s AND membership_id=%s
        RETURNING permission_code,allowed""",
        bindings,
    )
    tx.insert(
        "member_permission_audits",
        {
            "organization_id": tx.org,
            "membership_id": member["membership_id"],
            "actor_id": tx.actor,
            "member_version": member["version"] + 1,
            "previous_grants": Jsonb(sorted(previous, key=lambda grant: grant["permission_code"])),
            "new_grants": Jsonb([]),
            "access_before": Jsonb({key: member[key] for key in ("status", "role_code", "scope_mode")}),
        },
    )
    if not keep_scopes:
        tx.execute(
            """UPDATE farm.member_scopes SET valid_until=greatest(now(),valid_from)
            WHERE organization_id=%s AND membership_id=%s AND (valid_until IS NULL OR valid_until>now())
            AND (valid_until IS NULL OR valid_until>valid_from)""",
            bindings,
        )
    tx.execute(
        """UPDATE farm.company_reviewers SET valid_until=greatest(now(),valid_from)
        WHERE organization_id=%s AND user_id=%s AND (valid_until IS NULL OR valid_until>now())
        AND (valid_until IS NULL OR valid_until>valid_from)""",
        (tx.org, member["user_id"]),
    )

    if not station_manager:
        revoke_stopping(tx, member["membership_id"], command_id)

def is_legacy_inactive(member):
    return member["status"] != "ACTIVE" and member["access_reset_at"] is None


SUPER_ADMIN_ROLE_MESSAGE = "公司超级管理员请在‘公司设置’里添加"


def refuse_super_admin_role(role_code, current=None):
    """公司超级管理员只经公司开通 / 添加超管的流程产生；
    普通改职责、通过申请、纳入后台员工都不能直接设成它。"""
    if role_code == "COMPANY_ADMIN" and current != "COMPANY_ADMIN":
        fail("SUPER_ADMIN_ROLE_RESERVED", SUPER_ADMIN_ROLE_MESSAGE, 409)


def kept_role(member):
    """停用 / 清理后保留原职责；公司超级管理员的任命停用时已撤，职责落为场长（与迁移 013 同一规则）。"""
    return "MANAGER" if member["role_code"] == "COMPANY_ADMIN" else member["role_code"]


def prepare_inactive_preset(tx, member, command_id):
    if is_legacy_inactive(member):
        reset_access(tx, member, command_id)
        tx.execute(
            """UPDATE farm.company_memberships SET access_reset_at=now(),role_code=%s
            WHERE organization_id=%s AND membership_id=%s""",
            (kept_role(member), tx.org, member["membership_id"]),
        )


def patch(tx, member_id, body):
    from . import member_authority, member_people

    if body.status == "ACTIVE":
        # 恢复：加锁顺序与添加人员 / 认领 / 011 一致——手机号 → 公司 → 人 → 成员关系。
        # 先锁人再判定：并发的“是另一个人”要么先完成（下面要求补新号），要么等本次恢复提交后被拒
        phone = getattr(body, "phone", None)
        if phone:
            try:
                lock_phone(tx, normalize_phone(phone))
            except FarmError:
                pass  # 号码格式不对：需要补号时 ensure_restore_phone 会给出原因；不需要补号时照旧忽略
        lock_company(tx)
        target = tx.one(
            "SELECT user_id FROM farm.company_memberships WHERE organization_id=%s AND membership_id=%s",
            (tx.org, member_id),
        )
        if target:
            lock_person(tx, target["user_id"])
    member = member_for_update(tx, member_id, body.expected_version)
    stopping = member["status"] == "ACTIVE" and body.status in {"LEFT", "SUSPENDED"}
    restoring = member["status"] != "ACTIVE" and body.status == "ACTIVE"
    # 第四期闸门：成员行加锁之后、同一事务内（场长只能管本基地的人，任何人不能改 / 停自己）
    member_authority.check_target(tx, member)
    if not stopping and body.role_code is not None and body.role_code != member["role_code"]:
        member_authority.check_role(tx, body.role_code)
    if not stopping and body.scope_mode is not None:
        member_authority.check_scope_mode(tx, body.scope_mode)
    if restoring:
        # 原手机号已让给新的人（§5.9）：恢复时必须同时填一个新号
        member_people.ensure_restore_phone(tx, member, body)
    # 停用 / 离开：忽略请求里的职责与范围，保留原职责和范围（范围行也保留，停用期间不生效），只清个人调整；
    # 恢复后职责、范围照旧。
    if stopping:
        role, scope = kept_role(member), member["scope_mode"]
    else:
        refuse_super_admin_role(body.role_code, member["role_code"])
        role = body.role_code or (kept_role(member) if is_legacy_inactive(member) else member["role_code"])
        scope = body.scope_mode or member["scope_mode"]
    if stopping:
        # 必须在清理权限（会撤销负责人行）之前检查：不能停自己、不能停最后一位超级管理员
        assert_super_admin_change(tx, member, role, body.status)
    becomes_screen_viewer = not stopping and role == "SCREEN_VIEWER" and member["role_code"] != role
    scopes_follow = tx.__dict__.get("_scopes_follow")
    if not stopping and role == "SCREEN_VIEWER" and scope == "SCOPED" and not scopes_follow:
        # 只看大屏：留着的范围行只能是整个基地（同一次保存里随后整体替换范围行的，由 replace_scopes 查）
        member_authority.check_screen_viewer_rows(tx, member_id)
    reset = stopping or is_legacy_inactive(member)
    if reset:
        # 旧停用数据（无清理记录）照旧连范围一起清；本次停用保留范围
        reset_access(tx, member, body.client_command_id, keep_scopes=stopping)
    elif becomes_screen_viewer:
        # 只看大屏不能做个人调整：改成它时清掉原来的个人调整（记权限审计）
        member_people.clear_overrides(tx, member)
    with super_admin_guard():  # 改职责（原职责 COMPANY_ADMIN）由成员表触发器检查
        return tx.one(
            """UPDATE farm.company_memberships SET role_code=%s,scope_mode=%s,status=coalesce(%s,status),
            access_reset_at=CASE WHEN %s THEN now() ELSE access_reset_at END,
            revoked_at=CASE WHEN %s THEN now() WHEN %s='ACTIVE' THEN NULL ELSE revoked_at END,
            version=version+1 WHERE organization_id=%s AND membership_id=%s RETURNING *""",
            (role, scope, body.status, reset, stopping, body.status, tx.org, member_id),
        )


def approve(tx, user, body):
    member = tx.one(
        """SELECT * FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s FOR UPDATE""",
        (tx.org, user),
    )
    if "role_code" in body.model_fields_set or not member:
        refuse_super_admin_role(body.role_code, member["role_code"] if member else None)
    if body.expected_member_version is not None and (not member or member["version"] != body.expected_member_version):
        fail("VERSION_CONFLICT", "成员预设已有新版本，请重新读取职责、范围和权限后核对", 409)
    if not member:
        with super_admin_guard():  # 071 触发器：申请人已是保险公司在用人员 → PHONE_NOT_ADDABLE
            created = tx.one(
                """INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode)
                VALUES(%s,%s,%s,'SCOPED') RETURNING membership_id""",
                (tx.org, user, body.role_code),
            )
        refuse_released_phone(tx, user)
        return created
    if member["status"] == "ACTIVE":
        fail("VERSION_CONFLICT", "申请人已是有效成员，请在成员设置中调整职责", 409)
    reset = is_legacy_inactive(member)
    if reset:
        reset_access(tx, member, body.client_command_id)
    role = body.role_code if reset or "role_code" in body.model_fields_set else member["role_code"]
    with super_admin_guard():  # 071 触发器：申请人已是保险公司在用人员 → PHONE_NOT_ADDABLE
        restored = tx.one(
            """UPDATE farm.company_memberships SET status='ACTIVE',role_code=%s,
            scope_mode=CASE WHEN %s THEN 'SCOPED' ELSE scope_mode END,
            access_reset_at=CASE WHEN %s THEN now() ELSE access_reset_at END,revoked_at=NULL,
            version=version+1 WHERE organization_id=%s AND membership_id=%s RETURNING membership_id""",
            (role, reset, reset, tx.org, member["membership_id"]),
        )
    if role == "SCREEN_VIEWER":
        from . import member_authority, member_people

        # 只看大屏：同一次通过里不整体替换范围行（旧字段不带 scopes、也没有新 scope）时，
        # 留着的范围行只能是整个基地；随后替换的由 replace_scopes 查。原个人调整清掉（记审计）。
        scopes_follow = getattr(body, "scope", None) is not None or getattr(body, "scopes", None) is not None
        tx.__dict__["_scopes_follow"] = scopes_follow
        scope_mode = getattr(body, "scope_mode", None) or ("SCOPED" if reset else member["scope_mode"])
        if not scopes_follow and scope_mode == "SCOPED":
            member_authority.check_screen_viewer_rows(tx, member["membership_id"])
        member_people.clear_overrides(tx, member)
    refuse_released_phone(tx, user)
    return restored


def refuse_released_phone(tx, user):
    """通过申请写入成员关系之后锁人（此时本公司看得到他）：号码已让给新的人（含刚好并发完成的）则不通过，
    免得留下“在用却没有手机号”的人；还没让出的，锁住后并发的让号会因他已在用而被拒。"""
    from . import member_authority

    person = lock_person(tx, user)
    if person and person["phone"] is None:
        tx.__dict__.pop("_identity_flags", None)
        if (member_authority.identity_flags(tx).get(str(user)) or {}).get("phone_released"):
            fail("PHONE_RELEASED", "这个人的手机号已经给了别人，请让他用新手机号重新申请", 409)
