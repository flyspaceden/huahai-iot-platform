"""ED2 相机照片上传：取相机清单、领上传单、传照片（经在用的网，固定域名、校验证书）。

签名和请求头照第 1 期计划约定 B、C，和 ``huahai_iot_farm.camera_signing`` 逐字节相同。
请求只用校验过的 ASCII 拼；通行证只放请求头，不进任何错误码和日志。
照片从卡上按 4096 字节一段流式发，不整张读进内存。回答自己解析：头 ≤4096 字节、
体 ≤16KB，不跟随跳转、不认分块，204 没有 Content-Length 算 0。
"""

import binascii
import hashlib
import json
import os

from control_runtime import hmac_sha256
from network_runtime import HTTP_TIMEOUT_MS, HTTPS_HOST, HTTPS_PORT, VerifiedContext, _BoundedTLSStream

UPLOAD_KEY_PURPOSE = b"camera-upload"
SIGNATURE_VERSION = "HH-CAMERA-UPLOAD-v1"
DEVICE_PREFIX = "/api/iot/control/v1/devices/"
CHUNK_BYTES = 4096
MAX_HEADER_BYTES = 4096
MAX_BODY_BYTES = 16 * 1024
MAX_CLAIM_BYTES = 64 * 1024
MAX_BATCH = 20
MAX_PHOTO_BYTES = 3000000
IO_TIMEOUT_MS = HTTP_TIMEOUT_MS  # 每次读或写最多等这么久；整张图不设总时限
PEEK_MS = 20  # 发完照片后每一小步只探这么久，看回答到了没有
# 收不到东西时的错误号：EAGAIN（含 macOS 的 35）、ETIMEDOUT（各移植 110 / 116）
_WAIT_ERRNO = (11, 35, 110, 116)

DROP = "DROP"
CONTENT = "CONTENT"
SPLIT = "SPLIT"
RECLAIM = "RECLAIM"
RESYNC = "RESYNC"
RESIGN = "RESIGN"
LATER = "LATER"

_CONTENT_REASONS = ("SIZE_MISMATCH", "SHA256_MISMATCH", "NOT_JPEG", "TOO_LARGE")
_RESIGN_REASONS = ("BAD_NONCE", "NONCE_REPLAYED")
_TOKEN = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"


class Refused(Exception):
    """平台回绝（status 是 HTTP 状态）或没连上 / 回答不对（status 0）。

    ``reason`` 只取平台回答里的 reason_code；``code`` 是盒子自己的错误码，给状态显示用。
    不调用 Exception 的 __init__：盒子上的 MicroPython 没有它。
    """

    def __init__(self, status, reason, code=None):
        self.status = status
        self.reason = reason
        self.code = code


def _fail(code):
    raise Refused(0, None, code)


def _chars_in(value, allowed):
    return all(character in allowed for character in value)


def _check_node(node):
    if type(node) is not str or not 1 <= len(node) <= 64:
        _fail("CAMERA_NODE_INVALID")
    if node[0] in "_.:-" or not _chars_in(node, _TOKEN + ".:"):
        _fail("CAMERA_NODE_INVALID")
    return node


def _check_upload_id(value):
    """UUID 文本：8-4-4-4-12 位十六进制。"""
    if type(value) is not str or len(value) != 36:
        _fail("CAMERA_UPLOAD_ID_INVALID")
    for index in range(36):
        if index in (8, 13, 18, 23):
            if value[index] != "-":
                _fail("CAMERA_UPLOAD_ID_INVALID")
        elif value[index] not in "0123456789abcdefABCDEF":
            _fail("CAMERA_UPLOAD_ID_INVALID")
    return value


def _check_grant(value):
    if type(value) is not str or not 32 <= len(value) <= 256 or not _chars_in(value, _TOKEN):
        _fail("CAMERA_GRANT_INVALID")
    return value


def _check_nonce(value):
    if type(value) is not str or not 16 <= len(value) <= 64 or not _chars_in(value, _TOKEN):
        _fail("CAMERA_NONCE_INVALID")
    return value


