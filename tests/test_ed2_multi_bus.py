"""ED2 两路 485 管理：用真的 SerialScheduler 和假串口。"""

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware/ed1_v2"
sys.path.insert(0, str(FIRMWARE))


def load(name):
    spec = importlib.util.spec_from_file_location("ed2_multi_bus_" + name, FIRMWARE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


multi_bus = load("multi_bus")
scheduler = load("scheduler")
application = load("application")
app_slots = load("app_slots")
crc16 = load("template_codec").crc16

FIRST_BUS = {"bus_id": "rs485-1", "baudrate": 4800, "data_bits": 8, "parity": "E", "stop_bits": 1}


class Clock:
    def __init__(self):
        self.tick = 0

    def ticks_ms(self):
        return self.tick

    def ticks_diff(self, current, previous):
        return current - previous

    def sleep_ms(self, amount):
        self.tick += amount


class Port:
    def __init__(self):
        self.inits = []
        self.writes = []
        self.pending = b""
        self.silent = False
        self.fail_baudrate = None
        self.broken = False

    def init(self, **options):
        self.inits.append(options)
        if options["baudrate"] == self.fail_baudrate:
            raise OSError("init")

    def any(self):
        if self.broken:
            raise OSError("uart")
        return len(self.pending)

    def read(self, size):
        data, self.pending = self.pending[:size], self.pending[size:]
        return data

    def write(self, data):
        self.writes.append(bytes(data))
        if not self.silent:
            count = data[5]
            body = bytes((data[0], data[1], 2 * count)) + b"\x00\x0a" * count
            self.pending = body + crc16(body)
        return len(data)


def device(asset, channel, bus_id, address, count=1):
    return {
        "asset_id": asset, "point_id": "plot-1", "bus_id": bus_id, "modbus_address": address,
        "interval_seconds": 1, "enabled": True,
        "template": {
            "template_id": "soil", "version": 1, "source_ref": "test",
            "blocks": [{"block_id": "soil", "function": 3, "start": 0, "count": count}],
            "outputs": [{
                "channel_key": "temperature", "metric_code": 41301, "unit": "℃", "block_id": "soil",
                "register_offset": 0, "data_type": "u16", "byte_order": "AB", "scale": 0.1, "offset": 0.0,
                "reject_negative": True,
            }],
        },
        "channels": [{"channel_id": channel, "channel_key": "temperature", "binding_revision": 1,
                      "enabled": True}],
    }


def two_port_body(addr1=1, addr2=1, baud1=9600, baud2=9600, count1=1, revision=7):
    return {
        "schema": "HH-CONFIG-v1", "revision": revision, "node_id": "node-1",
        "buses": [{"bus_id": "rs485-1", "baudrate": baud1}, {"bus_id": "rs485-2", "baudrate": baud2}],
        "devices": [device("a", "ch-a", "rs485-1", addr1, count1), device("b", "ch-b", "rs485-2", addr2)],
    }


@pytest.fixture
def rig():
    port1, port2, clock = Port(), Port(), Clock()
    group = multi_bus.SerialGroup(
        clock, [("rs485-1", port1), ("rs485-2", port2)], scheduler.SerialScheduler,
        application._bus_settings, app_slots.derive_serial_timing, dict(FIRST_BUS),
    )
    return group, port1, port2, clock


def channels(events):
    return [event["channel_id"] for event in events]


def test_same_address_on_both_ports(rig):
    group, port1, port2, _ = rig
    assert group.configure(two_port_body(addr1=1, addr2=1), epoch=3) is True
    first, second = group.step(0), group.step(0)
    assert channels(first) == ["ch-a"] and channels(second) == ["ch-b"]
    assert (first[0]["config_epoch"], first[0]["config_revision"]) == (3, 7)
    assert [item["asset_id"] for item in group.devices] == ["a", "b"]
    assert set(group.state()) == {"a", "b"} and group.state("b")["healthy"] is True
    before1, before2 = list(port1.writes), len(port2.writes)
    assert group.diagnostic_read("rs485-2", 1, 3, 0, 1)["error_code"] is None
    assert port1.writes == before1 and len(port2.writes) == before2 + 1
    group.address_change("rs485-2", "SOIL5_ID_07D0_V1", 1, 2)
    assert port1.writes == before1 and len(port2.writes) == before2 + 2


def test_step_polls_one_port_per_call_in_turn(rig):
    group, port1, port2, _ = rig
    group.configure(two_port_body(), epoch=1)
    seen = []
    for index in range(4):
        group.step(index * 5000)
        seen.append((len(port1.writes), len(port2.writes)))
    assert seen == [(1, 0), (1, 1), (2, 1), (2, 2)]


def test_silent_probe_does_not_stop_other_port(rig):
    group, port1, _, clock = rig
    group.configure(two_port_body(), epoch=1)
    port1.silent = True
    for _ in range(3):
        assert group.step(clock.tick) == []
        assert channels(group.step(clock.tick)) == ["ch-b"]
        clock.tick += 5000
    assert group.state("a")["last_error"] == "SENSOR_RESPONSE_TIMEOUT"
    assert group.state("b")["healthy"] is True


def test_port_fault_costs_only_its_own_turn(rig):
    group, port1, _, clock = rig
    group.configure(two_port_body(), epoch=1)
    port1.broken = True
    assert group.step(0) == [] and channels(group.step(0)) == ["ch-b"]
    assert clock.tick < 1000
    assert group.state("a")["healthy"] is False

    # 轮询器自己抛错时也已经轮到下一路。
    def explode(_now):
        raise OSError("scheduler")

    group._schedulers[0].step = explode
    clock.tick += 5000
    with pytest.raises(OSError):
        group.step(clock.tick)
    assert channels(group.step(clock.tick)) == ["ch-b"]


def test_each_port_uses_its_own_speed(rig):
    group, port1, port2, _ = rig
    body = two_port_body(baud1=1200, baud2=9600, count1=100)
    body["buses"][0]["parity"] = "O"
    group.configure(body, epoch=1)
    assert port1.inits == [{"baudrate": 1200, "bits": 8, "parity": 1, "stop": 1, "timeout": 0}]
    assert port2.inits == [{"baudrate": 9600, "bits": 8, "parity": None, "stop": 1, "timeout": 0}]
    for child, bus, item in zip(group._schedulers, body["buses"], body["devices"], strict=True):
        expected = app_slots.derive_serial_timing([item], application._bus_settings(bus))
        assert (child.timeout_ms, child.inter_frame_delay_ms) == expected
    assert group._schedulers[0].timeout_ms > 1000 == group._schedulers[1].timeout_ms


def test_configure_failure_restores_everything(rig):
    group, port1, port2, _ = rig
    group.configure(two_port_body(), epoch=1)
    group.step(0)
    old = list(group._schedulers)
    old_state = group.state()
    port2.fail_baudrate = 4800
    with pytest.raises(ValueError) as caught:
        group.configure(two_port_body(addr1=5, addr2=6, baud1=4800, baud2=4800, revision=8), epoch=1)
    assert caught.value.reason_code == "UART_CONFIGURATION_FAILED"
    assert [item["baudrate"] for item in port1.inits] == [9600, 4800, 9600]
    assert [item["baudrate"] for item in port2.inits] == [9600, 4800, 9600]
    assert group._schedulers == old and group.state() == old_state
    assert [item["modbus_address"] for item in group.devices] == [1, 1]
    assert channels(group.step(0)) == ["ch-b"]


def test_bad_probe_list_touches_no_port(rig):
    group, port1, port2, _ = rig
    group.configure(two_port_body(), epoch=1)
    with pytest.raises(ValueError):
        group.configure(two_port_body(addr2=0, baud1=4800), epoch=1)
    assert len(port1.inits) == len(port2.inits) == 1


def test_reconfigure_keeps_retry_settings_of_same_port(rig):
    group, *_ = rig
    group.configure(two_port_body(), epoch=1)
    group._schedulers[1].retry_backoff_ms = 2500
    group.configure(two_port_body(revision=8), epoch=1)
    assert [item.retry_backoff_ms for item in group._schedulers] == [1000, 2500]


@pytest.mark.parametrize("names", [
    ["rs485-1"], ["rs485-1", "rs485-2", "rs485-3"], ["rs485-1", "rs485-9"], ["rs485-1", "rs485-1"],
])
def test_configure_requires_exact_port_names(rig, names):
    group, port1, port2, _ = rig
    body = {"revision": 1, "buses": [{"bus_id": name} for name in names], "devices": []}
    with pytest.raises(ValueError) as caught:
        group.configure(body, epoch=1)
    assert caught.value.reason_code == "BUS_LIST_UNSUPPORTED"
    assert port1.inits == port2.inits == []


def test_no_configuration_opens_both_ports(rig):
    group, port1, port2, _ = rig
    assert group.configure(None, epoch=1) is True
    assert port1.inits == [{"baudrate": 4800, "bits": 8, "parity": 0, "stop": 1, "timeout": 0}]
    assert port2.inits == [{"baudrate": 9600, "bits": 8, "parity": None, "stop": 1, "timeout": 0}]
    assert group.devices == [] and group.state() == {}
    assert group.step(0) == group.step(0) == []
    assert group.diagnostic_read("rs485-2", 1, 3, 0, 1)["error_code"] is None


def test_unknown_bus_is_refused(rig):
    group, port1, port2, _ = rig
    group.configure(two_port_body(), epoch=1)
    for call in (
        lambda: group.diagnostic_read("rs485-3", 1, 3, 0, 1),
        lambda: group.address_change("rs485-3", "SOIL5_ID_07D0_V1", 1, 2),
    ):
        with pytest.raises(ValueError) as caught:
            call()
        assert caught.value.reason_code == "UNKNOWN_BUS"
    assert port1.writes == port2.writes == []


# ---- 相机接进主循环（第 1B 期 Task 6） ----

camera_worker = load("camera_worker")


class Untouchable(types.ModuleType):
    """网口（network）、DO 和 TF 卡（machine）的假模块：被碰一下就记下来。"""

    def __init__(self, name, touched):
        super().__init__(name)
        self.__dict__["_touched"] = touched

    def __getattr__(self, attribute):
        self._touched.append((self.__name__, attribute))
        raise AttributeError(attribute)


def camera_rig(monkeypatch, attach, interval=1, clock=None, settings=None):
    """settings：盒子上 /camera_settings.json 的位置；不给就用一个存在的文件（装了相机）。"""
    monkeypatch.setattr(multi_bus, "CAMERA_SETTINGS", settings or __file__)
    port1, port2, clock = Port(), Port(), clock or Clock()
    module = types.ModuleType("camera_worker")
    module.attach = attach
    module.listen = lambda _app, _camera: None
    monkeypatch.setitem(sys.modules, "camera_worker", module)
    runtime = types.SimpleNamespace(clock=clock, last_sync_ms=None)
    group = multi_bus.SerialGroup(
        clock, [("rs485-1", port1), ("rs485-2", port2)], scheduler.SerialScheduler,
        application._bus_settings, app_slots.derive_serial_timing, dict(FIRST_BUS), runtime=runtime,
    )
    body = two_port_body()
    for item in body["devices"]:
        item["interval_seconds"] = interval
    group.configure(body, epoch=1)
    return group, runtime


def test_camera_crash_never_reaches_scheduler(monkeypatch):
    class Crashing:
        steps = 0

        def step(self, now_ms=None):
            self.steps += 1
            raise OSError("card pulled")

    camera = Crashing()
    group, runtime = camera_rig(monkeypatch, lambda got: camera if got is runtime else None)
    assert channels(group.step(0)) == ["ch-a"] and channels(group.step(0)) == ["ch-b"]
    assert group.camera is camera and camera.steps == 2
    assert group.camera_error == "OSError"

    # attach 自己抛错（设置不合格等）：只记一次错，以后不再试，探头照常
    calls = []

    def broken_attach(_runtime):
        calls.append(1)
        raise camera_worker.CameraError("CAMERA_SETTINGS_INVALID")

    group, _ = camera_rig(monkeypatch, broken_attach)
    for tick in (0, 0, 5000, 5000):
        assert len(group.step(tick)) == 1
    assert calls == [1] and group.camera is None and group.camera_error == "CAMERA_SETTINGS_INVALID"

    # import camera_worker 失败（ED1 的包里没有）：同样只记错误
    group, _ = camera_rig(monkeypatch, None)
    monkeypatch.setitem(sys.modules, "camera_worker", None)
    assert channels(group.step(0)) == ["ch-a"]
    assert group.camera is None and group.camera_error in ("ImportError", "ModuleNotFoundError")


def test_no_settings_file_means_no_camera(rig, monkeypatch, tmp_path):
    touched = []
    monkeypatch.setitem(sys.modules, "network", Untouchable("network", touched))
    monkeypatch.setitem(sys.modules, "machine", Untouchable("machine", touched))
    missing = str(tmp_path / "camera_settings.json")
    group, _ = camera_rig(monkeypatch, lambda got: camera_worker.attach(got, settings_path=missing))
    for tick in (0, 0, 5000, 5000):
        assert len(group.step(tick)) == 1
    assert group.camera is None and group.camera_error is None
    assert touched == []

    # 没给 runtime（老的调用方式）：根本不去找相机
    plain = rig[0]
    plain.configure(two_port_body(), epoch=1)
    monkeypatch.setitem(sys.modules, "camera_worker", None)
    assert channels(plain.step(0)) == ["ch-a"]
    assert plain.camera is None and plain.camera_error is None


def test_probe_interval_not_stretched_by_camera(monkeypatch):
    clock = Clock()

    class Busy:
        """一轮拍照：每次被叫到用满 300 毫秒的预算，前 2 分钟一直在忙。"""

        calls = 0

        def step(self, now_ms=None):
            self.calls += 1
            if clock.tick < 120000:
                clock.tick += 300

    camera = Busy()
    group, _ = camera_rig(monkeypatch, lambda _runtime: camera, interval=30, clock=clock)
    seen = []
    while clock.tick < 200000:
        events = group.step(clock.tick)
        if "ch-a" in channels(events):
            seen.append(clock.tick)
        clock.tick += 100  # Application.run 每圈睡 100 毫秒
    assert camera.calls > 100 and len(seen) >= 6
    assert max(b - a for a, b in zip(seen, seen[1:], strict=False)) <= 31000


def test_no_settings_file_skips_importing_camera_module(monkeypatch, tmp_path):
    monkeypatch.delitem(sys.modules, "camera_worker", raising=False)
    port1, port2, clock = Port(), Port(), Clock()
    monkeypatch.setattr(multi_bus, "CAMERA_SETTINGS", str(tmp_path / "camera_settings.json"))
    group = multi_bus.SerialGroup(
        clock, [("rs485-1", port1), ("rs485-2", port2)], scheduler.SerialScheduler,
        application._bus_settings, app_slots.derive_serial_timing, dict(FIRST_BUS),
        runtime=types.SimpleNamespace(clock=clock, last_sync_ms=None),
    )
    body = two_port_body()
    for item in body["devices"]:
        item["interval_seconds"] = 1
    group.configure(body, epoch=1)
    for tick in (0, 0, 5000, 5000):
        assert len(group.step(tick)) == 1
    assert "camera_worker" not in sys.modules  # 没装相机的 ED2 不编译、不常驻相机模块
    assert group.camera is None and group.camera_error is None


def test_multi_bus_forwards_camera_ptz(monkeypatch):
    class Camera:
        def __init__(self):
            self.got = []

        def step(self, now_ms=None):
            pass

        def ptz_submit(self, request, report):
            self.got.append((request, report))
            return None

    camera = Camera()
    group, _ = camera_rig(monkeypatch, lambda _runtime: camera)
    group.step(0)
    request, report = {"action": "END"}, object()
    assert group.camera_ptz(request, report) is None and camera.got == [(request, report)]

    bare, _ = camera_rig(monkeypatch, lambda _runtime: None)
    bare.step(0)
    assert bare.camera_ptz(request, report) == "UNKNOWN_CAMERA"


# ---- 联网切换接进主循环 ----


def net_rig(monkeypatch, attach):
    order = []
    camera = types.SimpleNamespace(step=lambda _now: order.append("camera"))
    group, runtime = camera_rig(monkeypatch, lambda _runtime: camera)
    module = types.ModuleType("net_switch")
    module.attach = attach
    monkeypatch.setitem(sys.modules, "net_switch", module)
    return group, runtime, order


def test_serial_group_attaches_net_switch_once_app_is_set(monkeypatch):
    calls = []

    def attach(runtime, app):
        calls.append((runtime, app))
        return types.SimpleNamespace(step=lambda now: order.append(("net", now)))

    group, runtime, order = net_rig(monkeypatch, attach)
    group.step(0)
    assert calls == [] and order == ["camera"]  # 主程序还没建好

    group.app = app = types.SimpleNamespace(capabilities={})
    order.clear()
    assert len(group.step(5000)) == 1
    group.step(5100)
    assert calls == [(runtime, app)] and app.capabilities == {"network_switch_v1": True}
    assert order == [("net", 5000), "camera", ("net", 5100), "camera"]
    assert group.net_error is None


def test_net_switch_error_does_not_stop_sensors(monkeypatch):
    calls = []

    def broken_attach(_runtime, _app):
        calls.append(1)
        raise OSError(5)

    group, _runtime, order = net_rig(monkeypatch, broken_attach)
    group.app = types.SimpleNamespace(capabilities={}, client=None)
    for tick in (0, 0, 5000, 5000):
        assert len(group.step(tick)) == 1
    assert calls == [1] and group.net is None and group.net_error == "OSError"
    # 没接上就不说支持，只报是哪种错
    assert group.app.capabilities == {"network_error": "OSError"} and order == ["camera"] * 4

    def broken_step(_now):
        raise ValueError

    group, _runtime, order = net_rig(monkeypatch, lambda *_: types.SimpleNamespace(step=broken_step))
    group.app = types.SimpleNamespace(capabilities={})
    for tick in (0, 0, 5000, 5000):
        assert len(group.step(tick)) == 1
    assert group.net_error == "ValueError" and order == ["camera"] * 4


def test_net_switch_steps_even_when_port_read_fails(monkeypatch):
    steps = []
    group, _runtime, _order = net_rig(monkeypatch, lambda *_: types.SimpleNamespace(step=steps.append))
    group.app = types.SimpleNamespace(capabilities={})

    def broken(_now):
        raise OSError(5)

    monkeypatch.setattr(group._schedulers[0], "step", broken)
    with pytest.raises(OSError):
        group.step(0)
    assert steps == [0]


HOME = {"ssid": "示例果园", "password": "example-pass"}  # 装机时写进 /device_config.py 的
ON_LTE = {"version": 3, "primary": "LTE", "backup": False, "lte": {"apn": ""}, "wifi": None}
ON_HOME = {"version": 3, "primary": "WIFI", "backup": False, "lte": None, "wifi": HOME}


class NetBox:
    """接不上联网切换的盒子；run(分钟) 按每半分钟一步往前走。"""

    def __init__(self, monkeypatch, tmp_path, state=None, app_ok=None, previous="A", healthy=True,
                 current=ON_LTE):
        self.path = tmp_path / "network_settings.json"
        monkeypatch.setattr(multi_bus, "NET_STATE", str(self.path))
        if state is None:
            state = json.dumps({"schema": "HH-NETWORK-STATE-v1", "current": current, "app_ok": app_ok})
        if state:
            self.path.write_text(state)
        self.attempts, self.reboots, self.broken = [], [], True
        self.slots = types.SimpleNamespace(state=lambda: {
            "status": "HEALTHY" if healthy else "TRIAL_BOOT", "active_package_sha256": "new",
            "pending_package_sha256": None, "previous_slot": previous})
        self.group, self.runtime, _order = net_rig(monkeypatch, self.attach)
        self.runtime.config = types.SimpleNamespace(WIFI_SSID=HOME["ssid"], WIFI_PASSWORD=HOME["password"])
        self.clock = self.group._clock
        self.rolled = []
        monkeypatch.setattr(self.group, "roll_back", self.roll_back)
        self.group.app = self.app = types.SimpleNamespace(
            capabilities={}, client=None, clock_trusted=True, app_slots=self.slots,
            reboot_callback=lambda: self.reboots.append(self.minutes()))

    def minutes(self):
        return round(self.clock.tick / 60000)  # 读探头也要花几毫秒

    def attach(self, _runtime, _app):
        self.attempts.append(self.minutes())
        if self.broken:
            raise MemoryError
        return types.SimpleNamespace(step=lambda _now: None)

    def roll_back(self):
        self.rolled.append(self.minutes())
        return self.slots.state()["previous_slot"] is not None

    def run(self, minutes):
        for _ in range(minutes * 2):
            self.group.step(self.clock.tick)
            self.clock.tick += 30000


def test_net_switch_attach_is_retried_every_five_minutes(monkeypatch, tmp_path):
    box = NetBox(monkeypatch, tmp_path, state="")
    box.run(9)
    assert box.attempts == [0, 5] and box.app.capabilities == {"network_error": "MemoryError"}
    box.broken = False
    box.run(10)
    assert box.attempts == [0, 5, 10] and box.group.net is not None and box.group.net_error is None
    assert box.app.capabilities == {"network_switch_v1": True}


def test_new_program_that_never_got_online_is_rolled_back(monkeypatch, tmp_path):
    box = NetBox(monkeypatch, tmp_path, app_ok="old")
    box.run(11)
    assert box.rolled == [10] and box.reboots == []


def test_proven_or_only_program_reboots_at_most_once_an_hour(monkeypatch, tmp_path):
    proven = NetBox(monkeypatch, tmp_path, app_ok="new")
    proven.run(59)
    assert proven.rolled == [] and proven.reboots == []
    proven.run(3)
    assert proven.reboots == [60]  # 重启后从头计时，所以两次至少隔 1 小时

    only = NetBox(monkeypatch, tmp_path, app_ok="old", previous=None)
    only.run(62)
    assert only.rolled == [10] and only.reboots == [60]


@pytest.mark.parametrize("state", ["", "{torn", "[]", '{"schema": "other"}'])
def test_box_without_usable_net_settings_only_retries(monkeypatch, tmp_path, state):
    box = NetBox(monkeypatch, tmp_path, state=state)
    box.run(130)
    assert len(box.attempts) == 26 and box.rolled == [] and box.reboots == []


@pytest.mark.parametrize("current", [None, ON_HOME])
@pytest.mark.parametrize("app_ok", ["old", "new"])
def test_box_on_its_installed_wifi_only_retries(monkeypatch, tmp_path, current, app_ok):
    box = NetBox(monkeypatch, tmp_path, app_ok=app_ok, current=current)
    box.run(130)  # 路由器断网：退回或重启都救不了，还会丢时钟
    assert len(box.attempts) == 26 and box.rolled == [] and box.reboots == []


@pytest.mark.parametrize("change", [
    {"primary": "LTE", "backup": True, "lte": {"apn": ""}}, {"backup": True, "lte": {"apn": ""}},
    {"wifi": {"ssid": "example-2", "password": "example-pass"}},
    {"wifi": {"ssid": HOME["ssid"], "password": "example-new"}},
])
def test_box_with_other_network_settings_is_rolled_back(monkeypatch, tmp_path, change):
    box = NetBox(monkeypatch, tmp_path, app_ok="old", current=dict(ON_HOME, **change))
    box.run(11)
    assert box.rolled == [10]


def test_settings_left_in_temporary_file_still_count(monkeypatch, tmp_path):
    box = NetBox(monkeypatch, tmp_path, app_ok="old")
    box.path.rename(str(box.path) + ".tmp")
    box.run(11)
    assert box.rolled == [10]


def test_online_box_is_not_rolled_back_or_rebooted(monkeypatch, tmp_path):
    box = NetBox(monkeypatch, tmp_path, app_ok="old")
    box.app.client = object()
    box.run(130)
    assert len(box.attempts) == 26 and box.rolled == [] and box.reboots == []
    box.app.client = None  # 断了：这版连上过，不退；断满 1 小时才重启
    box.run(50)
    assert box.reboots == []
    box.run(20)
    assert box.rolled == [] and len(box.reboots) == 1


def test_camera_waits_when_net_step_was_slow(monkeypatch):
    spent = [6000, 5]
    group, _runtime, order = net_rig(monkeypatch, lambda *_: types.SimpleNamespace(
        step=lambda _now: group._clock.sleep_ms(spent.pop(0))))
    group.app = types.SimpleNamespace(capabilities={}, client=None)
    group.step(0)
    assert order == []
    group.step(6000)
    assert order == ["camera"]


def test_camera_skips_at_most_three_rounds(monkeypatch):
    group, _runtime, order = net_rig(monkeypatch, lambda *_: types.SimpleNamespace(
        step=lambda _now: order.append("net") or group._clock.sleep_ms(6000)))
    group.app = types.SimpleNamespace(capabilities={}, client=None)
    for _ in range(8):
        group.step(group._clock.tick)
    assert order == (["net"] * 4 + ["camera"]) * 2


def test_half_imported_net_switch_is_imported_again(monkeypatch, tmp_path):
    box = NetBox(monkeypatch, tmp_path, state="")
    box.broken = False
    whole = sys.modules["net_switch"]
    monkeypatch.setitem(sys.modules, "net_switch", types.ModuleType("net_switch"))
    box.run(1)
    assert box.group.net_error == "AttributeError"
    (tmp_path / "net_switch.py").write_text("attach = None")
    monkeypatch.syspath_prepend(str(tmp_path))
    box.run(5)
    assert sys.modules["net_switch"].attach is None and sys.modules["net_switch"] is not whole
