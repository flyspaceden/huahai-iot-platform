"""保险接收人的预警提醒（第 4 期 Task 2）：通知进程排队与发送。通道全部用替身，不连外网。

前提：本地专用测试库（已执行到 next/075）。规划与发送走真实的 PostgresFarmRepository（多个连接、各自提交），
没法放进单个回滚事务，所以 076/077 没常驻时本模块开始提交执行、结束执行回退，库回到原状。
共享测试库里还有其他用例留下的预警，断言只看本用例自己的预警与人。
"""

import contextlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from test_alert_cases_postgres import add_log, make_alert
from test_alert_delivery_postgres import Fake, deliveries, opened, recipient
from test_alert_settings_postgres import owner
from test_farm_postgres import ORG_PATH, I, clients, database, unit  # noqa: F401
from test_insurers_070_postgres import DSN_FILE, ROOT, _act_as, _add_member, _body, _create, _save_grant

from huahai_iot_admin.security import hash_admin_password
from huahai_iot_farm import alert_delivery, insurer_notify
from huahai_iot_farm.alert_channels import ChannelError
from huahai_iot_farm.local_fixture import LOCAL_PROFILES
from huahai_iot_farm.repository import PostgresFarmRepository
from huahai_iot_farm.service import FarmService

ADMIN = LOCAL_PROFILES["admin"]
ORG = I["organization_id"]
UP = ROOT / "sql/baseline/next/076_insurer_alert_push.sql"
DOWN = ROOT / "sql/baseline/next/rollback/076_insurer_alert_push_down.sql"
UP_077 = ROOT / "sql/baseline/next/077_insurer_display_accounts.sql"
DOWN_077 = ROOT / "sql/baseline/next/rollback/077_insurer_display_accounts_down.sql"
MINI_APPID, OA_APPID, TPL = "wx-mini-ins-test", "wx-oa-ins-test", "tpl-ins-alert"


@pytest.fixture(scope="module", autouse=True)
def migration_076():
    """076、077 没常驻时：模块开始提交执行、结束按 077→076 回退；已常驻（回归一起跑）时不动它们。
    077 改写了 076 的 insurer_alert_finish，所以 077 在时不能再执行 076 正向脚本。"""
    if not DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    dsn = DSN_FILE.read_text().strip()
    with psycopg.connect(dsn, autocommit=True) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        resident = c.execute(
            "SELECT to_regprocedure('farm.insurer_alert_enqueue(uuid,text)') IS NOT NULL"
        ).fetchone()[0]
        sql_077 = "SELECT to_regclass('iam.insurer_display_accounts') IS NOT NULL"
        resident_077 = c.execute(sql_077).fetchone()[0]
        if not resident:
            c.execute(UP.read_text())
        if not resident_077:
            c.execute(UP_077.read_text())
    try:
        yield
    finally:
        with psycopg.connect(dsn, autocommit=True) as c:
            if not resident_077:
                c.execute(DOWN_077.read_text())
            if not resident:
                c.execute(DOWN.read_text())


class InsFake(Fake):
    """养殖公司通道替身 + 保险发送用的 send_to（按 openid 排队出错，记录收到的消息）。"""

    def __init__(self, name, appid, template_id=None, **kw):
        super().__init__(name, **kw)
        self.appid, self.template_id = appid, template_id
        self.sent_to = []

    def send_to(self, openid, message, *, page, client_msg_id=None):
        queue = self.errors.get(openid, [])
        error = queue.pop(0) if queue else None
        if error is not None:
            raise error
        self.sent_to.append({"openid": openid, "message": message, "page": page, "key": client_msg_id})
        return f"{self.name}-ins-{len(self.sent_to)}"


def channels(**kw):
    return {
        "MINIAPP": InsFake("MINIAPP", MINI_APPID, TPL, **kw.get("MINIAPP", {})),
        "WECHAT_OA": InsFake("WECHAT_OA", OA_APPID, **kw.get("WECHAT_OA", {})),
        "SMS": InsFake("SMS", None, **kw.get("SMS", {})),
    }


