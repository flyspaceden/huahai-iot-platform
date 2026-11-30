"""保险公司查看授权第 5 期（SQL 077）：保险公司的大屏幕账号（iam.insurer_display_accounts 与 admin_rpc.insurer_display_*）、
电脑账号的保险身份认出大屏幕账号、农事侧按 farm.admin_id 认它、保险公司停用即退出、列表剩余天数、提醒回写加固。
前提：本地专用测试库（已执行到 next/076）。每个用例在一个事务内先执行 077（去掉 BEGIN/COMMIT，可重复执行）、造数，
结束整体回滚，不把 077 提交进库。"""

import json
from contextlib import contextmanager
from datetime import date, timedelta
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from test_insurers_070_postgres import (
    DSN_FILE,
    ROOT,
    _act_as,
    _add_member,
    _admin_user,
    _body,
    _cmd,
    _company,
    _create,
    _save_grant,
    _strip,
)

UP = ROOT / "sql/baseline/next/077_insurer_display_accounts.sql"
DOWN = ROOT / "sql/baseline/next/rollback/077_insurer_display_accounts_down.sql"
DOWN_076 = ROOT / "sql/baseline/next/rollback/076_insurer_alert_push_down.sql"
DOWN_075 = ROOT / "sql/baseline/next/rollback/075_insurer_screen_down.sql"
DOWN_074 = ROOT / "sql/baseline/next/rollback/074_insurer_phase2_down.sql"
UP_075 = ROOT / "sql/baseline/next/075_insurer_screen.sql"
UP_076 = ROOT / "sql/baseline/next/076_insurer_alert_push.sql"
HASH = "$argon2id$local-077"
MINI, OA, TPL = "wx-mini-077", "wx-oa-077", "tpl-077"


@contextmanager
def _tx(apply=True):
    if not DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        try:
            if apply:
                c.execute(_strip(UP.read_text()))
            c.execute("INSERT INTO iam.roles(role_code,name) VALUES('VIEWER','只读用户') ON CONFLICT (role_code) DO NOTHING")
            yield c
        finally:
            c.rollback()


def _one(c, sql, params=()):
    return c.execute(sql, params).fetchone()[0]


def _owner(c):
    c.execute("RESET ROLE")
    c.execute("SELECT set_config('farm.organization_id','',true),set_config('farm.actor_id','',true),"
              "set_config('farm.admin_id','',true),set_config('farm.insurer_id','',true)")


def _phone():
    return "+86139" + str(uuid4().int)[:8]


def _login():
    return "scr_" + uuid4().hex[:12]


def _pc_session(c, admin_user):
    return _one(c, "INSERT INTO iam.admin_sessions(session_family_id,user_id,token_hash,csrf_hash,idle_expires_at,"
                   "absolute_expires_at,auth_time) VALUES(gen_random_uuid(),%s,%s,repeat('b',64),"
                   "now()+interval '1 hour',now()+interval '1 day',now()) RETURNING session_id",
                (admin_user, uuid4().hex + uuid4().hex))


def _live_sessions(c, admin_user):
    return _one(c, "SELECT count(*) FROM iam.admin_sessions WHERE user_id=%s AND revoked_at IS NULL", (admin_user,))


def _admin_status(c, admin_user):
    return _one(c, "SELECT status FROM iam.admin_users WHERE user_id=%s", (admin_user,))


