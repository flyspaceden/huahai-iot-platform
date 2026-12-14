"""ED2 板级支持：收发切换的时序、杂字节过滤、引脚和板型核对。"""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware/ed1_v2"
sys.path.insert(0, str(FIRMWARE))


def load(name):
    spec = importlib.util.spec_from_file_location("ed2_board_test_" + name, FIRMWARE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


board = load("board_ed2")
scheduler = load("scheduler")
crc16 = load("template_codec").crc16

REQ = bytes.fromhex("010300000001840a")
RSP = bytes.fromhex("010302000a3843")
SERIAL = {"baudrate": 9600, "bits": 8, "parity": None, "stop": 1, "timeout": 0}


class Box:
    """假 machine 和假时钟，所有动作按先后记进 events。"""

    OUT = "out"

    def __init__(self):
        self.events = []
        self.uarts = {}
        self.us = 0
        box = self

        class Pin:
            OUT = box.OUT

            def __init__(self, number, mode, value=None):
                assert mode == box.OUT
                self.number = number
                box.events.append(f"pin{number}={value}")

            def value(self, level):
                box.events.append(f"de={level}" if self.number == 35 else f"pin{self.number}={level}")

        class UART:
            def __init__(self, number, **options):
                self.rx = b""
                self.inits = [options]
                self.busy_polls = 0
                self.write_error = None
                self.arrivals = []  # 发送之后陆续到达的内容，每等 1 次到一段
                box.uarts[number] = self
                box.events.append(f"uart{number}")

            def init(self, **options):
                self.inits.append(options)

            def any(self):
                return len(self.rx)

            def read(self, size):
                box.events.append("drain")
                data, self.rx = self.rx[:size], self.rx[size:]
                return data or None

            def write(self, data):
                box.events.append("write")
                if self.write_error:
                    raise self.write_error
                return len(data)

            def txdone(self):
                box.events.append("txdone")
                self.busy_polls -= 1
                return self.busy_polls < 0

        self.Pin, self.UART = Pin, UART

    def ticks_us(self):
        self.us += 10
        return self.us

    def ticks_diff(self, current, start):
        return current - start

    def ticks_ms(self):
        return self.us // 1000

    def sleep_ms(self, amount):
        self.us += amount * 1000
        for raw in self.uarts.values():
            if raw.arrivals and "write" in self.events:
                raw.rx += raw.arrivals.pop(0)

    def sleep_us(self, amount):
        self.events.append(f"sleep_us:{amount}")
        self.us += amount


def open_box(machine_name="HaaS506-ED2 with ESP32S3"):
    box = Box()
    os_module = SimpleNamespace(uname=lambda: SimpleNamespace(machine=machine_name))
    ports = board.open_ports(machine=box, os_module=os_module, clock=box)
    return box, ports


@pytest.fixture
def first():
    box, ports = open_box()
    box.events.clear()
    return box, ports[0][1], box.uarts[1]


def ask(address, function, count):
    body = bytes((address, function, 0, 0, 0, count))
    return body + crc16(body)


def answer(address, function, count):
    body = bytes((address, function, 2 * count)) + b"\x00\x0a" * count
    return body + crc16(body)


def exchange(request, received):
    box, ports = open_box()
    port, raw = ports[0][1], box.uarts[1]
    assert port.write(request) == len(request)
    raw.rx = received
    return port.read(port.any())


def test_open_powers_interface_before_uarts():
    box, ports = open_box()
    assert board.HARDWARE == "ED2-V1"
    assert [name for name, _ in ports] == ["rs485-1", "rs485-2"]
    assert box.events == ["pin40=1", "pin35=0", "pin37=0", "uart1", "uart2"]


def test_write_holds_direction_pin_until_sent(first):
    box, port, raw = first
    raw.rx, raw.busy_polls = b"\x55", 1
    assert port.write(REQ) == 8
    assert box.events == ["drain", "de=1", "sleep_us:200", "write", "txdone", "txdone", "de=0"]


def test_direction_pin_released_when_sending_never_finishes(first):
    box, port, raw = first
    raw.busy_polls = 10**9
    port.write(REQ)
    limit = len(REQ) * 10 * 1000000 // 9600 * 4
    assert limit <= box.us - 200 <= limit + 100
    assert box.events[-1] == "de=0"


def test_direction_pin_released_when_write_raises(first):
    box, port, raw = first
    raw.write_error = OSError("fault")
    with pytest.raises(OSError):
        port.write(REQ)
    assert box.events[-1] == "de=0"


@pytest.mark.parametrize("stray", [b"", b"\x00", b"\x1d", b"\x00\x1d", b"\x60\x00"])
def test_stray_bytes_are_dropped(stray):
    assert exchange(REQ, stray + RSP) == RSP


def test_stray_byte_equal_to_address():
    assert exchange(REQ, b"\x01" + RSP) == RSP


def test_exception_reply_passes():
    reply = bytes.fromhex("018302c0f1")
    assert exchange(REQ, b"\x00" + reply) == reply


def test_partial_frame_waits_for_the_rest(first):
    _, port, raw = first
    port.write(REQ)
    raw.rx = b"\x1d" + RSP[:4]
    assert port.any() == 0 and port.read(7) is None
    raw.rx = RSP[4:]
    assert port.any() == len(RSP) and port.read(7) == RSP


@pytest.mark.parametrize("address,function,count", [(3, 3, 1), (4, 4, 2), (1, 3, 5)])
def test_stray_equal_to_address_and_function(address, function, count):
    reply = answer(address, function, count)
    for stray in (address, function):
        assert exchange(ask(address, function, count), bytes((stray,)) + reply) == reply


def test_longest_frame_fits_behind_most_stray_bytes(first):
    _, port, raw = first
    reply = answer(3, 3, 125)
    port.write(ask(3, 3, 125))
    raw.rx = b"\x03" * 16 + reply
    assert port.any() == 255 and port.read(255) == reply


def test_address_write_echo_passes():
    body = bytes.fromhex("010607d00002")
    echo = body + crc16(body)
    assert exchange(echo, b"\x60\x01" + echo) == echo


def test_bad_crc_is_passed_up():
    broken = RSP[:-1] + b"\x00"
    assert exchange(REQ, b"\x00" + broken) == broken


def test_scheduler_reads_probe_three_behind_stray_byte():
    box, ports = open_box()
    raw = box.uarts[2]
    reply = answer(3, 3, 1)
    # 杂字节 03 = 地址 = 功能码，整帧分两段到。
    raw.arrivals = [b"\x03" + reply[:3], reply[3:]]
    probe = {
        "asset_id": "a", "point_id": "p", "bus_id": "rs485-2", "modbus_address": 3,
        "template": {
            "template_id": "t", "version": 1, "source_ref": "test",
            "blocks": [{"block_id": "b", "function": 3, "start": 0, "count": 1}],
            "outputs": [{
                "channel_key": "temperature", "metric_code": 41301, "unit": "℃", "block_id": "b",
                "register_offset": 0, "data_type": "u16", "byte_order": "AB", "scale": 0.1, "offset": 0.0,
                "reject_negative": True,
            }],
        },
        "channels": [{"channel_id": "c", "channel_key": "temperature"}],
    }
    box.events.clear()
    runner = scheduler.SerialScheduler(ports[1][1], box, [probe])
    events = runner.step(0)
    assert runner.state("a")["last_error"] is None
    assert [(e["raw_frame_hex"], e["value"]) for e in events] == [(reply.hex(), 1.0)]


def test_too_many_stray_bytes_is_silence(first):
    _, port, raw = first
    assert exchange(REQ, b"\x00" * 16 + RSP) == RSP
    port.write(REQ)
    raw.rx = b"\x00" * 17 + RSP
    assert port.any() == 0
    raw.rx += RSP
    assert port.any() == 0 and port.read(7) is None
    port.write(REQ)
    assert port.any() == 0
    raw.rx = RSP
    assert port.read(port.any()) == RSP


def test_nothing_is_filtered_before_first_write(first):
    _, port, raw = first
    raw.rx = b"\x00\x1d"
    assert port.any() == 2 and port.read(2) == b"\x00\x1d"


def test_init_always_passes_pins():
    box, ports = open_box()
    for _, port in ports:
        port.init(baudrate=4800, bits=8, parity=0, stop=1, timeout=0)
    for number, tx, rx in ((1, 33, 34), (2, 38, 39)):
        opened, changed = box.uarts[number].inits
        assert opened == {**SERIAL, "tx": tx, "rx": rx}
        assert changed == {**SERIAL, "baudrate": 4800, "parity": 0, "tx": tx, "rx": rx}


@pytest.mark.parametrize("name", ["HaaS506-ED1 with ESP32S3", "HaaS506-ED20 with ESP32S3", ""])
def test_refuses_to_start_on_other_board(name):
    box = Box()
    os_module = SimpleNamespace(uname=lambda: SimpleNamespace(machine=name))
    with pytest.raises(ValueError) as caught:
        board.open_ports(machine=box, os_module=os_module, clock=box)
    assert caught.value.reason_code == "BOARD_MISMATCH"
    assert box.events == []