def _hex(data):
    return binascii.hexlify(data).decode("ascii")


def _random_nonce():
    return _hex(os.urandom(16))


def upload_key(control_key):
    """上传专用钥匙 = HMAC-SHA256(设备钥匙 32 字节, b"camera-upload")。"""
    if type(control_key) is not bytes or len(control_key) != 32:
        _fail("CONTROL_KEY_INVALID")
    return hmac_sha256(control_key, UPLOAD_KEY_PURPOSE)


def canonical(method, path, node, signed_at_ms, nonce, body_sha256_hex):
    fields = (SIGNATURE_VERSION, method.upper(), path, node, str(signed_at_ms), nonce, body_sha256_hex)
    for field in fields:
        if "\n" in field:
            _fail("SIGNED_FIELD_INVALID")
    return "\n".join(fields).encode("ascii")


def signature(key, method, path, node, signed_at_ms, nonce, body):
    message = canonical(method, path, node, signed_at_ms, nonce, _hex(hashlib.sha256(body).digest()))
    return _hex(hmac_sha256(key, message))


def classify(status, reason):
    """平台回答 → 盒子怎么办（约定 F）。领单里单张的 REJECTED 不走这里，由调用方直接 DROP。"""
    if status == 413 or (status == 422 and reason in _CONTENT_REASONS):
        return CONTENT
    if status == 422 and reason == "VALIDATION_FAILED":
        return SPLIT
    if status == 401:
        if reason == "GRANT_INVALID":
            return RECLAIM
        if reason == "SIGNATURE_EXPIRED":
            return RESYNC
        if reason in _RESIGN_REASONS:
            return RESIGN
    return LATER


def _quiet_close(stream):
    try:  # noqa: SIM105 - 盒子上没有 contextlib
        stream.close()
    except Exception:  # noqa: S110 - 关不掉也不能盖住原来的结果
        pass


def _read_response(stream, first=b""):
    """读状态行、头和体，返回 (status, body)。头一个字节一个字节读，不多吃体。
    ``first`` 是已经探到的回答开头。"""
    header = bytearray(first)
    while bytes(header[-4:]) != b"\r\n\r\n":
        if len(header) >= MAX_HEADER_BYTES:
            _fail("HTTP_HEADERS_TOO_LARGE")
        header.extend(stream.read_exact(1))
    try:
        lines = bytes(header[:-4]).decode("ascii").split("\r\n")
    except UnicodeError:
        _fail("HTTP_HEADERS_INVALID")
    status = lines[0].split(" ", 2)
    if len(status) < 2 or status[0] not in ("HTTP/1.0", "HTTP/1.1"):
        _fail("HTTP_STATUS_INVALID")
    if len(status[1]) != 3 or not _chars_in(status[1], "0123456789"):
        _fail("HTTP_STATUS_INVALID")
    code = int(status[1])
    length = None
    for line in lines[1:]:
        if ":" not in line:
            _fail("HTTP_HEADERS_INVALID")
        name, value = line.split(":", 1)
        name = name.strip().lower()
        if name == "transfer-encoding":
            _fail("HTTP_CHUNKED_UNSUPPORTED")
        if name == "content-length":
            value = value.strip()
            if length is not None or not 1 <= len(value) <= 9 or not _chars_in(value, "0123456789"):
                _fail("HTTP_CONTENT_LENGTH_INVALID")
            length = int(value)
    if length is None:
        if code == 204 or code == 304 or 100 <= code < 200:
            length = 0
        elif code == 200:
            _fail("HTTP_CONTENT_LENGTH_REQUIRED")
        else:
            length = 0  # 不知道多长的错误回答：不读体，原因码为空，按退避再来
    if length > MAX_BODY_BYTES:
        _fail("HTTP_BODY_TOO_LARGE")
    return code, stream.read_exact(length) if length else b""


def _reason_code(body):
    """只认 {"error": {"reason_code": "<大写码>"}}；别的（nginx 网页等）都算没有原因码。"""
    try:
        reason = json.loads(body)["error"]["reason_code"]
    except Exception:
        return None
    if type(reason) is not str or not 1 <= len(reason) <= 64:
        return None
    if not _chars_in(reason, "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"):
        return None
    return reason