@pytest.fixture
def service(database, tmp_path):  # noqa: F811
    return FarmService(
        PostgresFarmRepository(database),
        private_storage_root=tmp_path,
        local_test_mode=True,
        load_alert_provider_from_environment=False,
    )


def run(database, fn):  # noqa: F811
    return PostgresFarmRepository(database).run(UUID(ADMIN), UUID(ORG), fn)


def round_(database, service, chans):  # noqa: F811
    """通知进程一轮：规划 → 养殖公司分发 → 保险分发。"""
    now = datetime.now(UTC)
    run(database, lambda tx: alert_delivery.plan(tx, now=now, channels=chans))
    alert_delivery.dispatch(service, {"user_id": ADMIN}, ORG, channels=chans, now=now, limit=1000)
    return insurer_notify.dispatch(service, {"user_id": ADMIN}, ORG, chans, limit=500)


def insurer(unit_id, *, categories=("ALERTS",), bind=True):
    """平台超管建一家保险公司、一个人员、一份授权（只含 unit_id），人员绑定服务号。提交。"""
    name = "保险提醒人" + uuid4().hex[:6]
    openid = "o-ins-" + uuid4().hex[:12]
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        admin = c.execute(
            "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
            "VALUES(%s,'保险提醒超管',%s,'ACTIVE') RETURNING user_id",
            ("ins-notify-" + uuid4().hex[:10], hash_admin_password("local-insurer-" + uuid4().hex)),
        ).fetchone()[0]
        c.execute(
            "INSERT INTO iam.roles(role_code,name) VALUES('PLATFORM_SUPER_ADMIN','平台超级管理员') "
            "ON CONFLICT (role_code) DO NOTHING"
        )
        c.execute(
            "INSERT INTO iam.user_roles(user_id,role_id,valid_from) SELECT %s,role_id,now()-interval "
            "'1 minute' FROM iam.roles WHERE role_code='PLATFORM_SUPER_ADMIN'",
            (admin,),
        )
        session = c.execute(
            "INSERT INTO iam.admin_sessions(session_family_id,user_id,token_hash,csrf_hash,idle_expires_at,"
            "absolute_expires_at,auth_time) VALUES(gen_random_uuid(),%s,%s,%s,now()+interval '1 hour',"
            "now()+interval '1 day',now()) RETURNING session_id",
            (admin, secrets.token_hex(32), secrets.token_hex(32)),
        ).fetchone()[0]
        _act_as(c, admin, session)
        ins = _create(c, "保险提醒" + uuid4().hex[:6])
        member = _add_member(c, ins["insurer_id"], "+86137" + str(uuid4().int)[:8], name)
        grant = _save_grant(
            c, ins["insurer_id"], _body(SimpleNamespace(org=ORG), units=[unit_id], categories=categories)
        )
        c.execute("RESET ROLE")
        if bind:
            c.execute(
                "INSERT INTO farm.insurer_channel_bindings(user_id,channel,appid,external_id,subscribed) "
                "VALUES(%s,'WECHAT_OA',%s,%s,true)",
                (member["user_id"], OA_APPID, openid),
            )
    return SimpleNamespace(
        user_id=member["user_id"],
        name=name,
        openid=openid,
        insurer_id=ins["insurer_id"],
        grant_id=grant["grant_id"],
    )


def ins_rows(alert_id):
    with owner() as c:
        return c.execute(
            "SELECT user_id::text,channel,purpose,status,reason_code,attempts "
            "FROM farm.insurer_alert_deliveries WHERE alert_id=%s ORDER BY user_id,purpose,channel",
            (alert_id,),
        ).fetchall()


def place(unit_id):
    """这个塘的 公司·基地·塘名（按提醒的 20 字规则截过）。"""
    with owner() as c:
        return insurer_notify._place(
            c.execute(
                "SELECT o.name,s.name,u.name FROM farm.production_units u "
                "JOIN iot.stations s ON s.station_id=u.station_id "
                "JOIN iot.organizations o ON o.organization_id=u.organization_id WHERE u.unit_id=%s",
                (unit_id,),
            ).fetchone()
        )


