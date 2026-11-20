"""预警通知：规划（谁、哪个通道）与分发（重试、写回、测试提醒）。通道全部用替身，不连外网。

共享测试库里还有其他用例留下的预警，规划/分发是全公司范围的，所以断言只看本用例自己的预警与人。
"""

import uuid
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from test_alert_cases_postgres import add_log, make_alert
from test_alert_settings_postgres import configurer, new_member, owner  # noqa: F401
from test_farm_postgres import ORG_PATH, PREFIX, I, clients, command, database, unit  # noqa: F401

from huahai_iot_farm import alert_cases, alert_delivery
from huahai_iot_farm import models as m
from huahai_iot_farm.alert_channels import ChannelError, ChannelUnavailable, SmsChannel, sms_sent_today
from huahai_iot_farm.local_fixture import LOCAL_PROFILES
from huahai_iot_farm.repository import FarmError, PostgresFarmRepository
from huahai_iot_farm.service import FarmService

ADMIN = LOCAL_PROFILES["admin"]
T0 = datetime.now(UTC).replace(microsecond=0)


class Fake:
    """通道替身：unavailable/reserve_fail 按人给原因；errors 按人排队（None = 成功）。"""

    def __init__(self, name, *, unavailable=None, reserve_fail=None, errors=None):
        self.name = name
        self.unavailable, self.reserve_fail = unavailable or {}, reserve_fail or {}
        self.errors = {k: list(v) for k, v in (errors or {}).items()}
        self.sent, self.released = [], []

    def remaining(self, tx, user_id):
        return 0

    def available(self, tx, user_id, *, now=None):
        reason = self.unavailable.get(str(user_id))
        return reason is None, reason

    def reserve(self, tx, user_id, *, now=None):
        assert str(tx.actor) == str(user_id), "发送前必须在收件人本人的事务里占用"
        if str(user_id) in self.reserve_fail:
            raise ChannelUnavailable(self.reserve_fail[str(user_id)])
        return {"user_id": str(user_id)}

    def send(self, target, message, *, key=None):
        queue = self.errors.get(target["user_id"], [])
        error = queue.pop(0) if queue else None
        if error is not None:
            raise error
        self.sent.append({"user_id": target["user_id"], "message": message, "key": key})
        return {"provider_message_id": f"{self.name}-{len(self.sent)}"}

    def release(self, tx, target, error):
        self.released.append((target["user_id"], error.code))


def fakes(**kw):
    return {name: Fake(name, **kw.get(name, {})) for name in ("MINIAPP", "WECHAT_OA", "SMS")}


def run(database, user, fn):  # noqa: F811
    return PostgresFarmRepository(database).run(UUID(str(user)), UUID(I["organization_id"]), fn)


def plan(database, now, channels):  # noqa: F811
    return run(database, ADMIN, lambda tx: alert_delivery.plan(tx, now=now, channels=channels))


@pytest.fixture
def service(database, tmp_path):  # noqa: F811
    return FarmService(
        PostgresFarmRepository(database),
        private_storage_root=tmp_path,
        local_test_mode=True,
        load_alert_provider_from_environment=False,
    )


def dispatch(service, now, channels):  # noqa: F811
    return alert_delivery.dispatch(
        service, {"user_id": ADMIN}, I["organization_id"], channels=channels, now=now, limit=1000
    )


def deliveries(alert_id):
    with owner() as c:
        c.execute("SELECT set_config('farm.organization_id',%s,false)", (I["organization_id"],))
        rows = c.execute(
            "SELECT user_id::text,channel,purpose,seq,status,reason,attempts,next_attempt_at "
            "FROM farm.alert_deliveries WHERE alert_id=%s ORDER BY created_at,purpose,channel",
            (alert_id,),
        ).fetchall()
    keys = ("user_id", "channel", "purpose", "seq", "status", "reason", "attempts", "next_attempt_at")
    return [dict(zip(keys, r, strict=True)) for r in rows]


def alert_row(alert_id):
    with owner() as c:
        c.execute("SELECT set_config('farm.organization_id',%s,false)", (I["organization_id"],))
        cur = c.execute(
            "SELECT remind_count,last_remind_at,notified_manager_at,handling FROM farm.alerts"
            " WHERE alert_id=%s",
            (alert_id,),
        )
        return dict(zip([d.name for d in cur.description], cur.fetchone(), strict=True))


def logs(alert_id, kinds=None):
    with owner() as c:
        c.execute("SELECT set_config('farm.organization_id',%s,false)", (I["organization_id"],))
        rows = c.execute(
            "SELECT kind,planned_at,payload FROM farm.alert_logs WHERE alert_id=%s ORDER BY at,log_id",
            (alert_id,),
        ).fetchall()
    return [r for r in rows if kinds is None or r[0] in kinds]


def recipient(unit_id):
    """新成员，只授权这口塘，并被手动加为这口塘的接收人。"""
    user_id = new_member(unit_id)
    with owner() as c:
        c.execute(
            "INSERT INTO farm.alert_recipients(organization_id,unit_id,user_id,source,created_by) "
            "VALUES(%s,%s,%s,'MANUAL',%s)",
            (I["organization_id"], unit_id, user_id, ADMIN),
        )
    return user_id


def opened(unit_id, severity="CRITICAL", opened_ago=timedelta(minutes=1), **kw):
    a = make_alert(unit_id, severity=severity, opened_ago=opened_ago, **kw)
    add_log(a, "OPENED", payload={"kind": "WATER", "severity": severity, "metric_code": 41206})
    return a


def mine(rows, people):
    return sorted(
        (r["user_id"], r["channel"], r["purpose"], r["seq"], r["status"])
        for r in rows
        if r["user_id"] in {str(p) for p in people}
    )