def _finish(stream, first=b""):
    """读回答并关流，返回 (status, body)；平台回绝时抛 Refused。"""
    try:
        status, body = _read_response(stream, first)
    finally:
        _quiet_close(stream)
    if status in (200, 204):
        return status, body
    raise Refused(status, _reason_code(body))


def _network_code(error):
    code = getattr(error, "code", None) if isinstance(error, Refused) else getattr(error, "reason_code", None)
    if type(code) is str and code and _chars_in(code, "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"):
        return code
    return "HTTP_CONNECTION_LOST"


class Uplink:
    """一台盒子到收图服务的三种请求。``now_ms()`` 是已对过网络时间的 Unix 毫秒；
    ``nonce()`` 每次请求给一个新随机数（不传就用 os.urandom）；``connect()`` 返回已校验证书的流
    （有 ``write_all``、``read_exact``、``close``），一次请求一个连接。"""

    def __init__(self, node, key, now_ms, nonce, connect):
        self.node = _check_node(node)
        if type(key) is not bytes or len(key) != 32:
            _fail("CAMERA_UPLOAD_KEY_INVALID")
        self.key = key
        self.now_ms = now_ms
        self.nonce = nonce or _random_nonce
        self.connect = connect
        self.prefix = DEVICE_PREFIX + self.node + "/"

    def _signed(self, method, name, body):
        path = self.prefix + name
        signed_at = self.now_ms()
        if type(signed_at) is not int or signed_at <= 0:
            _fail("CAMERA_CLOCK_INVALID")
        nonce = _check_nonce(self.nonce())
        lines = method + " " + path + " HTTP/1.1\r\nHost: " + HTTPS_HOST + "\r\n"
        if method == "POST":
            lines += "Content-Type: application/json\r\nContent-Length: " + str(len(body)) + "\r\n"
        lines += (
            "X-HH-Signed-At: " + str(signed_at)
            + "\r\nX-HH-Nonce: " + nonce
            + "\r\nX-HH-Signature: " + signature(self.key, method, path, self.node, signed_at, nonce, body)
            + "\r\nAccept: application/json\r\nConnection: close\r\n\r\n"
        )
        stream = self._open()
        try:
            stream.write_all(lines.encode("ascii") + body)
        except Exception as error:
            _quiet_close(stream)
            raise Refused(0, None, _network_code(error)) from None
        try:
            _status, answer = _finish(stream)
        except Refused:
            raise
        except Exception as error:
            raise Refused(0, None, _network_code(error)) from None
        try:
            result = json.loads(answer)
        except Exception:
            result = None
        if type(result) is not dict:
            _fail("HTTP_RESPONSE_INVALID")
        return result

    def _open(self):
        try:
            return self.connect()
        except Refused:
            raise
        except Exception as error:
            raise Refused(0, None, _network_code(error)) from None

    def plan(self):
        """取相机清单，原样回 JSON。"""
        return self._signed("GET", "camera-plan", b"")

    def network(self, report):
        """报联网状态、取联网设置，原样回 JSON（net_switch 用）。"""
        return self._signed("POST", "network-settings", json.dumps(report).encode())

    def claim(self, items, failures):
        """领上传单，一次请求，原样回 JSON。整批 ≤20 张 + ≤20 条失败由调用方保证。"""
        if len(items) > MAX_BATCH or len(failures) > MAX_BATCH:
            _fail("CAMERA_BATCH_TOO_LARGE")
        body = json.dumps({"items": items, "failures": failures}).encode()
        if len(body) > MAX_CLAIM_BYTES:
            _fail("CAMERA_BATCH_TOO_LARGE")
        return self._signed("POST", "camera-uploads", body)

    def preview_begin(self, request_id, captured_at, byte_size, sha256):
        """调球机后的预览图领上传单，原样回 JSON（state 为 UPLOAD/DONE/REJECTED）。"""
        body = json.dumps({"request_id": request_id, "captured_at": captured_at,
                           "byte_size": byte_size, "sha256": sha256}).encode()
        return self._signed("POST", "camera-previews", body)

    def start_put(self, upload_id, grant, size, kind="camera-uploads"):
        if type(size) is not int or not 1 <= size <= MAX_PHOTO_BYTES:
            _fail("CAMERA_PHOTO_SIZE_INVALID")
        path = self.prefix + kind + "/" + _check_upload_id(upload_id) + "/content"
        head = (
            "PUT " + path + " HTTP/1.1\r\nHost: " + HTTPS_HOST
            + "\r\nAuthorization: Bearer " + _check_grant(grant)
            + "\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(size)
            + "\r\nAccept: application/json\r\nConnection: close\r\n\r\n"
        ).encode("ascii")
        return PutJob(self, head, size)


