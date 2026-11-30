"""保险预警提醒（SQL 076）：farm.insurer_channel_bindings / insurer_alert_subscriptions / insurer_alert_deliveries
三张平台级表，保险人员自己用的函数，通知进程用的函数，以及 runtime_task_scopes / insurer_member_list 的改动。
前提：本地专用测试库（已执行到 next/073）。每个用例在一个事务内先执行 076（可重复执行）、造数，结束回滚。"""

import json
from contextlib import contextmanager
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
    _person,
    _save_grant,
    _strip,
)

UP = ROOT / "sql/baseline/next/076_insurer_alert_push.sql"
DOWN = ROOT / "sql/baseline/next/rollback/076_insurer_alert_push_down.sql"
DOWN_077 = ROOT / "sql/baseline/next/rollback/077_insurer_display_accounts_down.sql"
TABLES = ("insurer_channel_bindings", "insurer_alert_subscriptions", "insurer_alert_deliveries")
FUNCTIONS = (
    "farm.insurer_my_channels(text,text[])",
    "farm.insurer_set_alert_push(boolean)",
    "farm.insurer_oa_bind(text,text,boolean)",
    "farm.insurer_oa_unbind()",
    "farm.insurer_save_subscription(uuid,text,jsonb)",
    "farm.insurer_alert_enqueue(uuid,text)",
    "farm.insurer_alert_due(integer)",
    "farm.insurer_alert_reserve(uuid,text,text,text)",
    "farm.insurer_alert_finish(uuid,text,text,text)",
)
MINI, OA, TPL = "wx-mini-test", "wx-oa-test", "tpl-alert"
ALERTS = ("ALERTS",)


@contextmanager
def _tx(apply=True):
    if not DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        try:
            if apply:
                # 库里已提交 077：先在本事务里回退它（076 正向在 077 还在时拒绝重跑）
                if c.execute("SELECT to_regclass('iam.insurer_display_accounts') IS NOT NULL").fetchone()[0]:
                    c.execute(_strip(DOWN_077.read_text()))
                c.execute(_strip(UP.read_text()))
            yield c
        finally:
            c.rollback()


def _phone():
    return "+86139" + str(uuid4().int)[:8]


def _owner(c):
    c.execute("RESET ROLE")
    c.execute("SELECT set_config('farm.organization_id','',true),set_config('farm.actor_id','',true)")


def _runtime(c, org=None, actor=None):
    """切到运行账号：公司级（org）或身份级（只有 actor）。"""
    c.execute("RESET ROLE")
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    c.execute("SELECT set_config('farm.organization_id',%s,true),set_config('farm.actor_id',%s,true)",
              (org or "", actor or ""))


def _one(c, sql, params=()):
    return c.execute(sql, params).fetchone()[0]


def _alert(c, farm, unit, *, kind="WATER", condition="ACTIVE", severity="WARNING"):
    """照 test_alert_cases_postgres.make_alert 造一条预警（属主直接插入；设备预警的网关编号不设外键）。"""
    station = _one(c, "SELECT station_id FROM farm.production_units WHERE unit_id=%s", (unit,))
    return str(_one(c, """INSERT INTO farm.alerts(organization_id,unit_id,station_id,kind,metric_code,severity,
 condition,peak_value,last_value,threshold_text,opened_at,recovered_at,gateway_id)
 VALUES(%s,%s,%s,%s,%s,%s,%s,2.8,3.2,'低于 4 mg/L',now()-interval '30 minutes',
 CASE WHEN %s='ACTIVE' THEN NULL ELSE now() END,%s) RETURNING alert_id""",
                    (farm.org, unit, station, kind, 41206 if kind == "WATER" else None, severity, condition,
                     condition, uuid4() if kind == "DEVICE" else None)))


def _enqueue(c, org, alert, purpose="OPEN"):
    _runtime(c, org)
    try:
        return _one(c, "SELECT farm.insurer_alert_enqueue(%s,%s)", (alert, purpose))
    finally:
        _owner(c)


def _rows(c, alert):
    return c.execute("SELECT user_id::text,channel,purpose,status,reason_code FROM farm.insurer_alert_deliveries "
                     "WHERE alert_id=%s ORDER BY user_id,channel,purpose", (alert,)).fetchall()