@pytest.fixture
def scene():
    """平台超管建保险公司甲（一个人、一条含塘 0 的授权）和乙；甲有一个大屏幕账号。"""
    with _tx() as c:
        farm = _company(c, "大屏养殖")
        admin, session = _admin_user(c, "大屏平台超管", platform=True)
        _act_as(c, admin, session)
        ins_a, ins_b = _create(c, "大屏甲" + uuid4().hex[:6]), _create(c, "大屏乙" + uuid4().hex[:6])
        member = _add_member(c, ins_a["insurer_id"], _phone())
        _save_grant(c, ins_a["insurer_id"], _body(farm, units=farm.units[:1], categories=("READINGS", "ALERTS")))
        display = _one(c, "SELECT admin_rpc.insurer_display_create(%s,%s,%s,%s,%s::jsonb)",
                       (ins_a["insurer_id"], " 理赔大厅屏 ", _login(), HASH, _cmd()))
        _owner(c)
        admin_of = _one(c, "SELECT admin_user_id FROM iam.insurer_display_accounts WHERE display_account_id=%s",
                        (display["display_account_id"],))
        yield SimpleNamespace(c=c, farm=farm, admin=admin, session=session, ins_a=ins_a, ins_b=ins_b,
                              member=member, person=str(member["user_id"]), display=display, display_admin=admin_of)


def _rpc(s, sql, params=()):
    _act_as(s.c, s.admin, s.session)
    value = _one(s.c, sql, params)
    _owner(s.c)
    return value


def _display_update(s, patch, version=None):
    if version is None:
        version = _one(s.c, "SELECT version FROM iam.insurer_display_accounts WHERE display_account_id=%s",
                       (s.display["display_account_id"],))
    return _rpc(s, "SELECT admin_rpc.insurer_display_update(%s,%s::jsonb,%s,%s::jsonb)",
                (s.display["display_account_id"], json.dumps(patch), version, _cmd()))


def _insurer_update(s, insurer, patch):
    version = _one(s.c, "SELECT version FROM farm.insurers WHERE insurer_id=%s", (insurer,))
    return _rpc(s, "SELECT admin_rpc.insurer_update(%s,%s::jsonb,%s,%s::jsonb)",
                (insurer, json.dumps(patch), version, _cmd()))


def _identity(c, admin_user):
    c.execute("RESET ROLE")
    c.execute("SET LOCAL ROLE huahai_admin_login")
    try:
        return _one(c, "SELECT admin_rpc.insurer_screen_identity(%s)", (admin_user,))
    finally:
        _owner(c)


def _farm(c, sql, params=(), *, actor="", admin="", insurer=""):
    """农事运行账号：大屏幕账号的电脑会话 = actor 为空、farm.admin_id = 它的电脑账号、farm.insurer_id = 它的保险公司。"""
    c.execute("RESET ROLE")
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    c.execute("SELECT set_config('farm.organization_id','',true),set_config('farm.actor_id',%s,true),"
              "set_config('farm.admin_id',%s,true),set_config('farm.insurer_id',%s,true),"
              "set_config('farm.platform_super_admin','false',true)", (actor, str(admin), insurer))
    try:
        return _one(c, sql, params)
    finally:
        _owner(c)


def test_create_display_account_has_no_company_or_person(scene):
    s, c = scene, scene.c
    d, admin_user = s.display, s.display_admin
    assert {k: d[k] for k in ("insurer_id", "name", "status", "last_login_at", "version")} == {
        "insurer_id": s.ins_a["insurer_id"], "name": "理赔大厅屏", "status": "ACTIVE", "last_login_at": None,
        "version": 1}
    assert d["login_name"].startswith("scr_")
    assert _one(c, "SELECT status FROM iam.admin_users WHERE user_id=%s AND login_name=%s",
                (admin_user, d["login_name"])) == "ACTIVE"
    roles = c.execute("SELECT r.role_code FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=%s",
                      (admin_user,)).fetchall()
    assert roles == [("VIEWER",)]
    for table in ("iam.user_organization_scopes", "iam.user_station_scopes", "iam.function_permission_sets"):
        assert _one(c, f"SELECT count(*) FROM {table} WHERE user_id=%s", (admin_user,)) == 0, table
    assert _one(c, "SELECT count(*) FROM farm.business_users WHERE linked_admin_user_id=%s", (admin_user,)) == 0
    assert _one(c, "SELECT created_by FROM iam.insurer_display_accounts WHERE admin_user_id=%s",
                (admin_user,)) == s.admin
    listed = _rpc(s, "SELECT admin_rpc.insurer_display_list(%s)", (s.ins_a["insurer_id"],))["items"]
    assert [i["display_account_id"] for i in listed] == [d["display_account_id"]]

    # 已有登录名（大小写不同）→ LOGIN_NAME_TAKEN；不合规则 → LOGIN_NAME_INVALID
    taken = "Scr_" + uuid4().hex[:8]
    c.execute("INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) VALUES(%s,'旧账号',%s,'ACTIVE')",
              (taken, HASH))
    _act_as(c, s.admin, s.session)
    for login, code in ((taken.lower(), "LOGIN_NAME_TAKEN"), ("sms_abcd", "LOGIN_NAME_INVALID"),
                        ("AB", "LOGIN_NAME_INVALID")):
        with pytest.raises(psycopg.Error, match=code), c.transaction():
            c.execute("SELECT admin_rpc.insurer_display_create(%s,'屏',%s,%s,%s::jsonb)",
                      (s.ins_a["insurer_id"], login, HASH, _cmd()))
    with pytest.raises(psycopg.Error, match="RESOURCE_NOT_FOUND"), c.transaction():
        c.execute("SELECT admin_rpc.insurer_display_list(%s)", (str(uuid4()),))
    _owner(c)


