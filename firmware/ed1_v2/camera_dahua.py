"""经网口向大华相机取图、转预置位、对时（HTTP/1.0 + digest 认证）。只打进 ED2 的程序包。

每次请求先不带认证要一次，拿到 401 和 nonce 后带认证再要一次；带认证仍被拒就停，
不再重发（大华连错几次会锁账号）。照片边收边交给 sink，不整张放进内存。
相机密码只用来算摘要，不出现在请求、结果和错误里。
"""

import binascii
import hashlib
import os

SNAPSHOT_PATH = "/cgi-bin/snapshot.cgi?channel=1"
STATUS_PATH = "/cgi-bin/ptz.cgi?action=getStatus&channel=1"
_PTZ = "/cgi-bin/ptz.cgi?action=start&channel=1&code="
TEXT_LIMIT = 2048
PORT = 80
CONNECT_TIMEOUT_S = 3
RECV_TIMEOUT_S = 0.05
CHUNK = 4096
HEAD_LIMIT = 8192
SIZE_SCAN = 65536
MIN_BYTES = 1000
MAX_BYTES = 3000000
TOTAL_MS = 20000
COMMAND_MS = 8000
# 收不到东西时的错误号：EAGAIN（含 macOS 的 35）、ETIMEDOUT（各移植 110 / 116）
_WAIT_ERRNO = (11, 35, 110, 116)


class CameraError(Exception):
    """只带 reason_code；不调内置错误类的 __init__（盒子上没有）。"""

    def __init__(self, reason_code):
        self.reason_code = reason_code


def preset_path(n):
    return _PTZ + "GotoPreset&arg1=0&arg2=" + str(n) + "&arg3=0"


def set_preset_path(n):
    return _PTZ + "SetPreset&arg1=0&arg2=" + str(n) + "&arg3=0"


def position_path(pan, tilt, zoom):
    """绝对转；三个参数是已换算好的整数。"""
    return _PTZ + "PositionABS&arg1={}&arg2={}&arg3={}".format(pan, tilt, zoom)


def parse_status(text):
    """getStatus 的回答 → (水平, 俯仰, 变倍)；大华拼成 Postion，也认 Position。"""
    found = {}
    for line in text.split("\n"):
        line = line.strip()
        for name in ("status.Postion[", "status.Position["):
            if line.startswith(name):
                try:
                    index, value = line[len(name) :].split("]=", 1)
                    found[int(index)] = float(value)
                except ValueError:
                    pass
    if 0 not in found or 1 not in found or 2 not in found:
        raise CameraError("PTZ_STATUS_UNREADABLE")
    return found[0], found[1], found[2]


def clock_path(beijing_tuple):
    """北京时间 (年, 月, 日, 时, 分, 秒, ...) → 对时请求的路径。"""
    return (
        "/cgi-bin/global.cgi?action=setCurrentTime&time={:04d}-{:02d}-{:02d}%20{:02d}:{:02d}:{:02d}".format(
            *beijing_tuple[:6]
        )
    )


def _field(line, name):
    part = line.split(name + '="', 1)
    return part[1].split('"', 1)[0] if len(part) == 2 else ""


def _algorithm(line):
    low = line.lower()
    at = low.find("algorithm=")
    if at < 0:
        return "md5"
    return low[at + 10 :].split(",", 1)[0].strip().strip('"')


def _hex(make, text):
    return binascii.hexlify(make(text.encode()).digest()).decode()


def digest_header(challenges, user, password, method, uri, cnonce):
    """按相机给的 challenge 算 Authorization 的值。

    有 MD5 用 MD5，只有 SHA-256 才用它；都没有回 ""。
    """
    line = None
    make = hashlib.md5
    name = "MD5"
    for item in challenges:
        if _algorithm(item) == "md5":
            line = item
            break
    if line is None:
        for item in challenges:
            if _algorithm(item) == "sha-256":
                line, make, name = item, hashlib.sha256, "SHA-256"
                break
    if line is None:
        return ""
    realm, nonce, opaque = _field(line, "realm"), _field(line, "nonce"), _field(line, "opaque")
    one = _hex(make, user + ":" + realm + ":" + password)
    answer = _hex(make, ":".join((one, nonce, "00000001", cnonce, "auth", _hex(make, method + ":" + uri))))
    text = (
        'Digest username="'
        + user
        + '", realm="'
        + realm
        + '", nonce="'
        + nonce
        + '", uri="'
        + uri
        + '", algorithm='
        + name
        + ', qop=auth, nc=00000001, cnonce="'
        + cnonce
        + '", response="'
        + answer
        + '"'
    )
    if opaque:
        text += ', opaque="' + opaque + '"'
    return text