@pytest.fixture
def scene():
    """平台超管建两家保险公司：甲（两个人，授权 pond_a 含预警）、乙（一个人，授权 pond_a 不含预警）。"""
    with _tx() as c:
        farm = _company(c, "保险提醒养殖")
        admin, session = _admin_user(c, "保险提醒平台超管", platform=True)
        _act_as(c, admin, session)
        ins_a, ins_b = _create(c, "提醒甲" + uuid4().hex[:6]), _create(c, "提醒乙" + uuid4().hex[:6])
        a1 = _add_member(c, ins_a["insurer_id"], _phone())
        a2 = _add_member(c, ins_a["insurer_id"], _phone())
        b1 = _add_member(c, ins_b["insurer_id"], _phone())
        grant_a = _save_grant(c, ins_a["insurer_id"], _body(farm, units=farm.units[:1], categories=ALERTS))
        _save_grant(c, ins_b["insurer_id"], _body(farm, units=farm.units[:1], categories=("READINGS",)))
        _owner(c)
        c.execute("UPDATE farm.insurer_members SET alert_push=false WHERE user_id=%s", (a2["user_id"],))
        ns = dict(c=c, farm=farm, admin=admin, session=session, ins_a=ins_a, ins_b=ins_b, a1=a1, a2=a2, b1=b1,
                  grant_a=grant_a, pond=farm.units[0])
        yield SimpleNamespace(**ns)


def test_enqueue_picks_eligible_people_only(scene):
    c, farm = scene.c, scene.farm
    alert = _alert(c, farm, scene.pond)
    assert _enqueue(c, farm.org, alert) == 2
    assert _rows(c, alert) == [(scene.a1["user_id"], "MINIAPP", "OPEN", "PENDING", None),
                               (scene.a1["user_id"], "WECHAT_OA", "OPEN", "PENDING", None)]

    # 授权没开始 / 已到期 / 已收回 / 保险公司停用 → 0 行（每种情形单独在保存点里试）
    gid = scene.grant_a["grant_id"]
    cases = [
        "UPDATE farm.insurer_grants SET valid_from=now()+interval '1 day',valid_until=now()+interval '2 days' "
        "WHERE grant_id=%(g)s",
        "UPDATE farm.insurer_grants SET valid_from=now()-interval '2 days',valid_until=now()-interval '1 day' "
        "WHERE grant_id=%(g)s",
        "UPDATE farm.insurer_grants SET status='REVOKED',revoked_at=now() WHERE grant_id=%(g)s",
        "UPDATE farm.insurers SET status='SUSPENDED' WHERE insurer_id=%(i)s",
    ]
    for sql in cases:
        with c.transaction(force_rollback=True):
            c.execute(sql, {"g": gid, "i": scene.ins_a["insurer_id"]})
            c.execute("DELETE FROM farm.insurer_alert_deliveries WHERE alert_id=%s", (alert,))
            assert _enqueue(c, farm.org, alert) == 0, sql


def test_enqueue_is_idempotent(scene):
    c = scene.c
    alert = _alert(c, scene.farm, scene.pond)
    assert _enqueue(c, scene.farm.org, alert) == 2
    assert _enqueue(c, scene.farm.org, alert) == 0
    assert len(_rows(c, alert)) == 2


def test_enqueue_ignores_device_alerts_and_other_purposes(scene):
    c = scene.c
    alert = _alert(c, scene.farm, scene.pond)
    for purpose in ("REMIND", "MANAGER", "TEST"):
        assert _enqueue(c, scene.farm.org, alert, purpose) == 0
    device = _alert(c, scene.farm, scene.pond, kind="DEVICE")
    assert _enqueue(c, scene.farm.org, device) == 0
    assert _rows(c, alert) == [] and _rows(c, device) == []


def test_enqueue_refuses_other_company_alert(scene):
    c = scene.c
    other = _company(c, "别家养殖", units=1)
    alert = _alert(c, scene.farm, scene.pond)
    assert _enqueue(c, other.org, alert) == 0
    assert _rows(c, alert) == []
    _runtime(c, other.org)
    assert _one(c, "SELECT farm.insurer_alert_due(50)") == []
    _owner(c)


def _due(c, org):
    _runtime(c, org)
    try:
        return [d["delivery_id"] for d in _one(c, "SELECT farm.insurer_alert_due(50)")]
    finally:
        _owner(c)


def _reserve(c, org, delivery):
    _runtime(c, org)
    try:
        return _one(c, "SELECT farm.insurer_alert_reserve(%s,%s,%s,%s)", (delivery, MINI, OA, TPL))
    finally:
        _owner(c)