def test_identity_recognizes_display_account(scene):
    s, c = scene, scene.c
    assert _identity(c, s.display_admin) == {
        "kind": "DISPLAY", "display_name": "理赔大厅屏",
        "insurer": {"insurer_id": s.ins_a["insurer_id"], "name": s.ins_a["name"]}}
    person_admin = _one(c, "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
                           "VALUES(%s,'查勘员',%s,'ACTIVE') RETURNING user_id", ("sms_" + uuid4().hex * 2, HASH))
    c.execute("INSERT INTO iam.insurer_screen_accounts(admin_user_id,user_id) VALUES(%s,%s)", (person_admin, s.person))
    assert _identity(c, person_admin) == {
        "kind": "PERSON", "insurer": {"insurer_id": s.ins_a["insurer_id"], "name": s.ins_a["name"]}}
    assert _identity(c, s.admin) is None

    with c.transaction(force_rollback=True):
        _display_update(s, {"status": "SUSPENDED"})
        assert _identity(c, s.display_admin)["insurer"] is None
    with c.transaction(force_rollback=True):
        _insurer_update(s, s.ins_a["insurer_id"], {"status": "SUSPENDED"})
        assert _identity(c, s.display_admin) == {"kind": "DISPLAY", "display_name": "理赔大厅屏", "insurer": None}


def test_display_account_reads_only_its_insurers_units(scene):
    s, c = scene, scene.c
    mine, other_pond = s.farm.units
    read = "SELECT farm.insurer_can_read_unit(%s)"
    me = dict(admin=s.display_admin, insurer=s.ins_a["insurer_id"])
    assert _farm(c, read, (mine,), **me) is True
    assert _farm(c, read, (other_pond,), **me) is False
    assert _farm(c, read, (mine,), admin=s.display_admin, insurer=s.ins_b["insurer_id"]) is False
    assert _farm(c, read, (mine,), admin=s.admin, insurer=s.ins_a["insurer_id"]) is False  # 不是大屏幕账号

    view = _farm(c, "SELECT farm.insurer_display_view()", admin=s.display_admin)
    own = _farm(c, "SELECT farm.insurer_visible_units()", actor=s.person)
    assert [u["unit_id"] for u in own] == [mine]
    assert view == {"insurer": {"insurer_id": s.ins_a["insurer_id"], "name": s.ins_a["name"],
                                "insurer_member_id": None, "alert_push": False}, "units": own}
    assert _farm(c, "SELECT farm.insurer_display_view()", actor=s.person, admin=s.display_admin) is None
    assert _farm(c, "SELECT farm.insurer_display_view()", admin=s.admin) is None

    _display_update(s, {"status": "SUSPENDED"})
    assert _farm(c, read, (mine,), **me) is False
    assert _farm(c, "SELECT farm.insurer_display_view()", admin=s.display_admin) is None


