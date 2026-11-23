"""身份验证器开关（SQL 010）：iam.security_policy.require_mfa 关闭时，“人员须已登记验证器”的检查一律放开；
打开时恢复原行为。只连本机任务专用测试库（.local/farm-dev/owner-dsn），每个用例在事务内造数、最后回滚。"""

import hashlib
import re
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from huahai_iot_farm.local_fixture import LOCAL_IDS, seed_local_fixture

ROOT = Path(__file__).resolve().parents[2]
DSN_FILE = ROOT / ".local/farm-dev/owner-dsn"
UP = ROOT / "sql/baseline/next/010_iam_mfa_policy.sql"
DOWN = ROOT / "sql/baseline/next/rollback/010_iam_mfa_policy_down.sql"
ORG = LOCAL_IDS["organization_id"]
GUARDED = [
    "iam.enforce_high_role_mfa()",
    "iam.company_permission_owner_active(uuid,uuid)",
    "iam.company_full_access_active(uuid,uuid)",
    "iam.company_member_access_allowed(uuid,uuid)",
    "iam.function_actor_can_manage(uuid,uuid,uuid)",
    "iam.function_action_eligible(uuid,uuid,uuid,text,text[])",
    "admin_rpc.set_company_permission_owner(uuid,uuid,bigint,text,text,uuid)",
    "admin_rpc.phone_identity(text,jsonb)",
]

pytestmark = pytest.mark.skipif(
    not DSN_FILE.exists(), reason="未起本机专用测试库（scripts/dev/live_test_db.sh up）"
)

strip = lambda text: re.sub(r"^(BEGIN|COMMIT);\s*$", "", text, flags=re.M)  # noqa: E731


@contextmanager
def tx(require_mfa=None):
    dsn = DSN_FILE.read_text().strip()
    parsed = psycopg.conninfo.conninfo_to_dict(dsn)
    assert parsed["host"] == "127.0.0.1" and parsed["dbname"] == "huahai_farm_local_20261015"
    with psycopg.connect(dsn) as c:
        try:
            if require_mfa is not None:
                c.execute("UPDATE iam.security_policy SET require_mfa=%s", (require_mfa,))
            seed_local_fixture(c)
            # 线上结构测试库只有表结构；本事务内补上用到的系统角色（与历史 004 种子同码，回滚即消失）。
            c.execute(
                "INSERT INTO iam.roles(role_code,name) VALUES('PLATFORM_SUPER_ADMIN','平台超级管理员'),"
                "('ORG_ADMIN','组织管理员'),('VIEWER','只读用户') ON CONFLICT (role_code) DO NOTHING"
            )
            yield c
        finally:
            c.rollback()


def person(c, role="VIEWER", *, mfa=False, org=ORG):
    """造一个后台人员；mfa=False 即“未登记验证器”。"""
    uid = uuid4()
    c.execute(
        "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) "
        "VALUES(%s,%s,'验证器开关测试','$argon2id$test-only','ACTIVE',%s)",
        (uid, "mfa-policy-" + str(uid), "ENROLLED" if mfa else "NOT_ENROLLED"),
    )
    if mfa:
        c.execute(
            "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,enrolled_at,"
            "confirmed_at) VALUES(%s,%s,'test',now()-interval '1 minute',now())",
            (uid, b"x" * 32),
        )
    add_role(c, uid, role)
    if org:
        c.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id,valid_from) "
            "VALUES(%s,%s,now()-interval '1 minute')",
            (uid, org),
        )
    return uid


def add_role(c, uid, role):
    assert c.execute(
        "INSERT INTO iam.user_roles(user_id,role_id,valid_from) "
        "SELECT %s,role_id,now()-interval '1 minute' FROM iam.roles WHERE role_code=%s",
        (uid, role),
    ).rowcount == 1


def appoint_directly(c, uid, by):
    c.execute(
        "INSERT INTO iam.company_permission_owners(organization_id,user_id,state,appointed_by) "
        "VALUES(%s,%s,'ACTIVE',%s)",
        (ORG, uid, by),
    )


def owner_flags(c, uid):
    return c.execute(
        "SELECT iam.company_permission_owner_active(%s,%s),iam.company_full_access_active(%s,%s),"
        "iam.function_actor_can_manage(%s,%s,%s)",
        (uid, ORG, uid, ORG, uid, uid, ORG),
    ).fetchone()


def appoint_via_rpc(c, platform, target):
    """平台超管走真实会话 + authorize_request 拿到本事务 capability，再调 set_company_permission_owner。"""
    token = hashlib.sha256(str(uuid4()).encode()).hexdigest()
    session = uuid4()
    c.execute(
        "INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,user_version,token_hash,"
        "csrf_hash,issued_at,last_seen_at,idle_expires_at,absolute_expires_at,auth_time,mfa_assurance) "
        "SELECT %s,%s,user_id,version,%s,%s,now(),now(),now()+interval '1 hour',"
        "now()+interval '2 hours',now(),'TOTP' FROM iam.admin_users WHERE user_id=%s",
        (session, uuid4(), token, "f" * 64, platform),
    )
    c.execute(
        "INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) "
        "VALUES(%s,%s,%s,now())",
        (token, session, "f" * 64),
    )
    c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
    actor = c.execute(
        "SELECT iam.authorize_request(%s,'function.permissions.manage',%s,NULL)", (token, ORG)
    ).fetchone()[0]
    assert actor == platform
    return c.execute(
        "SELECT admin_rpc.set_company_permission_owner(%s,%s,0,'ACTIVE','指定最高负责人',%s)",
        (target, ORG, uuid4()),
    ).fetchone()[0]


