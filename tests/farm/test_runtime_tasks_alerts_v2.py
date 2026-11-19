"""运行任务接入新预警：评价器、通知（含通道全未配置）、序列化冲突重试有界。"""

import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from test_alert_delivery_postgres import deliveries, opened, recipient
from test_alert_delivery_postgres import owner as owner_conn
from test_alert_settings_postgres import configurer  # noqa: F401
from test_farm_postgres import I, clients, database, unit  # noqa: F401

from huahai_iot_farm import alert_engine
from huahai_iot_farm import runtime_tasks as tasks
from huahai_iot_farm.local_fixture import LOCAL_PROFILES
from huahai_iot_farm.repository import FarmError, PostgresFarmRepository
from huahai_iot_farm.service import FarmService

ADMIN = LOCAL_PROFILES["admin"]
ORG = UUID(I["organization_id"])
NOW = datetime(2026, 11, 19, 3, 0, tzinfo=UTC)


def plain_service(**attrs):
    tx = SimpleNamespace(org=ORG, require=lambda code: None, one=lambda *_: {"version": 1})
    return SimpleNamespace(run=lambda actor, org, operation: operation(tx), alert_channels={}, **attrs)


def options():
    return {"actor_id": uuid4(), "company_id": ORG, "interval_seconds": 30}


def test_runtime_evaluate_uses_v2(monkeypatch):
    calls = []
    monkeypatch.setattr(
        alert_engine,
        "evaluate",
        lambda tx, now=None, **kw: calls.append(now) or {"units": 2, "failed_units": 0},
    )
    from huahai_iot_farm import pond_alert_worker

    for name in ("run_once", "run_forever", "_base", "_rules"):
        monkeypatch.setattr(
            pond_alert_worker, name, lambda *a, **k: pytest.fail("旧评价器不能再被运行任务调用")
        )
    result = tasks.run_once(plain_service(), "evaluate", now=NOW, **options())
    assert calls == [NOW] and result["units"] == 2


def test_evaluate_does_not_need_old_iot_reader():
    # 新评价器直接用数据库读数函数；服务没有 iot_reader 也能通过检查
    tasks.check_task(plain_service(iot_reader=None), "evaluate", **options())


def test_failed_units_make_a_round_incomplete():
    assert tasks.incomplete({"units": 3, "failed_units": 1})
    assert not tasks.incomplete({"units": 3, "failed_units": 0})


def test_evaluate_all_companies_uses_one_generic_loop(monkeypatch):
    seen = []
    monkeypatch.setattr(
        tasks.task_scopes,
        "run_forever",
        lambda service, task, operation, **kw: seen.append((task, kw["interval_seconds"])),
    )
    tasks.run_forever(
        plain_service(),
        "evaluate",
        all_companies=True,
        interval_seconds=30,
        stop_event=threading.Event(),
        actor_id=None,
        company_id=None,
        station_id=None,
    )
    assert seen == [("evaluate", 30)]


def test_beat_interval_uses_real_all_companies_loop():
    assert tasks.beat_interval(30, None) == 30  # 第一遍还没走完：用配置间隔
    assert tasks.beat_interval(30, 0.2) == 31
    assert tasks.beat_interval(30, 75.4) == 106  # 一遍 75 秒 + 等 30 秒
    assert tasks.beat_interval(30, 10**6) == 3600  # 心跳表上限
    assert tasks.beat_interval(30, -5) == 30


def test_all_companies_evaluate_beats_with_measured_loop_interval(monkeypatch):
    """--all-companies：评价心跳记录“一整遍公司 + 配置间隔”，而不是只记配置间隔（多公司时会误报中断）。"""
    from huahai_iot_farm import task_scopes

    beats, clock, org = [], iter([100.0, 190.0, 190.0, 300.0, 300.0]), uuid4()
    beaten = threading.Semaphore(0)
    monkeypatch.setattr(task_scopes, "_clock", lambda: next(clock))

    def page(service, task, cursor=None):
        if cursor is None:
            return [{"organization_id": org, "station_id": None}]
        assert beaten.acquire(timeout=5)  # 等这一遍唯一的公司评价完，再结束这一遍
        return []

    monkeypatch.setattr(task_scopes, "page", page)
    monkeypatch.setattr(task_scopes, "execute", lambda service, row, operation: operation(uuid4(), org, None))
    monkeypatch.setattr(
        tasks, "evaluate_once",
        lambda service, actor, company, now=None, interval_seconds=None: (
            beats.append(interval_seconds), beaten.release(), {})[2],
    )
    monkeypatch.setattr(tasks, "check_task", lambda *a, **k: None)
    stopping, waits = threading.Event(), []

    def wait(delay):
        waits.append(delay)
        if len(waits) == 2:
            stopping.set()

    monkeypatch.setattr(stopping, "wait", wait)
    tasks.run_forever(plain_service(), "evaluate", all_companies=True, interval_seconds=30,
                      stop_event=stopping, actor_id=None, company_id=None, station_id=None)
    # 第一遍：用配置间隔；第一遍用了 90 秒 → 第二遍心跳记 90 + 30
    assert beats[:2] == [30, 120] and waits == [30, 30]