def test_open_critical_plans_three_channels(database, clients):  # noqa: F811
    u = unit(clients)
    r1 = recipient(u)
    a = opened(u)
    add_log(a, "NOTE", note="数据中断，最后读数 10:20", payload={"reason": "DATA_INTERRUPTED"})
    created = plan(database, T0, fakes())
    assert created >= 3
    assert mine(deliveries(a), [r1]) == sorted(
        (r1, ch, "OPEN", 1, "PENDING") for ch in ("MINIAPP", "WECHAT_OA", "SMS")
    )
    assert {r["user_id"] for r in deliveries(a)} == {r1}  # 有接收人时不发给公司负责人
    assert all(row[1] is not None for row in logs(a))  # NOTE 也被标记为已规划，不会反复扫描
    assert alert_row(a)["last_remind_at"] == T0  # 严重级开始 = 第一次提醒，30 分钟后再提醒
    plan(database, T0 + timedelta(seconds=30), fakes())
    assert len(deliveries(a)) == 3  # 再规划不重复


def test_warning_no_sms(database, clients):  # noqa: F811
    u = unit(clients)
    r1 = recipient(u)
    a = opened(u, severity="WARNING")
    plan(database, T0, {"MINIAPP": Fake("MINIAPP")})
    rows = deliveries(a)
    assert mine(rows, [r1]) == [
        (r1, "MINIAPP", "OPEN", 1, "PENDING"),
        (r1, "WECHAT_OA", "OPEN", 1, "SKIPPED"),
    ]
    assert next(r for r in rows if r["channel"] == "WECHAT_OA")["reason"] == "服务号未配置"
    assert alert_row(a)["last_remind_at"] is None
    # 预警级不重复提醒、不升级到管理者
    plan(database, T0 + timedelta(hours=2), fakes())
    assert len(deliveries(a)) == 2
    # 升级为严重：三通道（含短信）重新通知
    with owner() as c:
        c.execute("UPDATE farm.alerts SET severity='CRITICAL',revision=revision+1 WHERE alert_id=%s", (a,))
    add_log(a, "ESCALATED", payload={"kind": "WATER", "from": "WARNING", "severity": "CRITICAL"})
    plan(database, T0 + timedelta(hours=2, minutes=1), fakes())
    escalate = [r for r in deliveries(a) if r["purpose"] == "ESCALATE"]
    assert sorted(r["channel"] for r in escalate) == ["MINIAPP", "SMS", "WECHAT_OA"]


def test_remind_every_30min_max_3(database, clients, configurer):  # noqa: F811
    u = unit(clients)
    r1 = recipient(u)
    a = opened(u)
    plan(database, T0, fakes())
    plan(database, T0 + timedelta(minutes=29), fakes())
    assert not [r for r in deliveries(a) if r["purpose"] == "REMIND"]
    for n, minutes in enumerate((30, 60, 90), start=1):
        plan(database, T0 + timedelta(minutes=minutes), fakes())
        reminds = [r for r in deliveries(a) if r["purpose"] == "REMIND" and r["user_id"] == r1]
        assert sorted((r["seq"], r["channel"]) for r in reminds if r["seq"] == n) == [
            (n, "MINIAPP"),
            (n, "WECHAT_OA"),  # 提醒不发短信（同一预警同一人短信至多 1 条）
        ]
        assert alert_row(a)["remind_count"] == n
    plan(database, T0 + timedelta(minutes=150), fakes())
    assert max(r["seq"] for r in deliveries(a) if r["purpose"] == "REMIND") == 3
    assert [r for r in deliveries(a) if r["channel"] == "SMS" and r["user_id"] == r1][0]["purpose"] == "OPEN"


def test_stop_reminding_after_claim(database, clients, configurer, service):  # noqa: F811
    u = unit(clients)
    r1 = recipient(u)
    a = opened(u)
    plan(database, T0, fakes())
    plan(database, T0 + timedelta(minutes=31), fakes())  # 第 1 次提醒 + 管理者（还没人认领）
    pending = [r for r in deliveries(a) if r["purpose"] in {"REMIND", "MANAGER"}]
    assert pending and all(r["status"] == "PENDING" for r in pending)
    run(
        database,
        r1,
        lambda tx: alert_cases.claim(tx, a, m.AlertClaim(client_command_id=uuid.uuid4(), revision=1)),
    )
    channels = fakes()
    dispatch(service, T0 + timedelta(minutes=32), channels)
    rows = deliveries(a)
    assert {r["status"] for r in rows if r["purpose"] == "OPEN"} == {"SENT"}
    cancelled = [r for r in rows if r["purpose"] in {"REMIND", "MANAGER"}]
    assert {(r["status"], r["reason"]) for r in cancelled} == {("SKIPPED", "已有人处理")}
    before = len(rows)
    plan(database, T0 + timedelta(minutes=95), fakes())
    assert len(deliveries(a)) == before  # 认领后不再提醒任何人
    detail = run(database, ADMIN, lambda tx: alert_cases.alert_detail(tx, a))
    assert detail["no_channel_users"] == []  # 被取消的发送不算“没有可用通知方式”


