"""成员范围与功能授权共享实现；原独立命令与审批事务复用相同校验和审计。"""

from psycopg.types.json import Jsonb

from . import member_lifecycle
from .repository import fail


def permissions(tx, membership_id):
    tx.require("members.permission_manage")
    from .effective_permissions import member_permissions

    member = tx.one(
        "SELECT * FROM farm.company_memberships WHERE organization_id=%s AND membership_id=%s",
        (tx.org, membership_id),
    )
    if not member:
        fail()
    grants = tx.all(
        """SELECT permission_code,allowed FROM farm.member_permission_overrides WHERE
organization_id=%s AND membership_id=%s ORDER BY permission_code""",
        (tx.org, membership_id),
    )
    if tx.one("SELECT to_regprocedure('farm.current_company_member_is_permission_owner(uuid)') AS fn")[
        "fn"
    ]:
        owner = bool(
            tx.one(
                "SELECT farm.current_company_member_is_permission_owner(%s) AS allowed", (membership_id,)
            )["allowed"]
        )
    else:
        owner = str(member["user_id"]) == str(tx.actor) and tx.is_company_permission_owner()
    allowed = member_permissions(tx, member, grants, is_owner=owner)
    from .koi_manual import hide_koi_items
    from .permission_items import KOI_ONLY_FARM_CODES

    if hide_koi_items(tx):
        # 非锦鲤公司：个人调整里的锦鲤专用码不显示（有效权限已在 member_permissions 里按公司类型去掉）
        grants = [g for g in grants if g["permission_code"] not in KOI_ONLY_FARM_CODES]
    return {
        "membership_id": membership_id,
        "version": member["version"],
        "grants": grants,
        "effective_permissions": sorted(allowed),
        "is_company_permission_owner": owner,
    }


def replace_scopes(tx, membership_id, body):
    from . import member_authority

    tx.require("members.scope_manage")
    tx.admin()
    prior = member_lifecycle.member_for_update(tx, membership_id, body.expected_version)
    # 第四期闸门：场长只能改本基地的人，新范围也只能在本基地内（旧接口同样经过这里）
    member_authority.check_target(tx, prior)
    member_authority.check_scope_rows(tx, body.scopes)
    member_authority.check_screen_viewer_scopes(prior["role_code"], body.scopes)
    member_lifecycle.prepare_inactive_preset(tx, prior, body.client_command_id)
    member = tx.one(
        """UPDATE farm.company_memberships SET version=version+1 WHERE organization_id=%s AND
    membership_id=%s AND version=%s RETURNING *""",
        (tx.org, membership_id, body.expected_version),
    )
    if not member:
        fail("VERSION_CONFLICT", "成员范围已有新版本", 409)
    current, keep, new = plan_scopes(tx, membership_id, body.scopes, lock=True)
    tx.execute(
        "UPDATE farm.member_scopes SET valid_until=greatest(now(),valid_from) WHERE organization_id=%s AND membership_id=%s AND (valid_until IS NULL OR valid_until>now()) AND NOT(scope_id=ANY(%s::uuid[]))",
        (tx.org, membership_id, keep),
    )
    for values in new:
        tx.insert(
            "member_scopes",
            {
                "organization_id": tx.org,
                "membership_id": membership_id,
                "granted_by": tx.actor,
                **values,
            },
        )
    pond_changed = any(resource_key(scope)[0] != "warehouse" for scope in new) or any(
        scope["scope_id"] not in keep and resource_key(scope)[0] != "warehouse"
        for scope in current
    )
    if member["scope_mode"] == "SCOPED" and pond_changed:
        tx.execute(
            """UPDATE farm.company_memberships SET pond_scope_confirmed_at=now()
            WHERE organization_id=%s AND membership_id=%s""",
            (tx.org, membership_id),
        )
    return {
        "membership_id": membership_id,
        "version": member["version"],
        "applied_scopes": [
            scope.model_dump(mode="json", exclude_unset=True) for scope in body.scopes
        ],
        "scopes": tx.all(
            "SELECT * FROM farm.member_scopes WHERE organization_id=%s AND membership_id=%s AND (valid_until IS NULL OR valid_until>now()) AND (valid_until IS NULL OR valid_until>valid_from)",
            (tx.org, membership_id),
        ),
    }