def _delivery(c, alert, user, channel, purpose="OPEN"):
    return str(_one(c, "SELECT delivery_id FROM farm.insurer_alert_deliveries WHERE alert_id=%s AND user_id=%s "
                       "AND channel=%s AND purpose=%s", (alert, user, channel, purpose)))


def _status(c, delivery):
    return c.execute("SELECT status,reason_code,attempts FROM farm.insurer_alert_deliveries WHERE delivery_id=%s",
                     (delivery,)).fetchone()


def _as_insurer(c, user, sql, params=()):
    _runtime(c, None, user)
    try:
        return _one(c, sql, params)
    finally:
        _owner(c)


def test_reserve_rechecks_and_reports_reason(scene):
    c, org, user = scene.c, scene.farm.org, scene.a1["user_id"]

    def fresh(**kw):
        alert = _alert(c, scene.farm, scene.pond, **kw)
        assert _enqueue(c, org, alert) == 2
        return alert

    def skipped(change, channel, reason, alert_kw=None):
        with c.transaction(force_rollback=True):
            alert = fresh(**(alert_kw or {}))
            change()
            d = _delivery(c, alert, user, channel)
            assert _reserve(c, org, d) == {"skipped": reason}
            assert _status(c, d)[:2] == ("SKIPPED", reason)

    gid = scene.grant_a["grant_id"]
    skipped(lambda: c.execute("UPDATE farm.insurer_grants SET status='REVOKED',revoked_at=now() WHERE grant_id=%s",
                              (gid,)), "WECHAT_OA", "NO_ACCESS")
    skipped(lambda: c.execute("UPDATE farm.insurer_members SET alert_push=false WHERE user_id=%s", (user,)),
            "WECHAT_OA", "PUSH_OFF")
    skipped(lambda: c.execute("UPDATE farm.insurer_members SET status='SUSPENDED' WHERE user_id=%s", (user,)),
            "WECHAT_OA", "INACTIVE")
    skipped(lambda: c.execute("UPDATE farm.alerts SET condition='RECOVERED',recovered_at=now() "
                              "WHERE organization_id=%s", (org,)), "WECHAT_OA", "ALERT_ENDED")
    skipped(lambda: None, "WECHAT_OA", "NOT_BOUND")
    c.execute("INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,%s,'mini-openid-a1')",
              (user, MINI))
    skipped(lambda: None, "MINIAPP", "NO_CREDIT")

    # 正常：服务号绑定 + 小程序订阅一次额度
    assert _as_insurer(c, user, "SELECT farm.insurer_oa_bind(%s,'oa-openid-a1',true)", (OA,))["oa"]["bound"]
    _as_insurer(c, user, "SELECT farm.insurer_save_subscription(%s,%s,%s::jsonb)",
                (str(uuid4()), MINI, json.dumps({TPL: "accept"})))
    assert _as_insurer(c, user, "SELECT farm.insurer_my_channels(%s,%s)", (MINI, [TPL]))["miniapp_remaining"] == 1
    alert = fresh()
    assert sorted(_due(c, org)) == sorted([_delivery(c, alert, user, "MINIAPP"),
                                           _delivery(c, alert, user, "WECHAT_OA")])
    oa = _reserve(c, org, _delivery(c, alert, user, "WECHAT_OA"))
    assert (oa["channel"], oa["purpose"], oa["to"]) == ("WECHAT_OA", "OPEN", "oa-openid-a1")
    names = c.execute("SELECT o.name,s.name,u.name FROM farm.production_units u JOIN iot.stations s USING(station_id) "
                      "JOIN iot.organizations o ON o.organization_id=u.organization_id WHERE u.unit_id=%s",
                      (scene.pond,)).fetchone()
    assert (oa["alert"]["organization_name"], oa["alert"]["station_name"], oa["alert"]["unit_name"]) == names
    assert oa["alert"]["alert_id"] == alert and "threshold_text" not in oa["alert"]
    mini_id = _delivery(c, alert, user, "MINIAPP")
    mini = _reserve(c, org, mini_id)
    assert (mini["channel"], mini["to"]) == ("MINIAPP", "mini-openid-a1")
    assert _status(c, mini_id) == ("SENDING", None, 1)
    assert _as_insurer(c, user, "SELECT farm.insurer_my_channels(%s,%s)", (MINI, [TPL]))["miniapp_remaining"] == 0
    assert _reserve(c, org, mini_id) is None  # 已在发送中：不再取

    # 小程序失败：额度还回去，60 秒后重试；成功则记 SENT
    oa_id = _delivery(c, alert, user, "WECHAT_OA")
    _runtime(c, org)
    c.execute("SELECT farm.insurer_alert_finish(%s,'FAILED','HTTP_500',NULL)", (mini_id,))
    c.execute("SELECT farm.insurer_alert_finish(%s,'SENT',NULL,'msg-1')", (oa_id,))
    _owner(c)
    assert _status(c, mini_id) == ("FAILED", "HTTP_500", 1)
    assert _as_insurer(c, user, "SELECT farm.insurer_my_channels(%s,%s)", (MINI, [TPL]))["miniapp_remaining"] == 1
    assert _due(c, org) == []  # 还没到 next_attempt_at
    assert _status(c, oa_id)[0] == "SENT"


