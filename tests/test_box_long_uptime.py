"""不重启连着跑很久：MicroPython 的毫秒计数 12.4 天转一圈，超过 6.2 天的旧时刻会被看成“还没到”。"""

import pytest
from box_fakes import DAY, EPOCH, HALF, MINUTE, PERIOD, Box, snapshot

INTERVAL = 10 * MINUTE
PAUSE = MINUTE  # 每圈一分钟，14 天才跑得完
# 一圈里先读后发，读数在下一圈、多一次重连等待后一定已到平台。
LONGEST_GAP = INTERVAL + 4 * MINUTE
STARTS = (0, HALF - 5000, PERIOD - 5000)
MODELS = ("ED1", "ED2")


def gaps(box, start, end):
    """这段时间里，平台上每个通道相邻两次读数的最长间隔。"""
    seen = {}
    for payload in box.server.stored.values():
        at = payload["observed_at_ms"] - EPOCH * 1000
        if start <= at <= end:
            seen.setdefault(payload["channel_id"], []).append(at)
    assert seen, "这段时间一条读数都没有"
    result = []
    for times in seen.values():
        times = [start, *sorted(times), end]
        result.append(max(later - earlier for earlier, later in zip(times, times[1:], strict=False)))
    return max(result)


@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize("model", MODELS)
def test_readings_never_pause_in_14_days(tmp_path, monkeypatch, model, start):
    box = Box(tmp_path, monkeypatch, model, start)
    box.configure(snapshot(model, interval=600, channels=1))
    box.boot().run_until(14 * DAY, PAUSE)
    assert gaps(box, 0, 14 * DAY) <= LONGEST_GAP
    assert len(box.server.hellos) > 14 * 24 * 50 and len(box.server.reports) > 14 * 24 * 50
    assert len(box.server.ntp_calls) > 14 * 23
    assert box.outbox.failed is False and len(box.outbox.items) <= 2 and box.resets == []


@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize("day", [7, 11])
@pytest.mark.parametrize("model", MODELS)
def test_configuration_applied_late_is_read_at_once(tmp_path, monkeypatch, model, day, start):
    box = Box(tmp_path, monkeypatch, model, start).boot()
    box.run_until(day * DAY, PAUSE)
    assert box.server.stored == {}
    box.send_configuration(snapshot(model, revision=2, interval=600, channels=1), 2)
    box.run_until((day + 1) * DAY, PAUSE)
    assert [item["status"] for item in box.server.acks] == ["APPLIED"]
    assert gaps(box, day * DAY, (day + 1) * DAY) <= LONGEST_GAP


@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize("back", [8, 12])
@pytest.mark.parametrize("model", MODELS)
def test_upload_resumes_after_days_without_mqtt(tmp_path, monkeypatch, model, back, start):
    box = Box(tmp_path, monkeypatch, model, start)
    box.configure(snapshot(model, interval=600, channels=1))
    box.boot().run_until(DAY, PAUSE)
    box.server.online = False
    box.run_until(back * DAY, PAUSE)
    box.server.online = True
    box.run_until((back + 2) * DAY, PAUSE)
    # 存满的旧读数先补传；恢复半小时后，新读数又一条不缺。
    assert gaps(box, back * DAY + 30 * MINUTE, (back + 2) * DAY) <= LONGEST_GAP
    assert len(box.outbox.items) <= 2


@pytest.mark.parametrize("model", MODELS)
def test_old_rate_limit_is_not_remembered(tmp_path, monkeypatch, model):
    box = Box(tmp_path, monkeypatch, model)
    box.configure(snapshot(model, interval=600, channels=1))
    box.boot()
    box.server.receipt(status="RETRY", scope="NODE", node_id="node-01", reason_code="RATE_LIMIT",
                       retry_after_seconds=3600, retry_until=1)
    box.run_until(14 * DAY, PAUSE)
    assert gaps(box, 3 * 60 * MINUTE, 14 * DAY) <= LONGEST_GAP


def test_host_camera_settings_file_is_ignored(tmp_path, monkeypatch):
    """跑测试的电脑根目录有 /camera_settings.json 时，整盒测试照样当没装相机。"""
    import os
    import sys

    real_stat = os.stat

    def stat(path, *args, **kwargs):
        return real_stat(__file__) if path == "/camera_settings.json" else real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    monkeypatch.delitem(sys.modules, "camera_worker", raising=False)
    box = Box(tmp_path, monkeypatch, "ED2")
    box.configure(snapshot("ED2", interval=600, channels=1))
    box.boot().run_until(10 * MINUTE)
    assert "camera_worker" not in sys.modules