def got(chans, person):
    return [s for s in chans["WECHAT_OA"].sent_to if s["openid"] == person.openid]


def test_open_alert_reaches_insurer_recipient(database, service, clients):  # noqa: F811
    u = unit(clients)
    a1 = insurer(u)
    alert = opened(u, severity="WARNING")
    chans = channels()
    round_(database, service, chans)
    [sent] = got(chans, a1)
    msg = sent["message"]
    assert msg["location"] == place(u)
    assert msg["title"].endswith("预警") and "严重" not in msg["title"]
    assert "（" not in msg["value_text"] and "(" not in msg["value_text"] and msg["value_text"] == "3.2mg/L"
    assert msg["state_text"] == "进行中"
    assert sent["page"].startswith("pages/aiDetection/index?insurer=1")
    assert f"unit_id={u}" in sent["page"] and f"alert_id={alert}" in sent["page"]
    assert sent["key"] is not None
    rows = {(r[1], r[2]): r[3:5] for r in ins_rows(alert)}
    assert rows[("WECHAT_OA", "OPEN")] == ("SENT", None)
    assert rows[("MINIAPP", "OPEN")] == ("SKIPPED", "NOT_BOUND")  # 没用小程序登录过


def test_field_soil_alert_reaches_insurer_as_soil(database, service, clients):  # noqa: F811
    """第 4 期：地块的水质类预警经真实发送链路推成“土壤预警”，数值写指标名、不带“—”。"""
    with owner() as c:
        c.execute("SELECT set_config('farm.organization_id',%s,false)", (ORG,))
        field = str(c.execute(
            "INSERT INTO farm.production_units(organization_id,station_id,group_id,unit_type,name) "
            "SELECT organization_id,station_id,group_id,'FIELD',%s FROM farm.production_units "
            "WHERE unit_id=%s RETURNING unit_id",
            ("测试地块-" + uuid4().hex[:6], unit(clients)),
        ).fetchone()[0])
    a1 = insurer(field)
    alert = opened(field, severity="WARNING", metric=41304, last="4.4", peak="4.3",
                   threshold="低于 4.5（中度及以上酸化，参照 HJ 964-2018）")
    chans = channels()
    round_(database, service, chans)
    [sent] = got(chans, a1)
    assert sent["message"]["title"] == "土壤预警" and sent["message"]["value_text"] == "土壤pH 4.4"
    assert f"unit_id={field}" in sent["page"] and f"alert_id={alert}" in sent["page"]


def test_farm_side_sees_nothing_about_insurer_recipients(database, service, clients):  # noqa: F811
    u = unit(clients)
    farmer = recipient(u)
    a1 = insurer(u)
    alert = opened(u, severity="WARNING")
    round_(database, service, channels())
    assert [r[3] for r in ins_rows(alert) if r[1] == "WECHAT_OA"] == ["SENT"]
    farm_rows = deliveries(alert)
    assert {r["user_id"] for r in farm_rows} == {str(farmer)}
    with owner() as c:
        logs = c.execute(
            "SELECT kind,note,payload::text FROM farm.alert_logs WHERE alert_id=%s", (alert,)
        ).fetchall()
    assert all(a1.user_id not in (p or "") and a1.name not in (n or "") for _, n, p in logs)
    detail = clients["admin"].get(ORG_PATH + f"/alerts/{alert}")
    assert detail.status_code == 200, detail.text
    data = detail.json()["data"]
    for key in ("deliveries", "logs", "no_channel_users"):
        text = json.dumps(data[key], ensure_ascii=False, default=str)
        assert a1.user_id not in text and a1.name not in text, key
    assert {d["user_id"] for d in data["deliveries"]} == {str(farmer)}


