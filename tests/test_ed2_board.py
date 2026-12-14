"""ED2 板级支持：收发切换的时序、杂字节过滤、引脚和板型核对。"""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

PATH = Path(__file__).resolve().parents[1] / "firmware/ed1_v2/board_ed2.py"
spec = importlib.util.spec_from_file_location("ed2_board_under_test", PATH)
board = importlib.util.module_from_spec(spec)
spec.loader.exec_module(board)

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


def test_lone_address_byte_waits_for_second(first):
    _, port, raw = first
    port.write(REQ)
    raw.rx = b"\x01"
    assert port.any() == 0 and port.read(7) is None
    raw.rx = b"\x03"
    assert port.any() == 2
    raw.rx = RSP[2:]
    assert port.read(1) + port.read(6) == RSP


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