def test_manager_escalation_after_30min(database, clients, configurer):  # noqa: F811
    u = unit(clients)
    r1 = recipient(u)
    a = opened(u, opened_ago=timedelta(minutes=10))
    plan(database, T0, fakes())
    plan(database, T0 + timedelta(minutes=19), fakes())
    assert not [r for r in deliveries(a) if r["purpose"] == "MANAGER"]
    plan(database, T0 + timedelta(minutes=21), fakes())
    managers = [r for r in deliveries(a) if r["purpose"] == "MANAGER"]
    assert ADMIN in {r["user_id"] for r in managers} and r1 not in {r["user_id"] for r in managers}
    assert sorted(r["channel"] for r in managers if r["user_id"] == ADMIN) == ["MINIAPP", "SMS", "WECHAT_OA"]
    assert alert_row(a)["notified_manager_at"] == T0 + timedelta(minutes=21)
    plan(database, T0 + timedelta(minutes=80), fakes())
    assert len([r for r in deliveries(a) if r["purpose"] == "MANAGER"]) == len(managers)
    # 公司负责人本来就是这口塘的接收人：已收到开始/提醒，不再重复发“升级到管理者”
    u2 = unit(clients)
    with owner() as c:
        c.execute(
            "INSERT INTO farm.alert_recipients(organization_id,unit_id,user_id,source,created_by) "
            "VALUES(%s,%s,%s,'MANUAL',%s)",
            (I["organization_id"], u2, ADMIN, ADMIN),
        )
    b = opened(u2, opened_ago=timedelta(minutes=10))
    plan(database, T0, fakes())
    plan(database, T0 + timedelta(minutes=21), fakes())
    assert ADMIN in {r["user_id"] for r in deliveries(b) if r["purpose"] == "OPEN"}
    assert ADMIN not in {r["user_id"] for r in deliveries(b) if r["purpose"] == "MANAGER"}
    assert alert_row(b)["notified_manager_at"] is not None


def test_recover_notifies_claimant_only(database, clients):  # noqa: F811
    u = unit(clients)
    r1, r2 = recipient(u), recipient(u)
    a = make_alert(u, condition="RECOVERED", handling="CLAIMED", claimed_by=r2, recovered_at=T0)
    add_log(a, "RECOVERED", payload={"kind": "WATER"})
    nobody = make_alert(u, metric=41201, condition="RECOVERED", recovered_at=T0)
    add_log(nobody, "RECOVERED", payload={"kind": "WATER"})
    stale = make_alert(u, metric=41202, severity="CRITICAL", condition="RECOVERED", recovered_at=T0)
    add_log(stale, "OPENED", payload={"severity": "CRITICAL"})  # 规划时已结束的开始通知不再发
    plan(database, T0, fakes())
    assert mine(deliveries(a), [r1, r2]) == [
        (r2, "MINIAPP", "RECOVER", 1, "PENDING"),
        (r2, "WECHAT_OA", "RECOVER", 1, "PENDING"),
    ]
    assert deliveries(nobody) == [] and deliveries(stale) == []
    assert all(row[1] is not None for row in logs(stale))


def test_device_alert_follows_current_pond(database, clients):  # noqa: F811
    old, new = unit(clients), unit(clients)
    r_old, r_new = recipient(old), recipient(new)
    gateway = str(uuid.uuid4())
    a = make_alert(old, kind="DEVICE", gateway_id=gateway, threshold="超过 30 分钟没有数据")
    with owner() as c:  # 评价器把设备预警改挂到仍在盯的塘
        c.execute("UPDATE farm.alerts SET unit_id=%s WHERE alert_id=%s", (new, a))
    add_log(a, "OPENED", payload={"kind": "DEVICE", "severity": "WARNING", "gateway_id": gateway})
    plan(database, T0, fakes())
    assert {r["user_id"] for r in deliveries(a)} == {r_new} and r_old not in {
        r["user_id"] for r in deliveries(a)
    }
    assert {r["channel"] for r in deliveries(a)} == {"MINIAPP", "WECHAT_OA"}  # 设备预警不发短信


def test_no_channel_is_visible(database, clients, service):  # noqa: F811
    u = unit(clients)
    r1 = recipient(u)
    a = opened(u)
    channels = {
        "MINIAPP": Fake("MINIAPP", reserve_fail={r1: "没有订阅次数"}),
        "SMS": Fake("SMS", unavailable={r1: "没有验证手机号"}),
    }
    plan(database, T0, channels)
    rows = {r["channel"]: r for r in deliveries(a)}
    assert rows["MINIAPP"]["status"] == "PENDING"  # 订阅授权只有本人可见，发送前再核
    assert (rows["WECHAT_OA"]["status"], rows["WECHAT_OA"]["reason"]) == ("SKIPPED", "服务号未配置")
    assert (rows["SMS"]["status"], rows["SMS"]["reason"]) == ("SKIPPED", "没有验证手机号")
    detail = run(database, ADMIN, lambda tx: alert_cases.alert_detail(tx, a))
    assert detail["no_channel_users"] == []  # 还有一条待发
    dispatch(service, T0, channels)
    rows = {r["channel"]: r for r in deliveries(a)}
    assert (rows["MINIAPP"]["status"], rows["MINIAPP"]["reason"]) == ("SKIPPED", "没有订阅次数")
    detail = run(database, ADMIN, lambda tx: alert_cases.alert_detail(tx, a))
    assert detail["no_channel_users"] == ["提醒测试成员"]
    assert not [x for x in logs(a, {"NOTIFIED", "NOTIFY_FAILED"})]  # 跳过不写时间线


class SmsSender:
    def __init__(self):
        self.calls = []

    def send_template(self, **kw):
        self.calls.append(kw)


def verify_phone(user_id):
    phone = "+86139" + str(uuid.uuid4().int)[:8]
    with owner() as c:
        c.execute(
            "UPDATE farm.business_users SET phone=%s,phone_verified_at=now() WHERE user_id=%s",
            (phone, user_id),
        )
    return phone