def test_suspending_insurer_signs_everyone_out(scene):
    s, c = scene, scene.c
    person_admin = _one(c, "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
                           "VALUES(%s,'查勘员',%s,'ACTIVE') RETURNING user_id", ("sms_" + uuid4().hex * 2, HASH))
    c.execute("UPDATE farm.business_users SET linked_admin_user_id=%s WHERE user_id=%s", (person_admin, s.person))
    c.execute("INSERT INTO farm.app_sessions(user_id,scope_kind,token_hash,family_id,expires_at) "
              "VALUES(%s,'IDENTITY',%s,gen_random_uuid(),now()+interval '1 hour')", (s.person, uuid4().hex * 2))
    _pc_session(c, person_admin)
    _pc_session(c, s.display_admin)
    # 登记在 insurer_screen_accounts、但已不是影子账号（不再关联）的电脑账号：也要按登记作废
    stale = _one(c, "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
                    "VALUES(%s,'旧电脑账号',%s,'ACTIVE') RETURNING user_id", (_login(), HASH))
    c.execute("INSERT INTO iam.insurer_screen_accounts(admin_user_id,user_id) VALUES(%s,%s)", (stale, s.person))
    _pc_session(c, stale)

    _insurer_update(s, s.ins_a["insurer_id"], {"status": "SUSPENDED"})
    assert _live_sessions(c, stale) == 0
    assert _one(c, "SELECT count(*) FROM farm.app_sessions WHERE user_id=%s AND revoked_at IS NULL", (s.person,)) == 0
    assert _live_sessions(c, person_admin) == 0 and _live_sessions(c, s.display_admin) == 0
    assert _admin_status(c, s.display_admin) == "DISABLED"
    with pytest.raises(psycopg.Error, match="INSURER_SUSPENDED"), c.transaction():
        _display_update(s, {"status": "ACTIVE"})
    _owner(c)

    _insurer_update(s, s.ins_a["insurer_id"], {"status": "ACTIVE"})
    assert _admin_status(c, s.display_admin) == "ACTIVE"


def test_password_reset_and_suspend_revoke_sessions(scene):
    s, c = scene, scene.c
    _pc_session(c, s.display_admin)
    renamed = _display_update(s, {"name": "二楼屏"})
    assert renamed["name"] == "二楼屏" and renamed["version"] == 2
    assert _live_sessions(c, s.display_admin) == 1  # 只改名不掉线

    reset = _rpc(s, "SELECT admin_rpc.insurer_display_set_password(%s,%s,%s::jsonb)",
                 (s.display["display_account_id"], "$argon2id$new-077", _cmd()))
    assert reset["display_account_id"] == s.display["display_account_id"]
    assert _one(c, "SELECT password_hash FROM iam.admin_users WHERE user_id=%s", (s.display_admin,)) == "$argon2id$new-077"
    assert _live_sessions(c, s.display_admin) == 0

    _pc_session(c, s.display_admin)
    stopped = _display_update(s, {"status": "SUSPENDED"})
    assert stopped["status"] == "SUSPENDED" and _admin_status(c, s.display_admin) == "DISABLED"
    assert _live_sessions(c, s.display_admin) == 0
    assert _display_update(s, {"status": "ACTIVE"})["status"] == "ACTIVE"
    assert _admin_status(c, s.display_admin) == "ACTIVE"


def _delivery(s, channel, unit):
    """给保险公司甲的人造一条正在发送的提醒记录（属主直接插入；同一口塘同一指标只能有一条进行中的预警）。"""
    c = s.c
    station = _one(c, "SELECT station_id FROM farm.production_units WHERE unit_id=%s", (unit,))
    alert = _one(c, "INSERT INTO farm.alerts(organization_id,unit_id,station_id,kind,metric_code,severity,condition,"
                    "peak_value,last_value,threshold_text,opened_at) VALUES(%s,%s,%s,'WATER',41206,'WARNING','ACTIVE',"
                    "2.8,3.2,'低于 4 mg/L',now()-interval '30 minutes') RETURNING alert_id",
                 (s.farm.org, unit, station))
    return _one(c, "INSERT INTO farm.insurer_alert_deliveries(organization_id,alert_id,unit_id,insurer_id,user_id,"
                   "channel,purpose,status,attempts) VALUES(%s,%s,%s,%s,%s,%s,'OPEN','SENDING',1) "
                   "RETURNING delivery_id",
                (s.farm.org, alert, unit, s.ins_a["insurer_id"], s.person, channel))


