"""全平台“详细用药”开关（SQL 047）：farm.platform_settings / farm.platform_setting_events、
farm.pathogen_drug_detail_enabled()、admin_rpc.get_platform_settings() / set_platform_setting(...)。
默认关；运行账号只能执行读取函数；只有平台超管能看和改；
版本 / 值没变 / 幂等重放 / 审计；回退后再执行恢复默认关。
前提：本地专用测试库（已执行到 next/046）。每个用例在一个事务内先执行 047（可重复执行）、造数，结束回滚。"""

import json
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from huahai_iot_admin.security import hash_admin_password

ROOT = Path(__file__).resolve().parents[2]
DSN_FILE = ROOT / ".local/farm-dev/owner-dsn"
UP = ROOT / "sql/baseline/next/047_platform_drug_detail_switch.sql"
DOWN = ROOT / "sql/baseline/next/rollback/047_platform_drug_detail_switch_down.sql"
KEY = "pathogen_drug_detail"
SET_FN = "admin_rpc.set_platform_setting(text,boolean,bigint,text,jsonb)"
GET_FN = "admin_rpc.get_platform_settings()"
READ_FN = "farm.pathogen_drug_detail_enabled()"


def _strip(text):
    return "\n".join(line for line in text.splitlines() if line.strip() not in {"BEGIN;", "COMMIT;"})


@contextmanager
def _owner_tx(apply=True):
    if not DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    dsn = DSN_FILE.read_text().strip()
    with psycopg.connect(dsn) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        try:
            if apply:
                c.execute(_strip(UP.read_text()))
            yield c
        finally:
            c.rollback()


def _admin_user(c, name, *, platform):
    user = c.execute(
        "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
        "VALUES(%s,%s,%s,'ACTIVE') RETURNING user_id",
        ("drug-switch-" + uuid4().hex[:10], name, hash_admin_password("local-drug-switch-" + uuid4().hex)),
    ).fetchone()[0]
    if platform:
        c.execute(
            "INSERT INTO iam.user_roles(user_id,role_id,valid_from) "
            "SELECT %s,role_id,now()-interval '1 minute' "
            "FROM iam.roles WHERE role_code='PLATFORM_SUPER_ADMIN'",
            (user,),
        )
    session = c.execute(
        "INSERT INTO iam.admin_sessions(session_family_id,user_id,token_hash,csrf_hash,idle_expires_at,"
        "absolute_expires_at,auth_time) VALUES(gen_random_uuid(),%s,repeat('a',64),repeat('b',64),"
        "now()+interval '1 hour',now()+interval '1 day',now()) RETURNING session_id",
        (user,),
    ).fetchone()[0]
    return user, session


def _act_as(c, user, session):
    """本事务的后台操作人换成 user（同 _Savepoint：先清掉本事务已有的 surface.backend.access 授权）。"""
    c.execute("RESET ROLE")
    c.execute("SET LOCAL session_replication_role=replica")
    c.execute("DELETE FROM iam.request_capabilities WHERE backend_pid=pg_backend_pid() "
              "AND transaction_id=txid_current()")
    c.execute("SET LOCAL session_replication_role=origin")
    c.execute(
        "INSERT INTO iam.request_capabilities(backend_pid,transaction_id,action,actor_id,session_id) "
        "VALUES(pg_backend_pid(),txid_current(),'surface.backend.access',%s,%s)",
        (user, session),
    )
    c.execute("SET LOCAL ROLE huahai_admin_login")


def _get(c):
    return c.execute(f"SELECT {GET_FN}").fetchone()[0]


def _set(c, enabled, version, reason="测试切换", command=None):
    command = command or str(uuid4())
    return c.execute(
        "SELECT admin_rpc.set_platform_setting(%s,%s,%s,%s,%s::jsonb)",
        (KEY, enabled, version, reason, json.dumps({"command_id": command})),
    ).fetchone()[0]


def _as_owner(c, sql, params=()):
    c.execute("RESET ROLE")
    try:
        return c.execute(sql, params).fetchone()
    finally:
        c.execute("SET LOCAL ROLE huahai_admin_login")


@pytest.fixture
def platform_tx():
    with _owner_tx() as c:
        user, session = _admin_user(c, "开关测试平台超管", platform=True)
        _act_as(c, user, session)
        yield c, user, session