def test_sms_daily_cap(database, clients, service):  # noqa: F811
    u = unit(clients)
    r1, r2, r3 = recipient(u), recipient(u), recipient(u)
    phones = {r1: verify_phone(r1), r2: verify_phone(r2)}
    used = run(database, ADMIN, lambda tx: sms_sent_today(tx, T0))
    sender = SmsSender()
    sms = SmsChannel(sender, "SMS_SYNTHETIC", {"pond": "p", "metric": "m", "value": "v"}, daily_cap=used + 1)
    a = opened(u, last="2.6", threshold="低于 3 mg/L")
    plan(database, T0, {"SMS": sms})
    rows = {r["user_id"]: r for r in deliveries(a) if r["channel"] == "SMS"}
    statuses = sorted((r["status"], r["reason"]) for r in rows.values())
    assert statuses == [("PENDING", None), ("SKIPPED", "今日短信已达上限"), ("SKIPPED", "没有验证手机号")]
    assert rows[r3]["reason"] == "没有验证手机号"
    winner = next(uid for uid, r in rows.items() if r["status"] == "PENDING")
    dispatch(service, T0, {"SMS": sms})
    assert {r["user_id"]: r["status"] for r in deliveries(a) if r["channel"] == "SMS"}[winner] == "SENT"
    assert winner in phones  # 名额给了先轮到的有号码的人；另一人记“上限”
    call = next(c for c in sender.calls if c["phone"] == phones[winner])  # 只认本用例的号码
    assert set(call["params"]) == {"p", "m", "v"} and call["params"]["m"] == "溶解氧严重预警"
    assert call["params"]["v"].startswith("2.6")
    assert run(database, ADMIN, lambda tx: sms_sent_today(tx, T0)) == used + 1


def test_retry_retryable_only(database, clients, service):  # noqa: F811
    u = unit(clients)
    r1 = recipient(u)
    a = opened(u)
    busy = ChannelError("微信系统繁忙", code="WECHAT_-1", retryable=True)
    channels = {
        "MINIAPP": Fake("MINIAPP", errors={r1: [busy, None]}),
        "WECHAT_OA": Fake("WECHAT_OA", errors={r1: [ChannelError("用户未关注服务号", code="WECHAT_43004")]}),
        "SMS": Fake(
            "SMS", errors={r1: [ChannelError("短信发送失败（isp.SYSTEM_ERROR）", retryable=True)] * 3}
        ),
    }
    plan(database, T0, channels)
    dispatch(service, T0, channels)
    rows = {r["channel"]: r for r in deliveries(a)}
    assert (rows["MINIAPP"]["status"], rows["MINIAPP"]["attempts"]) == ("PENDING", 1)
    assert rows["MINIAPP"]["next_attempt_at"] == T0 + timedelta(seconds=60)
    assert (rows["WECHAT_OA"]["status"], rows["WECHAT_OA"]["reason"]) == ("FAILED", "用户未关注服务号")
    assert channels["MINIAPP"].released == [(r1, "WECHAT_-1")]  # 明确失败归还订阅授权
    dispatch(service, T0 + timedelta(seconds=30), channels)  # 未到重试时间
    assert {r["channel"]: r["attempts"] for r in deliveries(a)}["MINIAPP"] == 1
    dispatch(service, T0 + timedelta(seconds=61), channels)
    dispatch(service, T0 + timedelta(seconds=122), channels)
    rows = {r["channel"]: r for r in deliveries(a)}
    assert (rows["MINIAPP"]["status"], rows["MINIAPP"]["attempts"]) == ("SENT", 2)
    assert (rows["SMS"]["status"], rows["SMS"]["attempts"]) == ("FAILED", 3)  # 最多 3 次
    timeline = logs(a, {"NOTIFIED", "NOTIFY_FAILED"})
    assert sorted((k, p["channel"]) for k, _, p in timeline) == [
        ("NOTIFIED", "MINIAPP"),
        ("NOTIFY_FAILED", "SMS"),
        ("NOTIFY_FAILED", "WECHAT_OA"),
    ]
    assert all(planned is not None for _, planned, _ in timeline)
    sent = channels["MINIAPP"].sent[-1]
    assert sent["message"]["alert_id"] == a and sent["message"]["test"] is False
    assert sent["key"].endswith("-2")  # 每次尝试换一个发送键


class KeyedFake(Fake):
    """记录每一次发送尝试用的发送键（含失败的那次）。"""

    def __init__(self, name, *, stable_key=False, **kw):
        super().__init__(name, **kw)
        self.stable_key, self.keys = stable_key, []

    def send(self, target, message, *, key=None):
        self.keys.append((target["user_id"], key))
        return super().send(target, message, key=key)


def test_official_account_retry_reuses_client_msg_id(database, clients, service):  # noqa: F811
    """M2：服务号每次重试用同一个 client_msg_id（= 发送行编号），短信等每次换一个。"""
    u = unit(clients)
    r1 = recipient(u)
    a = opened(u)
    busy = ChannelError("微信系统繁忙", code="WECHAT_-1", retryable=True)
    channels = {
        "WECHAT_OA": KeyedFake("WECHAT_OA", stable_key=True, errors={r1: [busy, None]}),
        "SMS": KeyedFake("SMS", errors={r1: [ChannelError("限流", retryable=True), None]}),
    }
    plan(database, T0, channels)
    dispatch(service, T0, channels)
    dispatch(service, T0 + timedelta(seconds=61), channels)
    rows = {r["channel"]: r for r in deliveries(a) if r["user_id"] == r1}
    assert rows["WECHAT_OA"]["status"] == "SENT" and rows["SMS"]["status"] == "SENT"
    oa = [k for user, k in channels["WECHAT_OA"].keys if user == r1]
    sms = [k for user, k in channels["SMS"].keys if user == r1]
    assert len(oa) == 2 and oa[0] == oa[1] and "-" in oa[0] and not oa[0].endswith(("-1", "-2"))
    UUID(oa[0])  # 就是发送行编号
    assert len(sms) == 2 and sms[0] != sms[1] and sms[0].endswith("-1") and sms[1].endswith("-2")


