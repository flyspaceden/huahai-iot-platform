import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "firmware/ed1_v2"))
spec = importlib.util.spec_from_file_location("scheduler", ROOT / "firmware/ed1_v2/scheduler.py")
scheduler = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scheduler)


BLOCK = {"block_id": "soil", "function": 3, "start": 0, "count": 2}
OUTPUTS = [
    {
        "channel_key": "temperature",
        "metric_code": 41301,
        "unit": "℃",
        "block_id": "soil",
        "register_offset": 0,
        "data_type": "u16",
        "byte_order": "AB",
        "scale": 0.1,
        "offset": 0.0,
        "reject_negative": True,
    },
    {
        "channel_key": "moisture",
        "metric_code": 41302,
        "unit": "%VWC",
        "block_id": "soil",
        "register_offset": 1,
        "data_type": "u16",
        "byte_order": "AB",
        "scale": 0.1,
        "offset": 0.0,
        "reject_negative": True,
    },
]


def device(asset_id="soil-1", address=1, interval_seconds=30, enabled=True):
    return {
        "asset_id": asset_id,
        "point_id": "plot-1",
        "bus_id": "rs485-1",
        "modbus_address": address,
        "interval_seconds": interval_seconds,
        "enabled": enabled,
        "template": {
            "template_id": "soil-template",
            "version": 1,
            "source_ref": "captured-frame",
            "blocks": [dict(BLOCK)],
            "outputs": [dict(item) for item in OUTPUTS],
        },
        "channels": [
            {"channel_id": asset_id + "-temperature", "channel_key": "temperature",
             "binding_revision": 3, "enabled": True},
            {"channel_id": asset_id + "-moisture", "channel_key": "moisture",
             "binding_revision": 4, "enabled": True},
        ],
    }


GOOD_FRAME = bytes.fromhex("01 03 04 01 4E 03 1D 5B 21")
GOOD_FRAME_2 = bytes.fromhex("02 03 04 01 4E 03 1D 68 21")


class Clock:
    def __init__(self):
        self.tick = 0

    def ticks_ms(self):
        return self.tick

    def ticks_diff(self, current, previous):
        return current - previous

    def sleep_ms(self, amount):
        self.tick += amount


class UART:
    def __init__(self, responses=None, write_hook=None):
        self.responses = responses or {}
        self.write_hook = write_hook
        self.pending = []
        self.writes = []

    def any(self):
        return len(self.pending[0]) if self.pending else 0

    def read(self, size):
        if not self.pending:
            return None
        value = self.pending.pop(0)
        return value[:size]

    def write(self, value):
        value = bytes(value)
        self.writes.append(value)
        response = self.responses.get(value[0], ())
        if self.write_hook is not None:
            response = self.write_hook(value[0], response)
        self.pending.extend(response)
        return len(value)


def test_single_bus_read_emits_identity_binding_revision_and_raw_frame():
    clock = Clock()
    uart = UART({1: [GOOD_FRAME[:2], GOOD_FRAME[2:]]})
    runner = scheduler.SerialScheduler(
        uart, clock, [device()], config_revision=9, config_epoch=2,
        timeout_ms=100,
    )
    events = runner.step(0)
    assert uart.writes == [bytes.fromhex("01 03 00 00 00 02 C4 0B")]
    assert [event["channel_id"] for event in events] == ["soil-1-temperature", "soil-1-moisture"]
    assert events[0]["asset_id"] == "soil-1"
    assert events[0]["point_id"] == "plot-1"
    assert events[0]["binding_revision"] == 3
    assert events[1]["binding_revision"] == 4
    assert events[0]["config_epoch"] == 2
    assert events[0]["config_revision"] == 9
    assert events[0]["metric_code"] == 41301
    assert events[0]["value"] == 33.4
    assert events[0]["raw_frame_hex"] == GOOD_FRAME.hex()
    assert runner.state("soil-1")["healthy"] is True


def test_address_change_fixed_profile_records_four_verified_frames():
    from template_codec import crc16

    responses = [
        bytes.fromhex("fa030200019c50"), bytes.fromhex("fa06006400039d9f"),
        bytes.fromhex("fa030200031d91"), bytes.fromhex("030302011e") + crc16(bytes.fromhex("030302011e")),
    ]

    class AddressUART(UART):
        def write(self, value):
            self.writes.append(bytes(value))
            self.pending.append(responses.pop(0))
            return len(value)

    uart = AddressUART()
    runner = scheduler.SerialScheduler(uart, Clock(), [device()], timeout_ms=100)
    proof = runner.address_change("rs485-1", "LD758C_ID_0064_V1", 1, 3)
    assert proof[0] == "APPLIED" and proof[5] is True
    assert proof[1].hex() == "fa030200019c50"
    assert proof[2].hex() == "fa06006400039d9f"
    assert [packet[:2] for packet in uart.writes] == [b"\xfa\x03", b"\xfa\x06", b"\xfa\x03", b"\x03\x03"]