def test_check_notifications_needs_channel_set_but_not_any_channel():
    tasks.check_task(plain_service(), "notifications", **options())  # 空字典 = 全未配置，仍可运行
    broken = plain_service()
    broken.alert_channels = None
    with pytest.raises(RuntimeError):
        tasks.check_task(broken, "notifications", **options())


@pytest.fixture
def service(database, tmp_path):  # noqa: F811
    return FarmService(
        PostgresFarmRepository(database),
        private_storage_root=tmp_path,
        local_test_mode=True,
        load_alert_provider_from_environment=False,
        alert_channels={},
    )


def test_notifications_run_without_channels(service, database, clients, configurer):  # noqa: F811
    u = unit(clients)
    r1 = recipient(u)
    a = opened(u)
    result = tasks.run_once(
        service, "notifications", now=NOW, actor_id=ADMIN, company_id=ORG, interval_seconds=30
    )
    assert result["planned"] >= 3 and result["processed"]
    mine = [r for r in deliveries(a) if r["user_id"] == r1]
    assert sorted(r["channel"] for r in mine) == ["MINIAPP", "SMS", "WECHAT_OA"]
    assert {r["status"] for r in mine} == {"SKIPPED"}
    assert {r["reason"] for r in mine} == {"小程序通知未配置", "服务号未配置", "短信未配置"}
    before = len(deliveries(a))
    again = tasks.run_once(
        service, "notifications", now=NOW, actor_id=ADMIN, company_id=ORG, interval_seconds=30
    )
    assert len(deliveries(a)) == before and again["planned"] == 0  # 再跑一轮不重复规划


def test_evaluate_serialization_conflict_retries_three_times_then_stops(service, monkeypatch, caplog):
    calls = []

    def conflict(tx, now=None, **kw):
        calls.append(1)
        raise psycopg.errors.SerializationFailure("合成冲突")

    monkeypatch.setattr(alert_engine, "evaluate", conflict)
    with pytest.raises(FarmError) as caught:
        tasks.evaluate_once(service, {"user_id": ADMIN}, ORG, now=NOW)
    assert caught.value.code == "RETRYABLE_UNAVAILABLE" and len(calls) == 3  # 有界，不会无限重试
    # 循环里：本轮失败只记一条日志，然后等一个完整间隔再来，不会立刻重跑
    waits, stopping = [], threading.Event()

    def wait(delay):
        waits.append(delay)
        stopping.set()

    monkeypatch.setattr(stopping, "wait", wait)
    calls.clear()
    tasks.run_forever(
        service, "evaluate", actor_id=ADMIN, company_id=ORG, interval_seconds=30, stop_event=stopping
    )
    assert waits == [30] and len(calls) == 3


def _scope_rows(service, task, organization):
    """真实调用 farm.runtime_task_scopes（不打补丁），翻页找本公司。"""
    from huahai_iot_farm import task_scopes

    cursor = None
    while True:
        rows = task_scopes.page(service, task, cursor)
        for row in rows:
            if str(row["organization_id"]) == str(organization):
                return row
        if len(rows) < task_scopes.PAGE_SIZE:
            return None
        last = rows[-1]
        cursor = (last["organization_id"], last["station_id"])