class PutJob:
    """一张照片的 PUT，分小步做：第一步建连接发请求头，之后每步在时间片内发若干段，
    发完以后每步只用 ``PEEK_MS`` 探回答的第一个字节，没到就让出（平台要收完、存盘、写库才回答），
    从发完起 ``IO_TIMEOUT_MS`` 还没到算 HTTP_TIMEOUT。完成时 ``step`` 回 ``(status, reason)``，没完成回 None。
    网络出错回 ``(0, None)``，盒子自己的错误码在 ``code``。卡读出错原样抛给调用方（流已关）。"""

    def __init__(self, uplink, head, size):
        self.uplink = uplink
        self.head = head
        self.size = size
        self.sent = 0
        self.stream = None
        self.result = None
        self.code = None
        self.waiting = None

    def _done(self, status, reason, code=None):
        if self.stream is not None:
            _quiet_close(self.stream)
            self.stream = None
        self.head = None
        self.result = (status, reason)
        self.code = code
        return self.result

    def abort(self):
        if self.result is None:
            self._done(0, None, "CAMERA_PUT_ABORTED")

    def _peek(self, now_ms):
        """回答的第一个字节；还没到回 None（等太久时已经 _done 成 HTTP_TIMEOUT）。"""
        if self.waiting is None:
            self.waiting = now_ms()
        poll = getattr(self.stream, "poll_byte", None)
        if poll is None:
            return b""  # 不会探的流：照旧阻塞读
        first = poll(PEEK_MS)
        if first is not None:
            return first
        elapsed = now_ms() - self.waiting
        if elapsed < 0:
            self.waiting = now_ms()  # 刚对过时、墙上时间往回跳：重新计
        elif elapsed > IO_TIMEOUT_MS:
            self._done(0, None, "HTTP_TIMEOUT")
        return None

    def step(self, read_chunk, budget_ms):
        if self.result is not None:
            return self.result
        now_ms = self.uplink.now_ms
        started = now_ms()
        try:
            if self.stream is None:
                # 建 TLS 连接是不能拆的一下（约 0.3 秒），之后这一步就让出去
                try:
                    self.stream = self.uplink.connect()
                except Refused as error:
                    return self._done(0, None, error.code)
                self.stream.write_all(self.head)
                return None
            if self.sent >= self.size:
                first = self._peek(now_ms)
                if first is None:
                    return self.result
                try:
                    status, _body = _finish(self.stream, first)
                except Refused as error:
                    self.stream = None
                    return self._done(error.status, error.reason, error.code)
                self.stream = None
                return self._done(status, None)
            while self.sent < self.size:
                want = min(CHUNK_BYTES, self.size - self.sent)
                try:
                    piece = read_chunk(want)
                except Exception:
                    self._done(0, None, "PHOTO_READ_FAILED")
                    raise
                if type(piece) is not bytes:
                    piece = bytes(piece)
                if not piece or len(piece) > want:
                    return self._done(0, None, "PHOTO_READ_SHORT")
                self.stream.write_all(piece)
                self.sent += len(piece)
                elapsed = now_ms() - started
                if elapsed < 0 or elapsed >= budget_ms:
                    break
            return None
        except Exception as error:
            if self.result is not None:
                raise
            return self._done(0, None, _network_code(error))


