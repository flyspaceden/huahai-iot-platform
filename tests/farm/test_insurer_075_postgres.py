"""保险公司查看授权第 3 期（SQL 075）：保险人员能扫码登录、保险专用电脑账号、电脑账号的保险身份、平台预览。
前提：本地专用测试库（已执行 070–074）。模块开头把 075 执行并提交进库（可重复执行，Task 2、3 共用这个库）；
保险公司和人用 insurer_scene 造（提交进库），扫码走真实小程序接口，电脑一侧用 huahai_admin_login 真实连接；
回退往返在一个事务里做完再回滚。"""

import secrets
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from insurer_scene import as_platform, grant, ins, scene  # noqa: F401
from people_scene import PREFIX, _session, error, new_phone
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from test_insurers_070_postgres import _cmd, _strip

ROOT = Path(__file__).resolve().parents[2]
DSN_FILE = ROOT / ".local/farm-dev/owner-dsn"
UP = ROOT / "sql/baseline/next/075_insurer_screen.sql"
DOWN = ROOT / "sql/baseline/next/rollback/075_insurer_screen_down.sql"
DOWN_077 = ROOT / "sql/baseline/next/rollback/077_insurer_display_accounts_down.sql"
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def owner():
    if not DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    c = psycopg.connect(DSN_FILE.read_text().strip())
    assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
    return c


def admin_login():
    """电脑一侧的数据库身份（session_user 必须是 huahai_admin_login）。"""
    parsed = conninfo_to_dict(DSN_FILE.read_text().strip())
    parsed["user"] = "huahai_admin_login"
    return psycopg.connect(make_conninfo(**parsed))


def resident_077(c):
    return c.execute("SELECT to_regclass('iam.insurer_display_accounts') IS NOT NULL").fetchone()[0]


@pytest.fixture(scope="module", autouse=True)
def applied():
    with owner() as c:
        # 077 已常驻时 075 一定已执行，且不能重跑（会覆盖 077 改写的函数，075 自己的守卫也会拒绝）
        if not resident_077(c):
            c.execute(_strip(UP.read_text()))
        # 线上结构测试库只有表结构：补只读系统角色（同 tests/admin/test_qr_login_postgres.py）
        c.execute("INSERT INTO iam.roles(role_code,name) VALUES('VIEWER','只读用户') "
                  "ON CONFLICT (role_code) DO NOTHING")


def verify_phone(user_id):
    with owner() as c:
        c.execute("UPDATE farm.business_users SET phone_verified_at=now() WHERE user_id=%s", (user_id,))


def phone_of(user_id):
    with owner() as c:
        return c.execute("SELECT phone FROM farm.business_users WHERE user_id=%s", (user_id,)).fetchone()[0]


def challenge():
    code = "".join(secrets.choice(ALPHABET) for _ in range(8))
    browser = secrets.token_hex(32)
    with admin_login() as c:
        created = c.execute("SELECT admin_rpc.qr_login_create(%s,%s)", (code, browser)).fetchone()[0]
    return created["challenge_id"], code, browser


def poll(challenge_id, browser):
    with admin_login() as c:
        return c.execute("SELECT admin_rpc.qr_login_poll(%s,%s)", (challenge_id, browser)).fetchone()[0]


def ensure(phone):
    with admin_login() as c:
        return c.execute(
            "SELECT admin_rpc.ensure_insurer_shadow_account(%s,%s,%s)",
            (phone, secrets.token_hex(32), "$argon2id$local-075"),
        ).fetchone()[0]


def screen_identity(admin_user):
    """075 的返回形状；077 常驻时人的账号多一项 kind=PERSON（077 的用例另测），这里去掉再比。"""
    with admin_login() as c:
        value = c.execute("SELECT admin_rpc.insurer_screen_identity(%s)", (admin_user,)).fetchone()[0]
    if isinstance(value, dict) and value.get("kind") == "PERSON":
        value.pop("kind")
    return value