def test_unknown_result_never_resent(database, clients, service):  # noqa: F811
    u = unit(clients)
    r1 = recipient(u)
    a = opened(u, severity="WARNING")
    lost = ChannelError("发送结果未知", code="SEND_RESULT_UNKNOWN", retryable=True, unknown=True)
    channels = {"MINIAPP": Fake("MINIAPP", errors={r1: [lost]}), "WECHAT_OA": Fake("WECHAT_OA")}
    plan(database, T0, channels)
    dispatch(service, T0, channels)
    dispatch(service, T0 + timedelta(minutes=5), channels)
    rows = {r["channel"]: r for r in deliveries(a)}
    assert (rows["MINIAPP"]["status"], rows["MINIAPP"]["attempts"]) == ("FAILED", 1)
    assert channels["MINIAPP"].released == []  # 结果不明：不归还授权，也不重发
    # 发送进程中途退出留下的“发送中”：拿到锁后记为结果未知，不重发
    with owner() as c:
        c.execute(
            "UPDATE farm.alert_deliveries SET status='SENDING' WHERE alert_id=%s AND channel='WECHAT_OA'",
            (a,),
        )
    dispatch(service, T0 + timedelta(minutes=6), channels)
    rows = {r["channel"]: r for r in deliveries(a)}
    assert (rows["WECHAT_OA"]["status"], rows["WECHAT_OA"]["reason"]) == ("FAILED", "发送结果未知")


def member_client(database, tmp_path, channels):  # noqa: F811
    """一个只授权 A 塘的新成员（每次新建，避免测试频率限制串用），已切到本公司身份。"""
    from huahai_iot_farm import create_farm_app

    app = create_farm_app(
        database,
        private_storage_root=tmp_path,
        local_test_mode=True,
        load_alert_provider_from_environment=False,
        alert_channels=channels,
    )
    user = new_member(I["unit_a_id"])
    client = TestClient(app)
    token = PostgresFarmRepository(database).session(UUID(user))["access_token"]
    client.headers["Authorization"] = "Bearer " + token
    switched = client.post(PREFIX + "/auth/company-context", json={"organization_id": I["organization_id"]})
    assert switched.status_code == 200, switched.text
    client.headers["Authorization"] = "Bearer " + switched.json()["data"]["access_token"]
    return client, user


def test_send_test_reports_each_channel(database, tmp_path):  # noqa: F811
    channels = {"MINIAPP": Fake("MINIAPP"), "SMS": Fake("SMS")}
    client, user = member_client(database, tmp_path, channels)
    channels["SMS"].errors[user] = [ChannelError("短信发送失败（isv.MOBILE_NUMBER_ILLEGAL）")]

    mine_now = client.get(ORG_PATH + "/me/alert-channels")
    assert mine_now.status_code == 200, mine_now.text
    assert mine_now.json()["data"] == {
        "miniapp": {"configured": True, "available": False, "remaining": 0},
        "oa": {"configured": False, "bound": False},
        "sms": {"configured": True, "phone_verified": False},
        "wechat_oa": {"enabled": False, "bound": False, "subscribed": None, "unbound_by_admin_at": None},  # 服务号绑定默认关闭
    }
    body = command()
    sent = client.post(ORG_PATH + "/alert-test", json=body)
    assert sent.status_code == 200, sent.text
    data = sent.json()["data"]
    assert data["results"] == [
        {"channel": "MINIAPP", "status": "SENT", "reason": None},
        {"channel": "WECHAT_OA", "status": "NOT_CONFIGURED", "reason": "服务号未配置"},
        {"channel": "SMS", "status": "FAILED", "reason": "短信发送失败（isv.MOBILE_NUMBER_ILLEGAL）"},
    ]
    assert data["replayed"] is False
    message = channels["MINIAPP"].sent[-1]["message"]
    assert message["test"] is True and message["title"].startswith("【测试】") and message["alert_id"] is None
    assert channels["MINIAPP"].sent[-1]["user_id"] == user
    replay = client.post(ORG_PATH + "/alert-test", json=body)
    assert replay.status_code == 200 and replay.json()["data"]["results"] == data["results"]
    assert replay.json()["data"]["replayed"] is True and len(channels["MINIAPP"].sent) == 1
    again = client.post(ORG_PATH + "/alert-test", json=command())
    assert again.status_code == 429 and again.json()["error"]["reason_code"] == "ALERT_TEST_TOO_FREQUENT"
    with owner() as c:  # 不建预警、不写发送记录
        assert (
            c.execute("SELECT count(*) FROM farm.alert_deliveries WHERE user_id=%s", (user,)).fetchone()[0]
            == 0
        )
        row = c.execute(
            "SELECT status,results FROM farm.alert_test_sends WHERE user_id=%s", (user,)
        ).fetchone()
    assert row[0] == "DONE" and row[1] == data["results"]


def test_send_test_foreign_command_id_sends_nothing(database, tmp_path):  # noqa: F811
    """命令编号被别的操作用过：发送前就 409，什么都不发，也不占名额。"""
    channels = {"MINIAPP": Fake("MINIAPP"), "SMS": Fake("SMS")}
    client, user = member_client(database, tmp_path, channels)
    used = str(uuid.uuid4())
    with owner() as c:
        c.execute(
            "INSERT INTO farm.command_receipts(scope_kind,organization_id,actor_id,client_command_id,"
            "route_key,"
            "payload_hash,response) VALUES('COMPANY',%s,%s,%s,'alert-note:other','synthetic','{}')",
            (I["organization_id"], user, used),
        )
    reused = client.post(ORG_PATH + "/alert-test", json={"client_command_id": used})
    assert reused.status_code == 409 and reused.json()["error"]["reason_code"] == "COMMAND_PAYLOAD_CONFLICT"
    assert channels["MINIAPP"].sent == [] and channels["SMS"].sent == []
    with owner() as c:
        assert (
            c.execute("SELECT count(*) FROM farm.alert_test_sends WHERE user_id=%s", (user,)).fetchone()[0]
            == 0
        )
    fresh = client.post(ORG_PATH + "/alert-test", json=command())
    assert fresh.status_code == 200 and len(channels["MINIAPP"].sent) == 1  # 没占名额


