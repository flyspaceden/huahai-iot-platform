"""开机失败后自己再试：等一分钟重启；人能用 Ctrl-C 停下；升级试运行不受影响；一路 485 坏了另一路照读。"""

import hashlib
import json
import re
import runpy
import sys
import types

import pytest
from box_fakes import DAY, EPOCH, MINUTE, Box, snapshot
from test_ed2_application import FIRMWARE, load

main = load("main")
app_slots = load("app_slots")


class Restarted(BaseException):
    """真机上 reset() 不会返回。"""


@pytest.fixture
def board(monkeypatch):
    """假的 time 和 machine：记下等了几秒、重启了几次。"""
    value = types.SimpleNamespace(slept=0, resets=[], interrupt_at=None)

    def sleep(seconds):
        if value.slept == value.interrupt_at:
            raise KeyboardInterrupt
        value.slept += seconds

    monkeypatch.setitem(sys.modules, "time", types.SimpleNamespace(sleep=sleep))

    def reset():
        value.resets.append(value.slept)
        raise Restarted

    machine = types.SimpleNamespace(reset=reset)
    monkeypatch.setitem(sys.modules, "machine", machine)
    # main.py 会清掉一组程序模块、装进槽里的假 application；用完照原样放回，不然后面的测试拿到的是假的。
    monkeypatch.setattr(sys, "path", list(sys.path))
    names = [path.stem for path in FIRMWARE.glob("*.py")]
    before = {name: sys.modules[name] for name in names if name in sys.modules}
    yield value
    for name in names:
        sys.modules.pop(name, None)
    sys.modules.update(before)


def start_main(monkeypatch, config):
    """像开机一样跑一次 main.py；返回它有没有重启盒子。"""
    monkeypatch.setitem(sys.modules, "device_config", config)
    return restarted(lambda: runpy.run_path(str(FIRMWARE / "main.py"), run_name="__main__"))


def restarted(call):
    try:
        call()
    except Restarted:
        return True
    return False


def private(root, **values):
    return types.SimpleNamespace(**{
        "UPLOAD_ENABLED": True, "APP_ROOT": str(root), "SUPPORT_PATH": str(root / "support"),
        "HARDWARE": "ED2-V1", "VENDOR_FIRMWARE": "0.1.1", "validate": lambda: True, **values,
    })


def test_missing_bundle_waits_a_minute_then_restarts(tmp_path, monkeypatch, board, capsys):
    start_main(monkeypatch, private(tmp_path))
    assert "RECOVERY_BUNDLE_BOOTSTRAP_REQUIRED" in capsys.readouterr().out
    assert board.resets == [60]


def test_switched_off_box_stays_stopped(tmp_path, monkeypatch, board):
    start_main(monkeypatch, private(tmp_path, UPLOAD_ENABLED=False))
    assert board.resets == [] and board.slept == 0


@pytest.mark.parametrize("code,restarts", [
    ("UPLOAD_DISABLED", False),
    ("PRIVATE_DEVICE_CONFIG_REQUIRED", False),
    ("HARDWARE_UNSUPPORTED", False),
    ("PRIVATE_DEVICE_CONFIG_INVALID", True),
    ("DEVICE_UID_UNAVAILABLE", True),
    ("CREDENTIAL_STATE_UNAVAILABLE", True),
    ("BUNDLE_BOOTSTRAP_REQUIRED", True),
    ("NO_VALID_APPLICATION_SLOT", True),
    ("TRIAL_REBOOT_REQUIRED", True),
])
def test_every_recovery_code_is_decided(monkeypatch, board, code, restarts):
    monkeypatch.setattr(main, "run", lambda **_options: "RECOVERY_" + code)
    assert restarted(main.supervise) is restarts
    assert board.resets == ([60] if restarts else [])


def test_fault_restarts_but_ctrl_c_always_gets_the_prompt(monkeypatch, board):
    def broken(**_options):
        raise OSError("flash")

    monkeypatch.setattr(main, "run", broken)
    board.interrupt_at = 30
    with pytest.raises(KeyboardInterrupt):  # 等待时
        main.supervise()
    assert board.resets == []
    board.interrupt_at = None
    assert restarted(main.supervise)
    assert len(board.resets) == 1

    def interrupted(**_options):
        raise KeyboardInterrupt

    monkeypatch.setattr(main, "run", interrupted)
    with pytest.raises(KeyboardInterrupt):  # 运行时
        main.supervise()
    assert len(board.resets) == 1


def test_nothing_can_restart_the_box_behind_the_installer():
    """Ctrl-C 之后程序就没有了：没有定时器、看门狗、线程，也没有吞掉 Ctrl-C 的地方。"""
    for path in [*FIRMWARE.glob("*.py"), *(FIRMWARE.parent / "ed1_v1").glob("*.py")]:
        source = path.read_text()
        assert not re.search(r"WDT\(|\bTimer\(|_thread|asyncio|BaseException|except\s*:", source), path.name