def test_recover_targets_those_with_sent_open(scene):
    c, org = scene.c, scene.farm.org
    a, b = scene.a1["user_id"], scene.a2["user_id"]
    c.execute("UPDATE farm.insurer_members SET alert_push=true WHERE user_id=%s", (b,))
    alert = _alert(c, scene.farm, scene.pond)
    assert _enqueue(c, org, alert) == 4
    c.execute("UPDATE farm.insurer_alert_deliveries SET status='SENT' WHERE alert_id=%s AND user_id=%s "
              "AND channel='MINIAPP'", (alert, a))
    c.execute("UPDATE farm.insurer_alert_deliveries SET status='SKIPPED' WHERE alert_id=%s AND user_id=%s",
              (alert, b))
    assert _enqueue(c, org, alert, "RECOVER") == 2
    recover = {(u, ch) for u, ch, p, *_ in _rows(c, alert) if p == "RECOVER"}
    assert recover == {(a, "MINIAPP"), (a, "WECHAT_OA")}


def test_binding_and_subscription_are_own_only(scene):
    c = scene.c
    a, b = scene.a1["user_id"], scene.b1["user_id"]
    first = _as_insurer(c, a, "SELECT farm.insurer_oa_bind(%s,'oa-x',true)", (OA,))
    assert first["oa"]["bound"] and first["oa"]["subscribed"]
    assert _as_insurer(c, b, "SELECT farm.insurer_oa_bind(%s,'oa-x',true)", (OA,)) == {"error": "TAKEN"}
    assert c.execute("SELECT user_id::text FROM farm.insurer_channel_bindings WHERE external_id='oa-x'"
                     ).fetchall() == [(a,)]
    assert not _as_insurer(c, b, "SELECT farm.insurer_my_channels(%s,%s)", (MINI, [TPL]))["oa"]["bound"]

    # 开关提醒 / 解绑只动自己的
    assert _as_insurer(c, b, "SELECT farm.insurer_set_alert_push(false)")["alert_push"] is False
    assert _one(c, "SELECT alert_push FROM farm.insurer_members WHERE user_id=%s", (a,)) is True
    assert _as_insurer(c, b, "SELECT farm.insurer_oa_unbind()")["oa"]["bound"] is False
    assert _as_insurer(c, a, "SELECT farm.insurer_my_channels(%s,%s)", (MINI, [TPL]))["oa"]["bound"] is True

    # 同一个 p_grant 重复提交不重复记；reject 不计额度
    grant = str(uuid4())
    for _ in range(2):
        _as_insurer(c, a, "SELECT farm.insurer_save_subscription(%s,%s,%s::jsonb)",
                    (grant, MINI, json.dumps({TPL: "accept", "tpl-other": "reject"})))
    assert _as_insurer(c, a, "SELECT farm.insurer_my_channels(%s,%s)", (MINI, [TPL, "tpl-other"]))[
        "miniapp_remaining"] == 1

    # 养殖公司的人 → RESOURCE_NOT_FOUND
    farmer = _person(c, _phone(), company=scene.farm.org)
    for sql in ("SELECT farm.insurer_my_channels('a',ARRAY['t'])", "SELECT farm.insurer_set_alert_push(true)",
                "SELECT farm.insurer_oa_bind('a','b',true)", "SELECT farm.insurer_oa_unbind()",
                f"SELECT farm.insurer_save_subscription('{uuid4()}','a','{{}}'::jsonb)"):
        with pytest.raises(psycopg.Error, match="RESOURCE_NOT_FOUND"), c.transaction():
            _runtime(c, None, str(farmer))
            c.execute(sql)
        _owner(c)

    # 运行账号直接读三张表 → 权限不足
    for t in TABLES:
        with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
            _runtime(c, scene.farm.org, a)
            c.execute(f"SELECT * FROM farm.{t}")
        _owner(c)

    # 后台人员列表多显示 alert_push / oa_bound
    _act_as(c, scene.admin, scene.session)
    items = _one(c, "SELECT admin_rpc.insurer_member_list(%s)", (scene.ins_a["insurer_id"],))["items"]
    _owner(c)
    flags = {i["user_id"]: (i["alert_push"], i["oa_bound"]) for i in items}
    assert flags == {a: (True, True), scene.a2["user_id"]: (False, False)}


