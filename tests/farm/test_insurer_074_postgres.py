"""保险公司查看授权（SQL 074）：insurer_can_read_unit 定点查、停用保险人员作废会话、加人撤回待处理加入申请、
后台解除微信绑定。
前提：本地专用测试库（已执行 070–073）。库内用例在一个事务内先执行 074（可重复执行）、造数，结束回滚；
“停用后旧令牌 401”走真实 HTTP，需要库里已提交 074。"""

from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from insurer_scene import as_platform, ins, scene  # noqa: F401
from people_scene import PREFIX, data, error
from test_insurers_070_postgres import (
    _act_as,
    _add_member,
    _admin_user,
    _body,
    _cmd,
    _company,
    _create,
    _person,
    _save_grant,
    _strip,
)

ROOT = Path(__file__).resolve().parents[2]
DSN_FILE = ROOT / ".local/farm-dev/owner-dsn"
UP = ROOT / "sql/baseline/next/074_insurer_phase2.sql"
DOWN = ROOT / "sql/baseline/next/rollback/074_insurer_phase2_down.sql"
UP_075 = ROOT / "sql/baseline/next/075_insurer_screen.sql"
DOWN_075 = ROOT / "sql/baseline/next/rollback/075_insurer_screen_down.sql"
UP_076 = ROOT / "sql/baseline/next/076_insurer_alert_push.sql"
DOWN_077 = ROOT / "sql/baseline/next/rollback/077_insurer_display_accounts_down.sql"
DOWN_076 = ROOT / "sql/baseline/next/rollback/076_insurer_alert_push_down.sql"
DOWN_077 = ROOT / "sql/baseline/next/rollback/077_insurer_display_accounts_down.sql"


@contextmanager
def _owner_tx():
    if not DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        try:
            c.execute(_strip(UP.read_text()))
            yield c
        finally:
            c.rollback()


def _without_later(c):
    """库里已提交 075 / 076 / 077 时，在本事务里先按顺序回退它们（074 回退有顺序守卫），结束随事务回滚。"""
    if c.execute("SELECT to_regclass('iam.insurer_display_accounts')").fetchone()[0]:
        c.execute(_strip(DOWN_077.read_text()))
    if c.execute("SELECT to_regclass('farm.insurer_alert_deliveries')").fetchone()[0]:
        c.execute(_strip(DOWN_076.read_text()))
    if c.execute("SELECT to_regclass('iam.insurer_screen_accounts')").fetchone()[0]:
        c.execute(_strip(DOWN_075.read_text()))


def _owner(c, sql, params=()):
    c.execute("RESET ROLE")
    cursor = c.execute(sql, params)
    return cursor.fetchall() if cursor.description else None


