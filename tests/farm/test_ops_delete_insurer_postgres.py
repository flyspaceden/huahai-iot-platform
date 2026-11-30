"""运维脚本 sql/ops/delete_insurer_test_data.sql：删除测试保险公司。
脚本自己提交事务，所以不能在共用测试库里跑：需要一个从快照复制出来的专用库，用环境变量指定：
  HUAHAI_OPS_TEST_DB=<库名，必须以 t_ 开头>          连接参数取 .local/farm-dev/owner-dsn，只把库名换掉
  HUAHAI_OPS_PG_CONTAINER=<容器名>（可选）            本机没有 psql 时经 docker exec 在容器里跑 psql
例：docker exec huahai-release-pg16 psql -U postgres -c "CREATE DATABASE t_insurer_delete TEMPLATE snap_merged_077"
    HUAHAI_OPS_TEST_DB=t_insurer_delete HUAHAI_OPS_PG_CONTAINER=huahai-release-pg16 \
      uv run pytest tests/farm/test_ops_delete_insurer_postgres.py
造数：保险公司甲（新建的人 + 曾在养殖公司已停用的人 + 同时在乙在用的人、授权、大屏幕账号（登录过）、人的保险电脑账号、
服务号绑定、订阅额度、发送记录、微信身份与小程序会话），保险公司乙（不动）。"""

import os
import shutil
import subprocess
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from test_insurers_070_postgres import (
    DSN_FILE,
    ROOT,
    _act_as,
    _add_member,
    _body,
    _cmd,
    _company,
    _create,
    _save_grant,
)

SCRIPT = ROOT / "sql/ops/delete_insurer_test_data.sql"
HASH = "$argon2id$local-ops-delete"
DB = os.environ.get("HUAHAI_OPS_TEST_DB", "")
CONTAINER = os.environ.get("HUAHAI_OPS_PG_CONTAINER", "")


def _dsn():
    if not DB or not DSN_FILE.exists():
        pytest.skip("未指定专用运维测试库 HUAHAI_OPS_TEST_DB")
    assert DB.startswith("t_"), "运维删除测试只能在 t_ 开头的专用复制库上跑"
    params = conninfo_to_dict(DSN_FILE.read_text().strip())
    assert params.get("host") == "127.0.0.1" and str(params.get("port")) not in {"55801", "55859"}
    params["dbname"] = DB
    return make_conninfo(**params)


def _run_script(dsn, insurer, name=None, *extra):
    """name=None 时不传 insurer_name；extra 是额外的 -v 参数（如 "dry_run=1"）。"""
    if CONTAINER:
        cmd = ["docker", "exec", "-i", CONTAINER, "psql", "-U", conninfo_to_dict(dsn)["user"], "-d", DB, "-X", "-q"]
    elif shutil.which("psql"):
        cmd = ["psql", dsn, "-X", "-q"]
    else:
        pytest.skip("没有 psql（可设 HUAHAI_OPS_PG_CONTAINER 经容器执行）")
    args = ["-v", f"insurer_id={insurer}"] + (["-v", f"insurer_name={name}"] if name is not None else [])
    for item in extra:
        args += ["-v", item]
    return subprocess.run(cmd + args + ["-f", "-"], input=SCRIPT.read_text(),
                          capture_output=True, text=True, timeout=120)


def _platform_admin(c):
    """平台超管和他的电脑会话（数据要提交，令牌摘要每次不同；同 070 测试的 _admin_user）。"""
    admin = _one(c, "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
                    "VALUES(%s,'删保险平台超管',%s,'ACTIVE') RETURNING user_id", ("ops-" + uuid4().hex[:12], HASH))
    c.execute("INSERT INTO iam.roles(role_code,name) VALUES('PLATFORM_SUPER_ADMIN','平台超级管理员') "
              "ON CONFLICT (role_code) DO NOTHING")
    c.execute("INSERT INTO iam.user_roles(user_id,role_id,valid_from) SELECT %s,role_id,now()-interval '1 minute' "
              "FROM iam.roles WHERE role_code='PLATFORM_SUPER_ADMIN'", (admin,))
    session = _one(c, "INSERT INTO iam.admin_sessions(session_family_id,user_id,token_hash,csrf_hash,idle_expires_at,"
                      "absolute_expires_at,auth_time) VALUES(gen_random_uuid(),%s,%s,repeat('b',64),"
                      "now()+interval '1 hour',now()+interval '1 day',now()) RETURNING session_id",
                   (admin, uuid4().hex + uuid4().hex))
    return admin, session