def test_admin_unbind_wechat_drops_oa_binding(scene):
    """平台解除微信绑定（通常是换了微信）：连同这个人的服务号绑定一起删，旧微信不再收提醒；别人的不动。"""
    c = scene.c
    a, a2 = scene.a1["user_id"], scene.a2["user_id"]
    _as_insurer(c, a, "SELECT farm.insurer_oa_bind(%s,'oa-unbind-a',true)", (OA,))
    _as_insurer(c, a2, "SELECT farm.insurer_oa_bind(%s,'oa-unbind-a2',true)", (OA,))
    _act_as(c, scene.admin, scene.session)
    result = _one(c, "SELECT admin_rpc.insurer_member_unbind_wechat(%s,%s::jsonb)",
                  (scene.a1["insurer_member_id"], _cmd()))
    _owner(c)
    assert result["wechat_bound"] is False
    assert c.execute("SELECT user_id::text FROM farm.insurer_channel_bindings WHERE user_id = ANY(%s::uuid[])",
                     ([a, a2],)).fetchall() == [(a2,)]  # a 的没了，a2 的还在


def _in_notifications_scope(c, org):
    c.execute("RESET ROLE")
    c.execute("SET LOCAL SESSION AUTHORIZATION huahai_farm_runtime")  # runtime_task_session 要求会话账号是运行账号
    try:
        after = None
        while True:
            rows = c.execute("SELECT organization_id FROM farm.runtime_task_scopes('notifications',%s,NULL,32)",
                             (after,)).fetchall()
            if any(str(r[0]) == str(org) for r in rows):
                return True
            if len(rows) < 32:
                return False
            after = rows[-1][0]
    finally:
        c.execute("RESET SESSION AUTHORIZATION")


def test_task_scope_sees_due_insurer_deliveries(scene):
    c, farm = scene.c, scene.farm
    c.execute("INSERT INTO farm.site_settings(station_id,organization_id,business_timezone,farm_enabled_at) "
              "VALUES(%s,%s,'Asia/Shanghai',clock_timestamp())", (farm.station, farm.org))
    alert = _alert(c, farm, scene.pond)
    assert not _in_notifications_scope(c, farm.org)  # 普通预警、没有待发的：不进通知任务范围
    assert _enqueue(c, farm.org, alert) == 2
    assert _in_notifications_scope(c, farm.org)
    c.execute("UPDATE farm.insurer_alert_deliveries SET status='FAILED',attempts=3,next_attempt_at=now() "
              "WHERE alert_id=%s", (alert,))
    assert not _in_notifications_scope(c, farm.org)  # 重试用完：不再空跑


def test_stale_sending_is_closed_as_unknown_result(scene):
    """reserve 之后进程崩溃：超过 30 分钟的 SENDING → FAILED / UNKNOWN_RESULT，不再取、不还小程序额度。"""
    c, farm, user = scene.c, scene.farm, scene.a1["user_id"]
    c.execute("INSERT INTO farm.site_settings(station_id,organization_id,business_timezone,farm_enabled_at) "
              "VALUES(%s,%s,'Asia/Shanghai',clock_timestamp())", (farm.station, farm.org))
    c.execute("INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,%s,'mini-openid-a1')", (user, MINI))
    _as_insurer(c, user, "SELECT farm.insurer_save_subscription(%s,%s,%s::jsonb)",
                (str(uuid4()), MINI, json.dumps({TPL: "accept"})))
    alert = _alert(c, farm, scene.pond)
    assert _enqueue(c, farm.org, alert) == 2
    mini_id = _delivery(c, alert, user, "MINIAPP")
    assert _reserve(c, farm.org, mini_id)["channel"] == "MINIAPP"
    c.execute("UPDATE farm.insurer_alert_deliveries SET status='SKIPPED' WHERE alert_id=%s AND channel='WECHAT_OA'",
              (alert,))
    assert not _in_notifications_scope(c, farm.org)  # 刚开始发送：不算待收尾
    c.execute("UPDATE farm.insurer_alert_deliveries SET updated_at=now()-interval '31 minutes' WHERE delivery_id=%s",
              (mini_id,))
    assert _in_notifications_scope(c, farm.org)
    assert _due(c, farm.org) == []
    assert _status(c, mini_id) == ("FAILED", "UNKNOWN_RESULT", 1)
    assert _one(c, "SELECT next_attempt_at FROM farm.insurer_alert_deliveries WHERE delivery_id=%s", (mini_id,)) is None
    assert _as_insurer(c, user, "SELECT farm.insurer_my_channels(%s,%s)", (MINI, [TPL]))["miniapp_remaining"] == 0
    assert _due(c, farm.org) == [] and not _in_notifications_scope(c, farm.org)


