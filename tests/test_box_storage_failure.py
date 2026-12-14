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