def _one(c, sql, params=()):
    return c.execute(sql, params).fetchone()[0]


def _phone():
    return "+86137" + str(uuid4().int)[:8]


def _owner(c):
    c.execute("RESET ROLE")


def _shadow_account(c, person):
    """人的保险电脑账号（同 075 ensure_insurer_shadow_account 建出来的样子）。"""
    phone_hash = uuid4().hex + uuid4().hex
    admin = _one(c, "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
                    "VALUES(%s,'理赔员',%s,'ACTIVE') RETURNING user_id", ("sms_" + phone_hash, HASH))
    c.execute("INSERT INTO iam.user_roles(user_id,role_id,valid_from) SELECT %s,role_id,now() FROM iam.roles "
              "WHERE role_code='VIEWER'", (admin,))
    c.execute("INSERT INTO iam.phone_identities(phone_hash,user_id,password_disabled) VALUES(%s,%s,false)",
              (phone_hash, admin))
    c.execute("UPDATE farm.business_users SET linked_admin_user_id=%s WHERE user_id=%s", (admin, person))
    c.execute("INSERT INTO iam.insurer_screen_accounts(admin_user_id,user_id) VALUES(%s,%s)", (admin, person))
    return admin


def _logged_in(c, admin):
    """这个电脑账号登录过：会话 + 只增不改的会话令牌和登录记录。"""
    token = uuid4().hex + uuid4().hex
    session = _one(c, "INSERT INTO iam.admin_sessions(session_family_id,user_id,token_hash,csrf_hash,idle_expires_at,"
                      "absolute_expires_at,auth_time) VALUES(gen_random_uuid(),%s,%s,repeat('b',64),"
                      "now()+interval '1 hour',now()+interval '1 day',now()) RETURNING session_id", (admin, token))
    c.execute("INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) "
              "VALUES(%s,%s,repeat('b',64),now())", (token, session))
    c.execute("INSERT INTO iam.login_events(user_id,result,reason_code) VALUES(%s,'SUCCESS','LOGIN_OK')", (admin,))


def _mini_app(c, person, org):
    c.execute("SELECT set_config('farm.actor_id',%s,true)", (str(person),))
    c.execute("INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,'wx-ops',%s)", (person, uuid4().hex))
    c.execute("INSERT INTO farm.app_sessions(user_id,scope_kind,token_hash,family_id,expires_at) "
              "VALUES(%s,'IDENTITY',%s,gen_random_uuid(),now()+interval '1 day')", (person, uuid4().hex))
    c.execute("SELECT set_config('farm.actor_id','',true)")


def _farm_counts(c, org):
    return c.execute(
        "SELECT (SELECT count(*) FROM iot.organizations WHERE organization_id=%s),"
        "(SELECT count(*) FROM iot.stations WHERE organization_id=%s),"
        "(SELECT count(*) FROM farm.production_units WHERE organization_id=%s),"
        "(SELECT count(*) FROM farm.alerts WHERE organization_id=%s),"
        "(SELECT count(*) FROM farm.company_memberships WHERE organization_id=%s)",
        (org, org, org, org, org)).fetchone()