def test_insurer_person_may_scan_and_confirm(ins):  # noqa: F811
    verify_phone(ins.person)
    challenge_id, code, browser = challenge()
    assert ins.client.post(f"{PREFIX}/me/qr-login/{code}/scan").status_code == 200
    assert ins.client.post(f"{PREFIX}/me/qr-login/{code}/confirm").status_code == 200
    confirmed = poll(challenge_id, browser)
    assert confirmed["status"] == "CONFIRMED" and confirmed["phone"] == phone_of(ins.person)

    # 既不是成员也不是保险人员的人：仍然 QR_NOT_ALLOWED
    with owner() as c:
        stranger = c.execute(
            "INSERT INTO farm.business_users(display_name,phone,phone_verified_at) "
            "VALUES('路人',%s,now()) RETURNING user_id",
            (new_phone(),),
        ).fetchone()[0]
    client = TestClient(ins.app, headers={"Authorization": "Bearer " + _session(str(stranger), None)})
    _, other_code, _ = challenge()
    assert error(client.post(f"{PREFIX}/me/qr-login/{other_code}/scan"), 403) == "QR_NOT_ALLOWED"
    assert error(client.post(f"{PREFIX}/me/qr-login/{other_code}/confirm"), 403) == "QR_NOT_ALLOWED"


def test_ensure_insurer_shadow_account_has_no_company_scope(ins):  # noqa: F811
    phone = phone_of(ins.person)
    account = ensure(phone)
    assert account is not None
    with owner() as c:
        assert c.execute("SELECT count(*) FROM iam.user_organization_scopes WHERE user_id=%s",
                         (account,)).fetchone()[0] == 0
        assert c.execute("SELECT user_id FROM iam.insurer_screen_accounts WHERE admin_user_id=%s",
                         (account,)).fetchone()[0] == UUID(ins.person)
        assert c.execute("SELECT linked_admin_user_id FROM farm.business_users WHERE user_id=%s",
                         (ins.person,)).fetchone()[0] == account
    assert ensure(phone) == account
    assert ensure(new_phone()) is None

    # 旧登记还在、但人已不再关联旧账号（停用后让号清空了 linked_admin_user_id，又恢复成保险人员）：
    # 新建的账号必须改登记进表，不能成为普通的无公司范围账号
    with owner() as c:
        c.execute("UPDATE farm.business_users SET linked_admin_user_id=NULL WHERE user_id=%s", (ins.person,))
    renewed = ensure(phone)
    assert renewed is not None and renewed != account
    with owner() as c:
        assert c.execute("SELECT admin_user_id FROM iam.insurer_screen_accounts WHERE user_id=%s",
                         (ins.person,)).fetchall() == [(renewed,)]


def test_insurer_screen_identity_follows_status(ins):  # noqa: F811
    account = ensure(phone_of(ins.person))
    assert screen_identity(account) == {
        "insurer": {"insurer_id": ins.insurer["insurer_id"], "name": ins.insurer["name"]}}
    as_platform(ins, "SELECT admin_rpc.insurer_member_update(%s,%s::jsonb,%s::jsonb)",
                (ins.member["insurer_member_id"], '{"status":"SUSPENDED"}', _cmd()))
    assert screen_identity(account) == {"insurer": None}
    assert screen_identity(ins.admin) is None


def test_preview_function_is_platform_only(ins):  # noqa: F811
    grant(ins, [ins.pond_a], ["PROFILE", "READINGS"])
    with owner() as c, c.transaction(force_rollback=True):
        c.row_factory = dict_row
        c.execute("SET LOCAL ROLE huahai_farm_runtime")

        def run(sql, params=(), *, actor="", platform="false", admin="", insurer=""):
            c.execute(
                "SELECT set_config('farm.actor_id',%s,true),set_config('farm.platform_super_admin',%s,true),"
                "set_config('farm.admin_id',%s,true),set_config('farm.insurer_id',%s,true)",
                (actor, platform, admin, insurer),
            )
            return c.execute(sql, params).fetchone()["v"]

        own = run("SELECT farm.insurer_visible_units() AS v", actor=ins.person)
        assert [u["unit_id"] for u in own] == [ins.pond_a]
        preview = run("SELECT farm.insurer_preview(%s) AS v", (ins.insurer["insurer_id"],),
                      platform="true", admin=ins.admin)
        assert preview == {
            "insurer": {"insurer_id": ins.insurer["insurer_id"], "name": ins.insurer["name"],
                        "insurer_member_id": None, "alert_push": False},
            "units": own,
        }
        preview_of = "SELECT farm.insurer_preview(%s) AS v"
        mine = (ins.insurer["insurer_id"],)
        assert run(preview_of, mine, admin=ins.admin) is None             # 没有平台标记
        assert run(preview_of, mine, platform="true") is None             # 没有电脑会话
        assert run(preview_of, (str(uuid4()),), platform="true", admin=ins.admin) is None  # 保险公司不存在

        read = "SELECT farm.insurer_can_read_unit(%s) AS v"
        stranger = str(uuid4())
        assert run(read, (ins.pond_a,), actor=stranger, platform="true", admin=ins.admin,
                   insurer=ins.insurer["insurer_id"]) is True
        assert run(read, (ins.pond_a,), actor=stranger, platform="true",
                   insurer=ins.insurer["insurer_id"]) is False