def _body_of(c, signature):
    return _one(c, "SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", (signature,))


def _original(path, head):
    text = (ROOT / path).read_text()
    return text[text.index(head):].split("AS $$", 1)[1].split("$$;", 1)[0]


def test_migration_076_requires_074():
    with _tx(apply=False) as c:
        c.execute("SELECT 1")  # 先开事务，下面的 c.transaction() 才是保存点（结束时整体回滚）
        with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="074 尚未执行"):
            with c.transaction():
                c.execute("DROP FUNCTION farm.insurer_person_unbind_wechat(uuid)")
                c.execute(_strip(UP.read_text()))


def test_migration_076_round_trip():
    with _tx() as c:
        c.execute(_strip(DOWN.read_text()))
        c.execute(_strip(DOWN.read_text()))  # 可重复执行
        assert c.execute("SELECT " + ",".join(f"to_regclass('farm.{t}')" for t in TABLES)).fetchone() == (None,) * 3
        assert all(_one(c, "SELECT to_regprocedure(%s)", (f,)) is None for f in FUNCTIONS)
        assert _body_of(c, "farm.runtime_task_scopes(text,uuid,uuid,integer)") == _original(
            "sql/baseline/next/042_koi_alert_defaults_and_summary.sql",
            "CREATE OR REPLACE FUNCTION farm.runtime_task_scopes(")
        assert _body_of(c, "admin_rpc.insurer_member_list(uuid)") == _original(
            "sql/baseline/next/070_insurers.sql", "CREATE OR REPLACE FUNCTION admin_rpc.insurer_member_list(")
        assert _body_of(c, "admin_rpc.insurer_member_unbind_wechat(uuid,jsonb)") == _original(
            "sql/baseline/next/074_insurer_phase2.sql",
            "CREATE OR REPLACE FUNCTION admin_rpc.insurer_member_unbind_wechat(")
        c.execute(_strip(UP.read_text()))
        c.execute(_strip(UP.read_text()))  # 可重复执行
        assert all(_one(c, "SELECT to_regprocedure(%s)", (f,)) is not None for f in FUNCTIONS)
        assert "insurer_alert_deliveries" in _body_of(c, "farm.runtime_task_scopes(text,uuid,uuid,integer)")
        assert "insurer_channel_bindings" in _body_of(c, "admin_rpc.insurer_member_unbind_wechat(uuid,jsonb)")
        assert "revoke_user_sessions" in _body_of(c, "admin_rpc.insurer_member_unbind_wechat(uuid,jsonb)")
        owners = c.execute("SELECT c.relname, pg_get_userbyid(c.relowner) FROM pg_class c "
                           "WHERE c.oid IN (" + ",".join(f"'farm.{t}'::regclass" for t in TABLES) + ")").fetchall()
        assert {o for _, o in owners} == {"huahai_owner"}
        assert not any(_one(c, "SELECT has_table_privilege('huahai_farm_runtime',%s,'SELECT,INSERT,UPDATE,DELETE')",
                            (f"farm.{t}",)) for t in TABLES)
        assert not any(_one(c, "SELECT has_function_privilege('public',%s,'EXECUTE')", (f,)) for f in FUNCTIONS)
        assert all(_one(c, "SELECT prosecdef AND proconfig=ARRAY['search_path=pg_catalog'] FROM pg_proc "
                           "WHERE oid=%s::regprocedure", (f,)) for f in FUNCTIONS)

