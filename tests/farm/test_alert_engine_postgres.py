"""新评价器联测（一次性审计库、每个用例全新公司）：真实读数 RPC、预警 / 处理记录 / 计时状态、设备离线预警。"""

# ruff: noqa: F811 -- pytest 显式导入的受控fixture。

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest
from test_collection_postgres import collection_scene  # noqa: F401
from test_collection_reads_postgres import reads_scene, register, store  # noqa: F401
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene  # noqa: F401

from huahai_iot_farm import alert_engine as e
from huahai_iot_farm.repository import FarmError, Tx

GOOD = {"quality": "GOOD", "calibration_state": "VERIFIED"}


def add_item(c, unit, code=41206, *, warn_low="4", warn_high=None, crit_low="3", crit_high=None, sustain=5):
    c.run(
        lambda tx: tx.execute(
            """INSERT INTO farm.alert_items(organization_id,unit_id,metric_code,
            warn_low,warn_high,crit_low,crit_high,
        sustain_minutes) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
            (tx.org, unit, code, warn_low, warn_high, crit_low, crit_high, sustain),
        )
    )


def run_sql(c, sql, params=()):
    """以运行账号执行（强制行级安全下只看本公司）；结果经 run() 序列化：UUID / 数值 / 时间均为字符串。"""

    def go(tx):
        cursor = tx.execute(sql, params)
        return cursor.fetchall() if cursor.description is not None else []

    return c.run(go)


def alerts(c, kind="WATER"):
    return run_sql(
        c,
        "SELECT * FROM farm.alerts WHERE organization_id=%s AND kind=%s ORDER BY opened_at",
        (c.s.ids["org"], kind),
    )


def logs(c, alert_id):
    return run_sql(
        c,
        "SELECT * FROM farm.alert_logs WHERE organization_id=%s AND alert_id=%s ORDER BY at,kind",
        (c.s.ids["org"], alert_id),
    )


def evaluate(c, at):
    return c.run(lambda tx: e.evaluate(tx, now=at))


def synthetic(c, unit, gateway, at, value, code=41206, **extra):
    return {
        "unit_id": str(unit),
        "metric_code": code,
        "value_text": str(value),
        "observed_at": at.isoformat(),
        "quality": "GOOD",
        "calibration_state": "VERIFIED",
        "source_type": "DEVICE",
        "gateway_id": str(gateway),
        "unit": "mg/L",
        "collection_provenance": {"resolution_state": "RESOLVED"},
        **extra,
    }


class Feed:
    """替换读数 RPC：按塘返回当前这一轮的读数；盒子最后数据时间也由测试控制。"""

    def __init__(self, monkeypatch, *, device_fresh=True):
        self.readings, self.calls, self.device_at = {}, [], None
        self.device_fresh = device_fresh
        monkeypatch.setattr(e, "_latest_readings", self.latest)
        monkeypatch.setattr(e, "_device_last_data", self.device)
        self.now = None

    def latest(self, tx, unit_ids, codes):
        self.calls.append((list(map(str, unit_ids)), list(codes)))
        return [r for u in unit_ids for r in self.readings.get(str(u), []) if r["metric_code"] in codes]

    def device(self, tx, gateway_ids):
        at = self.device_at or (self.now if self.device_fresh else None)
        return {
            str(g): {"gateway_id": str(g), "last_seen_at": at, "last_observed_at": at} for g in gateway_ids
        }


def drive(c, feed, unit, gateway, start, series, code=41206):
    """series: [(分钟, 值)]，每分钟一轮，评价时刻 = 读数 + 10 秒。返回每轮计数。"""
    out = []
    for minute, value in series:
        at = start + timedelta(minutes=minute)
        feed.readings[str(unit)] = [synthetic(c, unit, gateway, at, value, code)]
        feed.now = at + timedelta(seconds=10)
        out.append(evaluate(c, feed.now))
    return out


def test_evaluate_opens_and_logs(reads_scene):
    """端到端：真实 overview_iot / device_last_data，不替换任何读数函数。"""
    c = reads_scene
    ua, gateway = c.s.ids["ua"], c.gateways[0]
    now = datetime.now(UTC).replace(microsecond=0)
    register(c, now - timedelta(hours=2))
    add_item(c, ua)
    start = now - timedelta(minutes=20)
    for minute in range(5):
        at = start + timedelta(minutes=minute)
        store(c, at, 3.5, metric_reference=GOOD)
        counts = evaluate(c, at + timedelta(seconds=10))
        assert counts["units"] == 1 and counts["opened"] == 0
    assert alerts(c) == []
    state = run_sql(
        c, "SELECT * FROM farm.alert_evaluation_state WHERE organization_id=%s", (c.s.ids["org"],)
    )
    assert (
        len(state) == 1
        and state[0]["breach_level"] == "WARNING"
        and e.instant(state[0]["breach_since"]) == start
    )
    at = start + timedelta(minutes=5)
    store(c, at, 3.4, metric_reference={"quality": "GOOD", "calibration_state": "UNVERIFIED"})
    counts = evaluate(c, at + timedelta(seconds=10))
    assert counts == {
        "units": 1,
        "opened": 1,
        "escalated": 0,
        "recovered": 0,
        "device_opened": 0,
        "device_recovered": 0,
        "failed_units": 0,
        "weather_opened": 0,
        "weather_recovered": 0,
    }
    [alert] = alerts(c)
    assert alert["severity"] == "WARNING" and alert["condition"] == "ACTIVE" and alert["handling"] == "NONE"
    assert alert["unit_id"] == ua and alert["metric_code"] == 41206 and alert["station_id"] == c.s.ids["a"]
    assert alert["threshold_text"] == "低于 4 mg/L" and alert["revision"] == 1
    assert alert["last_value"] == "3.4" and alert["peak_value"] == "3.4"
    assert alert["gateway_id"] == gateway
    [opened] = logs(c, alert["alert_id"])
    assert opened["kind"] == "OPENED" and opened["planned_at"] is None and opened["actor_id"] is None
    payload = opened["payload"]
    assert payload["severity"] == "WARNING" and payload["value"] == "3.4" and payload["metric_code"] == 41206
    assert payload["threshold_text"] == "低于 4 mg/L" and payload["notes"] == ["探头未校准"]
    assert e.instant(payload["breach_since"]) == start
    # 同一条读数再评价：不重复开、不写记录。
    assert evaluate(c, at + timedelta(seconds=40))["opened"] == 0
    assert len(alerts(c)) == 1 and len(logs(c, alert["alert_id"])) == 1
    # 更低的读数刷新最新值 / 最差值，不涨 revision。
    store(c, at + timedelta(minutes=1), 3.1, metric_reference=GOOD)
    evaluate(c, at + timedelta(minutes=1, seconds=10))
    [alert] = alerts(c)
    assert alert["last_value"] == "3.1" and alert["peak_value"] == "3.1" and alert["revision"] == 1
    # 盒子 30 分钟没数据（且提醒项开启也满 30 分钟）：开一条设备预警；水质预警保持进行中并附注“数据中断”。
    later = at + timedelta(minutes=50)
    counts = evaluate(c, later)
    assert counts["device_opened"] == 1
    [device] = alerts(c, "DEVICE")
    assert (
        str(device["gateway_id"]) == gateway and device["severity"] == "WARNING" and device["unit_id"] == ua
    )
    assert device["threshold_text"] == "超过 30 分钟没有数据"
    [water] = alerts(c)
    assert water["condition"] == "ACTIVE"
    notes = [r for r in logs(c, water["alert_id"]) if r["kind"] == "NOTE"]
    expected = (at + timedelta(minutes=1)).astimezone(e.ZoneInfo("Asia/Shanghai")).strftime("%H:%M")
    assert len(notes) == 1 and notes[0]["note"] == "数据中断，最后读数 " + expected
    evaluate(c, later + timedelta(minutes=1))
    assert len([r for r in logs(c, water["alert_id"]) if r["kind"] == "NOTE"]) == 1
    # 中断期间补传一条更早采集的旧读数：仍是同一次中断，不再附注。
    store(c, at + timedelta(minutes=3), 3.3, metric_reference=GOOD)
    evaluate(c, later + timedelta(minutes=1, seconds=30))
    assert len([r for r in logs(c, water["alert_id"]) if r["kind"] == "NOTE"]) == 1
    assert len(alerts(c, "DEVICE")) == 1
    # 数据回来：设备预警恢复。
    store(c, later + timedelta(minutes=2), 3.2, metric_reference=GOOD)
    counts = evaluate(c, later + timedelta(minutes=2, seconds=10))
    assert counts["device_recovered"] == 1
    [device] = alerts(c, "DEVICE")
    assert device["condition"] == "RECOVERED" and device["recovered_at"] is not None
    assert [r["kind"] for r in logs(c, device["alert_id"])] == ["OPENED", "RECOVERED"]


def test_escalate_and_recover_write_logs(collection_scene, monkeypatch):
    c, feed = collection_scene, Feed(monkeypatch)
    ua, gateway = c.s.ids["ua"], c.gateways[0]
    add_item(c, ua)
    start = datetime(2026, 11, 18, 1, 0, tzinfo=UTC)
    drive(c, feed, ua, gateway, start, [(m, "3.5") for m in range(6)])
    counts = drive(c, feed, ua, gateway, start, [(m, "2.8") for m in range(6, 12)])
    assert sum(x["escalated"] for x in counts) == 1 and sum(x["opened"] for x in counts) == 0
    [alert] = alerts(c)
    assert (
        alert["severity"] == "CRITICAL"
        and alert["threshold_text"] == "低于 3 mg/L"
        and alert["revision"] == 2
    )
    assert alert["peak_value"] == "2.8"
    # 变成严重的时刻 = 升级日志时刻（升级到管理者从这里计时）。
    escalated_at = next(r for r in logs(c, alert["alert_id"]) if r["kind"] == "ESCALATED")["at"]
    assert e.instant(alert["critical_since"]) == e.instant(escalated_at)
    assert alert["critical_since"] != alert["opened_at"]
    # 部分回落不降级，变成严重的时刻也不变。
    drive(c, feed, ua, gateway, start, [(12, "3.5"), (13, "3.5")])
    [again] = alerts(c)
    assert again["severity"] == "CRITICAL" and again["critical_since"] == alert["critical_since"]
    counts = drive(c, feed, ua, gateway, start, [(m, "6") for m in range(14, 18)])
    assert [x["recovered"] for x in counts] == [0, 0, 0, 1]
    [alert] = alerts(c)
    assert alert["condition"] == "RECOVERED" and e.instant(alert["recovered_at"]) == start + timedelta(
        minutes=17, seconds=10
    )
    assert alert["last_value"] == "6" and alert["peak_value"] == "2.8"
    kinds = [r["kind"] for r in logs(c, alert["alert_id"])]
    assert kinds == ["OPENED", "ESCALATED", "RECOVERED"]
    escalated = next(r for r in logs(c, alert["alert_id"]) if r["kind"] == "ESCALATED")
    assert escalated["payload"]["from"] == "WARNING" and escalated["payload"]["severity"] == "CRITICAL"
    assert all(r["planned_at"] is None for r in logs(c, alert["alert_id"]))


def test_threshold_change_reevaluates(collection_scene, monkeypatch):
    c, feed = collection_scene, Feed(monkeypatch)
    ua, gateway = c.s.ids["ua"], c.gateways[0]
    add_item(c, ua)
    start = datetime(2026, 11, 18, 3, 0, tzinfo=UTC)
    drive(c, feed, ua, gateway, start, [(m, "3.5") for m in range(6)])
    [alert] = alerts(c)
    assert alert["condition"] == "ACTIVE"
    # 放宽阈值：不关闭，下一轮起按新线判断；持续回到线内满恢复窗口后自动恢复。
    run_sql(
        c,
        """UPDATE farm.alert_items SET warn_low=3.2,crit_low=2.5,version=version+1
               WHERE organization_id=%s AND unit_id=%s AND metric_code=41206""",
        (c.s.ids["org"], ua),
    )
    counts = drive(c, feed, ua, gateway, start, [(6, "3.5"), (7, "3.5"), (8, "3.5")])
    assert sum(x["recovered"] for x in counts) == 0
    [alert] = alerts(c)
    assert alert["condition"] == "ACTIVE"
    drive(c, feed, ua, gateway, start, [(9, "3.5")])
    [alert] = alerts(c)
    assert alert["condition"] == "RECOVERED" and alert["closed_reason"] is None
    assert [r["kind"] for r in logs(c, alert["alert_id"])] == ["OPENED", "RECOVERED"]
    # 再越线（新线下）开一件新事；删除该指标 → 关闭 + RULE_CHANGED 记录，计时清零。
    drive(c, feed, ua, gateway, start, [(m, "3.0") for m in range(10, 16)])
    second = next(a for a in alerts(c) if a["condition"] == "ACTIVE")
    assert second["alert_id"] != alert["alert_id"] and second["threshold_text"] == "低于 3.2 mg/L"
    run_sql(c, "DELETE FROM farm.alert_items WHERE organization_id=%s AND unit_id=%s", (c.s.ids["org"], ua))
    counts = drive(c, feed, ua, gateway, start, [(16, "3.0")])
    assert counts[0]["units"] == 0  # 没有开启的提醒项：只收尾关闭，不再读数
    closed = next(a for a in alerts(c) if a["alert_id"] == second["alert_id"])
    assert closed["condition"] == "CLOSED" and closed["closed_reason"] == "RULE_CHANGED"
    [changed] = [r for r in logs(c, second["alert_id"]) if r["kind"] == "RULE_CHANGED"]
    assert changed["note"] == "因修改提醒设置关闭" and changed["payload"]["reason"] == "ITEM_DELETED"
    assert changed["planned_at"] is None
    assert (
        run_sql(c, "SELECT * FROM farm.alert_evaluation_state WHERE organization_id=%s", (c.s.ids["org"],))
        == []
    )


def test_disabled_item_closes_and_reenable_starts_fresh(collection_scene, monkeypatch):
    c, feed = collection_scene, Feed(monkeypatch)
    ua, gateway = c.s.ids["ua"], c.gateways[0]
    add_item(c, ua)
    start = datetime(2026, 11, 18, 4, 0, tzinfo=UTC)
    drive(c, feed, ua, gateway, start, [(m, "3.5") for m in range(6)])
    run_sql(c, "UPDATE farm.alert_items SET enabled=false WHERE organization_id=%s", (c.s.ids["org"],))
    drive(c, feed, ua, gateway, start, [(6, "3.5")])
    [alert] = alerts(c)
    assert alert["condition"] == "CLOSED" and alert["closed_reason"] == "RULE_CHANGED"
    assert [r["payload"]["reason"] for r in logs(c, alert["alert_id"]) if r["kind"] == "RULE_CHANGED"] == [
        "ITEM_DISABLED"
    ]
    run_sql(c, "UPDATE farm.alert_items SET enabled=true WHERE organization_id=%s", (c.s.ids["org"],))
    counts = drive(c, feed, ua, gateway, start, [(m, "3.5") for m in range(7, 13)])
    assert [x["opened"] for x in counts] == [0, 0, 0, 0, 0, 1]


def test_device_alert_one_per_gateway(reads_scene, monkeypatch):
    c = reads_scene
    ua, gateway = c.s.ids["ua"], c.gateways[0]
    now = datetime.now(UTC).replace(microsecond=0)
    register(c, now - timedelta(hours=2))
    # 同一盒子下 3 个指标都开了提醒；读数函数替换成 3 条来自同一盒子的正常读数，
    # 盒子最后数据走真实函数（从未收到）。
    for code, low, crit in [(41206, "4", "3"), (41201, "15", "12"), (41202, "6.5", "6.0")]:
        add_item(c, ua, code, warn_low=low, crit_low=crit, sustain=15)
    readings = [
        synthetic(c, ua, gateway, now - timedelta(minutes=1), v, code)
        for code, v in [(41206, "6"), (41201, "25"), (41202, "7.5")]
    ]
    monkeypatch.setattr(e, "_latest_readings", lambda tx, units, codes: list(readings))
    # 刚开启提醒、盒子从未发过数据：先等 30 分钟，不立刻报。
    assert evaluate(c, now)["device_opened"] == 0
    assert evaluate(c, now + timedelta(minutes=29))["device_opened"] == 0
    first = evaluate(c, now + timedelta(minutes=31))
    assert first["device_opened"] == 1
    second = evaluate(c, now + timedelta(minutes=32))
    assert second["device_opened"] == 0
    [device] = alerts(c, "DEVICE")
    assert str(device["gateway_id"]) == gateway and device["condition"] == "ACTIVE"
    [opened] = logs(c, device["alert_id"])
    assert opened["kind"] == "OPENED" and opened["payload"]["unit_ids"] == [str(ua)]
    assert opened["payload"]["last_observed_at"] is None and opened["planned_at"] is None
    assert alerts(c) == []  # 读数正常，没有水质预警
    # 改提醒线（updated_at 变新）不能让没数据的盒子“恢复”。
    run_sql(
        c,
        "UPDATE farm.alert_items SET updated_at=%s WHERE organization_id=%s",
        (now + timedelta(minutes=33), c.s.ids["org"]),
    )
    assert evaluate(c, now + timedelta(minutes=34))["device_recovered"] == 0
    # 盒子有了新数据 → 恢复；之后再断满 30 分钟是新的一条。
    store(c, now + timedelta(minutes=35), 6.1, metric_reference=GOOD)
    assert evaluate(c, now + timedelta(minutes=36))["device_recovered"] == 1
    assert evaluate(c, now + timedelta(minutes=45))["device_opened"] == 0
    assert evaluate(c, now + timedelta(minutes=66))["device_opened"] == 1
    assert [a["condition"] for a in alerts(c, "DEVICE")] == ["RECOVERED", "ACTIVE"]


def test_device_alert_only_for_enabled_ponds(collection_scene, monkeypatch):
    c = collection_scene
    ua, ub = c.s.ids["ua"], c.s.ids["ub"]
    g_a, g_b = c.gateways
    add_item(c, ua)
    add_item(c, ub)
    now = datetime.now(UTC) + timedelta(minutes=31)  # 提醒开启已满 30 分钟
    run_sql(
        c,
        "UPDATE farm.alert_items SET enabled=false WHERE organization_id=%s AND unit_id=%s",
        (c.s.ids["org"], ub),
    )
    feed = Feed(monkeypatch, device_fresh=False)
    feed.readings = {str(ua): [synthetic(c, ua, g_a, now, "6")], str(ub): [synthetic(c, ub, g_b, now, "6")]}
    counts = evaluate(c, now)
    assert counts["units"] == 1 and counts["device_opened"] == 1
    assert feed.calls == [([str(ua)], [41206])]  # 没开提醒的塘不读数、不看盒子
    [device] = alerts(c, "DEVICE")
    assert str(device["gateway_id"]) == g_a
    # 该塘提醒全部停用：盒子离线预警随之关闭（因修改提醒设置）。
    run_sql(c, "UPDATE farm.alert_items SET enabled=false WHERE organization_id=%s", (c.s.ids["org"],))
    counts = evaluate(c, now + timedelta(minutes=1))
    assert counts["units"] == 0 and counts["device_opened"] == 0
    [device] = alerts(c, "DEVICE")
    assert device["condition"] == "CLOSED" and device["closed_reason"] == "RULE_CHANGED"
    assert [r["kind"] for r in logs(c, device["alert_id"])] == ["OPENED", "RULE_CHANGED"]


def test_device_alert_moves_to_pond_still_watched(collection_scene, monkeypatch):
    c = collection_scene
    ua, ub = c.s.ids["ua"], c.s.ids["ub"]
    gateway = c.gateways[0]
    add_item(c, ua)
    add_item(c, ub)
    now = datetime.now(UTC) + timedelta(minutes=31)
    feed = Feed(monkeypatch, device_fresh=False)
    # 一个盒子同时服务两口塘。
    feed.readings = {str(u): [synthetic(c, u, gateway, now, "6")] for u in (ua, ub)}
    assert evaluate(c, now)["device_opened"] == 1
    [device] = alerts(c, "DEVICE")
    first_unit = device["unit_id"]
    run_sql(
        c,
        "UPDATE farm.alert_items SET enabled=false WHERE organization_id=%s AND unit_id=%s",
        (c.s.ids["org"], first_unit),
    )
    evaluate(c, now + timedelta(minutes=1))
    [device] = alerts(c, "DEVICE")
    other = ub if first_unit == ua else ua
    assert device["condition"] == "ACTIVE" and device["unit_id"] == other
    assert device["station_id"] == (c.s.ids["b"] if other == ub else c.s.ids["a"])


def fail_pond(tx, how):
    if how == "error":
        tx.execute("SELECT 1/0")  # 这口塘的读数查询在库里出错
    elif how == "timeout":
        tx.execute("SET LOCAL statement_timeout='50ms'")
        tx.execute("SELECT pg_sleep(1)")  # 语句超时（QueryCanceled）
    elif how == "lock":
        raise psycopg.errors.LockNotAvailable("模拟拿不到锁")
    else:
        raise psycopg.errors.SerializationFailure("模拟并发冲突")


def test_ponds_are_read_together_but_judged_on_their_own_items(collection_scene, monkeypatch):
    """同一基地的塘一次取回（指标取并集），每口塘仍只看自己开启的指标，别的指标的盒子不算在盯。"""
    c = collection_scene
    ua, ua2 = c.s.ids["ua"], c.s.ids["ua2"]
    g_a, g_b = c.gateways
    add_item(c, ua, 41206)
    add_item(c, ua2, 41201, warn_low="15", crit_low="12")
    feed = Feed(monkeypatch, device_fresh=False)
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(minutes=31)  # 提醒开启已满 30 分钟
    for minute in range(6):
        at = start + timedelta(minutes=minute)
        # 第一口塘的水温、第二口塘的溶氧都严重越线，但这两项没有开启
        feed.readings = {
            str(ua): [synthetic(c, ua, g_a, at, "3.5"), synthetic(c, ua, g_a, at, "2", 41201)],
            str(ua2): [synthetic(c, ua2, g_b, at, "1")],
        }
        assert evaluate(c, at + timedelta(seconds=10))["units"] == 2
    assert len(feed.calls) == 6  # 每轮只取一次
    assert all(sorted(units) == sorted([str(ua), str(ua2)]) for units, _ in feed.calls)
    assert all(codes == [41201, 41206] for _, codes in feed.calls)
    [water] = alerts(c)
    assert (water["unit_id"], water["metric_code"]) == (ua, 41206)
    [device] = alerts(c, "DEVICE")  # 第二口塘开启的水温没有读数，只报溶氧的那台盒子不归它盯
    assert str(device["gateway_id"]) == g_a


@pytest.mark.parametrize("how", ["error", "timeout", "lock"])
def test_one_failing_pond_does_not_abort_company_round(collection_scene, monkeypatch, how):
    c = collection_scene
    ua, ua2, ub = c.s.ids["ua"], c.s.ids["ua2"], c.s.ids["ub"]  # 前两口在同一个基地
    gateway = c.gateways[0]
    add_item(c, ua)
    add_item(c, ua2)
    add_item(c, ub)
    start = datetime(2026, 11, 18, 9, 0, tzinfo=UTC)
    good = e._latest_readings

    def latest(tx, units, codes):
        if str(ua) in map(str, units):  # 和真实读数函数一样：一批里有读不了的塘就整批出错
            fail_pond(tx, how)
        return [synthetic(c, u, gateway, latest.at, "3.5") for u in units]

    monkeypatch.setattr(e, "_latest_readings", latest)
    monkeypatch.setattr(
        e,
        "_device_last_data",
        lambda tx, ids: {
            str(g): {"gateway_id": str(g), "last_seen_at": latest.at, "last_observed_at": latest.at}
            for g in ids
        },
    )
    totals = []
    for minute in range(6):
        latest.at = start + timedelta(minutes=minute)
        totals.append(evaluate(c, latest.at + timedelta(seconds=10)))
    assert all(t["failed_units"] == 1 and t["units"] == 2 for t in totals)
    assert sum(t["opened"] for t in totals) == 2
    assert {a["unit_id"] for a in alerts(c)} == {ua2, ub}
    assert good is not latest


def beat(c):
    return run_sql(
        c,
        "SELECT last_evaluated_at,units FROM farm.alert_evaluator_heartbeat WHERE organization_id=%s",
        (c.s.ids["org"],),
    )


def test_round_where_every_pond_fails_does_not_beat(collection_scene, monkeypatch):
    """所有尝试的塘都失败：本轮不记心跳，大屏/总览随后显示监测中断，而不是一直“监测中”。"""
    c = collection_scene
    ua, ub = c.s.ids["ua"], c.s.ids["ub"]
    gateway = c.gateways[0]
    add_item(c, ua)
    add_item(c, ub)
    at = datetime.now(UTC)
    broken = set()

    def latest(tx, units, codes):
        if str(units[0]) in broken:
            fail_pond(tx, "error")
        return [synthetic(c, u, gateway, at, "6") for u in units]

    monkeypatch.setattr(e, "_latest_readings", latest)
    monkeypatch.setattr(e, "_device_last_data", lambda tx, ids: {})
    first = evaluate(c, at)
    assert first["units"] == 2 and first["failed_units"] == 0
    [before] = beat(c)
    assert before["units"] == 2
    broken.add(str(ua))  # 只有一口塘失败：仍有塘评价成功，照常记心跳
    partial = evaluate(c, at + timedelta(seconds=30))
    assert partial["units"] == 1 and partial["failed_units"] == 1
    [middle] = beat(c)
    assert middle["units"] == 1 and middle["last_evaluated_at"] >= before["last_evaluated_at"]
    broken.add(str(ub))  # 全部失败：心跳不前进
    total = evaluate(c, at + timedelta(seconds=60))
    assert total["units"] == 0 and total["failed_units"] == 2
    assert beat(c) == [middle]


def test_production_record_does_not_close_alert(collection_scene, monkeypatch):
    c, feed = collection_scene, Feed(monkeypatch)
    ua, gateway = c.s.ids["ua"], c.gateways[0]
    add_item(c, ua)
    start = datetime(2026, 11, 18, 6, 0, tzinfo=UTC)
    drive(c, feed, ua, gateway, start, [(m, "3.5") for m in range(6)])
    response = c.s.admin.post(
        c.s.base + "/production/events",
        json={
            "client_command_id": str(uuid4()),
            "event_type": "MORTALITY",
            "occurred_at": "2026-11-18T14:00:00+08:00",
            "unit_id": ua,
            "count": "1",
        },
    )
    assert response.status_code == 201, response.text
    drive(c, feed, ua, gateway, start, [(m, "3.5") for m in range(6, 9)])
    [alert] = alerts(c)
    assert alert["condition"] == "ACTIVE" and alert["closed_reason"] is None
    assert [r["kind"] for r in logs(c, alert["alert_id"])] == ["OPENED"]


def test_flapping_opens_once_in_database(collection_scene, monkeypatch):
    c, feed = collection_scene, Feed(monkeypatch)
    ua, gateway = c.s.ids["ua"], c.gateways[0]
    add_item(c, ua)
    start = datetime(2026, 11, 18, 7, 0, tzinfo=UTC)
    counts = drive(c, feed, ua, gateway, start, [(m, "3.5" if m % 2 == 0 else "5") for m in range(40)])
    assert sum(x["opened"] for x in counts) == 1 and sum(x["recovered"] for x in counts) == 0
    [alert] = alerts(c)
    assert alert["condition"] == "ACTIVE" and [r["kind"] for r in logs(c, alert["alert_id"])] == ["OPENED"]
    assert alert["critical_since"] is None  # 预警级没有严重计时


def test_open_critical_sets_critical_since(collection_scene, monkeypatch):
    c, feed = collection_scene, Feed(monkeypatch)
    ua, gateway = c.s.ids["ua"], c.gateways[0]
    add_item(c, ua)
    start = datetime(2026, 11, 18, 9, 0, tzinfo=UTC)
    drive(c, feed, ua, gateway, start, [(m, "2.5") for m in range(7)])
    [alert] = alerts(c)
    assert alert["severity"] == "CRITICAL" and alert["critical_since"] == alert["opened_at"]


def test_untrusted_readings_never_open(collection_scene, monkeypatch):
    c, feed = collection_scene, Feed(monkeypatch)
    ua, gateway = c.s.ids["ua"], c.gateways[0]
    add_item(c, ua)
    start = datetime(2026, 11, 18, 8, 0, tzinfo=UTC)
    for minute in range(10):
        at = start + timedelta(minutes=minute)
        feed.readings[str(ua)] = [
            synthetic(c, ua, gateway, at, "1", collection_provenance={"resolution_state": "PENDING"})
        ]
        feed.now = at + timedelta(seconds=10)
        assert evaluate(c, feed.now)["opened"] == 0
    assert alerts(c) == []


def test_concurrent_open_is_absorbed_by_unique_index(collection_scene):
    c = collection_scene
    ua = c.s.ids["ua"]

    def twice(tx):
        values = {
            "organization_id": tx.org,
            "unit_id": ua,
            "station_id": c.s.ids["a"],
            "kind": "WATER",
            "metric_code": 41206,
            "severity": "WARNING",
            "threshold_text": "低于 4 mg/L",
        }
        first, created = e._insert_alert(tx, values)
        again, created_again = e._insert_alert(tx, {**values, "severity": "CRITICAL"})
        return created, created_again, first["alert_id"] == again["alert_id"]

    assert c.run(twice) == [True, False, True]
    assert len(alerts(c)) == 1


@pytest.mark.parametrize("missing", ["iot.alerts.read", "iot.telemetry.read"])
def test_evaluate_requires_read_permissions(collection_scene, monkeypatch, missing):
    c = collection_scene
    real = Tx.permissions
    monkeypatch.setattr(Tx, "permissions", lambda self: set(real(self)) - {missing})
    with pytest.raises(FarmError) as error:
        evaluate(c, datetime.now(UTC))
    assert error.value.status == 403


@pytest.mark.parametrize("by_base", ["serialization", "error"])
def test_serialization_failure_still_retries_whole_round(collection_scene, monkeypatch, by_base):
    """并发冲突要整轮重试，不能只跳过一口塘：按基地取时撞上，或退回逐塘后才撞上，都一样。"""
    c = collection_scene
    add_item(c, c.s.ids["ua"])
    calls = []

    def latest(tx, units, codes):
        calls.append(units)  # 只有一口塘：每次尝试先按基地取，出普通错误才再逐塘取
        fail_pond(tx, by_base if len(calls) % 2 else "serialization")

    monkeypatch.setattr(e, "_latest_readings", latest)
    with pytest.raises(FarmError) as error:
        evaluate(c, datetime.now(UTC))
    assert error.value.status == 503


def test_device_alert_stays_on_pond_skipped_this_round(collection_scene, monkeypatch):
    c = collection_scene
    ua, ub = c.s.ids["ua"], c.s.ids["ub"]
    gateway = c.gateways[0]
    add_item(c, ua)
    add_item(c, ub)
    now = datetime.now(UTC) + timedelta(minutes=31)
    broken = set()

    def latest(tx, units, codes):
        if str(units[0]) in broken:
            fail_pond(tx, "timeout")
        return [synthetic(c, u, gateway, now, "6") for u in units]

    monkeypatch.setattr(e, "_latest_readings", latest)
    monkeypatch.setattr(e, "_device_last_data", lambda tx, ids: {})
    assert evaluate(c, now)["device_opened"] == 1
    [device] = alerts(c, "DEVICE")
    broken.add(str(device["unit_id"]))  # 这一轮原塘读数超时被跳过
    assert evaluate(c, now + timedelta(minutes=1))["failed_units"] == 1
    [after] = alerts(c, "DEVICE")
    assert after["unit_id"] == device["unit_id"] and after["condition"] == "ACTIVE"


# ---------------------------------------------------------------- 并发：评价器 / 认领排队（两条真实连接）

import threading  # noqa: E402
import time  # noqa: E402
from uuid import UUID  # noqa: E402

from huahai_iot_farm import alert_cases, runtime_tasks  # noqa: E402
from huahai_iot_farm import models as fm  # noqa: E402


def _open_one(c, monkeypatch):
    feed = Feed(monkeypatch)
    ua, gateway = c.s.ids["ua"], c.gateways[0]
    add_item(c, ua)
    start = datetime.now(UTC) - timedelta(minutes=20)
    drive(c, feed, ua, gateway, start, [(m, "3.5") for m in range(7)])
    [alert] = alerts(c)
    return feed, alert


def _evaluate_once(c, at):
    return runtime_tasks.evaluate_once(
        c.s.service, {"user_id": c.s.ids["user"], "_independent_runtime_task": True}, c.s.ids["org"], now=at
    )


def _together(*jobs):
    barrier, out = threading.Barrier(len(jobs)), [None] * len(jobs)

    def go(i, job):
        barrier.wait()
        try:
            out[i] = ("ok", job())
        except Exception as error:  # noqa: BLE001 —— 收集各线程结果再统一断言
            out[i] = ("err", error)

    threads = [threading.Thread(target=go, args=(i, job)) for i, job in enumerate(jobs)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    return out


def test_two_evaluators_at_once_both_finish_without_duplicates(collection_scene, monkeypatch):
    """两个评价进程（两条真实连接）同时评价同一公司：排队执行，都成功，不重复开预警、不 503。"""
    c = collection_scene
    feed = Feed(monkeypatch)
    ua, gateway = c.s.ids["ua"], c.gateways[0]
    add_item(c, ua)
    start = datetime.now(UTC) - timedelta(minutes=20)
    for minute in range(8):
        at = start + timedelta(minutes=minute)
        feed.readings[str(ua)] = [synthetic(c, ua, gateway, at, "3.5")]
        feed.now = at + timedelta(seconds=10)
        results = _together(lambda: _evaluate_once(c, feed.now), lambda: _evaluate_once(c, feed.now))
        assert all(kind == "ok" for kind, _ in results), results
    [alert] = alerts(c)
    assert [r["kind"] for r in logs(c, alert["alert_id"])] == ["OPENED"]


def test_claim_during_evaluation_waits_instead_of_503_or_deadlock(collection_scene, monkeypatch):
    """评价器事务进行中有人点“我来处理”：排队等评价提交后再认领（快照包含评价器的更新），不 503、不死锁。"""
    c = collection_scene
    feed, alert = _open_one(c, monkeypatch)
    slow = feed.latest

    def latest(tx, unit_ids, codes):
        time.sleep(0.6)  # 让评价器事务多开一会儿，并在这期间刷新预警读数
        return slow(tx, unit_ids, codes)

    monkeypatch.setattr(e, "_latest_readings", latest)
    ua, gateway = c.s.ids["ua"], c.gateways[0]
    at = datetime.now(UTC)
    feed.readings[str(ua)] = [synthetic(c, ua, gateway, at, "3.4")]
    feed.now = at + timedelta(seconds=10)
    connect = c.s.service.repository.connect_factory

    def claimer():
        time.sleep(0.2)  # 评价器先拿到排队锁
        body = fm.AlertClaim(client_command_id=uuid4(), revision=alert["revision"])
        with alert_cases.case_lock(connect, c.s.ids["org"], alert["alert_id"]):
            return c.run(lambda tx: alert_cases.claim(tx, UUID(alert["alert_id"]), body))

    evaluated, claimed = _together(lambda: _evaluate_once(c, feed.now), claimer)
    assert evaluated[0] == "ok", evaluated
    assert claimed[0] == "ok", claimed
    assert claimed[1]["handling"] == "CLAIMED" and claimed[1]["last_value"] == "3.4"  # 看到了评价器刚写的读数


def test_many_concurrent_claims_one_wins_rest_conflict_not_503(collection_scene, monkeypatch):
    c = collection_scene
    _feed, alert = _open_one(c, monkeypatch)
    connect = c.s.service.repository.connect_factory

    def claimer():
        body = fm.AlertClaim(client_command_id=uuid4(), revision=alert["revision"])
        with alert_cases.case_lock(connect, c.s.ids["org"], alert["alert_id"]):
            return c.run(lambda tx: alert_cases.claim(tx, UUID(alert["alert_id"]), body))

    results = _together(*([claimer] * 6))
    oks = [r for kind, r in results if kind == "ok"]
    errors = [r for kind, r in results if kind == "err"]
    # 同一个人重复点“我来处理”不报错（视为已认领），所以全部成功或 409，绝不 503
    assert oks and all(isinstance(x, FarmError) and x.status == 409 for x in errors), errors
    assert not any(isinstance(x, FarmError) and x.status == 503 for x in errors)
    claimed = [r for r in logs(c, alert["alert_id"]) if r["kind"] == "CLAIMED"]
    assert len(claimed) == 1


def test_queue_timeout_returns_retryable_503(collection_scene, monkeypatch):
    c = collection_scene
    connect = c.s.service.repository.connect_factory
    monkeypatch.setattr(alert_cases, "CASE_LOCK_TIMEOUT", "200ms")
    with alert_cases.case_lock(connect, c.s.ids["org"], exclusive=True):
        with pytest.raises(FarmError) as busy, alert_cases.case_lock(connect, c.s.ids["org"], uuid4()):
            pass
    assert (busy.value.status, busy.value.code, busy.value.message) == (
        503, "RETRYABLE_UNAVAILABLE", "预警正在更新，请稍后重试"
    )
    with alert_cases.case_lock(connect, c.s.ids["org"], uuid4()):  # 释放后立即可用
        pass
