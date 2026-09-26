"""Read probe must be signed, bounded, correlated, and unable to write UART settings."""

import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from huahai_iot.config_control_service import ControlRunner
from huahai_iot.sensor_diagnostic import (
    DiagnosticError,
    ReadRequest,
    parse_result,
    signed_message,
    verify_frame,
)
from huahai_iot.sensor_diagnostic_service import DiagnosticControlService

ROOT = Path(__file__).resolve().parents[1]
FW = ROOT / "firmware" / "ed1_v2"
sys.path.insert(0, str(FW))


def load(name):
    spec = importlib.util.spec_from_file_location("_diagnostic_test_" + name, FW / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


device_control = load("control_runtime")
device_scheduler = load("scheduler")
KEY = b"0123456789abcdef0123456789abcdef"
REQUEST = ReadRequest(
    request_id="12478ebc-b614-49ed-af1f-b200534c5502", bus_id="rs485-1",
    address=5, function=3, start=0, count=4, expires_at_ms=1800000030000,
)
FRAME = "05030803e80117006800331ce7"


def test_signed_request_device_verifies_exact_payload_and_rejects_tampering():
    raw = signed_message(request=REQUEST, node="node-01", epoch=1, nonce="boot-1", seq=7, key=KEY)
    parsed = device_control.parse_desired_message(raw, expected_node="node-01")
    device_control.verify_control_envelope(
        parsed["diagnostic"], KEY, "node-01", 1, "boot-1", 7,
        "DIAGNOSTIC_READ", parsed["payload"],
    )
    assert json.loads(parsed["payload"])["count"] == 4
    with pytest.raises(device_control.ControlRuntimeError):
        device_control.verify_control_envelope(
            parsed["diagnostic"], KEY, "node-01", 1, "boot-1", 7,
            "DIAGNOSTIC_READ", parsed["payload"].replace(b'"count":4', b'"count":5'),
        )
    with pytest.raises(device_control.ControlRuntimeError):
        device_control.verify_control_envelope(
            parsed["diagnostic"], KEY, "node-01", 1, "boot-1", 8,
            "DIAGNOSTIC_READ", parsed["payload"],
        )


class Clock:
    tick = 0

    def ticks_ms(self):
        return self.tick

    def ticks_diff(self, now, old):
        return now - old

    def sleep_ms(self, amount):
        self.tick += amount


class Uart:
    def __init__(self):
        self.reply = b""
        self.writes = []

    def any(self):
        return len(self.reply)

    def read(self, count):
        data, self.reply = self.reply[:count], self.reply[count:]
        return data

    def write(self, data):
        self.writes.append(data)
        self.reply = bytes.fromhex(FRAME)
        return len(data)


def test_scheduler_one_read_uses_existing_bus_and_never_writes_registers():
    uart = Uart()
    scheduler = device_scheduler.SerialScheduler(uart, Clock(), [], bus_id="rs485-1")
    assert scheduler.diagnostic_read("rs485-1", 5, 3, 0, 4) == {
        "raw_frame_hex": FRAME, "error_code": None,
    }
    assert len(uart.writes) == 1 and uart.writes[0][0:2] == b"\x05\x03"
    for args in (("rs485-2", 5, 3, 0, 4), ("rs485-1", 5, 6, 0, 1), ("rs485-1", 5, 3, 0, 17)):
        with pytest.raises(device_scheduler.SchedulerError):
            scheduler.diagnostic_read(*args)
    assert len(uart.writes) == 1


def test_scheduler_preserves_bad_crc_frame_as_failed_diagnostic_evidence():
    uart = Uart()
    original = uart.write

    def bad_write(data):
        amount = original(data)
        uart.reply = bytes.fromhex(FRAME[:-2] + "00")
        return amount

    uart.write = bad_write
    result = device_scheduler.SerialScheduler(uart, Clock(), [], bus_id="rs485-1").diagnostic_read(
        "rs485-1", 5, 3, 0, 4,
    )
    assert result == {"raw_frame_hex": FRAME[:-2] + "00", "error_code": "DIAGNOSTIC_CRC_INVALID"}


def result(**changes):
    body = {
        "schema": "HH-DIAGNOSTIC-RESULT-v1", "node": "node-01", "epoch": 1,
        "nonce": "boot-1", "boot_id": "boot-id-1", "seq": 7,
        "request_id": REQUEST.request_id,
        "payload_sha256": hashlib.sha256(REQUEST.payload()).hexdigest(),
        "status": "OK", "raw_frame_hex": FRAME, "error_code": None,
        "observed_at_ms": 1800000000000,
    }
    body.update(changes)
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


def test_result_keeps_original_frame_and_rejects_other_address_crc_or_request():
    checked = parse_result(
        result(), node="node-01", request=REQUEST, epoch=1, nonce="boot-1", seq=7,
        digest=hashlib.sha256(REQUEST.payload()).hexdigest(),
    )
    assert checked["raw_frame_hex"] == FRAME
    for malformed in (FRAME.replace("05", "06", 1), FRAME[:-2] + "00"):
        with pytest.raises(DiagnosticError):
            verify_frame(malformed, REQUEST)
    with pytest.raises(DiagnosticError):
        parse_result(result(seq=8), node="node-01", request=REQUEST, epoch=1, nonce="boot-1", seq=7,
                     digest=hashlib.sha256(REQUEST.payload()).hexdigest())
    failed = parse_result(
        result(status="FAILED", raw_frame_hex=FRAME[:-2] + "00", error_code="DIAGNOSTIC_CRC_INVALID"),
        node="node-01", request=REQUEST, epoch=1, nonce="boot-1", seq=7,
        digest=hashlib.sha256(REQUEST.payload()).hexdigest(),
    )
    assert failed["raw_frame_hex"].endswith("00") and failed["status"] == "FAILED"


def test_service_dispatch_and_record_link_to_the_same_request():
    class Repo:
        marks = []
        recorded = []

        def claim(self):
            return {**json.loads(REQUEST.payload()), "node": "node-01", "epoch": 1,
                    "nonce": "boot-1", "boot_id": "boot-id-1", "seq": 7}

        def mark(self, *args):
            self.marks.append(args)
            return True

        def for_result(self, request_id, node):
            assert (request_id, node) == (REQUEST.request_id, "node-01")
            return {**self.claim(), "payload_hash": hashlib.sha256(REQUEST.payload()).hexdigest()}

        def record(self, body):
            self.recorded.append(body)
            return True

    class Vault:
        def get_control_key(self, node):
            assert node == "node-01"
            return KEY

    class Publisher:
        def publish(self, topic, raw, *, qos, retain):
            assert (topic, qos, retain) == ("huahai/control/v1/devices/node-01/desired", 1, False)
            assert device_control.parse_desired_message(raw)["payload"] == REQUEST.payload()
            return True

    repository = Repo()
    service = DiagnosticControlService(repository, Vault(), Publisher())
    assert service.dispatch_one() is True
    assert repository.marks[0][3] == "SENT"
    assert service.handle_result("huahai/control/v1/devices/node-01/diagnostic", result()) is True
    assert repository.recorded[0]["raw_frame_hex"] == FRAME


def test_disabled_diagnostic_does_not_subscribe_a_new_broker_topic():
    class Client:
        def __init__(self):
            self.topics = []

        def subscribe(self, topics):
            self.topics = topics
            return 0, None

    client = Client()
    runner = ControlRunner(client, object(), report_repository=object())
    runner.on_connect(client, None, None, SimpleNamespace(is_failure=False), None)
    assert [topic for topic, _ in client.topics] == [
        "huahai/control/v1/devices/+/hello",
        "huahai/control/v1/devices/+/ack",
        "huahai/control/v1/devices/+/reported",
    ]
    runner = ControlRunner(client, object(), report_repository=object(), diagnostic_service=object())
    runner.on_connect(client, None, None, SimpleNamespace(is_failure=False), None)
    assert client.topics[-1] == ("huahai/control/v1/devices/+/diagnostic", 1)