def test_send_test_counted_even_if_outcome_write_fails(database, tmp_path, monkeypatch):  # noqa: F811
    channels = {"MINIAPP": Fake("MINIAPP")}
    client, user = member_client(database, tmp_path, channels)

    def broken(tx, body, results):
        raise RuntimeError("synthetic outcome write failure")

    monkeypatch.setattr(alert_delivery, "_record_test", broken)
    body = command()
    sent = client.post(ORG_PATH + "/alert-test", json=body)
    assert sent.status_code == 200, sent.text
    assert sent.json()["data"]["results"][0] == {"channel": "MINIAPP", "status": "SENT", "reason": None}
    assert sent.json()["data"]["status"] == "SENDING" and len(channels["MINIAPP"].sent) == 1
    again = client.post(ORG_PATH + "/alert-test", json=command())
    assert again.status_code == 429  # 名额在发送前已落库
    replay = client.post(ORG_PATH + "/alert-test", json=body)
    assert replay.status_code == 200 and replay.json()["data"]["replayed"] is True
    assert len(channels["MINIAPP"].sent) == 1  # 同一编号不再发


def test_test_sms_counts_toward_company_daily_cap(database, clients, tmp_path):  # noqa: F811
    """M4：测试短信也占公司每日短信名额；名额用完后预警短信与下一次测试短信都记“今日短信已达上限”。"""
    used = run(database, ADMIN, lambda tx: sms_sent_today(tx, datetime.now(UTC)))
    sender = SmsSender()
    sms = SmsChannel(sender, "SMS_SYNTHETIC", {"pond": "p"}, daily_cap=used + 1)
    client, user = member_client(database, tmp_path, {"SMS": sms})
    verify_phone(user)
    sent = client.post(ORG_PATH + "/alert-test", json=command())
    assert sent.status_code == 200, sent.text
    assert [r for r in sent.json()["data"]["results"] if r["channel"] == "SMS"][0]["status"] == "SENT"
    assert len(sender.calls) == 1
    # 别人（规划器以公司任务身份）也看得到这条测试短信占的名额，但看不到是谁发的
    assert run(database, ADMIN, lambda tx: sms_sent_today(tx, datetime.now(UTC))) == used + 1
    u = unit(clients)
    r1 = recipient(u)
    verify_phone(r1)
    a = opened(u)
    plan(database, datetime.now(UTC), {"SMS": sms})
    row = next(r for r in deliveries(a) if r["user_id"] == r1 and r["channel"] == "SMS")
    assert (row["status"], row["reason"]) == ("SKIPPED", "今日短信已达上限")


def test_miniapp_grant_consumed_returned_and_counted(database, clients, service):  # noqa: F811
    """真实小程序通道 + 订阅授权表：发送前占用一次授权，明确失败归还，成功后少一次。"""
    from huahai_iot_farm.alert_channels import MiniappChannel
    from huahai_iot_farm.alert_notifications import WechatAlertProvider

    appid, template = "wx00000000000000a5", "synthetic-template-" + str(uuid.uuid4())[:8]
    replies = [
        {"access_token": "synthetic-token", "expires_in": 7200},
        {"errcode": 45009},
        {"errcode": 0, "msgid": 99},
    ]
    calls = []

    def transport(url, payload):
        calls.append((url, payload))
        return replies.pop(0)

    provider = WechatAlertProvider(
        appid=appid,
        app_secret="synthetic-secret",
        template_id=template,
        field_map={"location": "thing1", "type_label": "thing2", "value": "thing3", "time": "time4"},
        transport=transport,
    )
    channels = {"MINIAPP": MiniappChannel(provider)}
    u = unit(clients)
    r1, r2 = recipient(u), recipient(u)
    with owner() as c:
        c.execute(
            "INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,%s,%s)",
            (r1, appid, "openid-" + r1),
        )
        for _ in range(2):
            c.execute(
                "INSERT INTO farm.pond_alert_subscriptions"
                "(grant_id,organization_id,user_id,appid,template_id,result,"
                "available) VALUES(%s,%s,%s,%s,%s,'accept',true)",
                (uuid.uuid4(), I["organization_id"], r1, appid, template),
            )

    def remaining(user):
        return run(database, user, lambda tx: alert_delivery.my_channels(tx, channels))["miniapp"]

    assert remaining(r1) == {"configured": True, "available": True, "remaining": 2}
    assert run(database, r2, lambda tx: channels["MINIAPP"].available(tx, r2)) == [False, "未用小程序登录"]
    a = opened(u, severity="WARNING")
    plan(database, T0, channels)
    dispatch(service, T0, channels)
    rows = {r["user_id"]: r for r in deliveries(a) if r["channel"] == "MINIAPP"}
    assert (rows[r1]["status"], rows[r1]["reason"]) == ("PENDING", "微信接口调用超限")
    assert (rows[r2]["status"], rows[r2]["reason"]) == ("SKIPPED", "未用小程序登录")
    assert remaining(r1)["remaining"] == 2  # 明确失败：授权已归还
    dispatch(service, T0 + timedelta(seconds=61), channels)
    assert {r["user_id"]: r["status"] for r in deliveries(a) if r["channel"] == "MINIAPP"}[r1] == "SENT"
    assert remaining(r1)["remaining"] == 1
    payload = calls[-1][1]
    assert payload["touser"] == "openid-" + r1 and payload["template_id"] == template
    assert payload["page"].startswith("pages/aiDetection/index?alert_id=" + a)
    assert "unit_id=" + str(u) in payload["page"]