def _finish(s, delivery, status, reason):
    c = s.c
    c.execute("RESET ROLE")
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    c.execute("SELECT set_config('farm.organization_id',%s,true),set_config('farm.actor_id','',true)", (s.farm.org,))
    try:
        c.execute("SELECT farm.insurer_alert_finish(%s,%s,%s,NULL)", (delivery, status, reason))
        return [d["delivery_id"] for d in _one(c, "SELECT farm.insurer_alert_due(50)")]
    finally:
        _owner(c)


def test_finish_final_and_unsubscribed(scene):
    s, c = scene, scene.c
    final = _delivery(s, "WECHAT_OA", s.farm.units[0])
    assert _finish(s, final, "FAILED_FINAL", "WECHAT_40001") == []
    assert c.execute("SELECT status,reason_code,next_attempt_at FROM farm.insurer_alert_deliveries "
                     "WHERE delivery_id=%s", (final,)).fetchone() == ("FAILED", "WECHAT_40001", None)

    c.execute("INSERT INTO farm.insurer_channel_bindings(user_id,channel,appid,external_id,subscribed,checked_at) "
              "VALUES(%s,'WECHAT_OA',%s,%s,true,now()-interval '1 day')", (s.person, OA, "oa-" + uuid4().hex))
    mini = _delivery(s, "MINIAPP", s.farm.units[1])
    _finish(s, mini, "FAILED", "WECHAT_43004")  # 小程序通道的同一错误码不动服务号绑定
    assert _one(c, "SELECT subscribed FROM farm.insurer_channel_bindings WHERE user_id=%s", (s.person,)) is True
    c.execute("UPDATE farm.alerts SET condition='RECOVERED',recovered_at=now() WHERE unit_id=%s", (s.farm.units[1],))
    gone = _delivery(s, "WECHAT_OA", s.farm.units[1])
    _finish(s, gone, "FAILED", "WECHAT_43004")
    assert c.execute("SELECT subscribed, checked_at > now()-interval '1 minute' FROM farm.insurer_channel_bindings "
                     "WHERE user_id=%s", (s.person,)).fetchone() == (False, True)


def test_list_has_next_expiry_in_days(scene):
    s, c = scene, scene.c
    end = (date.today() + timedelta(days=10)).isoformat()
    _act_as(c, s.admin, s.session)
    saved = _save_grant(c, s.ins_b["insurer_id"], _body(s.farm, units=s.farm.units[1:], valid_until=end))
    items = _one(c, "SELECT admin_rpc.insurer_list()")["items"]
    _owner(c)
    row = next(i for i in items if i["insurer_id"] == s.ins_b["insurer_id"])
    assert row["next_expiry"] == end and row["next_expiry_in_days"] == saved["expires_in_days"]
    assert all("next_expiry_in_days" in i for i in items)
    # 修改、新建返回的是同一份 Insurer
    updated = _insurer_update(s, s.ins_b["insurer_id"], {"note": "改备注"})
    assert updated["next_expiry_in_days"] == saved["expires_in_days"]
    _act_as(c, s.admin, s.session)
    created = _create(c, "新保险" + uuid4().hex[:6])
    _owner(c)
    assert "next_expiry_in_days" in created and created["next_expiry_in_days"] is None


MANAGED = "HUAI_REASON:INSURER_MANAGED_ACCOUNT"


def _act_with(c, user, session, action):
    """平台超管再带上一项后台能力（通用账号管理函数开头 iam.require_capability 要它）。"""
    _act_as(c, user, session)
    c.execute("RESET ROLE")
    c.execute("INSERT INTO iam.request_capabilities(backend_pid,transaction_id,action,actor_id,session_id) "
              "VALUES(pg_backend_pid(),txid_current(),%s,%s,%s)", (action, user, session))
    c.execute("SET LOCAL ROLE huahai_admin_login")


