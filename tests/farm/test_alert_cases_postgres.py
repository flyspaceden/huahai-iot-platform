"""预警重做：预警列表、详情、认领、处理（含两人同时认领）。"""

import io
import threading
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from PIL import Image
from psycopg.types.json import Jsonb
from test_alert_settings_postgres import new_member, owner
from test_collection_postgres import collection_scene  # noqa: F401
from test_farm_postgres import ORG_PATH, I, clients, command, database, post, unit, upload  # noqa: F401
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene  # noqa: F401

from huahai_iot_farm import alert_cases, device_board
from huahai_iot_farm import models as m
from huahai_iot_farm.local_fixture import LOCAL_PROFILES
from huahai_iot_farm.repository import FarmError, PostgresFarmRepository

ADMIN, FARMER = LOCAL_PROFILES["admin"], LOCAL_PROFILES["farmer"]
NOW = datetime.now(UTC)


def make_alert(
    unit_id,
    *,
    org=None,
    kind="WATER",
    metric=41206,
    severity="WARNING",
    condition="ACTIVE",
    handling="NONE",
    opened_ago=timedelta(minutes=30),
    recovered_at=None,
    gateway_id=None,
    claimed_by=None,
    last="3.2",
    peak="2.8",
    threshold="低于 4 mg/L",
    conn=None,
):
    org = org or I["organization_id"]
    with (conn or owner)() as c:
        c.execute("SELECT set_config('farm.organization_id',%s,false)", (org,))
        station = c.execute(
            "SELECT station_id FROM farm.production_units WHERE unit_id=%s", (unit_id,)
        ).fetchone()[0]
        return str(
            c.execute(
                """INSERT INTO farm.alerts(organization_id,unit_id,station_id,kind,metric_code,severity,condition,handling,
 claimed_by,claimed_at,peak_value,last_value,threshold_text,opened_at,recovered_at,gateway_id)
 VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING alert_id""",
                (
                    org,
                    unit_id,
                    station,
                    kind,
                    metric if kind == "WATER" else None,
                    severity,
                    condition,
                    handling,
                    claimed_by,
                    NOW if claimed_by else None,
                    peak,
                    last,
                    threshold,
                    NOW - opened_ago,
                    recovered_at,
                    gateway_id,
                ),
            ).fetchone()[0]
        )


def add_log(alert_id, kind, *, org=None, actor=None, note=None, payload=None, at=None, conn=None):
    org = org or I["organization_id"]
    with (conn or owner)() as c:
        c.execute("SELECT set_config('farm.organization_id',%s,false)", (org,))
        c.execute(
            """INSERT INTO farm.alert_logs(organization_id,alert_id,at,kind,actor_id,note,payload)
 VALUES(%s,%s,%s,%s,%s,%s,%s)""",
            (org, alert_id, at or NOW, kind, actor, note, Jsonb(payload) if payload else None),
        )


def svc(database, user, fn):
    return PostgresFarmRepository(database).run(UUID(user), UUID(I["organization_id"]), fn)


def claim(alert_id, revision, **kw):
    return m.AlertClaim(client_command_id=uuid4(), revision=revision, **kw)


def handle_body(revision, measures=("AERATOR_ON",), **kw):
    return m.AlertHandle(client_command_id=uuid4(), revision=revision, measures=list(measures), **kw)


def row_of(result, alert_id):
    return next(i for i in result["items"] if i["alert_id"] == alert_id)


