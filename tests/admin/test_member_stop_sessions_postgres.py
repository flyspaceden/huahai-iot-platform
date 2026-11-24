"""停用成员立即退出（设计 §5.9）：小程序会话与电脑会话在停用当下作废。
还在别家公司在用的人：只作废本公司的小程序会话，电脑会话保留（本公司范围由 015 结束）。
只连本机任务专用测试库，每个用例在事务内造数、最后回滚。"""

import hashlib
from uuid import uuid4

from test_role_backend_postgres import ORG, member, pytestmark, sms_login, sql_allows, tx  # noqa: F401

from huahai_iot_farm.local_fixture import LOCAL_IDS

OTHER_ORG = LOCAL_IDS["other_organization_id"]


def app_session(c, person, org=None):
    sid = uuid4()
    c.execute(
        "INSERT INTO farm.app_sessions(session_id,user_id,organization_id,scope_kind,token_hash,family_id,"
        "expires_at) "
        "VALUES(%s,%s,%s,%s,%s,%s,now()+interval '12 hours')",
        (sid, person, org, "COMPANY" if org else "IDENTITY",
         hashlib.sha256(uuid4().bytes).hexdigest(), uuid4()),
    )
    return sid


def revoked(c, table, column, sid):
    return c.execute(f"SELECT revoked_at IS NOT NULL FROM {table} WHERE {column}=%s", (sid,)).fetchone()[0]


def admin_session_id(c, account):
    return c.execute("SELECT session_id FROM iam.admin_sessions WHERE user_id=%s", (account,)).fetchone()[0]


def stop(c, person, org=ORG, status="SUSPENDED"):
    """以小程序 / 农事运行身份（huahai_farm_runtime，本公司上下文）停用，与成员页停用同一数据库权限。"""
    c.execute("SELECT set_config('farm.organization_id',%s,true), set_config('farm.actor_id',%s,true)",
              (str(org), str(uuid4())))
    c.execute("SET SESSION AUTHORIZATION huahai_farm_runtime")
    try:
        c.execute("UPDATE farm.company_memberships SET status=%s WHERE organization_id=%s AND user_id=%s",
                  (status, org, person))
    finally:
        c.execute("RESET SESSION AUTHORIZATION")


def test_stopped_member_is_logged_out_on_mini_program_and_computer():
    with tx() as c:
        phone, person, _ = member(c, "EQUIPMENT")
        account, token = sms_login(c, phone)
        company, identity = app_session(c, person, ORG), app_session(c, person)
        assert sql_allows(c, token, "gateway.read", ORG) is True
        stop(c, person)
        assert revoked(c, "farm.app_sessions", "session_id", company)
        assert revoked(c, "farm.app_sessions", "session_id", identity)
        assert revoked(c, "iam.admin_sessions", "session_id", admin_session_id(c, account))
        assert sql_allows(c, token, "gateway.read", ORG) is not True


def test_member_still_active_elsewhere_only_loses_that_company():
    with tx() as c:
        phone, person, _ = member(c, "EQUIPMENT")
        c.execute("INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
                  "VALUES(%s,%s,'EQUIPMENT','ALL_COMPANY')", (OTHER_ORG, person))
        account, _ = sms_login(c, phone)
        here, there = app_session(c, person, ORG), app_session(c, person, OTHER_ORG)
        identity = app_session(c, person)
        stop(c, person, status="LEFT")
        assert revoked(c, "farm.app_sessions", "session_id", here)
        assert not revoked(c, "farm.app_sessions", "session_id", there)
        assert not revoked(c, "farm.app_sessions", "session_id", identity)
        assert not revoked(c, "iam.admin_sessions", "session_id", admin_session_id(c, account))


def test_restoring_or_editing_an_active_member_revokes_nothing():
    with tx() as c:
        _, person, _ = member(c, "EQUIPMENT")
        company = app_session(c, person, ORG)
        c.execute("UPDATE farm.company_memberships SET role_code='OBSERVER' "
                  "WHERE organization_id=%s AND user_id=%s",
                  (ORG, person))
        assert not revoked(c, "farm.app_sessions", "session_id", company)
