"""断网期间的读数补传，对时过期的宽限。ED2 用两只五通道探头，30 秒一次。"""

import pytest
from box_fakes import EPOCH, HOUR, KEEPALIVE_MS, MINUTE, Box, snapshot
from test_box_storage_failure import known, readings

WRITE_BYTES_PER_SECOND = 10 * 1024  # 比估算的真机速度（约 60 KB/秒）慢得多


@pytest.fixture
def box(tmp_path, monkeypatch):
    """平台每分钟最多收 60 条，2 秒后才回执；写文件要花时间。"""
    value = Box(tmp_path, monkeypatch, "ED2", quota=60)
    value.server.receipt_delay = 2000
    value.configure(snapshot("ED2"))
    value.boot()
    value.writes = []
    save = value.outbox._save

    def slow_save(path, items):
        size = len(value.outbox._state_bytes(items, 0))
        value.writes.append(size)
        value.clock.sleep_ms(size * 1000 // WRITE_BYTES_PER_SECOND)
        save(path, items)

    value.outbox._save = slow_save
    return value


def assert_each_reading_once(box):
    assert box.outbox.items == []
    assert len(box.server.stored) == readings(box)
    moments = {(item["channel_id"], item["observed_at_ms"]) for item in box.server.stored.values()}
    assert len(moments) == readings(box)


def settle(box):
    """停止读探头，等补传完。"""
    for child in box.app.scheduler._schedulers:
        child.devices = []
    box.run_until(box.clock.total + 30 * MINUTE)


def test_ten_minute_outage_across_hourly_sync(box):
    box.run_until(55 * MINUTE)
    box.server.online = False
    box.run_until(65 * MINUTE)
    waiting = len(box.outbox.items)
    assert 150 <= waiting <= 220
    box.server.online = True
    box.run_until(90 * MINUTE)
    settle(box)
    assert_each_reading_once(box)
    assert box.server.silence < KEEPALIVE_MS and box.resets == []
    assert max(box.writes) < 64 * 1024


def test_restart_during_outage_keeps_the_queue(box):
    box.run_until(10 * MINUTE)
    box.server.online = False
    box.run_until(20 * MINUTE)
    waiting = known(box)
    box.server.online = True
    box.boot().run_until(40 * MINUTE)
    assert waiting <= set(box.server.stored)


def test_clock_is_trusted_for_a_day_without_network(box):
    box.run_until(2 * MINUTE)
    box.server.online = False
    box.run_until(24 * HOUR - 5 * MINUTE, 10000)
    assert box.app.clock_trusted is True and len(box.outbox.items) == 1000
    box.run_until(24 * HOUR + 5 * MINUTE, 10000)
    assert box.app.clock_trusted is False
    box.server.online = True
    box.run_until(25 * HOUR, 1000)
    assert box.app.clock_trusted is True and box.server.silence < KEEPALIVE_MS
    assert max(item["observed_at_ms"] for item in box.server.stored.values()) > (EPOCH + 24.9 * 3600) * 1000


@pytest.mark.parametrize("model", ["ED1", "ED2"])
def test_time_service_down_is_tried_hourly(tmp_path, monkeypatch, model):
    box = Box(tmp_path, monkeypatch, model).boot()
    box.run_until(5 * MINUTE, 1000)
    box.server.ntp = False
    box.run_until(10 * HOUR, 1000)
    calls = box.server.ntp_calls[1:]
    assert box.app.clock_trusted is True and len(calls) in (18, 20)  # 每小时一次，每次两个地址
    box.run_until(24 * HOUR + 10 * MINUTE, 1000)
    assert box.app.clock_trusted is False
