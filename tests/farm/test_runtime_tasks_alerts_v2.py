"""运行任务接入新预警：评价器、通知（含通道全未配置）、序列化冲突重试有界。"""

import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from test_alert_delivery_postgres import deliveries, opened, recipient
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
        alert_engine, "evaluate", lambda tx, now=None: calls.append(now) or {"units": 2, "failed_units": 0}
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

    def conflict(tx, now=None):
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