def test_default_off_and_runtime_only_executes_reader():
    with _owner_tx() as c:
        assert c.execute("SELECT enabled,version,updated_at,updated_by FROM farm.platform_settings "
                         "WHERE setting_key=%s", (KEY,)).fetchone() == (False, 1, None, None)
        meta = c.execute(
            "SELECT p.provolatile,p.prosecdef,has_function_privilege('huahai_farm_runtime',p.oid,'EXECUTE'),"
            "has_function_privilege('public',p.oid,'EXECUTE') FROM pg_proc p WHERE p.oid=to_regprocedure(%s)",
            (READ_FN,),
        ).fetchone()
        assert meta == ("s", True, True, False)
        assert c.execute(
            "SELECT has_function_privilege('huahai_admin_login',to_regprocedure(%s),'EXECUTE'),"
            "has_function_privilege('huahai_admin_login',to_regprocedure(%s),'EXECUTE'),"
            "has_function_privilege('public',to_regprocedure(%s),'EXECUTE'),"
            "has_function_privilege('huahai_farm_runtime',to_regprocedure(%s),'EXECUTE'),"
            "(SELECT relrowsecurity FROM pg_class WHERE oid='farm.platform_settings'::regclass)",
            (GET_FN, SET_FN, SET_FN, SET_FN),
        ).fetchone() == (True, True, False, False, False)
        c.execute("SET LOCAL ROLE huahai_farm_runtime")
        assert c.execute(f"SELECT {READ_FN} AS enabled").fetchone()[0] is False
        with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
            c.execute("SELECT * FROM farm.platform_settings")
        with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
            c.execute("SELECT * FROM farm.platform_setting_events")
        c.execute("RESET ROLE")
        # 缺行按关闭
        c.execute("DELETE FROM farm.platform_settings WHERE setting_key=%s", (KEY,))
        assert c.execute(f"SELECT {READ_FN}").fetchone()[0] is False


def test_platform_admin_turns_on(platform_tx):
    c, user, _ = platform_tx
    before = _get(c)
    assert before["items"] == [{"key": KEY, "enabled": False, "version": 1,
                                "updated_at": None, "updated_by_name": None}]
    command = str(uuid4())
    after = _set(c, True, 1, reason="  已确认小程序服务类目  ", command=command)
    item = after["items"][0]
    assert (item["enabled"], item["version"], item["updated_by_name"]) == (True, 2, "开关测试平台超管")
    assert item["updated_at"]
    assert after == _get(c)
    events = [e for e in after["events"] if e["version"] == 2 and e["key"] == KEY]
    assert len(events) == 1
    assert {k: events[0][k] for k in ("enabled_from", "enabled_to", "reason", "actor_name")} == {
        "enabled_from": False, "enabled_to": True, "reason": "已确认小程序服务类目",
        "actor_name": "开关测试平台超管"}
    assert _as_owner(c, "SELECT count(*) FROM farm.platform_setting_events WHERE actor=%s", (user,))[0] == 1
    audit = _as_owner(
        c, "SELECT count(*),min(action),min(object_id),min(actor_id) FROM iot.audit_logs "
           "WHERE object_type='platform_setting' AND trace_id=%s", (command,))
    assert audit == (1, "platform.setting.update", KEY, str(user))
    assert _as_owner(c, f"SELECT {READ_FN}")[0] is True

    # 同一操作编号重放：返回第一次结果，不重复记修改记录 / 审计
    assert _set(c, True, 1, reason="已确认小程序服务类目", command=command) == after
    assert _as_owner(c, "SELECT count(*) FROM farm.platform_setting_events WHERE actor=%s", (user,))[0] == 1
    assert _as_owner(c, "SELECT count(*) FROM iot.audit_logs WHERE object_type='platform_setting' "
                        "AND trace_id=%s", (command,))[0] == 1
    # 同一操作编号换了内容：拒绝
    with pytest.raises(psycopg.Error, match="IDEMPOTENCY_KEY_REUSED"), c.transaction():
        _set(c, True, 1, reason="另一个原因", command=command)

    # 再切回关
    off = _set(c, False, 2, reason="暂时关闭")
    assert (off["items"][0]["enabled"], off["items"][0]["version"]) == (False, 3)
    assert [e["version"] for e in off["events"][:2]] == [3, 2]  # 新在前
    assert _as_owner(c, f"SELECT {READ_FN}")[0] is False