def test_all_companies_notifications_scope_finds_new_alert_and_runs_for_real(
    service,
    database,  # noqa: F811
    clients,  # noqa: F811
    configurer,  # noqa: F811
):
    """--all-companies 的公司列表来自真实 runtime_task_scopes：新预警必须让本公司出现并被通知任务处理。"""
    from huahai_iot_farm import task_scopes

    u = unit(clients)
    recipient(u)
    a = opened(u)  # 严重预警 + 一条尚未规划的 OPENED 日志
    row = _scope_rows(service, "notifications", ORG)
    assert row is not None, "有新预警的公司没有出现在通知任务的公司范围里（只看旧 outbox 的老 bug）"

    def operation(actor, company, station):
        return tasks.run_once(
            service, "notifications", interval_seconds=30, actor_id=actor, company_id=company
        )

    result = task_scopes.execute(service, row, operation)
    assert result["planned"] >= 3
    assert {r["status"] for r in deliveries(a)} == {"SKIPPED"}  # 通道全未配置 → 只有跳过记录
    # 评价任务的公司范围：有进行中的塘即在
    assert _scope_rows(service, "evaluate", ORG) is not None


def test_notifications_scope_only_lists_companies_with_work(service, database, clients, configurer):  # noqa: F811
    """没有未规划日志、没有待发行、没有需要提醒的严重预警 → 不在范围里。"""
    from test_alert_delivery_postgres import owner as delivery_owner

    with delivery_owner() as c:
        c.execute("SELECT set_config('farm.organization_id',%s,false)", (I["organization_id"],))
        c.execute("UPDATE farm.alert_logs SET planned_at=now() WHERE planned_at IS NULL")
        c.execute("UPDATE farm.alert_deliveries SET status='SENT' WHERE status IN ('PENDING','SENDING')")
        c.execute("UPDATE farm.alerts SET condition='CLOSED',closed_reason='TEST' WHERE condition='ACTIVE'")
    assert _scope_rows(service, "notifications", ORG) is None
    u = unit(clients)
    opened(u, severity="WARNING")  # 新日志 OPENED 未规划 → 出现
    assert _scope_rows(service, "notifications", ORG) is not None


def test_evaluator_heartbeat_marks_running_then_stale(service, database, clients, configurer, monkeypatch):  # noqa: F811  # noqa: F811
    from datetime import timedelta

    from huahai_iot_farm import alert_view

    u = unit(clients)

    def read(tx, at=None):
        return alert_view.evaluator_state(tx, at)

    def state(at=None):
        return service.run({"user_id": ADMIN}, ORG, lambda tx: read(tx, at))

    with owner_conn() as c:
        c.execute("DELETE FROM farm.alert_evaluator_heartbeat WHERE organization_id=%s", (ORG,))
    assert state()["state"] == "NOT_STARTED"
    tasks.evaluate_once(service, {"user_id": ADMIN}, ORG, interval_seconds=20)
    beat = state()
    assert beat["state"] == "RUNNING" and beat["interval_seconds"] == 20 and beat["last_evaluated_at"]
    last = (
        datetime.fromisoformat(str(beat["last_evaluated_at"]))
        if isinstance(beat["last_evaluated_at"], str)
        else beat["last_evaluated_at"]
    )
    assert state(last + timedelta(seconds=59))["state"] == "RUNNING"  # 3 × 20 秒以内
    assert state(last + timedelta(seconds=61))["state"] == "STALE"
    # 失败的一轮不记心跳（事务回滚）
    with owner_conn() as c:
        c.execute("DELETE FROM farm.alert_evaluator_heartbeat WHERE organization_id=%s", (ORG,))

    real = alert_engine.evaluate

    def broken(tx, now=None, **kw):
        real(tx, now=now, **kw)
        raise RuntimeError("本轮后半段失败")

    monkeypatch.setattr(alert_engine, "evaluate", broken)
    with pytest.raises(RuntimeError):
        tasks.evaluate_once(service, {"user_id": ADMIN}, ORG, interval_seconds=20)
    monkeypatch.setattr(alert_engine, "evaluate", real)
    assert state()["state"] == "NOT_STARTED"
    # 总览与大屏健康都带评价器状态
    tasks.evaluate_once(service, {"user_id": ADMIN}, ORG, interval_seconds=20)
    overview = service.run({"user_id": ADMIN}, ORG, lambda tx: alert_view.center(tx))
    assert overview["health"]["evaluation_state"] in {"RUNNING", "NOT_STARTED"}
    assert u