def test_recheck_before_send(database, service, clients):  # noqa: F811
    u = unit(clients)
    a1 = insurer(u)
    alert = opened(u, severity="WARNING")
    chans = channels()
    run(database, lambda tx: alert_delivery.plan(tx, now=datetime.now(UTC), channels=chans))
    assert {r[3] for r in ins_rows(alert)} == {"PENDING"}
    with owner() as c:
        c.execute(
            "UPDATE farm.insurer_grants SET status='REVOKED',revoked_at=now() WHERE grant_id=%s",
            (a1.grant_id,),
        )
    assert insurer_notify.dispatch(service, {"user_id": ADMIN}, ORG, chans, limit=500) >= 2
    assert got(chans, a1) == []
    assert {(r[1], r[3], r[4]) for r in ins_rows(alert)} == {
        ("MINIAPP", "SKIPPED", "NO_ACCESS"),
        ("WECHAT_OA", "SKIPPED", "NO_ACCESS"),
    }


def test_recover_goes_to_those_who_got_open(database, service, clients):  # noqa: F811
    u = unit(clients)
    a1 = insurer(u)
    alert = opened(u, severity="WARNING")
    chans = channels()
    round_(database, service, chans)
    assert len(got(chans, a1)) == 1
    b1 = insurer(u)  # 预警开始之后才授权，没收到过新预警提醒
    with owner() as c:
        c.execute("SELECT set_config('farm.organization_id',%s,false)", (ORG,))
        c.execute(
            "UPDATE farm.alerts SET condition='RECOVERED',recovered_at=now() WHERE alert_id=%s", (alert,)
        )
    add_log(alert, "RECOVERED")
    chans = channels()
    round_(database, service, chans)
    [sent] = got(chans, a1)
    assert sent["message"]["state_text"] == "已恢复" and sent["message"]["title"].endswith("已恢复正常")
    assert got(chans, b1) == []
    assert [(r[1], r[2], r[3]) for r in ins_rows(alert) if r[0] == b1.user_id] == []
    assert ("WECHAT_OA", "RECOVER", "SENT") in {
        (r[1], r[2], r[3]) for r in ins_rows(alert) if r[0] == a1.user_id
    }


def test_only_three_purposes_and_water_only(database, service, clients):  # noqa: F811
    u = unit(clients)
    recipient(u)
    a1 = insurer(u)
    # 严重预警挂了 31 分钟、没有 OPENED 记录：规划只会扫出催办和通知主管
    alert = make_alert(u, severity="CRITICAL", opened_ago=timedelta(minutes=31))
    chans = channels()
    round_(database, service, chans)
    purposes = {r["purpose"] for r in deliveries(alert)}
    assert {"REMIND", "MANAGER"} & purposes
    assert ins_rows(alert) == []
    assert all(s["user_id"] != a1.user_id for s in chans["SMS"].sent)
    assert got(chans, a1) == []
    device = make_alert(u, kind="DEVICE", gateway_id=str(uuid4()), threshold=None)
    add_log(device, "OPENED", payload={"kind": "DEVICE", "severity": "WARNING"})
    round_(database, service, chans)
    assert ins_rows(device) == []


