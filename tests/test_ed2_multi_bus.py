"""ED2 两路 485 管理：用真的 SerialScheduler 和假串口。"""

import importlib.util
import sys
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