def replace_permissions(tx, membership_id, body):
    tx.require("members.permission_manage")
    if not tx.is_company_permission_owner():
        fail("SCOPE_FORBIDDEN", "仅本公司超级管理员可管理成员功能权限", 403)
    prior = member_lifecycle.member_for_update(tx, membership_id, body.expected_version)
    from .member_adjustments import NOT_ADJUSTABLE, adjustable

    if not adjustable(prior["role_code"]):
        fail(*NOT_ADJUSTABLE)
    from .koi_manual import hide_koi_items
    from .permission_items import KOI_ONLY_FARM_CODES

    # 非锦鲤公司不能授锦鲤专用码（在任何写入前拒绝）
    if hide_koi_items(tx) and any(grant.permission_code in KOI_ONLY_FARM_CODES for grant in body.grants):
        fail("VALIDATION_FAILED", "这个功能只对锦鲤养殖场开放", 422)
    member_lifecycle.prepare_inactive_preset(tx, prior, body.client_command_id)
    # 审计记原始个人调整（含按公司类型不显示的锦鲤专用码，下面的 DELETE 同样会删掉它们）
    previous = {
        "grants": tx.all(
            """SELECT permission_code,allowed FROM farm.member_permission_overrides WHERE
organization_id=%s AND membership_id=%s ORDER BY permission_code""",
            (tx.org, membership_id),
        )
    }
    member = tx.one(
        """UPDATE farm.company_memberships SET version=version+1 WHERE organization_id=%s AND
    membership_id=%s AND version=%s RETURNING *""",
        (tx.org, membership_id, body.expected_version),
    )
    if not member:
        fail("VERSION_CONFLICT", "成员权限已有新版本", 409)
    from .permissions import OWNER_ONLY

    if any(grant.permission_code in OWNER_ONLY for grant in body.grants):
        fail(
            "VALIDATION_FAILED",
            "公司超级管理员的管理资格由“公司超级管理员”职责决定，不能用普通功能授权转授或取消",
            422,
        )
    tx.execute(
        "DELETE FROM farm.member_permission_overrides WHERE organization_id=%s AND membership_id=%s",
        (tx.org, membership_id),
    )
    grants = [g.model_dump() for g in body.grants]
    for grant in grants:
        tx.insert(
            "member_permission_overrides",
            {
                "organization_id": tx.org,
                "membership_id": membership_id,
                "updated_by": tx.actor,
                **grant,
            },
        )
    tx.insert(
        "member_permission_audits",
        {
            "organization_id": tx.org,
            "membership_id": membership_id,
            "actor_id": tx.actor,
            "member_version": member["version"],
            "previous_grants": Jsonb(previous["grants"]),
            "new_grants": Jsonb(grants),
        },
    )
    return permissions(tx, membership_id)


def resource_key(value):
    return next((kind, str(value[kind + "_id"])) for kind in ["station", "group", "unit", "warehouse"] if value.get(kind + "_id"))


def plan_scopes(tx, membership_id, scopes, *, lock=False):
    current = tx.all(
        "SELECT * FROM farm.member_scopes WHERE organization_id=%s AND membership_id=%s AND (valid_until IS NULL OR valid_until>now()) AND (valid_until IS NULL OR valid_until>valid_from)" + (" FOR UPDATE" if lock else ""),
        (tx.org, membership_id),
    )

    existing = {}
    for value in current:
        existing.setdefault(resource_key(value), []).append(value)
    keep = []
    new = []
    for scope in scopes:
        values = scope.model_dump()
        kind, identifier = resource_key(values)
        table = {
            "station": "iot.stations",
            "group": "farm.management_groups",
            "unit": "farm.production_units",
            "warehouse": "farm.warehouses",
        }[kind]
        if not tx.one(
            f"SELECT 1 FROM {table} WHERE organization_id=%s AND {kind}_id=%s",
            (tx.org, identifier),
        ):
            fail()
        previous = existing.get((kind, identifier), [])
        if len(previous) > 1 and not ({"valid_from", "valid_until"} & scope.model_fields_set):
            fail("VERSION_CONFLICT", "同一资源存在多段授权计划，请逐项核对时间后保存", 409)
        if len(previous) == 1 and not ({"valid_from", "valid_until"} & scope.model_fields_set):
            keep.append(previous[0]["scope_id"])
            continue
        if "valid_from" not in scope.model_fields_set and previous:
            values["valid_from"] = previous[0]["valid_from"]
        unchanged = next(
            (
                old
                for old in previous
                if old["valid_from"] == values["valid_from"]
                and old["valid_until"] == values["valid_until"]
            ),
            None,
        )
        if unchanged:
            keep.append(unchanged["scope_id"])
            continue
        if values["valid_from"] is None:
            values.pop("valid_from")
        if values.get("valid_until") is not None:
            effective_from = values.get("valid_from") or tx.one("SELECT now() AS at")["at"]
            if values["valid_until"] <= effective_from:
                fail("VALIDATION_FAILED", "授权结束时间必须晚于实际生效时间", 422)
        new.append(values)
    return current, keep, new
