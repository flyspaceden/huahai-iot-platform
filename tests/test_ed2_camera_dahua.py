"""ED2 向大华相机取图：digest 认证只试一次、分段收图、宽高、出错原因码。用假 socket 回放相机的回答。"""

import importlib.util
import sys
from pathlib import Path

import pytest

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware/ed1_v2"
sys.path.insert(0, str(FIRMWARE))


def load(name):
    spec = importlib.util.spec_from_file_location("ed2_camera_test_" + name, FIRMWARE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dahua = load("camera_dahua")

ADDRESS = "192.168.50.101"
SNAPSHOT = "/cgi-bin/snapshot.cgi?channel=1"
MD5_CHALLENGE = 'WWW-Authenticate: Digest realm="Login to cam", qop="auth", nonce="abc123", opaque="op42"'
SHA_CHALLENGE = MD5_CHALLENGE.replace('qop="auth",', 'qop="auth", algorithm=SHA-256,')
UNAUTHORIZED = (
    "HTTP/1.1 401 Unauthorized\r\n" + SHA_CHALLENGE + "\r\n" + MD5_CHALLENGE + "\r\n\r\n"
).encode()


def jpeg(width, height, size, marker=0xC0):
    """开头 FF D8、带 SOFn 段、结尾 FF D9 的假 JPEG。"""
    app0 = b"\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 9
    sof = (
        bytes([0xFF, marker, 0x00, 0x11, 0x08, height >> 8, height & 255, width >> 8, width & 255])
        + b"\x03" * 10
    )
    head = b"\xff\xd8" + app0 + sof + b"\xff\xda\x00\x08" + b"\x00" * 6
    return head + bytes(i % 251 for i in range(size - len(head) - 2)) + b"\xff\xd9"


def ok(body, length=True):
    top = "HTTP/1.1 200 OK\r\nContent-Type: image/jpeg\r\n"
    if length is True:
        length = len(body)
    if length is not None:
        top += f"Content-Length: {length}\r\n"
    return top.encode() + b"\r\n" + body


class Clock:
    def __init__(self):
        self.now = 0

    def ticks_ms(self):
        return self.now

    def ticks_diff(self, end, start):
        return end - start


class Conn:
    """一次 TCP 连接：每次 recv 最多回 chunk 字节、时钟走 per_recv 毫秒；回完后关闭或一直没动静。"""

    def __init__(self, camera, data, hang):
        self.camera = camera
        self.data = data
        self.hang = hang
        self.sent = b""
        self.closed = False

    def settimeout(self, seconds):
        self.camera.timeouts.append(seconds)

    def connect(self, address):
        if self.camera.refuse:
            raise OSError(113)
        assert address == (ADDRESS, 80)

    def sendall(self, data):
        self.sent += data

    def recv(self, size):
        assert size <= 4096
        self.camera.clock.now += self.camera.per_recv
        if not self.data:
            if self.hang:
                raise OSError(110)
            return b""
        part, self.data = self.data[: min(size, self.camera.chunk)], self.data[min(size, self.camera.chunk) :]
        return part

    def close(self):
        self.closed = True


class Camera:
    """假 socket 模块：每建一个连接就按顺序回放下一段回答，记下收到的请求。"""

    AF_INET = 2
    SOCK_STREAM = 1

    def __init__(self, clock, replies, hang=False, chunk=4096, per_recv=10):
        self.clock = clock
        self.replies = list(replies)
        self.hang = hang
        self.chunk = chunk
        self.per_recv = per_recv
        self.refuse = False
        self.conns = []
        self.timeouts = []

    def socket(self, *args):
        conn = Conn(self, self.replies.pop(0) if self.replies else b"", self.hang)
        self.conns.append(conn)
        return conn

    @property
    def requests(self):
        return [conn.sent.decode() for conn in self.conns if conn.sent]


class Sink:
    def __init__(self):
        self.data = bytearray()
        self.aborted = 0

    def write(self, chunk):
        self.data += chunk

    def abort(self):
        self.aborted += 1


def run(snapshot, clock, budget=300, limit=10000):
    for _ in range(limit):
        began = clock.now
        result = snapshot.step(budget)
        if result is not None:
            return result
        # 每一小步不超过时间片（最后一次 recv 可以跨过去一点）
        assert clock.now - began <= budget + 60
    raise AssertionError("没有结束")


def test_digest_prefers_md5_and_matches_rfc7616_vector():
    # RFC 7616 §3.9.1 的例子
    md5 = (
        'WWW-Authenticate: Digest realm="http-auth@example.org", qop="auth, auth-int", algorithm=MD5, '
        'nonce="7ypf/xlj9XXwfDPEoM4URrv/xwf94BcCAzFZH4GiTo0v", '
        'opaque="FQhe/qaU925kfnzjCev0ciny7QMkPqMAFRtzCUYo5tdS"'
    )
    sha = md5.replace("algorithm=MD5", "algorithm=SHA-256")
    cnonce = "f2/wE4q74E6zIJEtWaHKaf5wv/H5QzzpXusqGemxURZJ"
    both = dahua.digest_header([sha, md5], "Mufasa", "Circle of Life", "GET", "/dir/index.html", cnonce)
    assert both.startswith('Digest username="Mufasa", realm="http-auth@example.org"')
    assert "algorithm=MD5" in both and 'response="8ca523f5e9506fed4657c9700eebdbec"' in both
    assert 'opaque="FQhe/qaU925kfnzjCev0ciny7QMkPqMAFRtzCUYo5tdS"' in both
    assert "qop=auth, nc=00000001" in both and 'uri="/dir/index.html"' in both

    only_sha = dahua.digest_header([sha], "Mufasa", "Circle of Life", "GET", "/dir/index.html", cnonce)
    assert "algorithm=SHA-256" in only_sha
    assert 'response="753927fa0e85d155564e2e272a28d1802ca10daf4496794697cf8db5856cb6c1"' in only_sha


def test_snapshot_streams_in_slices():
    clock = Clock()
    image = jpeg(2560, 1440, 300 * 1024)
    camera = Camera(clock, [UNAUTHORIZED, ok(image)])
    sink = Sink()
    snapshot = dahua.Snapshot(ADDRESS, "admin", "example-pass", sink, clock, camera)

    assert run(snapshot, clock) == ("OK", 2560, 1440)
    assert bytes(sink.data) == image and sink.aborted == 0
    plain, signed = camera.requests
    assert plain.startswith("GET " + SNAPSHOT + " HTTP/1.0\r\n") and "Connection: close\r\n" in plain
    assert "Authorization" not in plain
    assert 'Authorization: Digest username="admin", realm="Login to cam", nonce="abc123"' in signed
    assert "algorithm=MD5" in signed and 'opaque="op42"' in signed and 'uri="' + SNAPSHOT + '"' in signed
    assert "example-pass" not in signed
    assert 0.05 in camera.timeouts and all(conn.closed for conn in camera.conns)
    assert snapshot.step(300) == ("OK", 2560, 1440) and len(camera.conns) == 2


def test_snapshot_uses_sha256_when_only_offered():
    clock = Clock()
    image = jpeg(1920, 1080, 5000, marker=0xC2)
    unauthorized = ("HTTP/1.1 401 Unauthorized\r\n" + SHA_CHALLENGE + "\r\n\r\n").encode()
    camera = Camera(clock, [unauthorized, ok(image, length=None)])
    snapshot = dahua.Snapshot(ADDRESS, "admin", "example-pass", Sink(), clock, camera)

    assert run(snapshot, clock) == ("OK", 1920, 1080)
    assert "algorithm=SHA-256" in camera.requests[1]


def test_wrong_password_sends_exactly_one_authorized_request():
    clock = Clock()
    camera = Camera(clock, [UNAUTHORIZED, UNAUTHORIZED, UNAUTHORIZED])
    sink = Sink()
    snapshot = dahua.Snapshot(ADDRESS, "admin", "wrong-pass", sink, clock, camera)

    assert run(snapshot, clock) == ("FAIL", "AUTH_FAILED")
    assert snapshot.step(300) == ("FAIL", "AUTH_FAILED")
    assert len(camera.requests) == 2
    assert ["Authorization" in request for request in camera.requests] == [False, True]
    assert sink.aborted == 1


@pytest.mark.parametrize(
    "case, reason",
    [
        ("short_then_close", "TIMEOUT"),
        ("short_then_silent", "TIMEOUT"),
        ("no_end_marker", "TIMEOUT"),
        ("refused", "UNREACHABLE"),
        ("too_large", "TOO_LARGE"),
    ],
)
def test_truncated_or_refused(case, reason):
    clock = Clock()
    image = jpeg(2560, 1440, 20000)
    replies = {
        "short_then_close": ok(image, length=len(image) + 500),
        "short_then_silent": ok(image, length=len(image) + 500),
        "no_end_marker": ok(image[:-2] + b"\x00\x00"),
        "refused": b"",
        "too_large": ok(image, length=3000001),
    }[case]
    camera = Camera(clock, [UNAUTHORIZED, replies], hang=case == "short_then_silent")
    camera.refuse = case == "refused"
    sink = Sink()
    snapshot = dahua.Snapshot(ADDRESS, "admin", "example-pass", sink, clock, camera)

    assert run(snapshot, clock) == ("FAIL", reason)
    assert sink.aborted == 1
    assert clock.now <= dahua.TOTAL_MS + 400


def test_jpeg_size_reads_sof0_and_sof2_only():
    assert dahua.jpeg_size(jpeg(2560, 1440, 2000)) == (2560, 1440)
    assert dahua.jpeg_size(jpeg(640, 480, 2000, marker=0xC2)) == (640, 480)
    assert dahua.jpeg_size(b"\x00" * 100) == (0, 0)
    assert dahua.jpeg_size(jpeg(2560, 1440, 2000)[:26]) == (0, 0)
    assert dahua.jpeg_size(b"\xff\xd8\xff\xda\x00\x08" + b"\x00" * 50) == (0, 0)


def test_command_tries_password_once():
    assert (
        dahua.preset_path(3) == "/cgi-bin/ptz.cgi?action=start&channel=1&code=GotoPreset&arg1=0&arg2=3&arg3=0"
    )
    assert (
        dahua.clock_path((2026, 12, 18, 9, 5, 7, 4, 352))
        == "/cgi-bin/global.cgi?action=setCurrentTime&time=2026-12-18%2009:05:07"
    )
    clock = Clock()
    camera = Camera(clock, [UNAUTHORIZED, b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nOK"])
    assert dahua.command(ADDRESS, "admin", "example-pass", dahua.preset_path(3), clock, camera) == "OK"
    assert camera.requests[1].startswith("GET " + dahua.preset_path(3) + " HTTP/1.0\r\n")

    camera = Camera(clock, [UNAUTHORIZED, UNAUTHORIZED, UNAUTHORIZED])
    assert dahua.command(
        ADDRESS, "admin", "wrong-pass", dahua.clock_path((2026, 12, 18, 9, 5, 7)), clock, camera
    ) == ("AUTH_FAILED")
    assert len(camera.requests) == 2

    camera = Camera(clock, [])
    camera.refuse = True
    assert (
        dahua.command(ADDRESS, "admin", "example-pass", dahua.preset_path(1), clock, camera) == "UNREACHABLE"
    )


@pytest.mark.parametrize(
    "replies, reason",
    [
        ([UNAUTHORIZED, b"HTTP/1.1 403 Forbidden\r\n\r\n"], "AUTH_FAILED"),
        ([b'HTTP/1.1 401 Unauthorized\r\nWWW-Authenticate: Basic realm="cam"\r\n\r\n'], "AUTH_FAILED"),
        ([b"HTTP/1.1 200 OK\r\nX-Pad: " + b"a" * 9000 + b"\r\n\r\n"], "TIMEOUT"),
    ],
)
def test_odd_answers(replies, reason):
    clock = Clock()
    camera = Camera(clock, replies)
    snapshot = dahua.Snapshot(ADDRESS, "admin", "example-pass", Sink(), clock, camera)

    assert run(snapshot, clock) == ("FAIL", reason)
    assert all("example-pass" not in request for request in camera.requests)
    if len(replies) == 1:
        assert len(camera.requests) == 1


def test_command_steps_in_slices():
    clock = Clock()
    camera = Camera(
        clock, [UNAUTHORIZED, b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nOK"], chunk=8, per_recv=10
    )
    job = dahua.Command(ADDRESS, "admin", "example-pass", dahua.preset_path(2), clock, camera)
    results = []
    while not results or results[-1] is None:
        began = clock.now
        results.append(job.step(30))
        assert clock.now - began <= 30 + 10
    assert results[-1] == "OK" and len(results) > 3 and all(r is None for r in results[:-1])
    assert job.step(30) == "OK" and len(camera.conns) == 2


def test_abort_mid_photo_closes_connection_and_drops_part():
    clock = Clock()
    camera = Camera(clock, [UNAUTHORIZED, ok(jpeg(2560, 1440, 300 * 1024))], chunk=1024)
    sink = Sink()
    snapshot = dahua.Snapshot(ADDRESS, "admin", "example-pass", sink, clock, camera)
    while len(camera.conns) < 2 or not sink.data:
        assert snapshot.step(30) is None
    snapshot.abort()
    assert all(conn.closed for conn in camera.conns) and sink.aborted == 1
    assert snapshot.step(300) == ("FAIL", "UNREACHABLE")


STATUS_TEXT = "status.Postion[0]=239.5\r\nstatus.Postion[1]=-3.0\r\nstatus.Postion[2]=5.1\r\n"


def test_parse_status_accepts_both_spellings():
    assert dahua.parse_status(STATUS_TEXT) == (239.5, -3.0, 5.1)
    assert dahua.parse_status("status.MoveStatus=Idle\r\n" + STATUS_TEXT.replace("Postion", "Position")) == (
        239.5, -3.0, 5.1)


def test_parse_status_missing_field_raises():
    for text in ("status.Postion[0]=239.5\r\nstatus.Postion[2]=5.1\r\n", "", "status.Postion[1]=abc\r\n"):
        with pytest.raises(dahua.CameraError) as caught:
            dahua.parse_status(text)
        assert caught.value.reason_code == "PTZ_STATUS_UNREADABLE"


def test_status_reads_text_body_with_digest():
    clock = Clock()
    body = STATUS_TEXT.encode()
    camera = Camera(clock, [UNAUTHORIZED, b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body],
                    chunk=16)
    job = dahua.Status(ADDRESS, "admin", "example-pass", clock, camera)
    assert run(job, clock, budget=30) == ("OK", STATUS_TEXT)
    assert dahua.STATUS_PATH == "/cgi-bin/ptz.cgi?action=getStatus&channel=1"
    assert camera.requests[1].startswith("GET " + dahua.STATUS_PATH + " HTTP/1.0\r\n")
    assert "Authorization: Digest" in camera.requests[1] and "example-pass" not in camera.requests[1]

    # 没有 Content-Length：收到关连接为止
    camera = Camera(clock, [UNAUTHORIZED, b"HTTP/1.1 200 OK\r\n\r\n" + body])
    assert run(dahua.Status(ADDRESS, "admin", "example-pass", clock, camera), clock) == ("OK", STATUS_TEXT)
    # 超过 2048 字节、认证失败、400
    camera = Camera(clock, [UNAUTHORIZED, b"HTTP/1.1 200 OK\r\n\r\n" + b"a" * 2049])
    assert run(dahua.Status(ADDRESS, "admin", "example-pass", clock, camera), clock) == ("FAIL", "TOO_LARGE")
    camera = Camera(clock, [UNAUTHORIZED, UNAUTHORIZED, UNAUTHORIZED])
    assert run(dahua.Status(ADDRESS, "admin", "x", clock, camera), clock) == ("FAIL", "AUTH_FAILED")
    assert len(camera.requests) == 2
    camera = Camera(clock, [UNAUTHORIZED, b"HTTP/1.1 400 Bad Request\r\n\r\nError\r\n"])
    assert run(dahua.Status(ADDRESS, "admin", "example-pass", clock, camera), clock) == ("FAIL", "REJECTED")


def test_command_400_is_rejected():
    clock = Clock()
    camera = Camera(clock, [UNAUTHORIZED, b"HTTP/1.1 400 Bad Request\r\nContent-Length: 7\r\n\r\nError\r\n"])
    path = dahua.position_path(244, -3, 5)
    assert dahua.command(ADDRESS, "admin", "example-pass", path, clock, camera) == "REJECTED"
    assert len(camera.requests) == 2
    # 照片仍按原样：400 算 TIMEOUT（照片线遇到 TIMEOUT 会重抓一次）
    camera = Camera(clock, [UNAUTHORIZED, b"HTTP/1.1 400 Bad Request\r\n\r\n"])
    snapshot = dahua.Snapshot(ADDRESS, "admin", "example-pass", Sink(), clock, camera)
    assert run(snapshot, clock) == ("FAIL", "TIMEOUT")


def test_position_and_preset_paths():
    assert dahua.position_path(244, -3, 5) == (
        "/cgi-bin/ptz.cgi?action=start&channel=1&code=PositionABS&arg1=244&arg2=-3&arg3=5")
    assert dahua.set_preset_path(2) == "/cgi-bin/ptz.cgi?action=start&channel=1&code=SetPreset&arg1=0&arg2=2&arg3=0"