def test_address_change_no_write_before_match_and_no_retry_after_write():
    class AddressUART(UART):
        def __init__(self, frames):
            super().__init__()
            self.frames = list(frames)

        def write(self, value):
            self.writes.append(bytes(value))
            if self.frames:
                frame = self.frames.pop(0)
                if frame is not None:
                    self.pending.append(frame)
            return len(value)

    uart = AddressUART([bytes.fromhex("fa030200029c50")])
    runner = scheduler.SerialScheduler(uart, Clock(), [device()], timeout_ms=50)
    assert runner.address_change("rs485-1", "LD758C_ID_0064_V1", 1, 3)[0] == "FAILED"
    assert len(uart.writes) == 1

    uart = AddressUART([bytes.fromhex("fa030200019c50"), None])
    runner = scheduler.SerialScheduler(uart, Clock(), [device()], timeout_ms=50)
    proof = runner.address_change("rs485-1", "LD758C_ID_0064_V1", 1, 3)
    assert proof[0] == "UNCERTAIN" and proof[5] is True
    assert len(uart.writes) == 2


def test_ld764c_v2_uses_current_slave_address_for_every_prewrite_read():
    from template_codec import crc16

    def frame(body):
        return body + crc16(body)

    responses = [
        bytes.fromhex("01030200017984"),
        frame(bytes.fromhex("010600640002")),
        frame(bytes.fromhex("0203020002")),
        frame(bytes.fromhex("0203020002")),
    ]

    class AddressUART(UART):
        def write(self, value):
            self.writes.append(bytes(value))
            self.pending.append(responses.pop(0))
            return len(value)

    uart = AddressUART()
    runner = scheduler.SerialScheduler(uart, Clock(), [device()], timeout_ms=100)
    proof = runner.address_change("rs485-1", "LD764C_ID_0064_V2", 1, 2)
    assert proof[0] == "APPLIED" and proof[5] is True
    assert proof[1].hex() == "01030200017984"
    assert [(packet[0], packet[1], packet[2:4]) for packet in uart.writes] == [
        (1, 3, b"\x00\x64"), (1, 6, b"\x00\x64"),
        (2, 3, b"\x00\x64"), (2, 3, b"\x00\x00"),
    ]


def test_ld764c_v2_wrong_old_id_never_writes():
    class AddressUART(UART):
        def write(self, value):
            self.writes.append(bytes(value))
            self.pending.append(bytes.fromhex("01030200023985"))
            return len(value)

    uart = AddressUART()
    runner = scheduler.SerialScheduler(uart, Clock(), [device()], timeout_ms=100)
    assert runner.address_change("rs485-1", "LD764C_ID_0064_V2", 1, 2)[0] == "FAILED"
    assert len(uart.writes) == 1


@pytest.mark.parametrize("before_address,write_reply", [(1, True), (1, False), (2, True)])
def test_hk_address_change_is_one_write_and_requires_power_cycle(before_address, write_reply):
    from template_codec import crc16

    def frame(body):
        return body + crc16(body)

    responses = [frame(bytes((1, 3, 2, 0, before_address)))]
    responses.append(frame(bytes.fromhex("0106000a0004")) if write_reply else None)

    class AddressUART(UART):
        def write(self, value):
            self.writes.append(bytes(value))
            response = responses.pop(0)
            if response is not None:
                self.pending.append(response)
            return len(value)

    uart = AddressUART()
    runner = scheduler.SerialScheduler(uart, Clock(), [device()], timeout_ms=50)
    proof = runner.address_change("rs485-1", "HK_TH_ID_000A_V1", 1, 4)
    assert uart.writes[0][2:4] == b"\x00\x0a"
    if before_address != 1:
        assert proof[0] == "FAILED" and proof[5] is False
        assert len(uart.writes) == 1
    else:
        assert proof[0] == "UNCERTAIN" and proof[5] is True
        assert len(uart.writes) == 2
        assert uart.writes[1] == frame(bytes.fromhex("0106000a0004"))
        assert proof[3:5] == (None, None)
        if write_reply:
            assert proof[2] == uart.writes[1]
            assert proof[6] == "ADDRESS_POWER_CYCLE_REQUIRED"
        else:
            assert proof[2] is None and proof[6] == "ADDRESS_READBACK_FAILED"
    # There are no premature reads of 04 and no writes to baudrate 000B.
    assert all(packet[0] == 1 and packet[2:4] == b"\x00\x0a" for packet in uart.writes)


def test_read_only_no_reply_keeps_specific_timeout_reason():
    runner = scheduler.SerialScheduler(UART(), Clock(), [device()], timeout_ms=25)
    with pytest.raises(scheduler.SchedulerError) as error:
        runner.diagnostic_read("rs485-1", 2, 3, 0, 1)
    assert error.value.reason_code == "SENSOR_RESPONSE_TIMEOUT"


