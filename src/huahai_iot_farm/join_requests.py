"""加入申请资料快照与最高负责人待处理入口；不修改全局姓名或历史申请。"""

import re

from psycopg.types.json import Jsonb

from .repository import fail, items


def profile(tx, body):
    me = tx.one(
        "SELECT display_name,phone,phone_verified_at,linked_admin_user_id FROM farm.business_users WHERE user_id=%s",
        (tx.actor,),
    )
    if me and me["linked_admin_user_id"] is None and me["phone_verified_at"] is None:
        # 一个手机号对应一个人：先短信验证手机号，才能申请加入公司。
        fail("PHONE_REQUIRED", "请先填写并验证手机号，再申请加入公司", 409)
    name = body.applicant_name
    if name is None and "applicant_name" not in body.model_fields_set:
        user = tx.one("SELECT display_name FROM farm.business_users WHERE user_id=%s", (tx.actor,))
        name = user["display_name"] if user else None
    name = name.strip() if isinstance(name, str) else ""
    if not name or name == "新用户" or len(name) > 200:
        fail("VALIDATION_FAILED", "请更新小程序，填写申请人姓名后再申请，不能使用默认名称“新用户”（最多200字）", 422)
    phone = (body.contact_phone or "").strip() or None
    if phone and (len(phone) > 40 or not re.fullmatch(r"[+0-9()（）\- ]+", phone)
                  or not re.search(r"[0-9]", phone)):
        fail("VALIDATION_FAILED", "联系电话格式不正确，请使用数字、加号、空格、括号或短横线（最多40字）", 422)
    if me and me["phone_verified_at"] is not None:
        phone = me["phone"]  # 以验证过的手机号为准，不能改填别人的号码
    return {"applicant_name": name, "contact_phone": phone}


def save_history(tx, before, after, command_id):
    tx.insert("join_request_profile_history", {
        "request_id": after["request_id"], "organization_id": after["organization_id"],
        "user_id": tx.actor, "version": after["version"], "client_command_id": command_id,
        "previous_value": Jsonb({key: before.get(key) for key in ("applicant_name", "contact_phone")})
        if before else None,
        "new_value": Jsonb({key: after[key] for key in ("applicant_name", "contact_phone")}),
    })


JOIN_STATION_INVALID = ("JOIN_STATION_INVALID", "这个基地不能申请加入，请重新选择基地", 422)


def with_station_name(tx, row):
    row["station_name"] = tx.one(
        "SELECT farm.join_request_station_name(%s) AS name", (row["request_id"],)
    )["name"] if row.get("station_id") else None
    return row


def create(tx, organization_id, body):
    def apply():
        directory = tx.one(
            "SELECT * FROM farm.company_directory_settings WHERE organization_id=%s AND public_join_enabled",
            (organization_id,),
        )
        if not directory:
            fail()
        if tx.one("SELECT farm.person_is_active_insurer(%s) AS insurer", (tx.actor,))["insurer"]:
            # 071：保险公司的在用人员不能加入养殖公司
            fail("PHONE_NOT_ADDABLE", "这个手机号不能添加，请联系平台", 409)
        if body.station_id is not None and not tx.one(
            "SELECT 1 FROM farm.public_join_stations(%s) WHERE station_id=%s",
            (organization_id, body.station_id),
        ):
            fail(*JOIN_STATION_INVALID)  # 基地不属于这家公司、已停用，或公司已关闭申请
        old = tx.one(
            """SELECT * FROM farm.company_join_requests WHERE organization_id=%s AND user_id=%s
            AND status='PENDING'""", (organization_id, tx.actor),
        )
        if old:
            return with_station_name(tx, old)
        values = {
            "organization_id": organization_id, "user_id": tx.actor, "note": body.note, **profile(tx, body),
        }
        if body.station_id is not None:
            values["station_id"] = body.station_id
        row = tx.insert("company_join_requests", values)
        save_history(tx, None, row, body.client_command_id)
        return with_station_name(tx, row)

    return tx.command(f"join:{organization_id}", body, apply, True)


def patch(tx, request_id, body):
    def apply():
        before = tx.one(
            """SELECT * FROM farm.company_join_requests WHERE request_id=%s AND user_id=%s
            AND status='PENDING' AND version=%s FOR UPDATE""",
            (request_id, tx.actor, body.expected_version),
        )
        if not before:
            fail("VERSION_CONFLICT", "申请已处理、不可修改或版本已变化，请刷新后重试", 409)
        values = profile(tx, body)
        if "contact_phone" not in body.model_fields_set:
            values["contact_phone"] = before.get("contact_phone")
        row = tx.one(
            """UPDATE farm.company_join_requests SET applicant_name=%s,contact_phone=%s,version=version+1
            WHERE request_id=%s AND user_id=%s AND status='PENDING' AND version=%s RETURNING *""",
            (values["applicant_name"], values["contact_phone"], request_id, tx.actor, body.expected_version),
        )
        if not row:
            fail("VERSION_CONFLICT", "申请已处理或版本已变化，请刷新后重试", 409)
        save_history(tx, before, row, body.client_command_id)
        return row

    return tx.command(f"join-profile:{request_id}", body, apply, True)


def managed(tx, status):
    if status != "PENDING":
        fail("VALIDATION_FAILED", "此入口仅支持待处理申请", 422)
    if not tx.one("SELECT farm.managed_join_request_authorized() AS allowed")["allowed"]:
        fail("SCOPE_FORBIDDEN", "仅平台管理员或公司超级管理员可查看待处理加入申请", 403)
    organizations = getattr(tx, "iam_organizations", None)
    query = """SELECT * FROM farm.managed_join_requests(%s::uuid[],%s::timestamptz,%s::uuid,%s::integer)
        ORDER BY created_at DESC,request_id DESC LIMIT %s"""
    key, limit, binding, after = tx.pagination_state(query, (organizations,))
    values = after.get("values") if after else [None, None]
    if not isinstance(values, list) or len(values) != 2:
        fail("CURSOR_INVALID", "游标格式已变化，请刷新", 409)
    rows = tx.all(query, [organizations, *values, limit + 1, limit + 1])
    return items(tx.finish_page(
        rows, [("created_at", "timestamptz"), ("request_id", "uuid")], key, limit, binding,
    ))


def configure_approved(tx, membership_id, body):
    from . import member_access, member_directory, member_lifecycle, models as m

    configured = ["role"] if "role_code" in body.model_fields_set else []
    member = tx.one("SELECT * FROM farm.company_memberships WHERE organization_id=%s AND membership_id=%s", (tx.org, membership_id))
    if "scope_mode" in body.model_fields_set:
        tx.require("members.scope_manage")
        member = member_lifecycle.patch(tx, membership_id, m.MemberPatch(
            client_command_id=body.client_command_id, expected_version=member["version"], scope_mode=body.scope_mode,
        ))
        configured.append("scope_mode")
    if body.scopes is not None:
        result = member_access.replace_scopes(tx, membership_id, m.ScopesSet(
            client_command_id=body.client_command_id, expected_version=member["version"], scopes=body.scopes,
        ))
        member["version"] = result["version"]
        configured.append("scopes")
    if body.grants is not None:
        result = member_access.replace_permissions(tx, membership_id, m.PermissionsSet(
            client_command_id=body.client_command_id, expected_version=member["version"], grants=body.grants,
        ))
        member["version"] = result["version"]
        configured.append("grants")
    final = member_directory.get(tx, membership_id)
    return {key: final[key] for key in ("membership_id", "version", "status", "role_code", "scope_mode", "farm_access_summary")} | {
        "configured": configured, "iam_account_created": False,
    }
