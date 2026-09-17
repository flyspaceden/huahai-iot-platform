import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'firmware/ed1_v1'))
from wifi_runtime import BoundedStream, Client


class Clock:
    tick = 0
    def ticks_ms(self): return self.tick
    def ticks_diff(self, a, b): return a - b
    def sleep_ms(self, n): self.tick += n


class Socket:
    def __init__(self, raw=b'', fragment=2):
        self.raw, self.fragment, self.sent = raw, fragment, bytearray()
        self.closed = False
    def settimeout(self, seconds): self.timeout = seconds
    def read(self, n):
        if not self.raw: return None
        size = min(n, self.fragment)
        part, self.raw = self.raw[:size], self.raw[size:]
        return part
    def write(self, data):
        part = data[:self.fragment]
        self.sent.extend(part)
        return len(part)
    def close(self): self.closed = True


def test_partial_io_is_completed():
    sock = Socket(b'abcdef')
    stream = BoundedStream(sock, Clock())
    assert stream.read(6) == b'abcdef'
    assert stream.write(b'123456') == 6
    assert sock.sent == b'123456'


class MicroTLS:
    """Reproduce the device API: intentionally no settimeout attribute."""
    def __init__(self, raw): self.raw = raw
    def read(self, n): return self.raw.read(n)
    def write(self, data): return self.raw.write(data)
    def close(self): self.raw.close()


def test_micro_tls_uses_underlying_socket_for_timeout():
    raw = Socket(b'abcdef')
    stream = BoundedStream(MicroTLS(raw), Clock(), timeout_socket=raw)
    assert stream.write(b'1234') == 4
    assert raw.timeout == 10
    assert stream.read(6) == b'abcdef'
    stream.setblocking(False)
    assert raw.timeout == 0
    assert stream.read(1) is None
    stream.setblocking(True)
    assert raw.timeout == 10
    stream.close()
    assert raw.closed


def test_micro_tls_partial_read_still_has_deadline():
    raw, clock = Socket(b'a'), Clock()
    stream = BoundedStream(MicroTLS(raw), clock, timeout_socket=raw)
    with pytest.raises(OSError, match='timeout'): stream.read(2)
    assert clock.tick <= 10000


def test_cpython_style_tls_does_not_use_detached_raw_socket():
    class Detached:
        def settimeout(self, value): pytest.fail('detached socket used')
    sock = Socket()
    stream = BoundedStream(sock, Clock(), timeout_socket=Detached())
    stream.write(b'x')
    assert sock.timeout == 10


def test_missing_both_timeout_controls_fails_closed():
    with pytest.raises(ValueError, match='timeout control'):
        BoundedStream(MicroTLS(Socket()), Clock())


def test_micro_tls_qos1_publish_and_receipt():
    raw = Socket(b'\x40\x02\x00\x01\x32\x06\x00\x01t\x00\x09v', fragment=1)
    client = Client(b'client', 'unused')
    client.sock = BoundedStream(MicroTLS(raw), Clock(), timeout_socket=raw)
    received = []
    client.set_callback(lambda t, value: received.append((t, value)))
    client.publish(b't', b'v', qos=1)
    client.check_msg()
    assert received == [(b't', b'v')]
    assert raw.sent.endswith(b'\x40\x02\x00\x09')


def test_nonblocking_empty_returns_without_waiting():
    clock = Clock()
    stream = BoundedStream(Socket(), clock)
    stream.setblocking(False)
    assert stream.read(1) is None
    assert clock.tick == 0


def test_missing_packet_tail_times_out():
    clock = Clock()
    stream = BoundedStream(Socket(b'a'), clock)
    with pytest.raises(OSError, match='timeout'): stream.read(2)
    assert clock.tick <= 10000


def test_rejects_negative_or_oversized_read():
    stream = BoundedStream(Socket(), Clock())
    for n in (-1, 4097):
        with pytest.raises(OSError): stream.read(n)


def test_qos1_puback_and_packet_id_wrap():
    raw = Socket(b'\x40\x02\x00\x01', fragment=1)
    client = Client(b'client', 'unused')
    client.sock = BoundedStream(raw, Clock())
    client.pid = 65535
    client.publish(b't', b'v', qos=1, retain=False)
    assert client.pid == 1
    assert raw.sent == b'\x32\x06\x00\x01t\x00\x01v'


def test_subscribe_requires_matching_ack():
    client = Client(b'client', 'unused')
    client.sock = BoundedStream(Socket(b'\x90\x03\x00\x02\x01'), Clock())
    client.set_callback(lambda *args: None)
    with pytest.raises(OSError, match='protocol'): client.subscribe(b't', qos=1)


def test_receipt_callback_handles_fragmented_qos1_frame():
    client = Client(b'client', 'unused')
    raw = Socket(b'\x32\x06\x00\x01t\x00\x09v', fragment=1)
    client.sock = BoundedStream(raw, Clock())
    received = []
    client.set_callback(lambda t, v: received.append((t, v)))
    client.check_msg()
    assert received == [(b't', b'v')]
    assert raw.sent == b'\x40\x02\x00\x09'


def test_no_qos0_or_retained_telemetry():
    client = Client(b'client', 'unused')
    with pytest.raises(ValueError): client.publish(b't', b'v', qos=0)
    with pytest.raises(ValueError): client.publish(b't', b'v', retain=True)
