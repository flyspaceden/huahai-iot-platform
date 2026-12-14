"""往闪存写队列失败：读数不丢、编号不重、盒子接着工作；一直写不进去就重启。"""

import builtins
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest
from box_fakes import MINUTE, Box, snapshot
from test_ed2_application import FIRMWARE, NODE

from huahai_iot.mqtt_v2 import Envelope

MODELS = ("ED1", "ED2")
STEPS = ("open", "write", "fsync", "sync", "rename", "sync after rename")
CHANNELS = 5


class Faults:
    """让队列写入在指定的一步失败 count 次。"""

    def __init__(self, monkeypatch, step, count):
        self.step, self.count = step, count
        self.tried = 0
        self.renamed = False
        real_rename = os.rename
        module = sys.modules["mqtt_outbox"]
        faults = self

        class File:
            def __init__(self, path):
                self.stream = builtins.open(path, "wb")  # noqa: SIM115

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                self.stream.close()

            def write(self, raw):
                if faults.hit("write"):
                    self.stream.write(raw[:100])
                    raise OSError(28)
                return self.stream.write(raw)

            def flush(self):
                self.stream.flush()

            def fileno(self):
                return self.stream.fileno()

        def fake_open(path, mode):
            if mode != "wb":
                return builtins.open(path, mode)
            self.tried += 1
            self.fail("open")
            self.renamed = False
            self.writing = True
            return File(path)

        def rename(source, target):
            if "telemetry" in target:
                self.fail("rename")
            real_rename(source, target)
            self.renamed = "telemetry" in target

        def sync():
            if self.writing:
                self.fail("sync after rename" if self.renamed else "sync")
                self.writing = not self.renamed

        self.writing = False
        monkeypatch.setattr(module, "open", fake_open, raising=False)
        monkeypatch.setattr(os, "rename", rename)
        monkeypatch.setattr(os, "sync", sync)
        monkeypatch.setattr(os, "fsync", lambda _fd: self.fail("fsync"))

    def hit(self, step):
        if step == self.step and self.count > 0 and self.writing is not None:
            self.count -= 1
            return True
        return False

    def fail(self, step):
        if self.hit(step):
            self.writing = False
            raise OSError(5)


def readings(box):
    """探头一共被读了多少个通道。"""
    return CHANNELS * sum(len(uart.requests) for uart in box.machine.uarts.values())


def known(box):
    return {item["message_id"] for item in box.outbox.items} | set(box.server.stored)


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("model", MODELS)
def test_one_failed_write_loses_nothing(tmp_path, monkeypatch, model, step):
    box = Box(tmp_path, monkeypatch, model)
    box.configure(snapshot(model))
    box.boot().run_until(5 * MINUTE, 1000)
    before, read = len(known(box)), readings(box)
    faults = Faults(monkeypatch, step, 1)
    box.run_until(20 * MINUTE, 1000)
    assert faults.count == 0 and box.outbox.failed is False and box.resets == []
    assert len(known(box)) - before == readings(box) - read > 100
    assert len(box.outbox.items) <= CHANNELS * 2


@pytest.mark.parametrize("model", MODELS)
def test_endless_write_failure_restarts_the_box(tmp_path, monkeypatch, model):
    box = Box(tmp_path, monkeypatch, model)
    box.configure(snapshot(model))
    box.boot().run_until(5 * MINUTE, 1000)
    stored, hellos = set(box.server.stored), len(box.server.hellos)
    faults = Faults(monkeypatch, "rename", 10**9)
    box.run_until(14 * MINUTE, 1000)
    # 这段时间照样读探头、在线，但编号没落盘的读数不发。
    assert box.resets == [] and len(box.server.hellos) >= hellos + 15
    assert set(box.server.stored) == stored and len(box.outbox.items) >= CHANNELS * 15
    assert faults.tried < 400
    box.run_until(16 * MINUTE + 5000, 1000)
    assert len(box.resets) == 1 and 14 * MINUTE < box.resets[0] < 16 * MINUTE + 5000
    # 重启后又能写：没落盘的编号重新用，平台没见过它们，不会冲突（见 box_fakes 的检查）。
    faults.count = 0
    box.boot().run_until(30 * MINUTE, 1000)
    assert len(box.server.stored) > len(stored) + 100 and len(box.resets) == 1