def _db_error(c, sql, params):
    """在保存点里调一次，返回数据库报的错（没报错返回 None）。"""
    try:
        with c.transaction():
            c.execute(sql, params)
    except psycopg.Error as error:
        return str(error)
    return None


def test_account_management_cannot_touch_insurer_accounts(scene):
    """通用账号管理（改名改状态、申请改角色 / 范围、功能权限、应用申请）对保险公司管的电脑账号一律
    INSURER_MANAGED_ACCOUNT；人的账号（075 登记）同样挡；普通账号照常走原函数。"""
    s, c = scene, scene.c
    def account(name):
        return _one(c, "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
                       "VALUES(%s,%s,%s,'ACTIVE') RETURNING user_id", (_login(), name, HASH))

    person_pc, plain = account("保险人员电脑账号"), account("普通账号")
    c.execute("INSERT INTO iam.insurer_screen_accounts(admin_user_id,user_id) VALUES(%s,%s)", (person_pc, s.person))
    hour = "now()+interval '1 hour'"
    calls = (
        ("iam.user.update", "SELECT admin_rpc.update_admin_user(%s,1,'改个名',NULL,%s::jsonb)",
         lambda u: (u, _cmd())),
        ("iam.role.assign", "SELECT admin_rpc.create_user_role_change_request(%s,'VIEWER','{}','{}',NULL,'试',1,"
                            + hour + ",%s::jsonb)", lambda u: (u, _cmd())),
        ("iam.role.assign", "SELECT admin_rpc.create_user_access_change_request(%s,'GRANT','VIEWER','{}','{}',"
                            "NULL,'试',1," + hour + ",%s::jsonb)", lambda u: (u, _cmd())),
        ("function.permissions.manage", "SELECT admin_rpc.set_function_permissions(%s,%s,0,'[]'::jsonb,'ADMIN',"
                                        "'试',gen_random_uuid())", lambda u: (u, s.farm.org)),
    )
    for action, sql, params in calls:
        for target in (s.display_admin, person_pc):
            _act_with(c, s.admin, s.session, action)
            error = _db_error(c, sql, params(target))
            _owner(c)
            assert error is not None and MANAGED in error, (sql, target, error)
        _act_with(c, s.admin, s.session, action)
        error = _db_error(c, sql, params(plain))
        _owner(c)
        assert error is None or MANAGED not in error, (sql, error)
    # 已有的、指向保险账号的申请单：应用时同样挡
    request = _one(c, "INSERT INTO iam.change_requests(action,object_type,object_id,payload,payload_hash,"
                      "base_version,scope_hash,evidence_hash,approval_policy,expires_at,created_by,"
                      "intended_applier_id) VALUES('iam.role.assign','admin_user',%s,'{}'::jsonb,repeat('a',64),1,"
                      "repeat('a',64),repeat('a',64),'{\"required_approvals\":1}'::jsonb,now()+interval '1 hour',"
                      "%s,%s) RETURNING request_id", (str(s.display_admin), s.admin, plain))
    _act_with(c, s.admin, s.session, "iam.role.assign")
    error = _db_error(c, "SELECT admin_rpc.apply_user_role_change_request(%s,%s,repeat('a',64),now(),%s::jsonb)",
                      (request, s.admin, _cmd()))
    _owner(c)
    assert error is not None and MANAGED in error, error
    # 收回角色 / 换范围申请（iam.access.maintain / admin_user_access，object_id 同样是账号）：应用时同样挡
    access = _one(c, "INSERT INTO iam.change_requests(action,object_type,object_id,payload,payload_hash,"
                     "base_version,scope_hash,evidence_hash,approval_policy,expires_at,created_by,"
                     "intended_applier_id) VALUES('iam.access.maintain','admin_user_access',%s,"
                     "'{\"operation\":\"REPLACE_SCOPES\"}'::jsonb,repeat('a',64),1,repeat('a',64),repeat('a',64),"
                     "'{\"required_approvals\":1}'::jsonb,now()+interval '1 hour',%s,%s) RETURNING request_id",
                  (str(person_pc), s.admin, plain))
    _act_with(c, s.admin, s.session, "iam.role.assign")
    error = _db_error(c, "SELECT admin_rpc.apply_user_role_change_request(%s,%s,repeat('a',64),now(),%s::jsonb)",
                      (access, s.admin, _cmd()))
    _owner(c)
    assert error is not None and MANAGED in error, error
    # 后台不能绕过外面这一层直接调原函数；保险账号状态没被动过
    assert _one(c, "SELECT has_function_privilege('huahai_admin_login',"
                   "'admin_rpc.update_admin_user_before_077(uuid,bigint,text,text,jsonb)','EXECUTE')") is False
    assert _admin_status(c, s.display_admin) == "ACTIVE"