def test_can_read_unit_same_answers_as_before():
    with _owner_tx() as c:
        a = _company(c, "定点甲", units=5)
        whole = _company(c, "定点基地", units=2)
        gone = _company(c, "定点收回", units=1)
        admin, session = _admin_user(c, "定点平台超管", platform=True)
        _act_as(c, admin, session)
        insurer, other = _create(c, "定点I"), _create(c, "定点J")
        person = str(_add_member(c, insurer["insurer_id"], "+8613911120001")["user_id"])
        other_person = str(_add_member(c, other["insurer_id"], "+8613911120002")["user_id"])
        save = lambda who, company, **kw: _save_grant(c, who["insurer_id"], _body(company, **kw))  # noqa: E731
        save(insurer, whole, mode="STATIONS", stations=[whole.station])           # 整个基地
        save(insurer, a, units=[a.units[0], a.units[4]])                        # 指定塘（4 号塘稍后停用）
        save(insurer, a, units=[a.units[1]], valid_from="2099-01-01", valid_until="2099-12-31")  # 未开始
        expired = save(insurer, a, units=[a.units[2]])                            # 已到期
        revoked = save(insurer, gone, units=gone.units)                           # 已收回
        c.execute("SELECT admin_rpc.insurer_grant_revoke(%s,%s,%s::jsonb)",
                  (revoked["grant_id"], revoked["version"], _cmd()))
        save(other, a, units=[a.units[3]])                                        # 保险公司停用
        _owner(c, "UPDATE farm.insurer_grants SET valid_from=now()-interval '10 days', "
                  "valid_until=now()-interval '1 second' WHERE grant_id=%s", (expired["grant_id"],))
        _owner(c, "UPDATE farm.production_units SET status='INACTIVE' WHERE unit_id=%s", (a.units[4],))
        _owner(c, "UPDATE farm.insurers SET status='SUSPENDED' WHERE insurer_id=%s", (other["insurer_id"],))

        units = [*a.units, *whole.units, *gone.units, str(uuid4())]
        contexts = [  # (保险公司, 当前人, 平台超管)
            (insurer["insurer_id"], person, False),
            (other["insurer_id"], other_person, False),
            (insurer["insurer_id"], other_person, False),  # 别家的人借用上下文
            (insurer["insurer_id"], str(uuid4()), True),   # 平台预览
            ("", person, False),
        ]

        def answers():
            c.execute("RESET ROLE")
            c.execute("SET LOCAL ROLE huahai_farm_runtime")
            out = []
            for insurer_id, actor, platform in contexts:
                c.execute(
                    "SELECT set_config('farm.insurer_id',%s,true),set_config('farm.actor_id',%s,true),"
                    "set_config('farm.platform_super_admin',%s,true)",
                    (insurer_id, actor, "true" if platform else "false"),
                )
                out.append([c.execute("SELECT farm.insurer_can_read_unit(%s)", (u,)).fetchone()[0] for u in units])
            c.execute("RESET ROLE")
            return out

        _without_later(c)
        now = answers()
        c.execute(_strip(DOWN.read_text()))  # 回到 072 的写法
        assert "insurer_grant_unit_rows" in _owner(
            c, "SELECT prosrc FROM pg_proc WHERE oid='farm.insurer_can_read_unit(uuid)'::regprocedure")[0][0]
        before = answers()
        assert now == before
        # 只有整个基地的两口塘和指定的 0 号塘能读；平台预览同一结果；别家的人、空上下文都读不到
        expected = [True, False, False, False, False, True, True, False, False]
        assert now[0] == expected and now[3] == expected
        assert not any(now[1]) and not any(now[2]) and not any(now[4])


def test_suspending_member_revokes_sessions(ins):  # noqa: F811
    assert data(ins.client.get(f"{PREFIX}/insurer/me"))["insurer"]["name"] == ins.insurer["name"]
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        # 再给他一个关联的电脑账号（成员影子账号）和一个电脑会话
        admin_user = c.execute(
            "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
            "VALUES(%s,'查勘员','$argon2id$test','ACTIVE') RETURNING user_id",
            ("sms_" + uuid4().hex + uuid4().hex,),
        ).fetchone()[0]
        c.execute("UPDATE farm.business_users SET linked_admin_user_id=%s WHERE user_id=%s", (admin_user, ins.person))
        c.execute(
            "INSERT INTO iam.admin_sessions(session_family_id,user_id,token_hash,csrf_hash,idle_expires_at,"
            "absolute_expires_at,auth_time) VALUES(gen_random_uuid(),%s,%s,repeat('b',64),"
            "now()+interval '1 hour',now()+interval '1 day',now())",
            (admin_user, uuid4().hex + uuid4().hex),
        )
    as_platform(ins, "SELECT admin_rpc.insurer_member_update(%s,'{\"status\":\"SUSPENDED\"}'::jsonb,%s::jsonb)",
                (ins.member["insurer_member_id"], _cmd()))
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        apps = c.execute("SELECT revoked_at IS NOT NULL FROM farm.app_sessions WHERE user_id=%s",
                         (ins.person,)).fetchall()
        computers = c.execute("SELECT revoked_at IS NOT NULL FROM iam.admin_sessions WHERE user_id=%s",
                              (admin_user,)).fetchall()
    assert apps and all(row[0] for row in apps)
    assert computers and all(row[0] for row in computers)
    assert error(ins.client.get(f"{PREFIX}/insurer/me"), 401) == "AUTH_REQUIRED"