@pytest.fixture
def scene():
    dsn = _dsn()
    with psycopg.connect(dsn, autocommit=False) as c:
        c.execute("INSERT INTO iam.roles(role_code,name) VALUES('VIEWER','只读用户') ON CONFLICT (role_code) DO NOTHING")
        farm = _company(c, "删保险养殖")
        admin, session = _platform_admin(c)
        _act_as(c, admin, session)
        ins = _create(c, "测试保险甲" + uuid4().hex[:6])
        other = _create(c, "测试保险乙" + uuid4().hex[:6])
        fresh = _add_member(c, ins["insurer_id"], _phone(), "新理赔员")
        _owner(c)
        # 曾在养殖公司、已全部停用的人（养殖公司那边有历史）
        veteran_phone = _phone()
        veteran = _one(c, "INSERT INTO farm.business_users(display_name,phone) VALUES('老员工',%s) RETURNING user_id",
                       (veteran_phone,))
        c.execute("INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode,status) "
                  "VALUES(%s,%s,'FARMER','ALL_COMPANY','LEFT')", (farm.org, veteran))
        # 在甲已停用、在乙在用的人
        both_phone = _phone()
        _act_as(c, admin, session)
        _add_member(c, ins["insurer_id"], veteran_phone, "老员工")
        both = _add_member(c, ins["insurer_id"], both_phone, "两家人")
        c.execute("SELECT admin_rpc.insurer_member_update(%s,'{\"status\":\"SUSPENDED\"}'::jsonb,%s::jsonb)",
                  (both["insurer_member_id"], _cmd()))
        _add_member(c, other["insurer_id"], both_phone, "两家人")
        grant = _save_grant(c, ins["insurer_id"], _body(farm, units=farm.units[:1], categories=("ALERTS", "DOCUMENTS")))
        other_grant = _save_grant(c, other["insurer_id"], _body(farm, units=farm.units[1:], categories=("ALERTS",)))
        display = _one(c, "SELECT admin_rpc.insurer_display_create(%s,%s,%s,%s,%s::jsonb)",
                       (ins["insurer_id"], "理赔大厅屏", "ops_" + uuid4().hex[:10], HASH, _cmd()))
        _owner(c)
        fresh_user = fresh["user_id"]
        display_admin = _one(c, "SELECT admin_user_id FROM iam.insurer_display_accounts WHERE display_account_id=%s",
                             (display["display_account_id"],))
        display_login = _one(c, "SELECT login_name FROM iam.admin_users WHERE user_id=%s", (display_admin,))
        _logged_in(c, display_admin)
        fresh_admin = _shadow_account(c, fresh_user)
        _logged_in(c, fresh_admin)
        veteran_admin = _shadow_account(c, veteran)
        _mini_app(c, fresh_user, farm.org)
        # 提醒：服务号绑定、订阅额度、一条预警和发送记录
        for person in (fresh_user, both["user_id"]):
            c.execute("INSERT INTO farm.insurer_channel_bindings(user_id,channel,appid,external_id) "
                      "VALUES(%s,'WECHAT_OA','wx-oa-ops',%s)", (person, uuid4().hex))
        c.execute("INSERT INTO farm.insurer_alert_subscriptions(grant_id,user_id,appid,template_id,result,available) "
                  "VALUES(%s,%s,'wx-mini-ops','tpl-ops','accept',2)", (grant["grant_id"], fresh_user))
        c.execute("INSERT INTO farm.insurer_alert_subscriptions(grant_id,user_id,appid,template_id,result,available) "
                  "VALUES(%s,%s,'wx-mini-ops','tpl-ops','accept',2)", (other_grant["grant_id"], both["user_id"]))
        alert = _one(c, "INSERT INTO farm.alerts(organization_id,unit_id,station_id,kind,metric_code,severity,condition,"
                        "peak_value,last_value,threshold_text,opened_at) VALUES(%s,%s,%s,'WATER',41206,'WARNING','ACTIVE',"
                        "2.8,3.2,'低于 4 mg/L',now()-interval '30 minutes') RETURNING alert_id",
                     (farm.org, farm.units[0], farm.station))
        for insurer, person in ((ins["insurer_id"], fresh_user), (other["insurer_id"], both["user_id"])):
            c.execute("INSERT INTO farm.insurer_alert_deliveries(organization_id,alert_id,unit_id,insurer_id,user_id,"
                      "channel,purpose,status) VALUES(%s,%s,%s,%s,%s,'MINIAPP','OPEN','SENT')",
                      (farm.org, alert, farm.units[0], insurer, person))
        c.commit()
        s = SimpleNamespace(dsn=dsn, c=c, farm=farm, admin=admin, session=session, ins=str(ins["insurer_id"]),
                            other=str(other["insurer_id"]), grant=str(grant["grant_id"]), fresh=str(fresh_user),
                            fresh_phone=_one(c, "SELECT phone FROM farm.business_users WHERE user_id=%s", (fresh_user,)),
                            veteran=str(veteran), both=str(both["user_id"]), display_admin=display_admin,
                            display_login=display_login, fresh_admin=fresh_admin, veteran_admin=veteran_admin,
                            name=_one(c, "SELECT name FROM farm.insurers WHERE insurer_id=%s", (ins["insurer_id"],)))
        c.commit()
        yield s


def _suspend(s):
    c = s.c
    version = _one(c, "SELECT version FROM farm.insurers WHERE insurer_id=%s", (s.ins,))
    _act_as(c, s.admin, s.session)
    c.execute("SELECT admin_rpc.insurer_update(%s,'{\"status\":\"SUSPENDED\"}'::jsonb,%s,%s::jsonb)",
              (s.ins, version, _cmd()))
    _owner(c)
    c.commit()