def test_list_counts_and_order(database, clients):
    u = unit(clients)
    warn_old = make_alert(u, metric=41206, opened_ago=timedelta(hours=3))
    crit = make_alert(
        u,
        metric=41201,
        severity="CRITICAL",
        opened_ago=timedelta(hours=1),
        last="35",
        peak="36",
        threshold="高于 34 ℃",
    )
    warn_new = make_alert(u, metric=41202, opened_ago=timedelta(minutes=30), last="9.2")
    claimed = make_alert(u, metric=41207, handling="CLAIMED", claimed_by=FARMER, last="0.6")
    handled = make_alert(u, metric=41208, handling="HANDLED", claimed_by=FARMER, last="0.3")
    today = make_alert(
        u,
        metric=41206,
        condition="RECOVERED",
        handling="CLAIMED",
        claimed_by=FARMER,
        opened_ago=timedelta(hours=2),
        recovered_at=NOW - timedelta(minutes=5),
    )
    auto = make_alert(
        u,
        metric=41201,
        condition="RECOVERED",
        opened_ago=timedelta(hours=2),
        recovered_at=NOW - timedelta(minutes=10),
    )
    old = make_alert(
        u,
        metric=41202,
        condition="RECOVERED",
        handling="HANDLED",
        claimed_by=FARMER,
        opened_ago=timedelta(days=3),
        recovered_at=NOW - timedelta(days=2),
    )
    closed = make_alert(u, metric=41207, condition="CLOSED", opened_ago=timedelta(hours=5))
    add_log(closed, "RULE_CHANGED", at=NOW - timedelta(hours=4), note="因修改提醒设置关闭")

    def lst(**kw):
        return svc(database, ADMIN, lambda tx: alert_cases.list_alerts(tx, unit_id=u, **kw))

    active = lst(status="active")
    assert [i["alert_id"] for i in active["items"]] == [crit, warn_new, warn_old]
    assert active["counts"] == {"active": 3, "handling": 2, "recovered_today": 2}
    top = active["items"][0]
    assert top["severity"] == "CRITICAL" and top["display_state"] == "OPEN" and top["metric_name"] == "水温"
    assert top["unit"] == "℃" and top["unit_name"] and top["station_name"] and top["last_value"] == "35"
    assert top["threshold_text"] == "高于 34 ℃" and top["handling"] == "NONE" and top["revision"] == 1
    assert 59 <= top["duration_minutes"] <= 62 and top["claimed_by_name"] is None
    handling = lst(status="handling")
    assert {i["alert_id"]: i["display_state"] for i in handling["items"]} == {
        claimed: "CLAIMED",
        handled: "HANDLED",
    }
    assert all(i["claimed_by_name"] == "现场员工" for i in handling["items"])
    ended = lst(status="ended")
    states = {i["alert_id"]: i["display_state"] for i in ended["items"]}
    assert states == {today: "RECOVERED", auto: "AUTO_RECOVERED", old: "RECOVERED", closed: "CLOSED"}
    assert row_of(ended, today)["duration_minutes"] == pytest.approx(115, abs=2)  # 恢复时刻 - 开始时刻
    assert row_of(ended, closed)["duration_minutes"] == pytest.approx(60, abs=2)  # 以关闭日志为终点
    only_device = lst(status="active", kind="DEVICE")
    assert only_device["items"] == []
    # 分页：每页 1 条，顺序与整页一致
    seen, cursor = [], None
    while True:
        page = lst(status="active", limit=1, cursor=cursor)
        seen += [i["alert_id"] for i in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == [crit, warn_new, warn_old]
    with pytest.raises(FarmError) as bad:
        lst(status="active", cursor="not-a-cursor")
    assert bad.value.status == 409
    with pytest.raises(FarmError) as bad_status:
        lst(status="whatever")
    assert bad_status.value.status == 422
    # 游标签名：改动内容、挪到别的筛选或换一个人都失效（409），只能按原样续读
    import base64
    import json

    first = lst(status="active", limit=1)["next_cursor"]
    encoded, signature = first.split(".")
    raw = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
    raw[0] = 0  # 篡改位置
    forged = base64.urlsafe_b64encode(json.dumps(raw).encode()).decode().rstrip("=") + "." + signature
    unsigned = base64.urlsafe_b64encode(json.dumps(raw[:3]).encode()).decode().rstrip("=")  # 旧版未签名格式
    for cursor in (forged, unsigned, first + "0"):
        with pytest.raises(FarmError) as tampered:
            lst(status="active", limit=1, cursor=cursor)
        assert tampered.value.code == "CURSOR_INVALID"
    with pytest.raises(FarmError) as other_filter:
        lst(status="active", kind="WATER", limit=1, cursor=first)
    assert other_filter.value.code == "CURSOR_INVALID"
    with pytest.raises(FarmError) as other_person:
        svc(database, FARMER, lambda tx: alert_cases.list_alerts(tx, unit_id=u, status="active", cursor=first))
    assert other_person.value.code == "CURSOR_INVALID"
    assert lst(status="active", limit=1, cursor=first)["items"][0]["alert_id"] == warn_new

    # M10：注入稳定密钥后，“另一个进程 / 重启后”（同一密钥、不同进程随机密钥）照样认；换了密钥不认
    def keyed(key, **kw):
        def fn(tx):
            tx.alert_cursor_key = key
            return alert_cases.list_alerts(tx, unit_id=u, status="active", **kw)

        return svc(database, ADMIN, fn)

    stable = b"k" * 32
    issued = keyed(stable, limit=1)["next_cursor"]
    original = alert_cases._PROCESS_CURSOR_KEY
    try:
        alert_cases._PROCESS_CURSOR_KEY = b"another-process-random-key-xxxx!"  # 模拟另一个进程
        assert keyed(stable, limit=1, cursor=issued)["items"][0]["alert_id"] == warn_new
        with pytest.raises(FarmError) as rotated:
            keyed(b"z" * 32, limit=1, cursor=issued)
        assert rotated.value.code == "CURSOR_INVALID"
    finally:
        alert_cases._PROCESS_CURSOR_KEY = original


def test_claim_then_handle_states(database, clients):
    u = unit(clients)
    a = make_alert(u)
    got = svc(database, FARMER, lambda tx: alert_cases.claim(tx, a, claim(a, 1)))
    assert got["handling"] == "CLAIMED" and got["display_state"] == "CLAIMED" and got["revision"] == 2
    assert got["claimed_by_name"] == "现场员工"
    # “是不是我”按当前账号计算：认领人本人为 True，其他人看同一条为 False
    assert got["claimed_by_me"] is True and got["handled_by_me"] is False
    seen = svc(database, ADMIN, lambda tx: alert_cases.alert_detail(tx, a))
    assert seen["claimed_by_me"] is False and seen["handled_by_me"] is False
    done = svc(
        database,
        FARMER,
        lambda tx: alert_cases.handle(
            tx, a, handle_body(2, ["AERATOR_ON", "STOP_FEED", "AERATOR_ON"], note="已开增氧机")
        ),
    )
    assert done["handling"] == "HANDLED" and done["display_state"] == "HANDLED" and done["revision"] == 3
    assert done["claimed_by_me"] is True and done["handled_by_me"] is True
    assert [(x["kind"], x["actor_name"]) for x in done["logs"]] == [
        ("CLAIMED", "现场员工"),
        ("HANDLED", "现场员工"),
    ]
    last = done["logs"][-1]
    assert (
        last["measures"] == ["AERATOR_ON", "STOP_FEED"]
        and last["note"] == "已开增氧机"
        and last["photo_ids"] == []
    )
    listed = svc(database, ADMIN, lambda tx: alert_cases.list_alerts(tx, status="handling", unit_id=u))
    assert [i["alert_id"] for i in listed["items"]] == [a]
    assert listed["items"][0]["claimed_by_me"] is False and listed["items"][0]["handled_by_me"] is False
    mine = svc(database, FARMER, lambda tx: alert_cases.list_alerts(tx, status="handling", unit_id=u))
    assert mine["items"][0]["claimed_by_me"] is True and mine["items"][0]["handled_by_me"] is True
    # 补充一条备注：不改版本，只加日志
    noted = svc(
        database,
        ADMIN,
        lambda tx: alert_cases.add_note(
            tx, a, m.AlertNote(client_command_id=uuid4(), note="水色偏绿，明早再看")
        ),
    )
    assert noted["revision"] == 3 and noted["logs"][-1]["kind"] == "NOTE"
    assert (
        noted["logs"][-1]["actor_name"] == "公司管理员" and noted["logs"][-1]["note"] == "水色偏绿，明早再看"
    )
    # 别人可以接手处理（夜班）：留下“改由…处理”记录，认领人换成接手的人
    took = svc(database, ADMIN, lambda tx: alert_cases.handle(tx, a, handle_body(3, ["WATER_CHANGE"])))
    assert took["handling"] == "HANDLED" and took["claimed_by_name"] == "公司管理员" and took["revision"] == 4
    assert took["claimed_by_me"] is True and took["handled_by_me"] is True
    claimed_logs = [x for x in took["logs"] if x["kind"] == "CLAIMED"]
    assert claimed_logs[-1]["note"] == "改由公司管理员处理"
    assert claimed_logs[-1]["payload"] == {"takeover": True, "from": FARMER}
    # 原认领人拿着旧版本再提交：被拒绝并告知是谁处理的
    with pytest.raises(FarmError) as stale:
        svc(database, FARMER, lambda tx: alert_cases.handle(tx, a, handle_body(3)))
    assert stale.value.status == 409 and stale.value.message == "已由公司管理员处理，请刷新后再看"
    # 认领本身仍然独占：别人不能“认领”已被认领的预警；本人重复认领是空操作
    with pytest.raises(FarmError) as other:
        svc(database, FARMER, lambda tx: alert_cases.claim(tx, a, claim(a, 4)))
    assert other.value.code == "ALREADY_CLAIMED" and "公司管理员" in other.value.message
    same = svc(database, ADMIN, lambda tx: alert_cases.claim(tx, a, claim(a, 1)))
    assert same["revision"] == 4 and same["claimed_by_name"] == "公司管理员"
    again = svc(database, ADMIN, lambda tx: alert_cases.handle(tx, a, handle_body(4, ["STOP_FEED"])))
    assert again["handling"] == "HANDLED" and again["revision"] == 5
    again_logs = [x for x in again["logs"] if x["kind"] == "CLAIMED"]
    assert len(again_logs) == len(claimed_logs)  # 本人再处理不算接手
    # 已恢复的预警不能再认领或处理，但仍可补备注
    with svc_owner() as c:
        c.execute("UPDATE farm.alerts SET condition='RECOVERED',recovered_at=now() WHERE alert_id=%s", (a,))
    with pytest.raises(FarmError) as ended:
        svc(database, FARMER, lambda tx: alert_cases.handle(tx, a, handle_body(5)))
    assert ended.value.status == 409 and ended.value.code == "ALERT_ENDED"
    shown = svc(database, FARMER, lambda tx: alert_cases.alert_detail(tx, a))
    assert shown["display_state"] == "RECOVERED"


def svc_owner():
    c = owner()
    c.execute("SELECT set_config('farm.organization_id',%s,false)", (I["organization_id"],))
    return c


@pytest.mark.parametrize("round_", range(4))
def test_concurrent_claim_one_wins(database, clients, round_):
    u = unit(clients)
    a = make_alert(u, severity="CRITICAL")
    barrier = threading.Barrier(2)
    outcomes = {}

    def go(name, user):
        def body(tx):
            return alert_cases.claim(tx, a, claim(a, 1))

        barrier.wait()
        try:
            outcomes[name] = ("ok", svc(database, user, body))
        except FarmError as error:
            outcomes[name] = ("err", error)

    threads = [threading.Thread(target=go, args=pair) for pair in (("farmer", FARMER), ("admin", ADMIN))]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    kinds = sorted(v[0] for v in outcomes.values())
    assert kinds == ["err", "ok"], outcomes
    winner = next(k for k, v in outcomes.items() if v[0] == "ok")
    loser = next(v[1] for v in outcomes.values() if v[0] == "err")
    winner_name = {"farmer": "现场员工", "admin": "公司管理员"}[winner]
    assert (
        loser.status == 409 and loser.code == "ALREADY_CLAIMED" and loser.message == f"已由{winner_name}处理"
    )
    with svc_owner() as c:
        logs = c.execute(
            "SELECT count(*) FROM farm.alert_logs WHERE alert_id=%s AND kind='CLAIMED'", (a,)
        ).fetchone()[0]
        row = c.execute(
            "SELECT handling,revision,claimed_by FROM farm.alerts WHERE alert_id=%s", (a,)
        ).fetchone()
    assert logs == 1 and row[0] == "CLAIMED" and row[1] == 2
    assert str(row[2]) == {"farmer": FARMER, "admin": ADMIN}[winner]


def test_handle_without_claim_autoclaims(database, clients):
    u = unit(clients)
    a = make_alert(u)
    done = svc(
        database, FARMER, lambda tx: alert_cases.handle(tx, a, handle_body(1, ["REDUCE_FEED"], note="  "))
    )
    assert done["handling"] == "HANDLED" and done["claimed_by_name"] == "现场员工" and done["revision"] == 2
    kinds = [x["kind"] for x in done["logs"]]
    assert kinds == ["CLAIMED", "HANDLED"] and done["logs"][0]["payload"] == {"auto": True}
    assert done["logs"][1]["note"] is None
    # 两人同时直接“处理”：只有一人成功
    b = make_alert(u, metric=41201)
    svc(database, ADMIN, lambda tx: alert_cases.handle(tx, b, handle_body(1)))
    with pytest.raises(FarmError) as lost:
        svc(database, FARMER, lambda tx: alert_cases.handle(tx, b, handle_body(1)))
    assert lost.value.status == 409 and lost.value.message == "已由公司管理员处理，请刷新后再看"


def test_revision_conflict(database, clients):
    u = unit(clients)
    a = make_alert(u)
    with pytest.raises(FarmError) as stale:
        svc(database, FARMER, lambda tx: alert_cases.claim(tx, a, claim(a, 7)))
    assert stale.value.status == 409 and stale.value.code == "VERSION_CONFLICT"
    svc(database, FARMER, lambda tx: alert_cases.claim(tx, a, claim(a, 1)))
    with pytest.raises(FarmError) as stale_handle:
        svc(database, FARMER, lambda tx: alert_cases.handle(tx, a, handle_body(1)))
    assert stale_handle.value.status == 409 and stale_handle.value.code == "VERSION_CONFLICT"
    # 评价器升级后版本变化：持旧版本的人必须刷新后再处理
    b = make_alert(u, metric=41201)
    with svc_owner() as c:
        c.execute("UPDATE farm.alerts SET severity='CRITICAL',revision=revision+1 WHERE alert_id=%s", (b,))
    with pytest.raises(FarmError) as escalated:
        svc(database, FARMER, lambda tx: alert_cases.claim(tx, b, claim(b, 1)))
    assert escalated.value.code == "VERSION_CONFLICT"
    ok = svc(database, FARMER, lambda tx: alert_cases.claim(tx, b, claim(b, 2)))
    assert ok["revision"] == 3


def test_no_access_unit_hidden(database, clients):
    mine, theirs = unit(clients), unit(clients)
    member = new_member(unit_scope=mine)
    a_mine, a_theirs = make_alert(mine), make_alert(theirs)
    got = svc(database, member, lambda tx: alert_cases.list_alerts(tx, status="active"))
    ids = {i["alert_id"] for i in got["items"]}
    assert a_mine in ids and a_theirs not in ids
    assert svc(database, member, lambda tx: alert_cases.alert_detail(tx, a_mine))["unit_id"] == mine
    for fn in (
        lambda tx: alert_cases.alert_detail(tx, a_theirs),
        lambda tx: alert_cases.claim(tx, a_theirs, claim(a_theirs, 1)),
        lambda tx: alert_cases.handle(tx, a_theirs, handle_body(1)),
        lambda tx: alert_cases.add_note(tx, a_theirs, m.AlertNote(client_command_id=uuid4(), note="x")),
        lambda tx: alert_cases.list_alerts(tx, status="active", unit_id=theirs),
    ):
        with pytest.raises(FarmError) as hidden:
            svc(database, member, fn)
        assert hidden.value.status == 404
    with svc_owner() as c:
        assert (
            c.execute("SELECT handling FROM farm.alerts WHERE alert_id=%s", (a_theirs,)).fetchone()[0]
            == "NONE"
        )
    # 范围被收回后，旧回执也不能再被重放出来
    body = claim(a_mine, 1)
    first = svc(database, member, lambda tx: alert_cases.claim(tx, a_mine, body))
    assert first["handling"] == "CLAIMED"
    with svc_owner() as c:
        c.execute("DELETE FROM farm.member_scopes WHERE unit_id=%s", (mine,))
    with pytest.raises(FarmError) as revoked:
        svc(database, member, lambda tx: alert_cases.claim(tx, a_mine, body))
    assert revoked.value.status in {403, 404}


def test_counts_only_cover_visible_units(database, clients):
    mine, theirs = unit(clients), unit(clients)
    member = new_member(unit_scope=mine)
    make_alert(mine, severity="CRITICAL")
    make_alert(theirs, severity="CRITICAL")
    make_alert(theirs, metric=41201)
    seen = svc(database, member, lambda tx: alert_cases.list_alerts(tx, status="active", unit_id=mine))
    assert seen["counts"]["active"] == 1
    whole = svc(database, member, lambda tx: alert_cases.list_alerts(tx, status="active"))
    everyone = svc(database, ADMIN, lambda tx: alert_cases.list_alerts(tx, status="active"))
    assert whole["counts"]["active"] < everyone["counts"]["active"]
    assert all(i["unit_id"] == mine for i in whole["items"] if i["unit_id"] in {mine, theirs})


def test_detail_renders_evaluator_logs_deliveries_and_suggestion(database, clients, monkeypatch):
    u = unit(clients)
    a = make_alert(u, severity="CRITICAL", last="2.6", peak="2.4", threshold="低于 3 mg/L")
    t0 = NOW - timedelta(minutes=50)
    add_log(
        a,
        "OPENED",
        at=t0,
        payload={
            "kind": "WATER",
            "metric_code": 41206,
            "value": "3.8",
            "severity": "WARNING",
            "threshold_text": "低于 4 mg/L",
            "notes": ["探头未校准"],
        },
    )
    add_log(
        a, "ESCALATED", at=t0 + timedelta(minutes=20), payload={"from": "WARNING", "severity": "CRITICAL"}
    )
    add_log(
        a,
        "NOTE",
        at=t0 + timedelta(minutes=25),
        note="数据中断，最后读数 10:20",
        payload={"reason": "DATA_INTERRUPTED", "text": "x"},
    )
    add_log(a, "RECOVERED", at=t0 + timedelta(minutes=30), payload={"kind": "WATER"})
    add_log(
        a,
        "RULE_CHANGED",
        at=t0 + timedelta(minutes=31),
        note="因修改提醒设置关闭",
        payload={"reason": "ITEM_DISABLED"},
    )
    with svc_owner() as c:
        c.execute("SELECT set_config('farm.organization_id',%s,false)", (I["organization_id"],))
        for user, channel, status, reason in [
            (FARMER, "MINIAPP", "SENT", None),
            (ADMIN, "MINIAPP", "SKIPPED", "没有订阅次数"),
            (ADMIN, "WECHAT_OA", "SKIPPED", "未绑定服务号"),
            (ADMIN, "SMS", "SKIPPED", "短信未配置"),
        ]:
            c.execute(
                """INSERT INTO farm.alert_deliveries(organization_id,alert_id,user_id,channel,purpose,status,reason)
 VALUES(%s,%s,%s,%s,'OPEN',%s,%s)""",
                (I["organization_id"], a, user, channel, status, reason),
            )
    monkeypatch.setattr(
        alert_cases,
        "_telemetry_rows",
        lambda tx, unit_id, metric, since_ms, until_ms: [
            {
                "metric_code": 41206,
                "observed_at": "2026-11-18T10:00:00+00:00",
                "original": {"value_text": "3.50", "quality": "GOOD", "source_type": "DEVICE"},
            },
            {
                "metric_code": 41206,
                "observed_at": "2026-11-18T09:55:00+00:00",
                "original": {"value_text": "3.9", "quality": "GOOD"},
            },
            {
                "metric_code": 41206,
                "observed_at": "2026-11-18T10:05:00+00:00",
                "original": {"value_text": "1", "quality": "BAD"},
            },
            {
                "metric_code": 41201,
                "observed_at": "2026-11-18T10:05:00+00:00",
                "original": {"value_text": "26", "quality": "GOOD"},
            },
            {
                "metric_code": 41206,
                "observed_at": "2026-11-18T10:06:00+00:00",
                "original": {"value_text": "9", "quality": "GOOD", "source_type": "MANUAL"},
            },
        ],
    )
    d = svc(database, FARMER, lambda tx: alert_cases.alert_detail(tx, a))
    assert [x["kind"] for x in d["logs"]] == ["OPENED", "ESCALATED", "NOTE", "RECOVERED", "RULE_CHANGED"]
    assert (
        d["logs"][0]["payload"]["notes"] == ["探头未校准"]
        and d["logs"][2]["note"] == "数据中断，最后读数 10:20"
    )
    assert d["logs"][0]["actor_name"] is None and set(d["logs"][0]) == {
        "log_id",
        "at",
        "kind",
        "actor_name",
        "measures",
        "note",
        "photo_ids",
        "payload",
    }
    assert d["series"] == [
        {"t": "2026-11-18T09:55:00+00:00", "v": "3.9"},
        {"t": "2026-11-18T10:00:00+00:00", "v": "3.5"},
    ]
    assert d["suggestion"] == "开增氧机，暂停投喂，30 分钟后复看读数"
    assert sorted((x["user_name"], x["channel"], x["status"]) for x in d["deliveries"]) == sorted(
        [
            ("现场员工", "MINIAPP", "SENT"),
            ("公司管理员", "MINIAPP", "SKIPPED"),
            ("公司管理员", "WECHAT_OA", "SKIPPED"),
            ("公司管理员", "SMS", "SKIPPED"),
        ]
    )
    assert next(x for x in d["deliveries"] if x["channel"] == "SMS")["reason"] == "短信未配置"
    # 每条发送带 user_id：同名的两个人在页面上也能分开
    assert sorted((str(x["user_id"]), x["channel"]) for x in d["deliveries"]) == sorted(
        [(FARMER, "MINIAPP"), (ADMIN, "MINIAPP"), (ADMIN, "WECHAT_OA"), (ADMIN, "SMS")]
    )
    assert d["no_channel_users"] == ["公司管理员"]
    assert d["last_value"] == "2.6" and d["peak_value"] == "2.4" and d["severity"] == "CRITICAL"


def test_series_needs_telemetry_permission_and_degrades(database, clients):
    u = unit(clients)
    a = make_alert(u)
    # 真实读数接口在本地库里没有数据：返回空列表，不报错
    assert svc(database, ADMIN, lambda tx: alert_cases.alert_detail(tx, a))["series"] == []
    assert svc(database, FARMER, lambda tx: alert_cases.alert_detail(tx, a))["series"] == []
    # 读数接口本身在事务里可调用（函数存在、授权可执行）
    rows = svc(database, ADMIN, lambda tx: alert_cases._telemetry_rows(tx, u, 41206, 0, 1000))
    assert rows == []


def test_suggestions_per_metric():
    s = alert_cases.suggestion
    assert s("WATER", 41201) == "加注新水或遮阴，减少投喂"
    assert s("WATER", 41202) == "少量换水，检查水色和藻相"
    assert s("WATER", 41207) == s("WATER", 41208) == "换水并减少投喂，必要时用水质改良剂"
    assert s("DEVICE", None) == "检查网关供电和网络，必要时报修"
    assert s("WATER", 41999) == "现场核实后处理"


def test_rain_suggestion_follows_base_units():
    """暴雨建议按基地里有什么写埂：纯地块基地不出现“塘”。"""
    s = alert_cases.suggestion
    assert s("WEATHER", 41117, "RAIN", ("FIELD",)) == "疏通沟渠及时排水，检查棚架和田埂"
    assert s("WEATHER", 41117, "RAIN", ("POND",)) == "疏通沟渠及时排水，检查棚架和塘埂"
    assert s("WEATHER", 41117, "RAIN", ("POND", "FIELD")) == "疏通沟渠及时排水，检查棚架、塘埂和田埂"
    assert s("WEATHER", 41117, "RAIN") == "疏通沟渠及时排水，检查棚架和塘埂"  # 查不到单元：照旧
    assert "塘" not in s("WEATHER", 41117, "RAIN", ("FIELD",))
    assert s("WEATHER", 41101, "HEAT", ("FIELD",)) == "遮阳降温，早晚补水，避开正午作业"

    class Tx:
        org = "org"

        def all(self, sql, params):
            assert "status='ACTIVE'" in sql and params == ("org", "s1")
            return [{"unit_type": "FIELD"}]

    weather = {"kind": "WEATHER", "station_id": "s1"}
    assert alert_cases._base_unit_types(Tx(), weather) == ("FIELD",)
    assert alert_cases._base_unit_types(Tx(), {"kind": "WATER", "station_id": "s1"}) == ()


def test_handle_validation_and_photos(database, clients):
    u = unit(clients)
    a = make_alert(u)
    with pytest.raises(ValueError):
        m.AlertHandle(client_command_id=uuid4(), revision=1, measures=[])
    with pytest.raises(ValueError):
        m.AlertHandle(client_command_id=uuid4(), revision=1, measures=["NOPE"])
    with pytest.raises(ValueError):
        m.AlertHandle(
            client_command_id=uuid4(), revision=1, measures=["OTHER"], photo_ids=[uuid4() for _ in range(7)]
        )
    with pytest.raises(ValueError):
        m.AlertHandle(client_command_id=uuid4(), revision=1, measures=["OTHER"], note="x" * 501)
    with pytest.raises(FarmError) as only_device:
        svc(
            database,
            FARMER,
            lambda tx: alert_cases.handle(tx, a, handle_body(1, ["DEVICE_REPAIR"], create_work_order=True)),
        )
    assert only_device.value.status == 422
    with pytest.raises(FarmError) as ghost:
        svc(database, FARMER, lambda tx: alert_cases.handle(tx, a, handle_body(1, photo_ids=[uuid4()])))
    assert ghost.value.status == 422 and ghost.value.code == "PHOTO_INVALID"
    # 失败的处理没有留下半截记录
    with svc_owner() as c:
        assert c.execute("SELECT handling FROM farm.alerts WHERE alert_id=%s", (a,)).fetchone()[0] == "NONE"
        assert c.execute("SELECT count(*) FROM farm.alert_logs WHERE alert_id=%s", (a,)).fetchone()[0] == 0
    image = io.BytesIO()
    Image.new("RGB", (10, 10), "teal").save(image, format="PNG")
    asset = upload(clients["farmer"], image.getvalue())
    loose = post(clients["farmer"], "/photos", command(asset_id=asset, capture_kind="CAMERA"))["photo_id"]
    with pytest.raises(FarmError) as unassigned:  # 没有归到塘的照片不能当这口塘的处理凭证
        svc(database, FARMER, lambda tx: alert_cases.handle(tx, a, handle_body(1, photo_ids=[UUID(loose)])))
    assert unassigned.value.code == "PHOTO_INVALID" and "没有归到这个塘或地块" in unassigned.value.message
    image = io.BytesIO()
    Image.new("RGB", (10, 10), "olive").save(image, format="PNG")
    asset = upload(clients["farmer"], image.getvalue())
    photo = post(clients["farmer"], "/photos", command(asset_id=asset, capture_kind="CAMERA", unit_id=u))["photo_id"]
    done = svc(
        database,
        FARMER,
        lambda tx: alert_cases.handle(tx, a, handle_body(1, photo_ids=[UUID(photo), UUID(photo)])),
    )
    assert done["logs"][-1]["photo_ids"] == [photo]


def test_device_alert_rejects_water_measures(database, clients):
    u = unit(clients)
    device = make_alert(u, kind="DEVICE", gateway_id=str(uuid4()), threshold="超过 30 分钟没有数据", last=None, peak=None)
    water = make_alert(u)
    for bad in (["AERATOR_ON"], ["OTHER", "WATER_CHANGE"], ["MEDICATE"]):
        with pytest.raises(FarmError) as error:
            svc(database, FARMER, lambda tx: alert_cases.handle(tx, device, handle_body(1, bad)))
        assert error.value.code == "MEASURE_NOT_ALLOWED" and error.value.status == 422
    with svc_owner() as c:  # 被拒绝的处理没有留下半截记录
        assert c.execute("SELECT handling FROM farm.alerts WHERE alert_id=%s", (device,)).fetchone()[0] == "NONE"
        assert c.execute("SELECT count(*) FROM farm.alert_logs WHERE alert_id=%s", (device,)).fetchone()[0] == 0
    done = svc(database, FARMER, lambda tx: alert_cases.handle(tx, device, handle_body(1, ["FALSE_ALARM", "OTHER"])))
    assert done["handling"] == "HANDLED"
    # 水质预警不受影响，仍可选设备检修之外的任意措施
    ok = svc(database, FARMER, lambda tx: alert_cases.handle(tx, water, handle_body(1, ["AERATOR_ON", "WATER_CHANGE"])))
    assert ok["handling"] == "HANDLED"


def test_device_handle_creates_work_order(collection_scene):
    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway)
    org, ua = c.s.ids["org"], c.s.ids["ua"]
    alert = make_alert(
        ua,
        org=org,
        kind="DEVICE",
        severity="WARNING",
        gateway_id=gateway,
        threshold="超过 30 分钟没有数据",
        last=None,
        peak=None,
        conn=c.s.owner,
    )
    shown = c.run(lambda tx: alert_cases.alert_detail(tx, alert))
    assert (
        shown["kind"] == "DEVICE"
        and shown["metric_name"]
        and shown["suggestion"] == "检查网关供电和网络，必要时报修"
    )
    assert shown["series"] == [] and shown["last_value"] is None
    done = c.run(
        lambda tx: alert_cases.handle(
            tx, alert, handle_body(1, ["DEVICE_REPAIR"], note="盒子没电", create_work_order=True)
        )
    )
    assert done["handling"] == "HANDLED"
    handled = done["logs"][-1]
    order_id = handled["payload"]["work_order_id"]
    orders = c.run(lambda tx: device_board.list_orders(tx, status="ACTIVE", device_id=gateway))["items"]
    assert [str(o["order_id"]) for o in orders] == [order_id]
    assert (
        orders[0]["detail"] == "盒子没电" and "预警" in orders[0]["title"] and str(orders[0]["unit_id"]) == ua
    )
    # 再处理一次不会重复开单
    c.run(lambda tx: alert_cases.handle(tx, alert, handle_body(2, ["DEVICE_REPAIR"], create_work_order=True)))
    orders = c.run(lambda tx: device_board.list_orders(tx, status="ACTIVE", device_id=gateway))["items"]
    assert len(orders) == 1
    # 没有勾选“同时报修”时不开单
    other = make_alert(
        ua,
        org=org,
        kind="DEVICE",
        gateway_id=c.gateways[1],
        threshold="x",
        last=None,
        peak=None,
        conn=c.s.owner,
    )
    c.deploy(c.gateways[1], ua)
    c.run(lambda tx: alert_cases.handle(tx, other, handle_body(1, ["DEVICE_REPAIR"])))
    assert (
        c.run(lambda tx: device_board.list_orders(tx, status="ACTIVE", device_id=c.gateways[1]))["items"]
        == []
    )