def outbox(name):
    spec = importlib.util.spec_from_file_location("storage_test_" + name, FIRMWARE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def event(number):
    return {
        "asset_id": "a", "point_id": "p", "channel_id": f"channel-{number}", "channel_key": "k",
        "binding_revision": 1, "config_epoch": 1, "config_revision": 1, "metric_code": 41301, "unit": "℃",
        "value": number / 10, "raw_frame_hex": "01030a" + "000a" * 5 + "ffff",
    }


def fill(box, start, count, batch=5):
    for number in range(start, start + count):
        box.enqueue_event(event(number), observed_at_ms=1800000000000 + number)
        if number % batch == batch - 1:
            box.flush()


def stored(box, message_id):
    topic = f"huahai/v1/devices/{NODE}/receipts".encode()
    assert box.receipt(topic, json.dumps({"message_id": message_id, "status": "STORED"}).encode())


def files(folder):
    return sorted(int(path.suffix[1:]) for path in Path(folder).iterdir())


def test_segments_hold_1000_and_survive_restart(tmp_path):
    module = outbox("segment_outbox")
    path = str(tmp_path / "queue.json")
    box = module.SegmentOutbox(path, NODE)
    fill(box, 0, 1000)
    assert files(tmp_path) == list(range(20))
    with pytest.raises(ValueError, match="QUEUE_FULL"):
        box.enqueue_event(event(1000), observed_at_ms=1800000000000)
    again = module.SegmentOutbox(path, NODE)
    assert again.items == box.items
    # 整段都有回执才删文件；没删的那段重启后会多发，平台去重。
    for item in list(again.items)[:74]:
        stored(again, item["message_id"])
    assert files(tmp_path) == list(range(1, 20)) and len(again.items) == 926
    assert len(module.SegmentOutbox(path, NODE).items) == 950
    for item in list(again.items):
        stored(again, item["message_id"])
    # 最后写的一段留到下次开机：多发一次，平台去重。
    assert files(tmp_path) == [] and again.items == []
    # 每次开机换一个随机的编号前缀，不看存储里剩下什么，编号不会重。
    used = {item["message_id"] for item in box.items}
    for _ in range(3):
        last = module.SegmentOutbox(path, NODE)
        fresh = last.enqueue_event(event(1), observed_at_ms=1800000000000)
        last.flush()
        assert fresh not in used
        used.add(fresh)
    assert {item["message_id"] for item in module.SegmentOutbox(path, NODE).items} <= used


def test_message_id_is_accepted_by_platform(tmp_path):
    box = outbox("segment_outbox").SegmentOutbox(str(tmp_path / "queue.json"), NODE)
    box.next_sequence = 2**31 - 2
    box.enqueue_event(event(1), observed_at_ms=1800000000000)
    Envelope.model_validate(box.items[0])


@pytest.mark.parametrize("rename_fails", [False, True])
def test_unreadable_segment_does_not_stop_the_box(tmp_path, monkeypatch, rename_fails):
    module = outbox("segment_outbox")
    path = str(tmp_path / "queue.json")
    box = module.SegmentOutbox(path, NODE)
    fill(box, 0, 300)
    assert files(tmp_path) == list(range(6))
    real_open, real_rename = builtins.open, os.rename

    def bad_open(name, *args, **options):
        if name == path + ".3":
            raise OSError(5, "EIO")
        return real_open(name, *args, **options)

    def bad_rename(source, target):
        if rename_fails and source == path + ".3":
            raise OSError(5, "EIO")
        real_rename(source, target)

    monkeypatch.setattr(builtins, "open", bad_open)
    monkeypatch.setattr(os, "rename", bad_rename)
    for _ in range(2):  # 挪不开时，每次开机都还能起来
        again = module.SegmentOutbox(path, NODE)
        assert again.items == box.items[:150] + box.items[200:]
    assert Path(path + ".bad").exists() is not rename_fails
    fill(again, 300, 5)
    assert len(module.SegmentOutbox(path, NODE).items) == 255
    if rename_fails:  # 没挪开的文件不删，哪天读得出来就接着发
        monkeypatch.setattr(builtins, "open", real_open)
        assert len(module.SegmentOutbox(path, NODE).items) == 305


def test_missing_newest_segment_does_not_repeat_ids(tmp_path):
    module = outbox("segment_outbox")
    path = str(tmp_path / "queue.json")
    box = module.SegmentOutbox(path, NODE)
    fill(box, 0, 120)
    os.remove(path + ".2")
    again = module.SegmentOutbox(path, NODE)
    assert again.items == box.items[:100]
    used = {item["message_id"] for item in box.items}
    assert again.enqueue_event(event(1), observed_at_ms=1800000000000) not in used


@pytest.mark.parametrize("bad,kept", [(0, 70), (2, 100)])
def test_broken_segment_is_set_aside(tmp_path, bad, kept):
    module = outbox("segment_outbox")
    path = str(tmp_path / "queue.json")
    box = module.SegmentOutbox(path, NODE)
    fill(box, 0, 120)
    Path(f"{path}.{bad}").write_bytes(b"{")
    again = module.SegmentOutbox(path, NODE)
    assert len(again.items) == kept and Path(path + ".bad").exists()
    used = {item["message_id"] for item in box.items}
    fresh = again.enqueue_event(event(1), observed_at_ms=1800000000000)
    assert fresh not in used
    # 没来得及写就断电，重启后编号也不会和用过的重。
    fresh = module.SegmentOutbox(path, NODE).enqueue_event(event(1), observed_at_ms=1800000000000)
    assert fresh not in used


def test_unwritten_readings_are_not_published(tmp_path):
    module = outbox("segment_outbox")
    box = module.SegmentOutbox(str(tmp_path / "queue.json"), NODE)
    box.enqueue_event(event(1), observed_at_ms=1800000000000)
    with pytest.raises(OSError):
        box.publish_pending(None)


class PowerCut(BaseException):
    """断电：后面的清理也不会执行。"""


class Flash:
    """每个文件操作前后都可以断电；改名盖掉旧文件时先删再改名。"""

    def __init__(self, monkeypatch):
        self.left = None
        real_open, real_rename, real_remove = builtins.open, os.rename, os.remove
        tick = self.tick

        def rename(source, target):
            tick()
            if Path(target).exists():
                real_remove(target)
                tick()
            real_rename(source, target)

        def remove(path):
            tick()
            real_remove(path)

        class Writer:
            def __init__(self, path):
                self.stream = real_open(path, "wb")  # noqa: SIM115

            def __enter__(self):
                return self

            def __exit__(self, *_error):
                self.stream.close()

            def write(self, raw):
                self.stream.write(raw[:len(raw) // 2])
                tick()
                self.stream.write(raw[len(raw) // 2:])
                return len(raw)

            def flush(self):
                self.stream.flush()

        def fake_open(path, mode="r", *args, **options):
            if mode != "wb":
                return real_open(path, mode, *args, **options)
            tick()
            return Writer(path)

        monkeypatch.setattr(os, "rename", rename)
        monkeypatch.setattr(os, "remove", remove)
        monkeypatch.setattr(os, "sync", tick)
        monkeypatch.setattr(builtins, "open", fake_open)

    def tick(self):
        if self.left is not None:
            self.left -= 1
            if self.left < 0:
                raise PowerCut


def test_power_cut_between_any_two_file_operations(tmp_path, monkeypatch):
    """两次断电：第二次落在恢复的过程里。写好的读数不丢，编号不重。"""
    module = outbox("segment_outbox")
    monkeypatch.setattr(module, "SEGMENT_ITEMS", 4)
    flash = Flash(monkeypatch)

    def scenario(folder, cuts):
        path = str(folder / "queue.json")
        server, durable, number = {}, set(), 0

        def run(rounds, drain):
            nonlocal number
            box = module.SegmentOutbox(path, NODE)
            for _ in range(rounds):
                batch = range(number, number + 3)
                number += 3
                for value in batch:
                    box.enqueue_event(event(value), observed_at_ms=1800000000000 + value)
                box.flush()
                durable.update(1800000000000 + value for value in batch)
                for item in list(box.items)[:None if drain else 2]:
                    previous = server.setdefault(item["message_id"], item["payload"])
                    assert previous == item["payload"], "编号重了，平台不给回执"
                    stored(box, item["message_id"])
            return box

        finished = False
        for index, cut in enumerate(cuts):
            flash.left = cut
            try:
                run(6, False)
                finished = finished or index == 0
            except PowerCut:
                pass
            flash.left = None
        box = run(1, True)
        assert box.items == []
        assert durable <= {payload["observed_at_ms"] for payload in server.values()}
        assert not list(folder.glob("*.bad"))
        return finished

    for first in range(1000):
        for second in (None, *range(16)):
            folder = tmp_path / f"{first}-{second}"
            folder.mkdir()
            finished = scenario(folder, (first, second))
        if finished:
            break
    assert 30 < first < 999