@pytest.mark.parametrize(("enabled", "version", "reason", "code"), [
    (True, 7, "原因", "VERSION_CONFLICT"),
    (False, 1, "原因", "SETTING_UNCHANGED"),
    (True, 1, "   ", "VALIDATION_FAILED"),
    (True, 1, "长" * 201, "VALIDATION_FAILED"),
], ids=["version", "unchanged", "blank-reason", "long-reason"])
def test_rejections(platform_tx, enabled, version, reason, code):
    c, _, _ = platform_tx
    with pytest.raises(psycopg.Error, match=code), c.transaction():
        _set(c, enabled, version, reason=reason)
    assert _get(c)["items"][0]["version"] == 1


def test_unknown_key_and_missing_command(platform_tx):
    c, _, _ = platform_tx
    with pytest.raises(psycopg.Error, match="RESOURCE_NOT_FOUND"), c.transaction():
        c.execute("SELECT admin_rpc.set_platform_setting('nope',true,1,'原因',%s::jsonb)",
                  (json.dumps({"command_id": str(uuid4())}),))
    with pytest.raises(psycopg.Error, match="VALIDATION_FAILED"), c.transaction():
        c.execute("SELECT admin_rpc.set_platform_setting(%s,true,1,'原因','{}'::jsonb)", (KEY,))


def test_non_platform_admin_rejected():
    with _owner_tx() as c:
        user, session = _admin_user(c, "普通后台成员", platform=False)
        _act_as(c, user, session)
        with pytest.raises(psycopg.Error, match="ROLE_FORBIDDEN"), c.transaction():
            _get(c)
        with pytest.raises(psycopg.Error, match="ROLE_FORBIDDEN"), c.transaction():
            _set(c, True, 1)
        c.execute("RESET ROLE")
        assert c.execute(f"SELECT {READ_FN}").fetchone()[0] is False


def test_rollback_then_reapply_restores_default_off():
    with _owner_tx() as c:
        c.execute("UPDATE farm.platform_settings SET enabled=true, version=5 WHERE setting_key=%s", (KEY,))
        c.execute(_strip(DOWN.read_text()))
        c.execute(_strip(DOWN.read_text()))  # 可重复执行
        assert c.execute(
            "SELECT to_regclass('farm.platform_settings'),to_regclass('farm.platform_setting_events'),"
            "to_regprocedure(%s),to_regprocedure(%s),to_regprocedure(%s),"
            "to_regprocedure('admin_rpc.platform_settings_json()'),"
            "to_regprocedure('farm.platform_setting_events_append_only()')",
            (READ_FN, GET_FN, SET_FN),
        ).fetchone() == (None,) * 7
        c.execute(_strip(UP.read_text()))
        c.execute(_strip(UP.read_text()))  # 可重复执行，不覆盖
        assert c.execute("SELECT enabled,version FROM farm.platform_settings").fetchall() == [(False, 1)]
        assert c.execute(f"SELECT {READ_FN}").fetchone()[0] is False


def test_rollback_refused_while_dependent_function_exists():
    with _owner_tx() as c:
        c.execute("CREATE FUNCTION farm.tmp_uses_drug_switch() RETURNS boolean LANGUAGE sql "
                  "AS $$ SELECT farm.pathogen_drug_detail_enabled() $$")
        refused = pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="047 回退被拒绝")
        with refused, c.transaction():
            c.execute(_strip(DOWN.read_text()))
        assert c.execute("SELECT to_regprocedure(%s) IS NOT NULL", (READ_FN,)).fetchone()[0]


def test_events_append_only():
    with _owner_tx() as c:
        user, _ = _admin_user(c, "x", platform=False)
        c.execute("INSERT INTO farm.platform_setting_events"
                  "(setting_key,enabled_from,enabled_to,version,reason,actor) "
                  "VALUES(%s,false,true,2,'r',%s)", (KEY, user))
        with pytest.raises(psycopg.Error, match="APPEND_ONLY"), c.transaction():
            c.execute("UPDATE farm.platform_setting_events SET reason='改' WHERE actor=%s", (user,))
        with pytest.raises(psycopg.Error, match="APPEND_ONLY"), c.transaction():
            c.execute("DELETE FROM farm.platform_setting_events WHERE actor=%s", (user,))