def jpeg_size(head):
    """从 JPEG 开头的 SOF0 / SOF2 段读 (宽, 高)；读不到回 (0, 0)。"""
    if len(head) < 4 or head[0] != 0xFF or head[1] != 0xD8:
        return 0, 0
    i = 2
    while i + 4 <= len(head):
        if head[i] != 0xFF:
            return 0, 0
        marker = head[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:
            i += 2
            continue
        if marker == 0xDA or marker == 0xD9:
            return 0, 0
        if marker == 0xC0 or marker == 0xC2:
            if i + 9 > len(head):
                return 0, 0
            return head[i + 7] << 8 | head[i + 8], head[i + 5] << 8 | head[i + 6]
        i += 2 + (head[i + 2] << 8 | head[i + 3])
    return 0, 0


def _close(sock):
    try:  # noqa: SIM105 - MicroPython 没有 contextlib
        sock.close()
    except Exception:
        pass


def _waiting(error):
    code = error.args[0] if error.args else None
    return not isinstance(code, int) or code in _WAIT_ERRNO


class _Exchange:
    """一次带 digest 认证的 GET，能分小步做完。sink 为 None 时只看状态码。"""

    def __init__(self, address, user, password, path, sink, clock, socket_module, total_ms):
        if socket_module is None:
            import socket as socket_module
        self._address = address
        self._user = user
        self._password = password
        self._path = path
        self._sink = sink
        self._clock = clock
        self._socket = socket_module
        self._total_ms = total_ms
        self._started = None
        self._result = None
        self._sock = None
        self._login = ""
        self._signed = False
        self._head = b""
        self._body = False
        self._length = None
        self._size = 0
        self._first = b""
        self._ends = b""
        self._scan = bytearray()
        self._width = 0
        self._height = 0
        self._text = None

    def step(self, budget_ms):
        if self._result is not None:
            return self._result
        clock = self._clock
        now = clock.ticks_ms()
        if self._started is None:
            self._started = now
        begin = now
        try:
            while self._result is None:
                if clock.ticks_diff(now, self._started) >= self._total_ms:
                    self._finish(("FAIL", "TIMEOUT"))
                    break
                if self._sock is None:
                    self._open()
                else:
                    self._receive()
                now = clock.ticks_ms()
                if self._result is None and clock.ticks_diff(now, begin) >= budget_ms:
                    return None
        except Exception:
            # sink 写不进去之类：先收拾干净，再交给调用方按它自己的错误码处理
            self._finish(("FAIL", "TIMEOUT"))
            raise
        return self._result

    def abort(self):
        """轮次被中途叫停（网口撞网段被关）：关掉连接、删掉写了一半的照片。"""
        if self._result is None:
            self._finish(("FAIL", "UNREACHABLE"))

    def _finish(self, result):
        self._result = result
        sock, self._sock = self._sock, None
        if sock is not None:
            _close(sock)
        if result[0] == "FAIL" and self._sink is not None:
            self._sink.abort()

    def _open(self):
        sock = self._socket.socket()
        self._sock = sock
        try:
            sock.settimeout(CONNECT_TIMEOUT_S)
            sock.connect((self._address, PORT))
        except OSError:
            self._finish(("FAIL", "UNREACHABLE"))
            return
        request = (
            "GET "
            + self._path
            + " HTTP/1.0\r\nHost: "
            + self._address
            + "\r\nConnection: close\r\n"
            + self._login
            + "\r\n"
        )
        try:
            sock.sendall(request.encode())
            sock.settimeout(RECV_TIMEOUT_S)
        except OSError:
            self._finish(("FAIL", "TIMEOUT"))

    def _receive(self):
        try:
            part = self._sock.recv(CHUNK)
        except OSError as error:
            if _waiting(error):
                return
            part = b""
        if not part:
            self._closed()
        elif self._body:
            self._take_body(part)
        else:
            self._take_head(part)

    def _take_head(self, part):
        data = self._head + part
        end = data.find(b"\r\n\r\n")
        if end < 0 or end > HEAD_LIMIT:
            if end >= 0 or len(data) > HEAD_LIMIT:
                self._finish(("FAIL", "TIMEOUT"))
            else:
                self._head = data
            return
        self._head = b""
        try:
            lines = data[:end].decode().split("\r\n")
            code = int(lines[0].split(" ")[1])
            asked = []
            length = None
            for line in lines[1:]:
                low = line.lower()
                if low.startswith("www-authenticate") and "digest" in low:
                    asked.append(line)
                elif low.startswith("content-length"):
                    length = int(line.split(":", 1)[1])
        except (ValueError, IndexError):
            self._finish(("FAIL", "TIMEOUT"))
            return
        self._respond(code, asked, length, data[end + 4 :])

    def _respond(self, code, asked, length, rest):
        if code == 401 or code == 403:
            login = ""
            # 带认证后的 401（哪怕 stale=true）也算 AUTH_FAILED：宁可少拍，不冒第二次错密码锁账号
            if code == 401 and not self._signed:
                cnonce = binascii.hexlify(os.urandom(8)).decode()
                login = digest_header(asked, self._user, self._password, "GET", self._path, cnonce)
            if not login:
                self._finish(("FAIL", "AUTH_FAILED"))
                return
            sock, self._sock = self._sock, None
            _close(sock)
            self._signed = True
            self._login = "Authorization: " + login + "\r\n"
            return
        if code != 200:
            # 球机拒绝参数回 400；照片（有 sink）仍按原来算 TIMEOUT
            self._finish(("FAIL", "REJECTED" if code == 400 and self._sink is None else "TIMEOUT"))
            return
        if self._sink is None and self._text is None:
            self._finish(("OK",))
            return
        if length is not None and length > MAX_BYTES:
            self._finish(("FAIL", "TOO_LARGE"))
            return
        self._length = length
        self._body = True
        if rest:
            self._take_body(rest)
        elif length == 0:
            self._complete()

    def _take_body(self, part):
        if self._length is not None and len(part) > self._length - self._size:
            part = part[: self._length - self._size]
        if self._size + len(part) > MAX_BYTES:
            self._finish(("FAIL", "TOO_LARGE"))
            return
        if len(self._first) < 2:
            self._first = (self._first + part[:2])[:2]
        self._ends = (self._ends + part[-2:])[-2:]
        if self._scan is not None:
            self._scan += part[: SIZE_SCAN - len(self._scan)]
            if len(self._scan) >= SIZE_SCAN:
                self._read_size()
        self._sink.write(part)
        self._size += len(part)
        if self._length is not None and self._size >= self._length:
            self._complete()

    def _read_size(self):
        self._width, self._height = jpeg_size(self._scan)
        self._scan = None

    def _closed(self):
        if self._body and self._length is None:
            self._complete()
        else:
            self._finish(("FAIL", "TIMEOUT"))

    def _complete(self):
        if self._scan is not None:
            self._read_size()
        whole = (
            self._size > MIN_BYTES
            and (self._length is None or self._size == self._length)
            and self._first == b"\xff\xd8"
            and self._ends == b"\xff\xd9"
        )
        self._finish(("OK", self._width, self._height) if whole else ("FAIL", "TIMEOUT"))


class Snapshot(_Exchange):
    """取一张照片。step(budget_ms)：没完回 None；完了回 ("OK", 宽, 高) 或 ("FAIL", 原因码)。"""

    def __init__(self, address, user, password, sink, clock, socket_module=None):
        super().__init__(address, user, password, SNAPSHOT_PATH, sink, clock, socket_module, TOTAL_MS)


class Command(_Exchange):
    """转预置位、对时用。step(budget_ms)：没完回 None；完了回 "OK" 或原因码；同样只试一次认证。"""

    def __init__(self, address, user, password, path, clock, socket_module=None):
        super().__init__(address, user, password, path, None, clock, socket_module, COMMAND_MS)

    def step(self, budget_ms):
        result = super().step(budget_ms)
        if result is None:
            return None
        return "OK" if result[0] == "OK" else result[1]


class Status(_Exchange):
    """读球机位置（getStatus）。step(budget_ms)：没完回 None；完了回 ("OK", 文本) 或 ("FAIL", 原因码)。"""

    def __init__(self, address, user, password, clock, socket_module=None):
        super().__init__(address, user, password, STATUS_PATH, None, clock, socket_module, COMMAND_MS)
        self._text = b""

    def _take_body(self, part):
        if self._length is not None:
            part = part[: self._length - len(self._text)]
        self._text += part
        if len(self._text) > TEXT_LIMIT:
            self._finish(("FAIL", "TOO_LARGE"))
        elif self._length is not None and len(self._text) >= self._length:
            self._complete()

    def _complete(self):
        try:
            self._finish(("OK", self._text.decode()))
        except UnicodeError:
            self._finish(("FAIL", "TIMEOUT"))


def command(address, user, password, path, clock, socket_module=None):
    """一口气跑完一个 Command（测试和简单场合用；盒子主循环里要按时间片调 Command.step）。"""
    job = Command(address, user, password, path, clock, socket_module)
    result = None
    while result is None:
        result = job.step(COMMAND_MS)
    return result
