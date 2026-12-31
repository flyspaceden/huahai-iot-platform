"""盒子自己退回上一版程序后，平台再发同一版不会反复装。旧程序也用现场在跑的 2.3.0-ed2 验一遍。"""

import hashlib
import importlib
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
from test_ed1_v2_application import KEY, NODE, Client, Clock, Runtime, private_config

from huahai_iot.app_release import ReleaseRecord, build_release_offer

ROOT = Path(__file__).resolve().parents[1]
FIRMWARE = ROOT / "firmware/ed1_v2"
FIELD_COMMIT = "24660609"  # 按它打的包和现场的 2.3.0-ed2 指纹一样
SLOT_MODULES = tuple(path.stem for path in FIRMWARE.glob("*.py"))
multi_bus = importlib.import_module("multi_bus")  # 要验的总是现在这份
TOPIC = b"huahai/control/v1/devices/node-01/desired"


class Uart:
    def any(self):
        return 0

    def read(self, _size):
        return None

    def write(self, data):
        return len(data)


def package(version):
    payload = ("program " + version).encode()
    manifest = {
        "schema": "HH-APP-PACKAGE-v1", "version": version,
        "files": [{"path": "application.py", "size": len(payload),
                   "sha256": hashlib.sha256(payload).hexdigest()}],
        "total_size": len(payload), "target_hardware": "ED1-V1",
        "vendor_firmware_min": "1.0.0", "vendor_firmware_max": "2.0.0",
        "config_schema_min": "HH-CONFIG-v1", "config_schema_max": "HH-CONFIG-v1",
        "min_launcher_version": "1.0.0",
    }
    raw = json.dumps(manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    return manifest, raw, payload, hashlib.sha256(raw).hexdigest()


OLD, NEW = package("1.0.0"), package("2.0.0")


class Transport:
    def __init__(self):
        self.payload = NEW[2]
        self.calls = []

    def fetch(self, path, _grant=None):
        self.calls.append(path)
        return NEW[1] if path.endswith("/manifest") else self.payload


class Box:
    """一台盒子：程序槽和状态文件一直在，每次 boot 换一份程序来跑。"""

    def __init__(self, tmp_path, old_firmware):
        self.root = tmp_path / "box"
        self.config = private_config(self.root)
        self.old_firmware = old_firmware
        self.transport, self.reboots, self.seq = Transport(), [], 0
        self.slots = importlib.import_module("app_slots").AppSlots(
            str(self.root), self.transport, hardware="ED1-V1", vendor_firmware="1.5.0",
            config_schema="HH-CONFIG-v1", launcher_version="1.0.0")
        self.transport.payload = OLD[2]
        self.slots.install(OLD[0], manifest_raw=OLD[1])
        self.transport.payload = NEW[2]
        self.slots.trial_boot()
        self.slots.mark_healthy()
        self.transport.calls.clear()

    def boot(self):
        state = self.slots.state()
        if state["pending_slot"] is not None:
            state = self.slots.trial_boot()
        version = state["pending_version"] or state["active_version"]
        for name in SLOT_MODULES:
            if name != "app_slots":
                sys.modules.pop(name, None)
        sys.path.insert(0, str(self.old_firmware if version == OLD[0]["version"] else FIRMWARE))
        module = importlib.import_module("application")
        self.clock, self.client = Clock(), Client()
        runtime = Runtime(client=self.client)
        runtime.download_transport = self.transport
        self.app = module.run(
            runtime=runtime, config=self.config, root=str(self.root), clock=self.clock, uart=Uart(),
            iterations=1, app_slots=self.slots,
            reboot_callback=lambda: self.reboots.append(version))["application"]
        self.group = multi_bus.SerialGroup(
            self.clock, [("rs485-1", None)], None, None, None, {"bus_id": "rs485-1"})
        self.group.app = self.app
        return version

    def offer(self):
        """平台发 2.0.0；回盒子答的状态。"""
        self.seq += 1
        release = ReleaseRecord("release-2", "2.0.0", NEW[0], NEW[1], NEW[3], "a" * 64)
        raw = build_release_offer(control_key=KEY, node=NODE, control_epoch=1, nonce=self.app.boot_nonce,
                                  seq=self.seq, release=release).raw
        self.client.messages.append((TOPIC, raw))
        self.app.step(self.clock.tick)
        self.app.step(self.clock.tick)
        return [item[1]["status"] for item in self.client.published if item[0].endswith(b"/ack")]

    def healthy(self):
        for self.clock.tick in (1000, 32000):
            self.app.step(self.clock.tick)
        assert self.slots.state()["status"] == "HEALTHY"


@pytest.fixture(params=["current", "field"])
def box(request, tmp_path, monkeypatch):
    firmware = FIRMWARE
    if request.param == "field":
        command = ["git", "archive", FIELD_COMMIT, "firmware/ed1_v2"]
        done = subprocess.run(command, cwd=ROOT, capture_output=True)
        if done.returncode:
            pytest.skip("这份代码没有带历史")
        with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
            archive.extractall(tmp_path / "field", filter="data")
        firmware = tmp_path / "field/firmware/ed1_v2"
    monkeypatch.setattr(sys, "path", list(sys.path))
    kept = {name: sys.modules.get(name) for name in SLOT_MODULES}
    yield Box(tmp_path, firmware)
    for name, module in kept.items():
        sys.modules.pop(name, None)
        if module is not None:
            sys.modules[name] = module


def assert_refused(box):
    """跑的是旧程序；平台再发，只回“已退回”，不下载、不重启。"""
    downloads, reboots = len(box.transport.calls), len(box.reboots)
    assert box.boot() == "1.0.0"
    assert box.offer() == ["ROLLED_BACK"]
    assert (len(box.transport.calls), len(box.reboots)) == (downloads, reboots)


def test_rolled_back_release_is_not_installed_again(box):
    box.boot()
    assert box.offer() == ["REBOOT_PENDING"] and box.reboots == ["1.0.0"]
    assert box.boot() == "2.0.0"
    box.healthy()
    before = box.slots.state()

    assert box.group.roll_back() is True
    after = box.slots.state()
    assert box.reboots == ["1.0.0", "2.0.0"]
    assert after["status"] == "ROLLED_BACK" and after["generation"] == before["generation"] + 1
    assert (after["active_slot"], after["active_version"]) == (before["previous_slot"], "1.0.0")
    assert after["active_package_sha256"] == OLD[3]
    assert after["previous_slot"] is None and after["pending_slot"] is None
    assert_refused(box)


def test_trial_is_rolled_back_with_revert(box):
    box.boot()
    box.offer()
    assert box.boot() == "2.0.0"
    assert box.group.roll_back() is True and box.reboots == ["1.0.0", "2.0.0"]
    assert box.slots.state()["status"] == "ROLLED_BACK"
    assert_refused(box)


def test_usb_installed_release_comes_back_at_most_once(box):
    box.slots.install(NEW[0], manifest_raw=NEW[1])  # 插 USB 装的：没有平台下发的记录
    assert box.boot() == "2.0.0"
    box.healthy()
    assert box.group.roll_back() is True

    assert box.boot() == "1.0.0"
    assert box.offer() == ["REBOOT_PENDING"]  # 旧程序不知道失败过，会再装一次
    assert box.boot() == "2.0.0"
    box.healthy()
    assert box.group.roll_back() is True
    assert_refused(box)


def test_nothing_changes_when_old_program_is_missing_or_broken(box):
    box.boot()
    assert box.group.roll_back() is False and box.reboots == []  # 只有一版程序

    box.offer()
    box.boot()
    box.healthy()
    state = box.slots.state()
    (box.root / "apps" / state["previous_slot"] / "application.py").write_bytes(b"torn")
    reboots = list(box.reboots)
    assert box.group.roll_back() is False
    assert box.slots.state() == state and box.reboots == reboots


def test_first_program_on_trial_is_kept(box):
    """还没有任何旧程序时不能 revert：退了就一版都没有了。"""
    state = {"status": "TRIAL_BOOT", "pending_slot": "A", "active_slot": None, "previous_slot": None}
    box.boot()
    box.app.app_slots = type("Slots", (), {"state": lambda self: dict(state)})()
    assert box.group.roll_back() is False and box.reboots == []