def test_pond_member_device_handle_files_work_order(collection_scene):
    """没有 collection.read 的塘成员：处理自己塘里的设备离线预警时也能同时报修（按塘范围）。"""
    c = collection_scene
    gateway = c.gateways[0]
    org, ua, peer = c.s.ids["org"], c.s.ids["ua"], c.s.ids["peer"]
    c.deploy(gateway, ua)
    c.sql(
        """INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by)
        SELECT %s,membership_id,%s,%s FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s""",
        (org, ua, c.s.ids["user"], org, peer),
    )
    alert = make_alert(
        ua, org=org, kind="DEVICE", gateway_id=gateway, threshold="超过 30 分钟没有数据", last=None, peak=None,
        conn=c.s.owner,
    )
    done = c.run(
        lambda tx: alert_cases.handle(tx, alert, handle_body(1, ["DEVICE_REPAIR"], create_work_order=True)), peer
    )
    assert done["work_order"]["created"] is True
    orders = c.run(lambda tx: device_board.list_orders(tx, device_id=gateway), peer)["items"]
    assert [str(o["order_id"]) for o in orders] == [done["work_order"]["work_order_id"]]


def test_http_routes_roundtrip_and_replay(clients):
    farmer, admin = clients["farmer"], clients["admin"]
    u = unit(clients)
    a = make_alert(u, severity="CRITICAL")
    listed = farmer.get(ORG_PATH + "/alerts", params={"status": "active", "unit_id": u})
    assert listed.status_code == 200, listed.text
    data = listed.json()["data"]
    assert [i["alert_id"] for i in data["items"]] == [a] and data["counts"]["active"] == 1
    assert farmer.get(ORG_PATH + "/alerts", params={"status": "bogus"}).status_code == 422
    detail = farmer.get(ORG_PATH + f"/alerts/{a}")
    assert detail.status_code == 200 and detail.json()["data"]["logs"] == []
    assert farmer.get(ORG_PATH + f"/alerts/{uuid4()}").status_code == 404
    body = command(revision=1)
    first = farmer.post(ORG_PATH + f"/alerts/{a}/claim", json=body)
    assert first.status_code == 200, first.text
    assert first.json()["data"]["handling"] == "CLAIMED" and first.json()["data"]["replayed"] is False
    replay = farmer.post(ORG_PATH + f"/alerts/{a}/claim", json=body)
    assert replay.status_code == 200 and replay.json()["data"]["replayed"] is True
    loser = admin.post(ORG_PATH + f"/alerts/{a}/claim", json=command(revision=1))
    assert loser.status_code == 409 and loser.json()["error"]["reason_code"] == "ALREADY_CLAIMED"
    assert loser.json()["error"]["message"] == "已由现场员工处理"
    handled = farmer.post(
        ORG_PATH + f"/alerts/{a}/handle",
        json=command(
            revision=2,
            measures=["AERATOR_ON", "STOP_FEED"],
            note="开了两台",
            photo_ids=[],
            create_work_order=False,
        ),
    )
    assert handled.status_code == 200, handled.text
    assert handled.json()["data"]["display_state"] == "HANDLED"
    note = admin.post(ORG_PATH + f"/alerts/{a}/notes", json=command(note="我晚上再来看"))
    assert note.status_code == 200 and note.json()["data"]["logs"][-1]["kind"] == "NOTE"
    assert (
        farmer.post(ORG_PATH + f"/alerts/{a}/handle", json=command(revision=3, measures=[])).status_code
        == 422
    )
    assert farmer.post(ORG_PATH + f"/alerts/{a}/notes", json=command(note="")).status_code == 422
    assert (
        farmer.post(
            ORG_PATH + f"/alerts/{a}/claim", json={**command(revision=1), "actor_id": ADMIN}
        ).status_code
        == 422
    )
    ended = farmer.get(ORG_PATH + "/alerts", params={"status": "handling", "unit_id": u}).json()["data"]
    assert [i["alert_id"] for i in ended["items"]] == [a]


