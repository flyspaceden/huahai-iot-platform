"""ED2 接入：按型号选单路或多路，盒子编号来源。用真的板级代码和假 machine。"""

import hashlib
import importlib
import importlib.util
import json
import os
import sys
import time
import types
from pathlib import Path

import pytest

from huahai_iot.config_dispatch import build_config_manifest
from huahai_iot.sensor_configuration import CapabilityProfile, GatewayConfiguration, compile_configuration

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware/ed1_v2"
sys.path.insert(0, str(FIRMWARE))


def load(name):
    spec = importlib.util.spec_from_file_location("ed2_app_test_" + name, FIRMWARE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


application = load("application")
network_runtime = load("network_runtime")
main = load("main")
ConfigStore = load("config_store").ConfigStore
crc16 = load("template_codec").crc16

KEY = b"0123456789abcdef0123456789abcdef"
NODE = "node-01"
MULTI = ("multi_bus", "board_ed2", "segment_outbox")
NET = ("net_link", "net_switch")
CHIP_ID = b"\x10\x20\x30\x00\x00\x00"
MAC = b"\x10\x20\x30\x40\x50\x60"


class Clock:
    tick = 0

    def ticks_ms(self):
        return self.tick

    def ticks_diff(self, current, previous):
        return current - previous

    def sleep_ms(self, amount):
        self.tick += amount

    def gmtime(self, _seconds):
        return (1970,)

    def time(self):
        return 1800000000


class Machine(types.ModuleType):
    """假 machine：每个串口都按请求回一帧正确的数据。"""

    def __init__(self):
        super().__init__("machine")
        self.opened = []
        self.uarts = uarts = {}
        opened = self.opened

        class Pin:
            OUT = 1

            def __init__(self, *_args, **_kwargs):
                pass

            def value(self, _level):
                pass

        class UART:
            def __init__(self, *args, **options):
                self.pending = b""
                self.requests = []
                self.inits = []
                self.fail = None
                opened.append((args, options))
                uarts[args[0]] = self

            def init(self, **options):
                self.inits.append(options)
                if options["baudrate"] == self.fail:
                    raise OSError("init")

            def any(self):
                return len(self.pending)

            def read(self, size):
                data, self.pending = self.pending[:size], self.pending[size:]
                return data

            def write(self, data):
                self.requests.append(bytes(data))
                body = bytes((data[0], data[1], 2 * data[5])) + b"\x00\x0a" * data[5]
                self.pending = body + crc16(body)
                return len(data)

            def txdone(self):
                return True

        self.Pin, self.UART = Pin, UART

    def unique_id(self):
        return CHIP_ID


@pytest.fixture
def machine(monkeypatch):
    fake = Machine()
    monkeypatch.setitem(sys.modules, "machine", fake)
    monkeypatch.setattr(os, "uname", lambda: types.SimpleNamespace(machine="HaaS506-ED2 with ESP32S3"))
    monkeypatch.setattr(time, "ticks_us", lambda: 0, raising=False)
    monkeypatch.setattr(time, "ticks_diff", lambda current, start: current - start, raising=False)
    monkeypatch.setattr(time, "sleep_us", lambda _amount: None, raising=False)
    for name in MULTI + NET:
        monkeypatch.delitem(sys.modules, name, raising=False)
    # 跑测试的电脑根目录有 /camera_settings.json 也当没装相机。不提前导入 multi_bus
    # （ED1 用例要查它没被导入），改成让 os.stat 查这个路径时报“没有这个文件”
    real_stat = os.stat

    def stat(path, *args, **kwargs):
        if path == "/camera_settings.json":
            raise FileNotFoundError(path)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    return fake


class Client:
    def __init__(self):
        self.messages = []
        self.published = []

    def set_callback(self, callback):
        self.callback = callback

    def connect(self):
        pass

    def subscribe(self, _topic, qos):
        pass

    def check_msg(self):
        if self.messages:
            self.callback(*self.messages.pop(0))

    def publish(self, topic, raw, *, retain, qos):
        self.published.append((topic, json.loads(raw)))


class Runtime:
    tls_verified = True

    def __init__(self, client=None, payload=None):
        self.client = client
        self.download_transport = types.SimpleNamespace(fetch=lambda _path, _grant=None: payload)

    def prepare(self):
        return True

    def mqtt_factory(self):
        if self.client is None:
            raise OSError("offline")
        return self.client


def config(root, hardware="ED2-V1"):
    return types.SimpleNamespace(
        NODE_ID=NODE, APP_ROOT=str(root), CONTROL_KEY_HEX=KEY.hex(), UPLOAD_ENABLED=True, CONTROL_EPOCH=1,
        HARDWARE=hardware, VENDOR_FIRMWARE="0.1.1", CONFIG_SCHEMA="HH-CONFIG-v1", LAUNCHER_VERSION="1.0.0",
        CONFIG_STATE_DIR=str(root / "state/config"),
        TELEMETRY_QUEUE_PATH=str(root / "state/telemetry-v2.json"), validate=lambda: True,
    )


def snapshot(revision=1, baudrate=9600):
    def device(number):
        return {
            "asset_id": f"asset-{number}", "point_id": "plot-1", "bus_id": f"rs485-{number}",
            "modbus_address": 1,
            "template": {
                "template_id": "soil", "version": 1, "source_ref": "fixture",
                "blocks": [{"block_id": "soil", "function": 3, "start": 0, "count": 1}],
                "outputs": [{
                    "channel_key": "temperature", "metric_code": 41301, "unit": "℃", "block_id": "soil",
                    "register_offset": 0, "data_type": "u16", "byte_order": "AB", "scale": 0.1,
                }],
            },
            "channels": [{"channel_id": f"channel-{number}", "channel_key": "temperature"}],
        }

    buses = [{"bus_id": f"rs485-{number}", "baudrate": baudrate} for number in (1, 2)]
    body = GatewayConfiguration.model_validate(
        {"node_id": NODE, "buses": buses, "devices": [device(1), device(2)]}
    )
    return compile_configuration(body, revision, CapabilityProfile()).payload


def start(root, *, saved=True, iterations=2, hardware="ED2-V1", clock=None, runtime=None, **private):
    if saved:
        (root / "state").mkdir()
        ConfigStore(str(root / "state/config")).commit(snapshot(), 1, 1)
    value = config(root, hardware)
    vars(value).update(private)
    return application.run(
        runtime=runtime or Runtime(), config=value, root=str(root), clock=clock or Clock(),
        iterations=iterations,
    )


def test_ed2_run_reads_both_ports(tmp_path, machine):
    result = start(tmp_path)
    assert [args for args, _ in machine.opened] == [(1,), (2,)]
    queued = [item["payload"] for item in result["outbox"].items]
    assert [item["channel_id"] for item in queued] == ["channel-1", "channel-2"]
    assert all(item["value"] == 1.0 for item in queued)
    assert result["application"].scheduler is result["scheduler"]


def test_ed2_config_change_failure_rolls_back(tmp_path, machine):
    client, clock, payload = Client(), Clock(), snapshot(revision=2, baudrate=4800)
    result = start(tmp_path, clock=clock, runtime=Runtime(client, payload))
    app = result["application"]
    machine.uarts[2].fail = 4800
    client.messages.append((f"huahai/control/v1/devices/{NODE}/desired".encode(), build_config_manifest(
        control_key=KEY, node=NODE, control_epoch=1, nonce=app.boot_nonce, seq=2, revision=2,
        payload_sha256=hashlib.sha256(payload).hexdigest(),
    ).raw))
    app.step(clock.tick)
    ack = [body for topic, body in client.published if topic.endswith(b"/ack")][-1]
    assert ack["status"] == "REJECTED" and "UART_CONFIGURATION_FAILED" in ack.values()
    assert app.config_store.load()["seq"] == 1
    for uart in machine.uarts.values():
        assert uart.inits[-1]["baudrate"] == 9600
        uart.requests.clear()
    clock.tick += 60000
    app.step(clock.tick)
    app.step(clock.tick)
    assert [len(uart.requests) for uart in machine.uarts.values()] == [1, 1]
    assert {item["config_revision"] for item in result["scheduler"].step(clock.tick + 60000)} == {1}


def test_ed2_uses_pending_epoch_for_new_configuration(tmp_path, machine):
    result = start(tmp_path)
    app = result["application"]
    app._pending_config_epoch = 5
    assert app.config_apply(json.loads(snapshot(revision=2))) is True
    assert result["scheduler"].step(60000)[0]["config_epoch"] == 5


def test_ed2_restores_default_without_config(tmp_path, machine):
    result = start(tmp_path, saved=False, UART_BAUDRATE=4800)
    app, group = result["application"], result["scheduler"]
    assert group.devices == []
    assert app.config_apply(json.loads(snapshot())) is True
    assert len(group.devices) == 2
    app.config_restore(None)
    assert group.devices == [] and app.scheduler is group
    # 第 1 路用私有配置里的参数，第 2 路用默认值。
    assert [machine.uarts[number].inits[-1]["baudrate"] for number in (1, 2)] == [4800, 9600]
    assert group.step(60000) == group.step(60000) == []


def test_ed2_first_start_failure_reaches_caller(tmp_path, machine, monkeypatch):
    def refuse(self, **_options):
        raise OSError("init")

    monkeypatch.setattr(machine.UART, "init", refuse)
    with pytest.raises(ValueError) as caught:
        start(tmp_path)
    assert caught.value.reason_code == "UART_CONFIGURATION_FAILED"


def test_ed1_never_imports_multi_port_code(tmp_path, machine):
    for hardware in ("ED1-V1", "ED1-V2"):
        machine.opened.clear()
        root = tmp_path / hardware
        root.mkdir()
        start(root, saved=False, iterations=1, hardware=hardware)
        assert machine.opened == [((2,), {})]
        assert not set(MULTI + NET) & set(sys.modules)


class Network(types.ModuleType):
    STA_IF = 0

    def __init__(self, mac=MAC):
        super().__init__("network")
        self.mac = mac
        self.on = False

    def WLAN(self, interface):
        assert interface == self.STA_IF
        return self

    def active(self, value=None):
        if value is not None:
            self.on = value
        return self.on

    def config(self, name):
        assert name == "mac" and self.on
        return self.mac


def identity_config(root, hardware):
    value = config(root, hardware)
    value.CREDENTIAL_MIGRATION_ENABLED = True
    value.UPLOAD_ENABLED = False
    value.SUPPORT_PATH = str(FIRMWARE)
    return value


def identity_hash(raw):
    return hashlib.sha256(raw.hex().encode()).hexdigest()


@pytest.fixture
def store_module(monkeypatch):
    module = load("credential_store")
    monkeypatch.setitem(sys.modules, "credential_store", module)
    return module


@pytest.mark.parametrize("hardware,uid", [("ED1-V1", CHIP_ID), ("ED1-V2", CHIP_ID), ("ED2-V1", MAC)])
def test_uid_source_by_model(tmp_path, machine, monkeypatch, store_module, hardware, uid):
    network = Network()
    assert store_module.device_uid(hardware, machine=machine, network=network) == uid
    # main 和 network_runtime 必须算出同一个值。
    seen = []

    class Store(store_module.CredentialStore):
        def __init__(self, value, directory, hardware_sha256):
            seen.append(hardware_sha256)
            super().__init__(value, directory, hardware_sha256)

    monkeypatch.setattr(store_module, "CredentialStore", Store)
    monkeypatch.setitem(sys.modules, "network", network)
    value = identity_config(tmp_path, hardware)
    main._committed_credentials(value)
    network_runtime.Runtime(value, time_module=Clock())
    assert seen == [identity_hash(uid)] * 2


@pytest.mark.parametrize("mac", [bytes(6), MAC[:3], b"", None])
def test_ed2_refuses_unusable_address(store_module, machine, mac):
    with pytest.raises(store_module.CredentialError) as caught:
        store_module.device_uid("ED2-V1", machine=machine, network=Network(mac))
    assert caught.value.reason_code == "DEVICE_UID_UNAVAILABLE"


@pytest.mark.parametrize("hardware,mac,key,reason", [
    ("ED2-V1", bytes(6), KEY.hex(), "DEVICE_UID_UNAVAILABLE"),
    ("ED3-V1", MAC, KEY.hex(), "HARDWARE_UNSUPPORTED"),
    ("ED2-V1", MAC, "bad", "CREDENTIAL_STATE_UNAVAILABLE"),
])
def test_startup_names_the_uid_problem(tmp_path, monkeypatch, store_module, hardware, mac, key, reason):
    monkeypatch.setitem(sys.modules, "network", Network(mac))
    value = identity_config(tmp_path, hardware)
    value.CONTROL_KEY_HEX = key
    assert main.run(root=str(tmp_path), config=value) == "RECOVERY_" + reason


def test_unknown_model_has_no_uid(store_module, machine):
    with pytest.raises(store_module.CredentialError) as caught:
        store_module.device_uid("ED3-V1", machine=machine, network=Network())
    assert caught.value.reason_code == "HARDWARE_UNSUPPORTED"


@pytest.mark.parametrize("hardware", ["ED1-V1", "ED1-V2"])
def test_ed1_runtime_works_with_old_credential_store(tmp_path, machine, monkeypatch, store_module, hardware):
    # 现场 ED1 的 support 文件不随远程升级更新，里面没有 device_uid。
    monkeypatch.delattr(store_module, "device_uid", raising=False)
    runtime = network_runtime.Runtime(
        identity_config(tmp_path, hardware), network_module=Network(), time_module=Clock()
    )
    assert runtime.credential_store.hardware_sha256 == identity_hash(CHIP_ID)


def test_slot_switch_forgets_multi_port_modules(monkeypatch):
    for name in MULTI + NET:
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    saved = dict(sys.modules)
    try:
        main._clear_slot_module_cache()
        assert not set(MULTI + NET) & set(sys.modules)
    finally:
        sys.modules.update(saved)


def test_ed2_board_camera_ptz_wiring(tmp_path, machine):
    """板级 ED2：调度器有 camera_ptz；没装相机回 UNKNOWN_CAMERA，装了交给相机模块。"""
    from huahai_iot.camera_ptz_control import PtzRequest, signed_message

    client, clock = Client(), Clock()
    result = start(tmp_path, clock=clock, runtime=Runtime(client, snapshot()))
    app, group = result["application"], result["scheduler"]
    assert callable(group.camera_ptz) and group.camera is None
    topic = f"huahai/control/v1/devices/{NODE}/desired".encode()

    def send(seq):
        request = PtzRequest(request_id="7d4f2a1e-3b6c-4d8e-9f01-23456789abcd", camera_no=1, preset_no=3,
                             action="GOTO", direction=None, step=None, expires_at_ms=1800000060000)
        client.messages.append((topic, signed_message(request=request, node=NODE, epoch=1,
                                                      nonce=app.boot_nonce, seq=seq, key=KEY)))
        app.step(clock.tick)
        return [body for sent, body in client.published if sent.endswith(b"/diagnostic")][-1]

    assert (send(5)["status"], send(6)["error_code"]) == ("FAILED", "UNKNOWN_CAMERA")
    submitted = []
    group.camera = types.SimpleNamespace(
        ptz_submit=lambda request, report: submitted.append(request) or "BUSY_ROUND", step=lambda _now: None)
    assert send(7)["error_code"] == "BUSY_ROUND" and len(submitted) == 1
    app._publish_hello(clock.tick)
    assert [body for sent, body in client.published if sent.endswith(b"/hello")][-1]["capabilities"][
        "camera_ptz_v1"] is True


def lte_box(root, monkeypatch, path, **settings):
    """整台 ED2：开机连着装机 WiFi；设置里主用 WiFi、备用 4G。"""
    from box_fakes import Box, Lte
    from box_fakes import snapshot as box_snapshot

    net_switch = importlib.import_module("net_switch")
    monkeypatch.setattr(net_switch, "STATE_PATH", path)
    home = {"ssid": "test", "password": "test-password"}  # 和 box_fakes 的装机 WiFi 一样
    current = {"version": 3, "primary": "WIFI", "backup": True, "lte": {"apn": ""}, "wifi": home}
    net_switch.save_state(dict(net_switch.load_state(path), current=current), path)
    box = Box(root, monkeypatch, "ED2")
    box.configure(box_snapshot("ED2"))
    box.boot()
    modem = Lte(box.server)
    box.runtime.network.LTE = lambda: modem
    return box


def test_ed2_hello_carries_network_switch_v1_and_live_wifi_name(tmp_path, monkeypatch):
    box = lte_box(tmp_path, monkeypatch, str(tmp_path / "network_settings.json"))
    box.run_until(5 * 60000)
    group = box.app.scheduler
    assert group.app is box.app and group.net_error is None
    hello = box.server.hellos[-1]["capabilities"]
    assert hello["network_switch_v1"] is True and hello["wifi_ssid_hex"] == b"test".hex()

    box.runtime.wlan.unused = True  # WiFi 断了，换到 4G
    box.run_until(20 * 60000)
    assert group.net.link.kind == "LTE" and box.app.client is not None
    hello = box.server.hellos[-1]["capabilities"]
    assert hello["network_switch_v1"] is True and "wifi_ssid_hex" not in hello


def test_identity_unchanged_while_on_lte(tmp_path, monkeypatch, store_module):
    """编号取自 WiFi 网卡：只在开机读一次，之后关掉 WiFi、用 4G，凭据和 hello 照常。"""
    import box_fakes

    reads = []

    def mac(wlan, name):
        assert name == "mac"
        reads.append(wlan)
        return MAC

    monkeypatch.setattr(box_fakes.Wlan, "config", mac, raising=False)
    build = box_fakes.network_runtime.Runtime

    def with_identity(value, **options):
        value.CREDENTIAL_MIGRATION_ENABLED = True
        return build(value, **options)

    monkeypatch.setattr(box_fakes.network_runtime, "Runtime", with_identity)
    box = lte_box(tmp_path, monkeypatch, str(tmp_path / "network_settings.json"))
    identity = box.runtime.credential_store
    before = (identity.hardware_sha256, identity.profile())
    assert identity.hardware_sha256 == identity_hash(MAC) and len(reads) == 1

    box.run_until(5 * 60000)
    box.runtime.wlan.unused = True
    box.run_until(20 * 60000)
    assert box.app.scheduler.net.link.kind == "LTE"
    assert box.runtime.wlan.calls[-1] == ("active", False)  # WiFi 真的关着
    assert (identity.hardware_sha256, identity.profile()) == before and len(reads) == 1
    count = len(box.server.hellos)
    box.run_until(22 * 60000)
    assert len(box.server.hellos) > count and box.resets == []
    hello = box.server.hellos[-1]
    assert hello["node"] == NODE
    assert hello["capabilities"]["credential_migration"] == "HH-CREDENTIAL-MIGRATION-v1"