def test_manager_clock_starts_when_alert_became_critical(database, clients, configurer, service):  # noqa: F811
    """09:00 开始预警级、10:30 升为严重：10:30 不找管理者，11:00 才找。"""
    u = unit(clients)
    r1 = recipient(u)
    a = make_alert(u, severity="CRITICAL", opened_ago=timedelta(minutes=90))
    with owner() as c:
        c.execute("UPDATE farm.alerts SET critical_since=%s WHERE alert_id=%s", (T0, a))
    add_log(a, "OPENED", payload={"kind": "WATER", "severity": "WARNING"}, at=T0 - timedelta(minutes=90))
    add_log(a, "ESCALATED", payload={"kind": "WATER", "from": "WARNING", "severity": "CRITICAL"}, at=T0)
    plan(database, T0, fakes())
    assert {r["purpose"] for r in deliveries(a)} == {"OPEN", "ESCALATE"}
    plan(database, T0 + timedelta(minutes=29), fakes())
    assert "MANAGER" not in {r["purpose"] for r in deliveries(a)}
    plan(database, T0 + timedelta(minutes=30), fakes())
    managers = [r for r in deliveries(a) if r["purpose"] == "MANAGER"]
    assert ADMIN in {r["user_id"] for r in managers} and r1 not in {r["user_id"] for r in managers}
    channels = fakes()
    dispatch(service, T0 + timedelta(minutes=30), channels)
    sent = [x for x in channels["MINIAPP"].sent if x["message"]["alert_id"] == a and x["user_id"] == ADMIN]
    local = T0.astimezone(alert_delivery.LOCAL_ZONE).strftime("%Y-%m-%d %H:%M")
    assert sent and sent[0]["message"]["time_text"] == local  # 时间从变成严重算，不是 09:00


def test_one_bad_write_back_does_not_stop_the_round(database, clients, service, monkeypatch):  # noqa: F811
    u = unit(clients)
    r1, r2 = recipient(u), recipient(u)
    a = opened(u, severity="WARNING")
    channels = {"MINIAPP": Fake("MINIAPP")}
    plan(database, T0, channels)
    real, failed = alert_delivery._finish, []

    def flaky(tx, delivery, *args, **kw):
        if delivery["user_id"] == r1 and not failed:
            failed.append(True)
            raise FarmError("RETRYABLE_UNAVAILABLE", "synthetic", 503)
        return real(tx, delivery, *args, **kw)

    monkeypatch.setattr(alert_delivery, "_finish", flaky)
    dispatch(service, T0, channels)
    rows = {r["user_id"]: r for r in deliveries(a) if r["channel"] == "MINIAPP"}
    assert (
        failed and rows[r1]["status"] == "SENT" and rows[r2]["status"] == "SENT"
    )  # 写回重试成功，不是“结果未知”
    assert len([x for x in channels["MINIAPP"].sent if x["message"]["alert_id"] == a]) == 2


def test_poison_row_is_parked_and_others_continue(database, clients, service, monkeypatch):  # noqa: F811
    u = unit(clients)
    r1, r2 = recipient(u), recipient(u)
    a = opened(u, severity="WARNING")
    channels = {"MINIAPP": Fake("MINIAPP")}
    plan(database, T0, channels)
    real = alert_delivery._access

    def poisoned(tx, alert):
        if str(tx.actor) == r1:
            raise RuntimeError("synthetic deterministic failure")
        return real(tx, alert)

    monkeypatch.setattr(alert_delivery, "_access", poisoned)
    dispatch(service, T0, channels)
    rows = {r["user_id"]: r for r in deliveries(a) if r["channel"] == "MINIAPP"}
    assert rows[r2]["status"] == "SENT"
    assert (rows[r1]["status"], rows[r1]["attempts"], rows[r1]["reason"]) == ("PENDING", 1, "发送前出错")
    assert rows[r1]["next_attempt_at"] == T0 + timedelta(seconds=60)  # 推后，不堵队首
    dispatch(service, T0 + timedelta(seconds=61), channels)
    dispatch(service, T0 + timedelta(seconds=122), channels)
    row = next(r for r in deliveries(a) if r["user_id"] == r1 and r["channel"] == "MINIAPP")
    assert (row["status"], row["attempts"]) == ("FAILED", 3)
    assert [p["user_id"] for k, _, p in logs(a, {"NOTIFY_FAILED"})] == [r1]


def test_transient_database_error_does_not_use_up_attempts(database, clients, service, monkeypatch):  # noqa: F811
    """暂存（发送前）遇数据库瞬时错误：只推后 60 秒，不计入 3 次；之后正常发出。"""
    u = unit(clients)
    r1 = recipient(u)
    a = opened(u, severity="WARNING")
    channels = {"MINIAPP": Fake("MINIAPP")}
    plan(database, T0, channels)
    real, busy = alert_delivery._access, {"left": 4}

    def contended(tx, alert):
        if str(tx.actor) == r1 and busy["left"]:
            busy["left"] -= 1
            raise FarmError("RETRYABLE_UNAVAILABLE", "并发写入繁忙，请使用原命令重试", 503)
        return real(tx, alert)

    monkeypatch.setattr(alert_delivery, "_access", contended)
    for step in range(4):  # 连续 4 轮都撞上瞬时错误：超过 3 次也不判失败
        dispatch(service, T0 + timedelta(seconds=61 * step), channels)
        row = next(r for r in deliveries(a) if r["user_id"] == r1)
        assert (row["status"], row["attempts"], row["reason"]) == ("PENDING", 0, "数据库繁忙，稍后重试")
        assert row["next_attempt_at"] == T0 + timedelta(seconds=61 * step + 60)
    dispatch(service, T0 + timedelta(seconds=61 * 4), channels)
    row = next(r for r in deliveries(a) if r["user_id"] == r1)
    assert (row["status"], row["attempts"]) == ("SENT", 1)
    assert not logs(a, {"NOTIFY_FAILED"})