def test_sampling_interval_bounds_repeat_reads_without_duplicate_due_poll():
    clock = Clock()
    uart = UART({1: [GOOD_FRAME]})
    runner = scheduler.SerialScheduler(uart, clock, [device(interval_seconds=1)], timeout_ms=100)
    assert len(runner.step(0)) == 2
    assert runner.step(clock.tick) == []
    assert runner.step(clock.tick + 999) == []
    uart.responses[1] = [GOOD_FRAME]
    assert len(runner.step(clock.tick + 1000)) == 2
    assert len(uart.writes) == 2


def test_timeout_backoff_is_per_device_and_healthy_sensor_still_runs():
    clock = Clock()
    uart = UART({2: [GOOD_FRAME_2]})
    bad, good = device("bad", 1, interval_seconds=1), device("good", 2, interval_seconds=1)
    runner = scheduler.SerialScheduler(
        uart, clock, [bad, good], timeout_ms=20, retry_backoff_ms=50, max_backoff_ms=200,
        poll_ms=5,
    )
    events = runner.step(0)
    assert [event["asset_id"] for event in events] == ["good", "good"]
    bad_state = runner.state("bad")
    good_state = runner.state("good")
    assert bad_state["healthy"] is False
    assert bad_state["failure_count"] == 1
    assert bad_state["backoff_ms"] == 50
    assert bad_state["next_due_ms"] > clock.tick
    assert good_state["healthy"] is True

    # The bad device is not retried merely because the healthy device is due.
    writes_before = len(uart.writes)
    assert len(runner.step(clock.tick + 100)) == 0
    assert len(uart.writes) == writes_before


def test_crc_or_decoder_failure_isolated_from_later_device():
    clock = Clock()
    bad_frame = bytearray(GOOD_FRAME)
    bad_frame[-1] ^= 1
    uart = UART({1: [bytes(bad_frame)], 2: [GOOD_FRAME_2]})
    runner = scheduler.SerialScheduler(
        uart, clock, [device("bad", 1), device("good", 2)], timeout_ms=100
    )
    events = runner.step(0)
    assert {event["asset_id"] for event in events} == {"good"}
    assert runner.state("bad")["last_error"] == "MODBUS_CRC_MISMATCH"


def test_disabled_device_is_not_polled_or_emitted():
    clock = Clock()
    uart = UART({1: [GOOD_FRAME]})
    runner = scheduler.SerialScheduler(uart, clock, [device(enabled=False)])
    assert runner.step(0) == []
    assert uart.writes == []


def test_one_uart_rejects_multiple_buses_and_duplicate_enabled_addresses():
    with pytest.raises(scheduler.SchedulerError, match="MULTIPLE_BUSES_UNSUPPORTED"):
        scheduler.SerialScheduler(
            UART(), Clock(), [device("a", 1), dict(device("b", 2), bus_id="rs485-2")]
        )
    with pytest.raises(scheduler.SchedulerError, match="MODBUS_ADDRESS_CONFLICT"):
        scheduler.SerialScheduler(UART(), Clock(), [device("a", 1), device("b", 1)])


@pytest.mark.parametrize("field,value", [("interval_seconds", True), ("enabled", 1)])
def test_device_boolean_fields_are_not_coerced(field, value):
    candidate = device()
    candidate[field] = value
    with pytest.raises(scheduler.SchedulerError):
        scheduler.SerialScheduler(UART(), Clock(), [candidate])


def test_fragmented_exception_frame_is_bounded_and_reported():
    clock = Clock()
    exception_body = bytes.fromhex("01 83 02")
    codec_spec = importlib.util.spec_from_file_location(
        "template_codec", ROOT / "firmware/ed1_v2/template_codec.py"
    )
    template_codec = importlib.util.module_from_spec(codec_spec)
    codec_spec.loader.exec_module(template_codec)
    exception = exception_body + template_codec.crc16(exception_body)
    uart = UART({1: [exception[:1], exception[1:]]})
    runner = scheduler.SerialScheduler(uart, clock, [device()], timeout_ms=100)
    assert runner.step(0) == []
    assert runner.state("soil-1")["last_error"] == "MODBUS_EXCEPTION_2"


def test_timeout_remains_bounded_when_injected_clock_does_not_advance():
    class StalledClock(Clock):
        def sleep_ms(self, amount):
            pass

    clock = StalledClock()
    runner = scheduler.SerialScheduler(
        UART(), clock, [device()], timeout_ms=5, poll_ms=1, inter_frame_delay_ms=0
    )
    assert runner.step(0) == []
    assert runner.state("soil-1")["last_error"] == "SENSOR_RESPONSE_TIMEOUT"