@pytest.mark.parametrize("round_", range(3))
def test_concurrent_handles_one_wins(database, clients, round_):
    u = unit(clients)
    a = make_alert(u, severity="CRITICAL")
    barrier = threading.Barrier(2)
    outcomes = {}

    def go(name, user):
        barrier.wait()
        try:
            outcomes[name] = ("ok", svc(database, user, lambda tx: alert_cases.handle(tx, a, handle_body(1))))
        except FarmError as error:
            outcomes[name] = ("err", error)

    threads = [threading.Thread(target=go, args=pair) for pair in (("farmer", FARMER), ("admin", ADMIN))]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert sorted(v[0] for v in outcomes.values()) == ["err", "ok"], outcomes
    winner = next(k for k, v in outcomes.items() if v[0] == "ok")
    loser = next(v[1] for v in outcomes.values() if v[0] == "err")
    name = {"farmer": "现场员工", "admin": "公司管理员"}[winner]
    assert loser.status == 409 and loser.message == f"已由{name}处理，请刷新后再看"
    with svc_owner() as c:
        n = c.execute(
            "SELECT count(*) FROM farm.alert_logs WHERE alert_id=%s AND kind='HANDLED'", (a,)
        ).fetchone()[0]
    assert n == 1


def test_note_whitespace_and_photo_other_unit(database, clients, monkeypatch):
    with pytest.raises(ValueError):
        m.AlertNote(client_command_id=uuid4(), note="   ")
    assert m.AlertNote(client_command_id=uuid4(), note="  好  ").note == "好"
    u = unit(clients)
    a = make_alert(u)
    from huahai_iot_farm.repository import Tx

    other = uuid4()
    monkeypatch.setattr(Tx, "photo", lambda self, photo_id=None, record_id=None: {"unit_id": other})
    with pytest.raises(FarmError) as wrong:
        svc(database, FARMER, lambda tx: alert_cases.handle(tx, a, handle_body(1, photo_ids=[uuid4()])))
    assert wrong.value.code == "PHOTO_INVALID"
    monkeypatch.setattr(Tx, "photo", lambda self, photo_id=None, record_id=None: {"unit_id": None})
    with pytest.raises(FarmError) as loose:
        svc(database, FARMER, lambda tx: alert_cases.handle(tx, a, handle_body(1, photo_ids=[uuid4()])))
    assert loose.value.code == "PHOTO_INVALID"
    # 没有塘的设备预警：只能用同样没有归塘的照片
    class Stub:
        def __init__(self, photo_unit):
            self.photo_unit = photo_unit

        def photo(self, photo_id=None, record_id=None):
            return {"unit_id": self.photo_unit}

    pid = uuid4()
    assert alert_cases._photos(Stub(None), [pid], None) == [str(pid)]
    with pytest.raises(FarmError):
        alert_cases._photos(Stub(u), [pid], None)
    monkeypatch.setattr(Tx, "photo", lambda self, photo_id=None, record_id=None: {"unit_id": u})
    ok = svc(database, FARMER, lambda tx: alert_cases.handle(tx, a, handle_body(1, photo_ids=[uuid4()])))
    assert ok["handling"] == "HANDLED"