def test_migration_077_round_trip():
    with _tx() as c:
        admin, session = _admin_user(c, "往返平台超管", platform=True)
        _act_as(c, admin, session)
        insurer = _create(c, "往返保险" + uuid4().hex[:6])
        display = _one(c, "SELECT admin_rpc.insurer_display_create(%s,'屏',%s,%s,%s::jsonb)",
                       (insurer["insurer_id"], _login(), HASH, _cmd()))
        _owner(c)
        account = _one(c, "SELECT admin_user_id FROM iam.insurer_display_accounts WHERE display_account_id=%s",
                       (display["display_account_id"],))
        _pc_session(c, account)

        # 乱序被拒：077 还在时不能回退 076 / 075 / 074，也不能重跑 075 / 076
        for script, message in ((DOWN_076, "076 回退被拒绝"), (DOWN_075, "075 回退被拒绝：077"),
                                (DOWN_074, "074 回退被拒绝：077"), (UP_075, "075 被拒绝：077 已执行"),
                                (UP_076, "076 被拒绝：077 已执行")):
            with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match=message), c.transaction():
                if script is DOWN_074:  # 074 回退先查 075 / 076：本保存点里先拿掉它们的标记表，只留 077
                    c.execute("ALTER TABLE iam.insurer_screen_accounts RENAME TO insurer_screen_accounts_x")
                    c.execute("ALTER TABLE farm.insurer_alert_deliveries RENAME TO insurer_alert_deliveries_x")
                c.execute(_strip(script.read_text()))

        # 通用账号管理五个函数：回退后原函数（原文、属主）改回原名，后台又能直接调
        wrapped = {
            "update_admin_user": "uuid,bigint,text,text,jsonb",
            "create_user_role_change_request": "uuid,text,uuid[],uuid[],timestamptz,text,bigint,timestamptz,jsonb",
            "create_user_access_change_request":
                "uuid,text,text,uuid[],uuid[],timestamptz,text,bigint,timestamptz,jsonb",
            "apply_user_role_change_request": "uuid,uuid,character,timestamptz,jsonb",
            "set_function_permissions": "uuid,uuid,bigint,jsonb,text,text,uuid",
        }
        originals = {name: _one(c, "SELECT (prosrc, proowner) FROM pg_proc WHERE oid=%s::regprocedure",
                                (f"admin_rpc.{name}_before_077({args})",)) for name, args in wrapped.items()}

        c.execute(_strip(DOWN.read_text()))
        c.execute(_strip(DOWN.read_text()))  # 可重复执行
        for name, args in wrapped.items():
            assert _one(c, "SELECT to_regprocedure(%s)", (f"admin_rpc.{name}_before_077({args})",)) is None
            restored = f"admin_rpc.{name}({args})"
            assert _one(c, "SELECT (prosrc, proowner) FROM pg_proc WHERE oid=%s::regprocedure",
                        (restored,)) == originals[name], name
            assert _one(c, "SELECT has_function_privilege('huahai_admin_login',%s,'EXECUTE')", (restored,)), name
        assert _one(c, "SELECT to_regprocedure('admin_rpc.insurer_managed_account(uuid)')") is None
        assert _one(c, "SELECT to_regclass('iam.insurer_display_accounts')") is None
        assert _admin_status(c, account) == "DISABLED" and _live_sessions(c, account) == 0
        for f in ("admin_rpc.insurer_display_list(uuid)", "farm.insurer_display_view()"):
            assert _one(c, "SELECT to_regprocedure(%s)", (f,)) is None
        for signature, path in (
            ("admin_rpc.insurer_screen_identity(uuid)", "075_insurer_screen.sql"),
            ("farm.insurer_can_read_unit(uuid)", "075_insurer_screen.sql"),
            ("admin_rpc.insurer_update(uuid,jsonb,bigint,jsonb)", "070_insurers.sql"),
            ("admin_rpc.insurer_json(uuid)", "070_insurers.sql"),
            ("farm.insurer_alert_finish(uuid,text,text,text)", "076_insurer_alert_push.sql"),
        ):
            text = (ROOT / "sql/baseline/next" / path).read_text()
            head = "CREATE OR REPLACE FUNCTION " + signature.split("(")[0] + "("
            original = text[text.index(head):].split("AS $$", 1)[1].split("$$;", 1)[0]
            assert _one(c, "SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", (signature,)) == original, signature

        c.execute(_strip(UP.read_text()))
        c.execute(_strip(UP.read_text()))  # 可重复执行
        assert _one(c, "SELECT to_regclass('iam.insurer_display_accounts')") is not None

        # 076 缺失时执行 077 → 报错
        with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="076 尚未执行"), c.transaction():
            c.execute(_strip(DOWN.read_text()))
            c.execute(_strip(DOWN_076.read_text()))
            c.execute(_strip(UP.read_text()))
        # 075 缺失时（074、076 都在）执行 077 → 报“075 尚未执行”，而不是晦涩的“表不存在”
        with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="075 尚未执行"), c.transaction():
            c.execute(_strip(DOWN.read_text()))
            c.execute("ALTER TABLE iam.insurer_screen_accounts RENAME TO insurer_screen_accounts_x")
            c.execute(_strip(UP.read_text()))