def test_failed_send_retries_then_stops(database, service, clients):  # noqa: F811
    u = unit(clients)
    a1 = insurer(u)
    alert = opened(u, severity="WARNING")
    boom = [ChannelError("微信系统繁忙", code="WECHAT_-1", retryable=True) for _ in range(5)]
    chans = channels(WECHAT_OA={"errors": {a1.openid: boom}})
    run(database, lambda tx: alert_delivery.plan(tx, now=datetime.now(UTC), channels=chans))

    def oa_row():
        with owner() as c:
            return c.execute(
                "SELECT status,reason_code,attempts,next_attempt_at>now()+interval '30 seconds' "
                "FROM farm.insurer_alert_deliveries WHERE alert_id=%s AND user_id=%s AND channel='WECHAT_OA'",
                (alert, a1.user_id),
            ).fetchone()

    for attempt in (1, 2, 3):
        insurer_notify.dispatch(service, {"user_id": ADMIN}, ORG, chans, limit=500)
        assert oa_row() == ("FAILED", "WECHAT_-1", attempt, True)
        with owner() as c:  # 跳过 60 秒等待
            c.execute(
                "UPDATE farm.insurer_alert_deliveries SET next_attempt_at=now()-interval '1 second' "
                "WHERE alert_id=%s AND user_id=%s AND channel='WECHAT_OA'",
                (alert, a1.user_id),
            )
    due = run(database, lambda tx: tx.one("SELECT farm.insurer_alert_due(500) AS items", ()))["items"]
    with owner() as c:
        oa_id = str(
            c.execute(
                "SELECT delivery_id FROM farm.insurer_alert_deliveries WHERE alert_id=%s AND "
                "user_id=%s AND channel='WECHAT_OA'",
                (alert, a1.user_id),
            ).fetchone()[0]
        )
    assert oa_id not in {d["delivery_id"] for d in due}
    insurer_notify.dispatch(service, {"user_id": ADMIN}, ORG, chans, limit=500)
    assert oa_row()[:3] == ("FAILED", "WECHAT_-1", 3)
    assert len(chans["WECHAT_OA"].errors[a1.openid]) == 2  # 只试了 3 次
    assert got(chans, a1) == []


def test_farm_delivery_behaviour_unchanged(database, service, clients):  # noqa: F811
    u = unit(clients)
    farmer = recipient(u)
    alert = opened(u, severity="WARNING")
    chans = channels()
    round_(database, service, chans)
    rows = [
        (r["user_id"], r["channel"], r["purpose"], r["seq"], r["status"], r["attempts"])
        for r in deliveries(alert)
    ]
    assert sorted(rows) == [
        (str(farmer), "MINIAPP", "OPEN", 1, "SENT", 1),
        (str(farmer), "WECHAT_OA", "OPEN", 1, "SENT", 1),
    ]
    assert [s["user_id"] for s in chans["MINIAPP"].sent if s["user_id"] == str(farmer)] == [str(farmer)]
    assert ins_rows(alert) == []
    with owner() as c:
        kinds = [
            r[0]
            for r in c.execute(
                "SELECT kind FROM farm.alert_logs WHERE alert_id=%s ORDER BY at,log_id", (alert,)
            ).fetchall()
        ]
    assert kinds.count("NOTIFIED") == 2


def test_unconfigured_channel_is_skipped_others_sent(database, service, clients):  # noqa: F811
    u = unit(clients)
    a1 = insurer(u)
    alert = opened(u, severity="WARNING")
    chans = channels()
    chans["MINIAPP"] = None  # 小程序通道没配置
    round_(database, service, chans)
    assert len(got(chans, a1)) == 1
    rows = {(r[1], r[2]): r[3:5] for r in ins_rows(alert)}
    assert rows[("MINIAPP", "OPEN")] == ("SKIPPED", "NOT_CONFIGURED")
    assert rows[("WECHAT_OA", "OPEN")] == ("SENT", None)


def test_insurer_enqueue_error_does_not_block_farm_plan(database, service, clients, monkeypatch):  # noqa: F811
    u = unit(clients)
    farmer = recipient(u)
    insurer(u)
    alert = opened(u, severity="WARNING")
    monkeypatch.setattr(insurer_notify, "ENQUEUE_SQL", "SELECT farm.insurer_no_such_function(%s,%s) AS n")
    chans = channels()
    round_(database, service, chans)
    assert sorted((r["channel"], r["status"]) for r in deliveries(alert)) == [
        ("MINIAPP", "SENT"),
        ("WECHAT_OA", "SENT"),
    ]
    assert {r["user_id"] for r in deliveries(alert)} == {str(farmer)}
    assert ins_rows(alert) == []


class _SavepointTx:
    """只够 plan_log 用的事务替身：保存点照常进出，排队这一步抛指定的错误。"""

    def __init__(self, error):
        self.error = error
        self.connection = SimpleNamespace(transaction=contextlib.nullcontext)

    def one(self, sql, params):
        raise self.error