def package(root, version, source):
    """把一个只有 application.py 的小程序包放进候选目录。"""
    raw = source.encode()
    folder = root / "apps/candidate"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "application.py").write_bytes(raw)
    manifest = {
        "schema": "HH-APP-PACKAGE-v1", "version": version, "target_hardware": "ED2-V1",
        "vendor_firmware_min": "0.1.1", "vendor_firmware_max": "0.1.1", "config_schema_min": "HH-CONFIG-v1",
        "config_schema_max": "HH-CONFIG-v1", "min_launcher_version": "1.0.0", "total_size": len(raw),
        "files": [{"path": "application.py", "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}],
    }
    return raw, manifest, json.dumps(manifest, sort_keys=True).encode()


# 前 faults 次启动失败，之后正常并确认健康。
APP = """
import os
def run(app_slots, config, **_options):
    config.boots.append({version!r})
    if config.faults and {version!r} == '2.0.0':
        config.faults -= 1
        raise OSError('port')
    if app_slots.state()['pending_slot']:
        app_slots.mark_healthy()
    return {{}}
def _build_runtime(_config):
    return object()
"""


@pytest.mark.parametrize("faults,version,boots", [
    (2, "2.0.0", ["2.0.0"] * 3),
    (9, "1.0.0", ["2.0.0"] * 3 + ["1.0.0"]),
])
def test_upgrade_trial_survives_passing_faults(tmp_path, monkeypatch, board, faults, version, boots):
    config = private(tmp_path, boots=[], faults=0)
    _raw, _manifest, manifest_raw = package(tmp_path, "1.0.0", APP.format(version="1.0.0"))
    (tmp_path / "manifest.json").write_bytes(manifest_raw)
    start_main(monkeypatch, config)
    raw, manifest, manifest_raw = package(tmp_path, "2.0.0", APP.format(version="2.0.0"))
    manager = app_slots.AppSlots(
        str(tmp_path), types.SimpleNamespace(fetch=lambda _path, _grant=None: raw), hardware="ED2-V1",
        vendor_firmware="0.1.1", config_schema="HH-CONFIG-v1", launcher_version="1.0.0",
    )
    manager.install(manifest, manifest_raw=manifest_raw)
    config.boots.clear()
    # 私有配置暂时读不了：只重启，不算试运行的次数。
    config.validate = lambda: 1 / 0
    for _ in range(5):
        start_main(monkeypatch, config)
    assert len(board.resets) == 5 and manager.state()["trial_attempts"] == 0
    assert manager.state()["status"] == "TRIAL_READY"

    config.validate, config.faults = (lambda: True), faults
    board.resets.clear()
    board.slept = 0
    while start_main(monkeypatch, config):
        assert len(board.resets) < 10
    state = manager.state()
    assert state["active_version"] == version and state["pending_slot"] is None
    assert config.boots == boots
    assert board.slept == 120  # 几次试运行隔着一分钟，不是连着


def test_one_dead_port_does_not_silence_the_other(tmp_path, monkeypatch):
    box = Box(tmp_path, monkeypatch, "ED2")
    box.configure(snapshot("ED2"))
    working, broken = box.machine.UART, {2: True}

    def open_uart(number, **options):
        if broken.get(number):
            raise OSError("uart")
        return working(number, **options)

    box.machine.UART = open_uart
    box.boot().run_until(10 * MINUTE)

    def channels(since):
        since += EPOCH * 1000
        stored = box.server.stored.values()
        return {item["channel_id"][:9] for item in stored if item["observed_at_ms"] >= since}

    assert channels(0) == {"channel-0"} and len(box.server.stored) >= 18 * 5
    report = {item["channel_id"]: item for item in box.server.reports[-1]["channels"]}
    assert report["channel-0-0"]["status"] == "OK"
    assert report["channel-1-0"]["status"] == "READ_ERROR"
    assert report["channel-1-0"]["error_code"] == "UART_CONFIGURATION_FAILED"
    # 坏着一路时，后台改配置照样生效。
    box.send_configuration(snapshot("ED2", revision=2, interval=60), 2)
    box.run_until(12 * MINUTE)
    assert box.server.acks[-1]["status"] == "APPLIED"
    # 坏了 7 天才好，马上接着读。
    box.run_until(7 * DAY, 60000)
    assert channels(0) == {"channel-0"}
    broken.clear()
    start = box.clock.total
    box.run_until(start + 3 * MINUTE)
    assert channels(start) == {"channel-0", "channel-1"}
    assert box.app.scheduler.state("asset-1")["healthy"] is True and box.resets == []


def test_both_ports_dead_is_a_start_failure(tmp_path, monkeypatch):
    box = Box(tmp_path, monkeypatch, "ED2")

    def refuse(*_args, **_options):
        raise OSError("uart")

    box.machine.UART = refuse
    with pytest.raises(ValueError) as caught:
        box.boot()
    assert caught.value.reason_code == "UART_CONFIGURATION_FAILED"