def test_rollbacks_refuse_when_executor_cannot_bypass_rls(scene):
    """077、075 回退在执行者绕不过 iam.admin_users 的行级安全时（停用静默改 0 行）中止，而不是删表放过。"""
    s, c = scene, scene.c
    c.execute("RESET ROLE")
    limited = "huahai_rollback_probe_" + uuid4().hex[:8]
    c.execute(f"CREATE ROLE {limited} NOSUPERUSER NOBYPASSRLS")
    c.execute(f"GRANT huahai_owner, huahai_admin_rpc_owner, huahai_admin_data_rpc_owner TO {limited}")
    c.execute(f"GRANT USAGE, CREATE ON SCHEMA admin_rpc, iam, farm TO {limited}")
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="077 回退被拒绝：有大屏幕账号没能停用"), \
            c.transaction():
        c.execute(f"SET LOCAL ROLE {limited}")
        c.execute(_strip(DOWN.read_text()))
    _owner(c)
    assert _admin_status(c, s.display_admin) == "ACTIVE"

    # 075：先以能绕过的身份回退 077，再登记一个在用的保险人员电脑账号
    c.execute(_strip(DOWN.read_text()))
    person_pc = _one(c, "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
                        "VALUES(%s,'人',%s,'ACTIVE') RETURNING user_id", (_login(), HASH))
    c.execute("INSERT INTO iam.insurer_screen_accounts(admin_user_id,user_id) VALUES(%s,%s)", (person_pc, s.person))
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="075 回退被拒绝：有保险电脑账号没能停用"), \
            c.transaction():
        c.execute(f"SET LOCAL ROLE {limited}")
        c.execute(_strip(DOWN_075.read_text()))
    _owner(c)
    assert _admin_status(c, person_pc) == "ACTIVE"