def test_adding_member_withdraws_pending_join_requests():
    with _owner_tx() as c:
        first, second = _company(c, "申请甲", units=1), _company(c, "申请乙", units=1)
        user = _person(c, "+8613911120011")
        for company in (first, second):
            c.execute("INSERT INTO farm.company_join_requests(organization_id,user_id) VALUES(%s,%s)",
                      (company.org, user))
        admin, session = _admin_user(c, "申请平台超管", platform=True)
        _act_as(c, admin, session)
        _add_member(c, _create(c, "申请保险")["insurer_id"], "+8613911120011")
        rows = _owner(c, "SELECT status,version FROM farm.company_join_requests WHERE user_id=%s", (user,))
        assert sorted(rows) == [("WITHDRAWN", 2), ("WITHDRAWN", 2)]


def test_unbind_wechat_removes_identity_and_sessions():
    with _owner_tx() as c:
        admin, session = _admin_user(c, "解绑平台超管", platform=True)
        _act_as(c, admin, session)
        member = _add_member(c, _create(c, "解绑保险")["insurer_id"], "+8613911120021")
        user = member["user_id"]
        _owner(c, "INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,'wx-074',%s) "
                  "RETURNING identity_id", (user, "openid-" + uuid4().hex))
        _owner(c, "INSERT INTO farm.app_sessions(user_id,scope_kind,token_hash,family_id,expires_at) "
                  "VALUES(%s,'IDENTITY',%s,gen_random_uuid(),now()+interval '1 hour') RETURNING session_id",
               (user, uuid4().hex + uuid4().hex))
        _act_as(c, admin, session)
        command = _cmd()
        result = c.execute("SELECT admin_rpc.insurer_member_unbind_wechat(%s,%s::jsonb)",
                           (member["insurer_member_id"], command)).fetchone()[0]
        assert result["insurer_member_id"] == member["insurer_member_id"] and result["wechat_bound"] is False
        again = c.execute("SELECT admin_rpc.insurer_member_unbind_wechat(%s,%s::jsonb)",
                          (member["insurer_member_id"], command)).fetchone()[0]
        assert again == result
        assert _owner(c, "SELECT count(*) FROM farm.wechat_identities WHERE user_id=%s", (user,)) == [(0,)]
        assert _owner(c, "SELECT bool_and(revoked_at IS NOT NULL) FROM farm.app_sessions WHERE user_id=%s",
                      (user,)) == [(True,)]
        audit = _owner(c, "SELECT count(*) FROM iot.audit_logs WHERE actor_id=%s AND object_type='insurer_member' "
                          "AND object_id=%s", (str(admin), member["insurer_member_id"]))
        assert audit == [(2,)]  # 加人一条 + 解绑一条（重放不再记）
        _act_as(c, admin, session)
        with pytest.raises(psycopg.Error, match="RESOURCE_NOT_FOUND"), c.transaction():
            c.execute("SELECT admin_rpc.insurer_member_unbind_wechat(%s,%s::jsonb)", (str(uuid4()), _cmd()))


def test_migration_074_round_trip():
    with _owner_tx() as c:
        # 库里已提交 077：先在本事务里回退它（075 正向、074 回退在 077 还在时都拒绝执行）
        if c.execute("SELECT to_regclass('iam.insurer_display_accounts') IS NOT NULL").fetchone()[0]:
            c.execute(_strip(DOWN_077.read_text()))

        def state():
            return c.execute(
                "SELECT to_regprocedure('admin_rpc.insurer_member_unbind_wechat(uuid,jsonb)') IS NOT NULL,"
                "position('insurer_grant_unit_rows' in (SELECT prosrc FROM pg_proc "
                "WHERE oid='farm.insurer_can_read_unit(uuid)'::regprocedure)) > 0"
            ).fetchone()

        assert state() == (True, False)
        # 乱序回退被拒：075 / 076 还在时不能回退 074
        for later in (UP_076, UP_075):
            c.execute(_strip(later.read_text()))
        with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="074 回退被拒绝"):
            with c.transaction():
                c.execute(_strip(DOWN.read_text()))
        _without_later(c)
        c.execute(_strip(DOWN.read_text()))
        c.execute(_strip(DOWN.read_text()))  # 可重复执行
        assert state() == (False, True)
        c.execute(_strip(UP.read_text()))
        c.execute(_strip(UP.read_text()))  # 可重复执行
        assert state() == (True, False)