class _Stream:
    """已校验证书的 TLS 连接：每次读或写最多等 ``IO_TIMEOUT_MS``，没有整条连接的总时限
    （一张 3MB 的照片分很多小步发，network_runtime 那个 10 秒总时限不够用）。"""

    def __init__(self, tls_socket, raw_socket, clock, _timeout_ms=None):
        self.sock = tls_socket
        self.raw_socket = raw_socket
        self.clock = clock
        self.timeout_socket = tls_socket if callable(getattr(tls_socket, "settimeout", None)) else raw_socket
        if not callable(getattr(self.timeout_socket, "settimeout", None)):
            _fail("TLS_TIMEOUT_CONTROL_UNAVAILABLE")

    def read_exact(self, size):
        data = bytearray()
        started = self.clock.ticks_ms()
        while len(data) < size:
            if self.clock.ticks_diff(self.clock.ticks_ms(), started) > IO_TIMEOUT_MS:
                _fail("HTTP_TIMEOUT")
            self.timeout_socket.settimeout(IO_TIMEOUT_MS / 1000)
            value = self.sock.read(min(2048, size - len(data)))
            if value is None:
                self.clock.sleep_ms(5)
                continue
            if not value:
                _fail("HTTP_CONNECTION_LOST")
            data.extend(value)
        return bytes(data)

    def poll_byte(self, timeout_ms):
        """最多等 ``timeout_ms`` 读 1 个字节；没到回 None（不算错），连接断了抛错。"""
        self.timeout_socket.settimeout(timeout_ms / 1000)
        try:
            value = self.sock.read(1)
        except OSError as error:
            code = error.args[0] if error.args else None
            if code in _WAIT_ERRNO or type(error).__name__ in ("timeout", "TimeoutError", "SSLWantReadError"):
                return None
            raise
        if value is None:
            return None
        if not value:
            _fail("HTTP_CONNECTION_LOST")
        return bytes(value)

    def write_all(self, data):
        offset = 0
        while offset < len(data):
            self.timeout_socket.settimeout(IO_TIMEOUT_MS / 1000)
            count = self.sock.write(data[offset:] if offset else data)
            if type(count) is not int or count <= 0:
                _fail("HTTP_CONNECTION_LOST")
            offset += count

    def close(self):
        for sock in (self.sock, self.raw_socket):
            try:  # noqa: SIM105 - 盒子上没有 contextlib
                sock.close()
            except Exception:  # noqa: S110
                pass


def connector(runtime, socket_module=None, ssl_module=None, limit_ms=None):
    """盒子上的 ``connect``：连正式域名、按 runtime.ca_file 校验证书和域名。
    调用前由调用方把默认出口定到在用的网（``network.route.set_default(link.iface)``）。
    给了 ``limit_ms`` 时，建连接最多等这么久，握手后整个请求也最多这么久（不传照片的短请求用）。"""

    def stream(tls_socket, raw_socket, clock, _timeout_ms):
        if limit_ms is None:
            return _Stream(tls_socket, raw_socket, clock)
        return _BoundedTLSStream(tls_socket, raw_socket, clock, limit_ms)

    def connect():
        sockets = socket_module
        if sockets is None:
            import socket as sockets
        try:
            try:
                infos = sockets.getaddrinfo(HTTPS_HOST, HTTPS_PORT, 0, sockets.SOCK_STREAM)
            except TypeError:  # 有的固件只认 2 个参数（同 network_runtime）
                infos = sockets.getaddrinfo(HTTPS_HOST, HTTPS_PORT)
            address = infos[0][-1]
        except Exception:
            _fail("HTTP_DNS_FAILED")
        raw = sockets.socket()
        try:
            raw.settimeout((limit_ms or IO_TIMEOUT_MS) / 1000)
            raw.connect(address)
            context = VerifiedContext(ssl_module=ssl_module, ca_file=runtime.ca_file, clock=runtime.clock,
                                      stream_factory=stream)
            return context.wrap_socket(raw, HTTPS_HOST)
        except Exception as error:
            _quiet_close(raw)
            raise Refused(0, None, _network_code(error)) from None

    return connect
