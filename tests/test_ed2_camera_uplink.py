"""ED2 相机照片上传：签名和平台逐字节相同，请求能被平台验过，传图按小步流式发。"""

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from huahai_iot_farm import camera_signing

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware/ed1_v2"
sys.path.insert(0, str(FIRMWARE))


def load(name):
    spec = importlib.util.spec_from_file_location("ed2_camera_uplink_" + name, FIRMWARE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


uplink = load("camera_uplink")
network_runtime = load("network_runtime")

CONTROL_KEY = bytes(range(32))
NODE = "test-node-01"
PREFIX = "/api/iot/control/v1/devices/" + NODE
NOW = 1_766_000_000_000
UPLOAD_ID = "0b6f4c1e-3d2a-4f5b-9c8d-7e6f5a4b3c2d"
GRANT = "g" * 43


class FakeStream:
    """收下盒子写出的字节，按脚本回答。"""

    def __init__(self, answer):
        self.sent = bytearray()
        self.answer = answer
        self.offset = 0
        self.closed = False

    def write_all(self, data):
        assert type(data) is bytes
        self.sent.extend(data)

    def read_exact(self, size):
        if self.offset + size > len(self.answer):
            raise network_runtime.NetworkRuntimeError("HTTP_CONNECTION_LOST")
        value = self.answer[self.offset : self.offset + size]
        self.offset += size
        return value

    def close(self):
        self.closed = True


class FakeTLS:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.streams = []

    def __call__(self):
        stream = FakeStream(self.answers.pop(0))
        self.streams.append(stream)
        return stream


class Clock:
    def __init__(self, step=0):
        self.value = NOW
        self.step = step

    def __call__(self):
        current = self.value
        self.value += self.step
        return current


def json_answer(status, payload, phrase="OK"):
    body = json.dumps(payload).encode()
    return (f"HTTP/1.1 {status} {phrase}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n\r\n").encode() + body


def split_request(raw):
    head, body = bytes(raw).split(b"\r\n\r\n", 1)
    lines = head.decode("ascii").split("\r\n")
    method, path, version = lines[0].split(" ")
    headers = {}
    for line in lines[1:]:
        name, value = line.split(": ", 1)
        assert name.lower() not in headers
        headers[name.lower()] = value
    return method, path, version, headers, body


def make_uplink(tls, clock=None, nonces=None):
    nonce = None if nonces is None else iter(nonces).__next__
    return uplink.Uplink(NODE, uplink.upload_key(CONTROL_KEY), clock or Clock(), nonce, tls)


def test_signature_matches_platform():
    key = uplink.upload_key(CONTROL_KEY)
    assert key == camera_signing.derive_upload_key(CONTROL_KEY)
    body = b'{"items": [], "failures": []}'
    empty = hashlib.sha256(b"").hexdigest()
    for method, name, payload in (("GET", "camera-plan", b""), ("POST", "camera-uploads", body)):
        path = PREFIX + "/" + name
        digest = hashlib.sha256(payload).hexdigest()
        assert uplink.canonical(method, path, NODE, NOW, "a" * 32, digest) == camera_signing.canonical(
            method, path, NODE, NOW, "a" * 32, digest)
        assert uplink.signature(key, method, path, NODE, NOW, "a" * 32, payload) == camera_signing.sign(
            key, method, path, NODE, NOW, "a" * 32, payload)
    assert uplink.canonical("GET", PREFIX, NODE, NOW, "b" * 32, empty).endswith(empty.encode())


def test_plan_and_claim_requests_verify_on_platform_side():
    plan = {"plan_version": "v", "cameras": [], "schedule": {"capture_hours": [9]}}
    claimed = {"items": [{"state": "DONE", "upload_id": UPLOAD_ID}], "failures_recorded": 1}
    tls = FakeTLS(json_answer(200, plan), json_answer(200, claimed))
    box = make_uplink(tls)
    assert box.plan() == plan
    item = {"camera_no": 1, "preset": None, "kind": "DAY_ROUND", "round_at": "2026-12-18T09:00:00+08:00",
            "captured_at": "2026-12-18T09:00:41+08:00", "byte_size": 512345, "sha256": "c" * 64}
    failure = {"camera_no": 2, "preset": None, "round_at": "2026-12-18T09:00:00+08:00", "reason": "TIMEOUT"}
    assert box.claim([item], [failure]) == claimed

    nonces = []
    requests = (("GET", "camera-plan"), ("POST", "camera-uploads"))
    for stream, (method, name) in zip(tls.streams, requests, strict=True):
        assert stream.closed
        got_method, path, version, headers, body = split_request(stream.sent)
        assert (got_method, path, version) == (method, PREFIX + "/" + name, "HTTP/1.1")
        assert headers["host"] == network_runtime.HTTPS_HOST
        assert "transfer-encoding" not in headers and "authorization" not in headers
        assert int(headers.get("content-length", "0")) == len(body)
        camera_signing.verify(uplink.upload_key(CONTROL_KEY), headers["x-hh-signature"], method, path, NODE,
                              int(headers["x-hh-signed-at"]), headers["x-hh-nonce"], body, now_ms=NOW)
        nonces.append(headers["x-hh-nonce"])
    assert json.loads(body) == {"items": [item], "failures": [failure]}
    assert headers["content-type"] == "application/json"
    assert len(set(nonces)) == 2 and all(len(value) == 32 for value in nonces)


def test_uplink_network_signs_post_like_other_requests():
    answer = {"ack": "0" * 64, "desired_version": 0, "settings": None}
    tls = FakeTLS(json_answer(200, answer))
    report = {"schema": "HH-NETWORK-REPORT-v1", "active_version": 0}
    assert make_uplink(tls).network(report) == answer
    method, path, _version, headers, body = split_request(tls.streams[0].sent)
    assert (method, path) == ("POST", PREFIX + "/network-settings") and json.loads(body) == report
    camera_signing.verify(uplink.upload_key(CONTROL_KEY), headers["x-hh-signature"], method, path, NODE,
                          int(headers["x-hh-signed-at"]), headers["x-hh-nonce"], body, now_ms=NOW)


def test_refusal_carries_reason_code_and_bad_answers_are_later():
    tls = FakeTLS(
        json_answer(401, {"error": {"reason_code": "NONCE_REPLAYED"}}, "Unauthorized"),
        b"HTTP/1.1 502 Bad Gateway\r\nContent-Type: text/html\r\nContent-Length: 5\r\n\r\n<b/>\n",
        b"HTTP/1.1 200 OK\r\nContent-Length: 16385\r\n\r\n" + b" " * 16385,
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nX-Pad: " + b"a" * 5000 + b"\r\n\r\n",
        b"",
    )
    box = make_uplink(tls)
    seen = []
    for _ in range(6):
        with pytest.raises(uplink.Refused) as caught:
            box.plan()
        seen.append((caught.value.status, caught.value.reason, uplink.classify(caught.value.status,
                                                                               caught.value.reason)))
    assert seen == [(401, "NONCE_REPLAYED", "RESIGN"), (502, None, "LATER")] + [(0, None, "LATER")] * 4
    assert all(stream.closed for stream in tls.streams)


def test_put_streams_file_in_steps_and_accepts_204_without_length():
    photo = bytes((index * 7) % 251 for index in range(600_000))
    tls = FakeTLS(b"HTTP/1.1 204 No Content\r\nServer: nginx\r\n\r\n")
    box = make_uplink(tls, clock=Clock(step=1))
    job = box.start_put(UPLOAD_ID, GRANT, len(photo))
    offset = [0]
    asked = []

    def read_chunk(size):
        asked.append(size)
        piece = photo[offset[0] : offset[0] + size]
        offset[0] += len(piece)
        return piece

    steps, result = 0, None
    while result is None:
        steps += 1
        assert steps < 1000
        result = job.step(read_chunk, 40)
    assert result == (204, None)
    assert steps > 3 and max(asked) == 4096
    stream = tls.streams[0]
    assert stream.closed
    method, path, version, headers, body = split_request(stream.sent)
    assert (method, path) == ("PUT", PREFIX + "/camera-uploads/" + UPLOAD_ID + "/content")
    assert headers["authorization"] == "Bearer " + GRANT
    assert headers["content-type"] == "image/jpeg"
    assert headers["content-length"] == "600000" and "transfer-encoding" not in headers
    assert "x-hh-signature" not in headers
    assert body == photo


def test_put_refusal_and_short_file():
    tls = FakeTLS(json_answer(422, {"error": {"reason_code": "SHA256_MISMATCH"}}, "Unprocessable"), b"")
    box = make_uplink(tls)
    job = box.start_put(UPLOAD_ID, GRANT, 10)
    result = None
    while result is None:
        result = job.step(lambda size: b"x" * min(size, 10), 300)
    assert result == (422, "SHA256_MISMATCH")
    short = box.start_put(UPLOAD_ID, GRANT, 10)
    pieces = iter([b"x" * 4, b""])
    result = None
    while result is None:
        result = short.step(lambda size: next(pieces), 300)
    assert result == (0, None) and short.code == "PHOTO_READ_SHORT"
    assert all(stream.closed for stream in tls.streams)
    with pytest.raises(uplink.Refused) as caught:
        box.start_put(UPLOAD_ID, "short", 10)
    assert "short" not in repr(caught.value.args) + str(caught.value.code)


def test_classify_table():
    rows = [
        ((413, "TOO_LARGE"), "CONTENT"),
        ((422, "SIZE_MISMATCH"), "CONTENT"),
        ((422, "SHA256_MISMATCH"), "CONTENT"),
        ((422, "NOT_JPEG"), "CONTENT"),
        ((422, "VALIDATION_FAILED"), "SPLIT"),
        ((401, "GRANT_INVALID"), "RECLAIM"),
        ((401, "SIGNATURE_EXPIRED"), "RESYNC"),
        ((401, "BAD_NONCE"), "RESIGN"),
        ((401, "NONCE_REPLAYED"), "RESIGN"),
        ((401, "BAD_SIGNATURE"), "LATER"),
        ((403, "GATEWAY_NOT_IN_SERVICE"), "LATER"),
        ((408, None), "LATER"),
        ((429, None), "LATER"),
        ((503, "UNAVAILABLE"), "LATER"),
        ((502, None), "LATER"),
        ((404, None), "LATER"),
        ((401, None), "LATER"),
        ((0, None), "LATER"),
    ]
    assert [uplink.classify(*args) for args, _ in rows] == [expected for _, expected in rows]


def test_connector_verifies_certificate_for_fixed_host():
    calls = []

    class Sock:
        def settimeout(self, value):
            calls.append(("timeout", value))

        def connect(self, address):
            calls.append(("connect", address))

        def read(self, size):
            return b"HTTP/1.1 204 No Content\r\n\r\n"[:size]

        def write(self, data):
            return len(data)

        def close(self):
            calls.append(("close",))

    class Context:
        def __init__(self, protocol):
            self.verify_mode, self.check_hostname = None, False

        def load_verify_locations(self, cafile):
            calls.append(("ca", cafile))

        def wrap_socket(self, raw, server_hostname):
            calls.append(("wrap", server_hostname))
            return raw

    ssl = type("ssl", (), {"SSLContext": Context, "CERT_REQUIRED": 2, "PROTOCOL_TLS_CLIENT": 16})
    resolve = staticmethod(lambda host, port, *rest: [(0, 0, 0, "", (host, port))])
    sockets = type("socket", (), {"SOCK_STREAM": 1, "socket": Sock, "getaddrinfo": resolve})
    clock = type("Clock", (), {"ticks_ms": lambda self: 0, "ticks_diff": lambda self, a, b: a - b,
                               "sleep_ms": lambda self, ms: None})()
    runtime = type("Runtime", (), {"ca_file": "isrgrootx1.pem", "clock": clock})()
    stream = uplink.connector(runtime, socket_module=sockets, ssl_module=ssl)()
    stream.write_all(b"x")
    assert stream.read_exact(4) == b"HTTP"
    host = network_runtime.HTTPS_HOST
    assert ("connect", (host, 443)) in calls and ("ca", "isrgrootx1.pem") in calls and ("wrap", host) in calls
    calls.clear()  # 短请求有自己的时限，建连接和收发都按它
    stream = uplink.connector(runtime, socket_module=sockets, ssl_module=ssl, limit_ms=5000)()
    stream.write_all(b"x")
    assert stream.read_exact(4) == b"HTTP"
    assert {value for name, value, *_ in (c for c in calls if c[0] == "timeout")} == {5}


class SlowStream(FakeStream):
    """平台收完照片还在处理：前几次探回答都没到。第一个字节到之前不许阻塞读。"""

    def __init__(self, answer, silent_polls):
        super().__init__(answer)
        self.silent = silent_polls
        self.polls = []
        self.ready = False

    def poll_byte(self, timeout_ms):
        self.polls.append(timeout_ms)
        if self.silent > 0:
            self.silent -= 1
            return None
        self.ready = True
        return super().read_exact(1)

    def read_exact(self, size):
        assert self.ready, "发完照片后阻塞等回答"
        return super().read_exact(size)


def test_put_waits_for_answer_without_blocking():
    stream = SlowStream(b"HTTP/1.1 204 No Content\r\n\r\n", silent_polls=5)
    box = uplink.Uplink(NODE, uplink.upload_key(CONTROL_KEY), Clock(), None, lambda: stream)
    job = box.start_put(UPLOAD_ID, GRANT, 10)
    results = [job.step(lambda size: b"x" * size, 300) for _ in range(8)]
    assert results == [None] * 7 + [(204, None)]
    assert len(stream.polls) == 6 and max(stream.polls) <= 50
    assert stream.closed


def test_put_answer_wait_keeps_overall_deadline():
    stream = SlowStream(b"", silent_polls=10**6)
    clock = Clock()
    box = uplink.Uplink(NODE, uplink.upload_key(CONTROL_KEY), clock, None, lambda: stream)
    job = box.start_put(UPLOAD_ID, GRANT, 10)
    assert job.step(lambda size: b"x" * size, 300) is None  # 建连接、发头
    assert job.step(lambda size: b"x" * size, 300) is None  # 发完照片
    assert job.step(lambda size: b"x" * size, 300) is None  # 开始等回答
    clock.value += uplink.IO_TIMEOUT_MS
    assert job.step(lambda size: b"x" * size, 300) is None
    clock.value += 1
    assert job.step(lambda size: b"x" * size, 300) == (0, None)
    assert job.code == "HTTP_TIMEOUT" and stream.closed


def test_stream_poll_byte_returns_none_until_answer_arrives():
    class Sock:
        def __init__(self, reads):
            self.reads = list(reads)
            self.timeouts = []

        def settimeout(self, value):
            self.timeouts.append(value)

        def read(self, size):
            value = self.reads.pop(0)
            if isinstance(value, BaseException):
                raise value
            return value

    clock = type("Clock", (), {"ticks_ms": lambda self: 0, "ticks_diff": lambda self, a, b: a - b,
                               "sleep_ms": lambda self, ms: None})()
    sock = Sock([None, TimeoutError("timed out"), OSError(110), OSError(11), b"H", b""])
    stream = uplink._Stream(sock, sock, clock)
    assert [stream.poll_byte(20) for _ in range(5)] == [None, None, None, None, b"H"]
    assert max(sock.timeouts) <= 0.05
    with pytest.raises(uplink.Refused) as caught:
        stream.poll_byte(20)
    assert caught.value.code == "HTTP_CONNECTION_LOST"


def test_connector_falls_back_to_two_argument_getaddrinfo():
    asked = []

    class Sock:
        def settimeout(self, value):
            pass

        def connect(self, address):
            asked.append(("connect", address))

        def close(self):
            pass

    def resolve(host, port, *rest):
        if rest:
            raise TypeError("function takes 2 positional arguments")  # 有的固件只认 2 个参数
        return [(0, 0, 0, "", (host, port))]

    class Context:
        def __init__(self, protocol):
            self.verify_mode, self.check_hostname = None, False

        def load_verify_locations(self, cafile):
            pass

        def wrap_socket(self, raw, server_hostname):
            return raw

    ssl = type("ssl", (), {"SSLContext": Context, "CERT_REQUIRED": 2, "PROTOCOL_TLS_CLIENT": 16})
    sockets = type("socket", (), {"SOCK_STREAM": 1, "socket": Sock, "getaddrinfo": staticmethod(resolve)})
    clock = type("Clock", (), {"ticks_ms": lambda self: 0, "ticks_diff": lambda self, a, b: a - b,
                               "sleep_ms": lambda self, ms: None})()
    runtime = type("Runtime", (), {"ca_file": "isrgrootx1.pem", "clock": clock})()
    uplink.connector(runtime, socket_module=sockets, ssl_module=ssl)()
    assert asked == [("connect", (network_runtime.HTTPS_HOST, 443))]


def test_preview_begin_signs_four_keys():
    answer = {"state": "UPLOAD", "upload_id": UPLOAD_ID, "grant": GRANT}
    tls = FakeTLS(json_answer(200, answer))
    box = make_uplink(tls)
    request_id = "5b0e1f7a-2c3d-4e5f-8a9b-0c1d2e3f4a5b"
    got = box.preview_begin(request_id, "2026-12-21T10:00:05+08:00", 81234, "d" * 64)
    assert got == answer
    method, path, _version, headers, body = split_request(tls.streams[0].sent)
    assert (method, path) == ("POST", "/api/iot/control/v1/devices/test-node-01/camera-previews")
    camera_signing.verify(uplink.upload_key(CONTROL_KEY), headers["x-hh-signature"], method, path, NODE,
                          int(headers["x-hh-signed-at"]), headers["x-hh-nonce"], body, now_ms=NOW)
    assert json.loads(body) == {"request_id": request_id, "captured_at": "2026-12-21T10:00:05+08:00",
                                "byte_size": 81234, "sha256": "d" * 64}
    assert headers["content-type"] == "application/json" and int(headers["content-length"]) == len(body)


def test_start_put_preview_path():
    photo = b"\xff\xd8" + b"x" * 1000 + b"\xff\xd9"
    for kind, name in ((None, "camera-uploads"), ("camera-previews", "camera-previews")):
        tls = FakeTLS(b"HTTP/1.1 204 No Content\r\n\r\n")
        box = make_uplink(tls, clock=Clock(step=1))
        if kind is None:
            job = box.start_put(UPLOAD_ID, GRANT, len(photo))
        else:
            job = box.start_put(UPLOAD_ID, GRANT, len(photo), kind=kind)
        offset = [0]

        def read_chunk(size, offset=offset):
            piece = photo[offset[0] : offset[0] + size]
            offset[0] += len(piece)
            return piece

        result = None
        for _ in range(100):
            result = job.step(read_chunk, 40)
            if result is not None:
                break
        assert result == (204, None)
        method, path, _version, headers, body = split_request(tls.streams[0].sent)
        assert (method, path) == ("PUT", PREFIX + "/" + name + "/" + UPLOAD_ID + "/content")
        assert headers["authorization"] == "Bearer " + GRANT and headers["content-type"] == "image/jpeg"
        assert body == photo