def _snapshot(c, s):
    """甲相关的每一张表的残留行数。"""
    return dict(zip(
        ("insurers", "members", "grants", "grant_units", "grant_stations", "subscriptions", "deliveries",
         "displays", "screen_accounts", "bindings"),
        c.execute(
            "SELECT (SELECT count(*) FROM farm.insurers WHERE insurer_id=%(i)s),"
            "(SELECT count(*) FROM farm.insurer_members WHERE insurer_id=%(i)s),"
            "(SELECT count(*) FROM farm.insurer_grants WHERE insurer_id=%(i)s),"
            "(SELECT count(*) FROM farm.insurer_grant_units WHERE grant_id=%(g)s),"
            "(SELECT count(*) FROM farm.insurer_grant_stations WHERE grant_id=%(g)s),"
            "(SELECT count(*) FROM farm.insurer_alert_subscriptions WHERE grant_id=%(g)s),"
            "(SELECT count(*) FROM farm.insurer_alert_deliveries WHERE insurer_id=%(i)s),"
            "(SELECT count(*) FROM iam.insurer_display_accounts WHERE insurer_id=%(i)s),"
            "(SELECT count(*) FROM iam.insurer_screen_accounts WHERE user_id=%(f)s),"
            "(SELECT count(*) FROM farm.insurer_channel_bindings WHERE user_id=%(f)s)",
            {"i": s.ins, "g": s.grant, "f": s.fresh}).fetchone(), strict=True))


def test_refuses_active_insurer_then_deletes_suspended_one(scene):
    s, c = scene, scene.c
    before_farm = _farm_counts(c, s.farm.org)
    before = _snapshot(c, s)
    assert all(before[k] >= 1 for k in before if k != "grant_stations")

    refused = _run_script(s.dsn, s.ins, s.name)
    assert refused.returncode != 0 and "先在平台后台停用" in refused.stderr
    c.rollback()
    assert _snapshot(c, s) == before

    _suspend(s)
    # 名称二次确认：不传、传错都拒绝；dry_run 只认 0 / 1
    missing = _run_script(s.dsn, s.ins)
    assert missing.returncode != 0 and "缺少参数 insurer_name" in missing.stderr
    wrong = _run_script(s.dsn, s.ins, s.name + "x")
    assert wrong.returncode != 0 and "名称不符" in wrong.stderr
    bad_dry = _run_script(s.dsn, s.ins, s.name, "dry_run=yes")
    assert bad_dry.returncode != 0 and "dry_run 只能是 0 或 1" in bad_dry.stderr
    c.rollback()
    assert _snapshot(c, s) == before
    # 试跑：打印每张表的影响行数，然后整体回滚，库里不变
    states = lambda: c.execute("SELECT array_agg(status||login_name ORDER BY user_id) FROM iam.admin_users "  # noqa: E731
                               "WHERE user_id = ANY(%s)", ([s.display_admin, s.fresh_admin],)).fetchone()[0]
    accounts_before = states()
    trial = _run_script(s.dsn, s.ins, s.name, "dry_run=1")
    assert trial.returncode == 0, trial.stderr
    assert "【试跑" in trial.stderr and "farm.insurer_alert_deliveries      1" in trial.stderr
    assert "iam.admin_users 退役               2" in trial.stderr and "试跑结束" in trial.stdout
    c.rollback()
    assert _snapshot(c, s) == before
    assert states() == accounts_before
    assert _one(c, "SELECT count(*) FROM farm.business_users WHERE user_id=%s", (s.fresh,)) == 1
    assert _one(c, "SELECT count(*) FROM iam.security_audit_events WHERE action='ops.insurer.delete_test_data' "
                   "AND target_hint=%s", (s.ins,)) == 0

    done = _run_script(s.dsn, s.ins, s.name, "dry_run=0")
    assert done.returncode == 0, done.stderr
    c.rollback()

    # 甲相关的表全部无残留
    assert set(_snapshot(c, s).values()) == {0}
    # 新建的人整个删掉（微信身份、小程序会话、人本身），手机号放开
    assert _one(c, "SELECT count(*) FROM farm.business_users WHERE user_id=%s", (s.fresh,)) == 0
    assert _one(c, "SELECT count(*) FROM farm.business_users WHERE phone=%s", (s.fresh_phone,)) == 0
    assert _one(c, "SELECT count(*) FROM farm.wechat_identities WHERE user_id=%s", (s.fresh,)) == 0
    assert _one(c, "SELECT count(*) FROM farm.app_sessions WHERE user_id=%s", (s.fresh,)) == 0
    # 电脑账号（大屏幕账号的、新人的）退役：停用、登录名放开、会话全作废、手机号身份删掉；登录记录保留
    for admin in (s.display_admin, s.fresh_admin):
        status, login = c.execute("SELECT status, login_name FROM iam.admin_users WHERE user_id=%s", (admin,)).fetchone()
        assert status == "DISABLED" and login == "released_" + str(admin).replace("-", "")
        assert _one(c, "SELECT count(*) FROM iam.admin_sessions WHERE user_id=%s AND revoked_at IS NULL", (admin,)) == 0
        assert _one(c, "SELECT count(*) FROM iam.admin_session_tokens t JOIN iam.admin_sessions a USING (session_id) "
                       "WHERE a.user_id=%s AND t.revoked_at IS NULL", (admin,)) == 0
        assert _one(c, "SELECT count(*) FROM iam.phone_identities WHERE user_id=%s", (admin,)) == 0
        assert _one(c, "SELECT count(*) FROM iam.login_events WHERE user_id=%s", (admin,)) == 1
    assert _one(c, "SELECT count(*) FROM iam.admin_users WHERE lower(login_name)=lower(%s)", (s.display_login,)) == 0
    # 养殖公司那边有历史的人保留，不再是保险人员；他的保险电脑账号登记与账号原样
    assert _one(c, "SELECT count(*) FROM farm.business_users WHERE user_id=%s", (s.veteran,)) == 1
    assert _one(c, "SELECT farm.person_is_active_insurer(%s)", (s.veteran,)) is False
    assert _one(c, "SELECT count(*) FROM iam.insurer_screen_accounts WHERE user_id=%s", (s.veteran,)) == 1
    assert _one(c, "SELECT status FROM iam.admin_users WHERE user_id=%s", (s.veteran_admin,)) == "ACTIVE"
    # 乙和在乙在用的人不受影响
    assert _one(c, "SELECT status FROM farm.insurers WHERE insurer_id=%s", (s.other,)) == "ACTIVE"
    assert _one(c, "SELECT count(*) FROM farm.insurer_members WHERE insurer_id=%s AND status='ACTIVE'", (s.other,)) == 1
    assert _one(c, "SELECT count(*) FROM farm.insurer_grants WHERE insurer_id=%s", (s.other,)) == 1
    assert _one(c, "SELECT count(*) FROM farm.insurer_alert_deliveries WHERE insurer_id=%s", (s.other,)) == 1
    assert _one(c, "SELECT count(*) FROM farm.insurer_alert_subscriptions WHERE user_id=%s", (s.both,)) == 1
    assert _one(c, "SELECT count(*) FROM farm.insurer_channel_bindings WHERE user_id=%s", (s.both,)) == 1
    # 养殖公司数据不动
    assert _farm_counts(c, s.farm.org) == before_farm
    # 审计：脚本自己记一条
    assert _one(c, "SELECT count(*) FROM iam.security_audit_events WHERE action='ops.insurer.delete_test_data' "
                   "AND target_hint=%s", (s.ins,)) == 1

    # 再跑一次：保险公司已不存在，拒绝
    again = _run_script(s.dsn, s.ins, s.name)
    assert again.returncode != 0 and "不存在" in again.stderr