@pytest.mark.parametrize("error", [psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected])
def test_serialization_failure_is_not_swallowed(error):
    alert = {"kind": "WATER", "alert_id": str(uuid4())}
    with pytest.raises(error):
        insurer_notify.plan_log(_SavepointTx(error("冲突")), alert, "OPENED")
    # 其他错误照旧只记日志、不拖垮养殖公司的规划
    other = _SavepointTx(psycopg.errors.UndefinedFunction("缺函数"))
    assert insurer_notify.plan_log(other, alert, "OPENED") == 0


def test_unsubscribed_oa_marks_binding_and_stops(database, service, clients):  # noqa: F811
    u = unit(clients)
    a1 = insurer(u)
    alert = opened(u, severity="WARNING")
    gone = [ChannelError("WECHAT_43004", retryable=False) for _ in range(3)]
    chans = channels(WECHAT_OA={"errors": {a1.openid: gone}})
    round_(database, service, chans)
    with owner() as c:
        oa_id, status, reason, attempts, next_at = c.execute(
            "SELECT delivery_id::text,status,reason_code,attempts,next_attempt_at "
            "FROM farm.insurer_alert_deliveries WHERE alert_id=%s AND user_id=%s AND channel='WECHAT_OA'",
            (alert, a1.user_id),
        ).fetchone()
        subscribed = c.execute(
            "SELECT subscribed FROM farm.insurer_channel_bindings WHERE user_id=%s AND channel='WECHAT_OA'",
            (a1.user_id,),
        ).fetchone()[0]
    assert (status, reason, attempts, next_at) == ("FAILED", "WECHAT_43004", 1, None)
    assert subscribed is False
    due = run(database, lambda tx: tx.one("SELECT farm.insurer_alert_due(500) AS items", ()))["items"]
    assert oa_id not in {d["delivery_id"] for d in due}
    insurer_notify.dispatch(service, {"user_id": ADMIN}, ORG, chans, limit=500)
    assert len(chans["WECHAT_OA"].errors[a1.openid]) == 2  # 只发过 1 次


def test_unexpected_send_error_is_not_resent(database, service, clients):  # noqa: F811
    # 通道抛出意外异常：发没发出去不知道，按“结果不明不重发”记 FAILED_FINAL，以后不再取到
    u = unit(clients)
    a1 = insurer(u)
    alert = opened(u, severity="WARNING")
    chans = channels(WECHAT_OA={"errors": {a1.openid: [RuntimeError("连接中途断开") for _ in range(3)]}})
    round_(database, service, chans)
    with owner() as c:
        row = c.execute(
            "SELECT status,reason_code,attempts,next_attempt_at "
            "FROM farm.insurer_alert_deliveries WHERE alert_id=%s AND user_id=%s AND channel='WECHAT_OA'",
            (alert, a1.user_id),
        ).fetchone()
    assert row == ("FAILED", insurer_notify.SEND_UNKNOWN, 1, None)
    insurer_notify.dispatch(service, {"user_id": ADMIN}, ORG, chans, limit=500)
    assert len(chans["WECHAT_OA"].errors[a1.openid]) == 2  # 只发过 1 次


def test_location_keeps_pond_name():
    company, station = "华" * 18, "基" * 6
    row = {
        "purpose": "OPEN",
        "alert": {
            "metric_code": 41206,
            "severity": "WARNING",
            "organization_name": company,
            "station_name": station,
            "unit_name": "3 号塘",
            "last_value": 3.2,
            "opened_at": datetime.now(UTC),
            "unit_id": str(uuid4()),
            "alert_id": str(uuid4()),
        },
    }
    place = insurer_notify.build_message(row)["location"]
    assert len(place) <= 20 and place.endswith("·" + station + "·3 号塘")
    assert place.startswith("华") and place.split("·")[0].endswith("…")
    # 塘名自己超过 20 字时才截塘名
    row["alert"]["unit_name"] = "塘" * 25
    place = insurer_notify.build_message(row)["location"]
    assert place == "塘" * 19 + "…"