@contextmanager
def _owner_tx():
    with owner() as c:
        try:
            yield c
        finally:
            c.rollback()


def test_migration_075_round_trip(ins):  # noqa: F811
    account = ensure(phone_of(ins.person))
    with _owner_tx() as c:
        # 库里已提交 077：先在本事务里回退它（075 回退在大屏幕账号表还在时拒绝）
        if resident_077(c):
            c.execute(_strip(DOWN_077.read_text()))
        c.execute(
            "INSERT INTO iam.admin_sessions(session_family_id,user_id,token_hash,csrf_hash,idle_expires_at,"
            "absolute_expires_at,auth_time) VALUES(gen_random_uuid(),%s,%s,repeat('b',64),"
            "now()+interval '1 hour',now()+interval '1 day',now())",
            (account, secrets.token_hex(32)),
        )

        def state():
            return c.execute(
                "SELECT to_regclass('iam.insurer_screen_accounts') IS NOT NULL,"
                "position('qr_login_scanner_allowed' in (SELECT prosrc FROM pg_proc "
                "WHERE oid='farm.qr_login_scan(text)'::regprocedure)) > 0,"
                "position('qr_login_person_allowed' in (SELECT prosrc FROM pg_proc "
                "WHERE oid='farm.qr_login_scan(text)'::regprocedure)) > 0,"
                "to_regprocedure('farm.insurer_preview(uuid)') IS NOT NULL"
            ).fetchone()

        assert state() == (True, True, False, True)
        # 乱序回退被拒：074 已回退（以它的内部函数不在为准）时不能回退 075
        with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="075 回退被拒绝"):
            with c.transaction():
                c.execute("DROP FUNCTION farm.insurer_person_stop_sessions(uuid)")
                c.execute(_strip(DOWN.read_text()))
        c.execute(_strip(DOWN.read_text()))
        c.execute(_strip(DOWN.read_text()))  # 可重复执行
        assert state() == (False, False, True, False)
        # 回退会停用全部保险电脑账号并作废它们的会话
        status = c.execute("SELECT status FROM iam.admin_users WHERE user_id=%s", (account,)).fetchone()[0]
        assert status == "DISABLED"
        assert c.execute("SELECT bool_and(revoked_at IS NOT NULL) FROM iam.admin_sessions WHERE user_id=%s",
                         (account,)).fetchone()[0] is True
        restored = c.execute(
            "SELECT bool_or(position('insurer_screen_accounts' in prosrc) > 0 "
            "OR position('farm.admin_id' in prosrc) > 0 "
            "OR position('qr_login_scanner_allowed' in prosrc) > 0) FROM pg_proc WHERE oid = ANY(ARRAY["
            "'admin_rpc.ensure_member_shadow_account(text,text,text)'::regprocedure,"
            "'farm.insurer_can_read_unit(uuid)'::regprocedure,'admin_rpc.qr_login_poll(uuid,text)'::regprocedure,"
            "'farm.qr_login_confirm(text)'::regprocedure])"
        ).fetchone()[0]
        assert restored is False
        c.execute(_strip(UP.read_text()))
        c.execute(_strip(UP.read_text()))  # 可重复执行
        assert state() == (True, True, False, True)