def test_self_check_refuses_account_with_platform_role(scene):
    """被删人的保险电脑账号带了平台超管角色：退役前自查不通过，整体回滚，什么都不删。"""
    s, c = scene, scene.c
    _suspend(s)
    c.execute("INSERT INTO iam.user_roles(user_id,role_id,valid_from) SELECT %s,role_id,now()-interval '1 minute' "
              "FROM iam.roles WHERE role_code='PLATFORM_SUPER_ADMIN'", (s.fresh_admin,))
    c.commit()
    before = _snapshot(c, s)
    refused = _run_script(s.dsn, s.ins, s.name)
    assert refused.returncode != 0 and "自查不通过" in refused.stderr and str(s.fresh_admin) in refused.stderr
    c.rollback()
    assert _snapshot(c, s) == before
    assert _one(c, "SELECT count(*) FROM farm.business_users WHERE user_id=%s", (s.fresh,)) == 1
    assert c.execute("SELECT status, login_name FROM iam.admin_users WHERE user_id=%s",
                     (s.fresh_admin,)).fetchone()[0] == "ACTIVE"
    assert _one(c, "SELECT status FROM iam.admin_users WHERE user_id=%s", (s.display_admin,)) == "DISABLED"
    assert _one(c, "SELECT login_name FROM iam.admin_users WHERE user_id=%s", (s.display_admin,)) == s.display_login