def test_device_handle_with_missing_gateway_says_device_missing(database, clients):
    """网关已不存在 / 已解绑：处理照常成功，报修跳过的原因说“设备不存在”，不再说“无权限”。"""
    u = unit(clients)
    gateway = str(uuid4())
    a = make_alert(
        u, kind="DEVICE", gateway_id=gateway, threshold="超过 30 分钟没有数据", last=None, peak=None
    )
    done = svc(
        database,
        FARMER,
        lambda tx: alert_cases.handle(tx, a, handle_body(1, ["DEVICE_REPAIR"], create_work_order=True)),
    )
    assert done["handling"] == "HANDLED"
    assert done["work_order"] == {"created": False, "reason": "设备不存在或已解绑，未生成报修单"}


def test_device_handle_without_any_device_permission_says_no_permission(database, clients):
    u = unit(clients)
    a = make_alert(
        u, kind="DEVICE", gateway_id=str(uuid4()), threshold="超过 30 分钟没有数据", last=None, peak=None
    )
    with owner() as c:  # 收回农户的读数权限（既不是设备负责人，也不能按塘报修）
        c.execute(
            """INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,updated_by)
            SELECT %s,membership_id,'iot.telemetry.read',false,%s FROM farm.company_memberships
            WHERE organization_id=%s AND user_id=%s
            ON CONFLICT(membership_id,permission_code) DO UPDATE SET allowed=false""",
            (I["organization_id"], ADMIN, I["organization_id"], FARMER),
        )
    try:
        done = svc(
            database,
            FARMER,
            lambda tx: alert_cases.handle(tx, a, handle_body(1, ["DEVICE_REPAIR"], create_work_order=True)),
        )
    finally:
        with owner() as c:
            c.execute(
                "DELETE FROM farm.member_permission_overrides WHERE organization_id=%s AND permission_code="
                "'iot.telemetry.read' AND membership_id IN (SELECT membership_id FROM farm.company_memberships"
                " WHERE organization_id=%s AND user_id=%s)",
                (I["organization_id"], I["organization_id"], FARMER),
            )
    assert done["handling"] == "HANDLED"
    assert done["work_order"] == {"created": False, "reason": "无权限创建报修单，请联系设备负责人"}
