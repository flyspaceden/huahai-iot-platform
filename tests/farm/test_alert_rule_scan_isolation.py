import threading
from datetime import timedelta
from types import SimpleNamespace

from test_alert_rule_input_windows import setup
from test_alert_rule_live_inputs import LEAF, NOW, STATION, UNIT, sample

from huahai_iot_farm import alert_rule_center as center
from huahai_iot_farm import alert_rule_worker as worker
from huahai_iot_farm import pond_alert_worker
from huahai_iot_farm.repository import serializable


def test_long_rule_cpu_is_outside_write_lock_and_stale_fact_is_not_committed(monkeypatch):
    rows = [sample("2", 0)]
    tx, _ = setup(monkeypatch, [("低氧", LEAF)], rows)
    monkeypatch.setattr(
        center, "_units",
        lambda tx, **scope: [{"unit_id": UNIT, "station_id": STATION, "status": "ACTIVE"}],
    )
    calls, running, changed = [], False, False
    original = worker._live_result

    def run(actor, organization_id, operation):
        nonlocal running
        assert not running
        running = True
        try:
            return serializable(operation(tx))
        finally:
            running = False

    def lock(tx):
        assert running
        calls.append("write-lock")

    def compute(*args, **kwargs):
        nonlocal changed
        assert not running
        calls.append("compute")
        result = original(*args, **kwargs)
        if not changed:
            changed = True
            rows[:] = [sample("8", 0)]
        return result

    monkeypatch.setattr(center, "_lock", lock)
    original_read = center.live_observations

    def read(*args, **kwargs):
        assert running
        calls.append("read")
        return original_read(*args, **kwargs)

    monkeypatch.setattr(center, "live_observations", read)
    monkeypatch.setattr(worker, "_lock_write_authority", lambda *args: calls.append("authority"))
    monkeypatch.setattr(worker, "_live_result", compute)
    service = SimpleNamespace(run=run)
    rejected = worker.scan(service, {}, tx.org, now=NOW)
    assert rejected["deferred_rules"] == 1 and rejected["evaluated_rules"] == 0
    assert not tx.states and not tx.emitted
    assert calls == ["read", "compute", "read"]

    committed = worker.scan(service, {}, tx.org, now=NOW + timedelta(seconds=1))
    assert committed["evaluated_rules"] == 1 and committed["deferred_rules"] == 0
    assert next(iter(tx.states.values()))["result"]["truth"] == "FALSE"
    assert calls[-5:] == ["read", "compute", "read", "write-lock", "authority"]


def test_slow_window_does_not_block_base_or_short_scan(monkeypatch):
    slow_started, fast_finished, base_finished = (threading.Event() for _ in range(3))
    stopping = threading.Event()
    threads = []

    def rule(*args, lane, stopping, **kwargs):
        threads.append(threading.current_thread().name)
        if lane == "window":
            slow_started.set()
            stopping.wait(5)
        else:
            assert slow_started.wait(5)
            fast_finished.set()
        return {}

    def base(*args, **kwargs):
        assert slow_started.wait(5)
        assert fast_finished.wait(5)
        base_finished.set()
        stopping.set()
        return {}

    monkeypatch.setattr(pond_alert_worker, "_rules", rule)
    monkeypatch.setattr(pond_alert_worker, "_base", base)
    pond_alert_worker.run_forever(
        SimpleNamespace(iot_reader=True), {}, "company", interval_seconds=1, stop_event=stopping
    )
    assert base_finished.is_set()
    assert {"pond-alert-short", "pond-alert-window"}.issubset(threads)
    assert not {thread.name for thread in threading.enumerate()}.intersection(threads)