def test_policy_off_owner_active_without_mfa():
    with tx() as c:
        assert c.execute("SELECT iam.mfa_required()").fetchone()[0] is False
        platform = person(c, "PLATFORM_SUPER_ADMIN", mfa=True, org=None)
        viewer = person(c)
        appoint_directly(c, viewer, platform)
        assert owner_flags(c, viewer) == (True, True, True)


def test_policy_off_allows_viewer_owner_target():
    with tx() as c:
        platform = person(c, "PLATFORM_SUPER_ADMIN", mfa=True, org=None)
        viewer = person(c)
        result = appoint_via_rpc(c, platform, viewer)
        assert result["state"] == "ACTIVE" and result["user_id"] == str(viewer)


def test_policy_off_allows_org_admin_role_insert():
    with tx() as c:
        viewer = person(c)
        add_role(c, viewer, "ORG_ADMIN")
        assert c.execute(
            "SELECT count(*) FROM iam.user_roles ur JOIN iam.roles r USING(role_id) "
            "WHERE ur.user_id=%s AND r.role_code='ORG_ADMIN'",
            (viewer,),
        ).fetchone()[0] == 1


def test_policy_off_platform_admin_without_mfa_keeps_platform_branches():
    with tx() as c:
        platform = person(c, "PLATFORM_SUPER_ADMIN", org=None)
        assert c.execute(
            "SELECT iam.company_full_access_active(%s,%s),iam.function_actor_can_manage(%s,%s,%s)",
            (platform, ORG, platform, platform, ORG),
        ).fetchone() == (True, True)


def test_policy_on_keeps_old_behaviour():
    with tx(require_mfa=True) as c:
        assert c.execute("SELECT iam.mfa_required()").fetchone()[0] is True
        platform = person(c, "PLATFORM_SUPER_ADMIN", mfa=True, org=None)
        viewer = person(c)
        appoint_directly(c, viewer, platform)
        assert owner_flags(c, viewer) == (False, False, False)
        with pytest.raises(psycopg.errors.RaiseException, match="enrolled TOTP MFA"), c.transaction():
            add_role(c, viewer, "ORG_ADMIN")
        with pytest.raises(psycopg.errors.RaiseException, match="enrolled TOTP MFA"), c.transaction():
            person(c, "PLATFORM_SUPER_ADMIN", org=None)
        c.execute("DELETE FROM iam.company_permission_owners WHERE user_id=%s", (viewer,))
        with pytest.raises(psycopg.errors.RaiseException, match="MFA_ENROLLMENT_REQUIRED"):
            appoint_via_rpc(c, platform, viewer)


def test_policy_row_missing_means_required():
    with tx() as c:
        c.execute("DELETE FROM iam.security_policy")
        assert c.execute("SELECT iam.mfa_required()").fetchone()[0] is True


def test_contract_rollback_and_reapply():
    def contract(c):
        return c.execute(
            "SELECT pg_get_userbyid(p.proowner),p.prosecdef,p.provolatile,p.proconfig,"
            "has_function_privilege('public',p.oid,'EXECUTE'),"
            "has_function_privilege('huahai_admin_data_rpc_owner',p.oid,'EXECUTE'),"
            "has_function_privilege('huahai_farm_iot_read_owner',p.oid,'EXECUTE'),"
            "has_function_privilege('huahai_admin_login',p.oid,'EXECUTE'),"
            "has_table_privilege('huahai_admin_login','iam.security_policy','SELECT'),"
            "(SELECT require_mfa FROM iam.security_policy) "
            "FROM pg_proc p WHERE p.oid=to_regprocedure('iam.mfa_required()')"
        ).fetchone()

    def guarded(c):
        return [
            "iam.mfa_required()"
            in c.execute("SELECT pg_get_functiondef(%s::regprocedure)", (name,)).fetchone()[0]
            for name in GUARDED
        ]

    # 属主 / 定义者 / STABLE / search_path / PUBLIC 无权 / 原两个授权角色可执行
    # / 登录角色既不能执行也读不到表 / 默认关
    expected = (
        "huahai_admin_rpc_owner", True, "s", ["search_path=pg_catalog"],
        False, True, True, False, False, False,
    )
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        assert contract(c) == expected
        assert guarded(c) == [True] * len(GUARDED)
        c.execute(strip(DOWN.read_text()))
        gone = c.execute("SELECT to_regprocedure('iam.mfa_required()'),to_regclass('iam.security_policy')")
        assert gone.fetchone() == (None, None)
        assert guarded(c) == [False] * len(GUARDED)
        c.execute(strip(UP.read_text()))
        c.execute(strip(UP.read_text()))  # 可重复执行
        assert contract(c) == expected
        assert guarded(c) == [True] * len(GUARDED)
        c.rollback()