def test_transient_database_errors_give_up_after_about_30_requeues(database, clients, service, monkeypatch):  # noqa: F811
    """M5：一直撞瞬时错误的发送行不会无限推后：建立 30 分钟后（≈30 次 × 60 秒）记失败并写时间线。"""
    u = unit(clients)
    r1 = recipient(u)
    a = opened(u, severity="WARNING")
    channels = {"MINIAPP": Fake("MINIAPP")}
    plan(database, T0, channels)
    real = alert_delivery._access

    def contended(tx, alert):
        if str(tx.actor) == r1:
            raise FarmError("RETRYABLE_UNAVAILABLE", "并发写入繁忙，请使用原命令重试", 503)
        return real(tx, alert)

    monkeypatch.setattr(alert_delivery, "_access", contended)
    with owner() as c:  # 发送行建立时刻按测试时钟算
        c.execute("UPDATE farm.alert_deliveries SET created_at=%s WHERE alert_id=%s", (T0, a))
    for step in range(40):
        dispatch(service, T0 + timedelta(seconds=61 * step), channels)
        row = next(r for r in deliveries(a) if r["user_id"] == r1)
        if row["status"] != "PENDING":
            break
    assert step == 30 and (row["status"], row["attempts"]) == ("FAILED", 0)  # 前 30 次推后，第 31 次放弃
    assert row["reason"] == "数据库持续繁忙，30 分钟内没能发出"
    assert [p["reason"] for k, _, p in logs(a, {"NOTIFY_FAILED"})] == ["数据库持续繁忙，30 分钟内没能发出"]
    assert channels["MINIAPP"].sent == []


def test_dispatch_sends_critical_before_warning(database, clients, service):  # noqa: F811
    dispatch(service, T0 + timedelta(hours=6), fakes())  # 先清掉库里其他用例留下的待发
    u = unit(clients)
    r1 = recipient(u)
    warning = opened(u, severity="WARNING", metric=41201)
    plan(database, T0 + timedelta(hours=6), {"MINIAPP": Fake("MINIAPP")})
    critical = opened(u, severity="CRITICAL", metric=41206)
    plan(database, T0 + timedelta(hours=6, seconds=1), {"MINIAPP": Fake("MINIAPP")})
    channels = {"MINIAPP": Fake("MINIAPP")}
    dispatch(service, T0 + timedelta(hours=6, seconds=2), channels)
    order = [
        x["message"]["alert_id"]
        for x in channels["MINIAPP"].sent
        if x["message"]["alert_id"] in {warning, critical} and x["user_id"] == r1
    ]
    assert order == [critical, warning]


def test_manager_sees_members_real_subscription_count(database, clients, configurer):  # noqa: F811
    """订阅表只许本人读；有配置权的人经定义者权限函数看到别人的真实剩余次数，别的公司/离职的人看不到。"""
    from huahai_iot_farm import alert_settings

    u = unit(clients)
    r1, r2 = recipient(u), recipient(u)
    outsider = str(uuid.uuid4())
    with owner() as c:
        for user, n in ((r1, 2), (r2, 1)):
            for _ in range(n):
                c.execute(
                    "INSERT INTO farm.pond_alert_subscriptions"
                    "(grant_id,organization_id,user_id,appid,template_id,result,available) VALUES"
                    "(%s,%s,%s,'wx00000000000000b1','synthetic-template','accept',true)",
                    (uuid.uuid4(), I["organization_id"], user),
                )
        # 被拒收之后的旧授权失效（与 count_grants 同口径）
        c.execute(
            "INSERT INTO farm.pond_alert_subscriptions"
            "(grant_id,organization_id,user_id,appid,template_id,result,available,created_at) VALUES"
            "(%s,%s,%s,'wx00000000000000b1','synthetic-template','reject',false,"
            "now()+interval '1 second')",
            (uuid.uuid4(), I["organization_id"], r2),
        )
        c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'别家成员')", (outsider,))
        c.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode,status) "
            "VALUES(%s,%s,'COMPANY_ADMIN','ALL_COMPANY','ACTIVE')",
            (I["other_organization_id"], outsider),
        )
    seen = run(database, ADMIN, lambda tx: alert_settings._channels(tx, [UUID(r1), UUID(r2)]))
    assert {str(k): v["miniapp_remaining"] for k, v in seen.items()} == {r1: 2, r2: 0}
    shown = configurer.get(ORG_PATH + f"/units/{u}/alert-items").json()["data"]["recipients"]
    assert {x["user_id"]: x["channels"]["miniapp_remaining"] for x in shown} == {r1: 2, r2: 0}
    # 没有配置权的人：只看得到自己的
    own = run(database, r2, lambda tx: alert_settings.subscription_remaining(tx, [r1, r2]))
    assert own == {}
    # 不是本公司成员：函数什么都不返回
    foreign = run(
        database,
        outsider,
        lambda tx: tx.all(
            "SELECT * FROM farm.alert_subscription_remaining(%s::uuid[],NULL,NULL)", ([r1, r2],)
        ),
    )
    assert foreign == []
    with owner() as c:  # r1 离职后不再统计
        c.execute(
            "UPDATE farm.company_memberships SET status='LEFT' WHERE organization_id=%s AND user_id=%s",
            (I["organization_id"], r1),
        )
    seen = run(database, ADMIN, lambda tx: alert_settings.subscription_remaining(tx, [r1, r2]))
    assert seen == {}
