"""ED2 调球机任务：转预置位 / 按方向挪一步 / 存预置位，读位置、抓预览、回报、传预览。只打进 ED2。

先回报、后传预览（回报要在 expires_at + 10 秒前到平台）。预览放内存不落卡，超过 512KB 算拍失败。
每次 step 不超过时间片；唯一不能拆的是领预览上传单（一次签名 HTTPS 请求，约 0.3–1 秒，
和 1B 取清单、领单一样），所以它只在某次 step 的开头做，做完就让出。
大华认证失败不重试（_Exchange 只带一次认证）；相机密码只交给 camera_dahua 算摘要。
"""

import binascii
import hashlib
import json

from camera_dahua import (
    CameraError,
    Command,
    Snapshot,
    Status,
    parse_status,
    position_path,
    preset_path,
    set_preset_path,
)
from camera_uplink import CONTENT, classify

# 2026-12-31 ED2 接 25 倍球机实测：水平、俯仰收发都是度；变倍收发都是 1–128 的刻度，不是倍数，
# 而且两边不一样：读回 128 = ZOOM_MAX 倍，发出去 1–128 对应 1–ZOOM_MAX 倍。换镜头倍数不同的球机要重测。
TILT_MIN = -15
TILT_MAX = 90
ZOOM_MAX = 25
PAN_SIGN = 1  # 现场看 LEFT 画面往右走，就改成 -1
TILT_SIGN = -1  # 俯仰 90 是垂直朝下，所以 UP 要减；现场看 UP 画面往下走，就改成 1
STEPS = {"SMALL": (5, 3, 1.25), "LARGE": (20, 10, 2.0)}
MAX_PREVIEW_BYTES = 1536 * 1024  # 树叶多的画面实测近 800KB；盒子空闲内存约 13MB
# 挪完不死等 wait_ms：隔一会儿读一次位置，两次一样就是停稳了；再留一点时间对焦就拍预览。
# 最多还是等到 wait_ms。定时拍照不走这里，照旧等满。
POLL_MS = 1000
GOTO_MS = 3000
FOCUS_MS = {"PAN": 1000, "ZOOM": 3000}  # 只转方向时焦距基本不变；变倍、转预置位要重新对焦
REPORT_GRACE_MS = 5000  # 到 expires_at + 5 秒还没回报，就用手上的位置回 FAILED
PREVIEW_GRACE_MS = 110000  # 预览传到 expires_at + 110 秒还没完就放弃
MAX_BEGINS = 2

MOVE = "MOVE"
WAIT = "WAIT"
READ = "READ"
SNAP = "SNAP"
REPORT = "REPORT"
BEGIN = "BEGIN"
PUT = "PUT"
DONE = "DONE"

_KEYS = ("action", "camera_no", "direction", "expires_at_ms", "preset_no", "request_id", "step")
_DIRECTIONS = ("LEFT", "RIGHT", "UP", "DOWN", "ZOOM_IN", "ZOOM_OUT")
_CODES = {"AUTH_FAILED": "CAMERA_AUTH_FAILED", "REJECTED": "PTZ_REJECTED", "TOO_LARGE": "PTZ_REJECTED"}


def _int(value, low, high):
    return type(value) is int and low <= value <= high


def _uuid(value):
    if type(value) is not str or len(value) != 36:
        return False
    for index, char in enumerate(value):
        if (char != "-") if index in (8, 13, 18, 23) else (char not in "0123456789abcdef"):
            return False
    return True


def parse_request(payload):
    """payload 字节 → dict；只查键和取值（不查有效期），不合格抛 CAMERA_PTZ_PAYLOAD_INVALID。"""
    try:
        body = json.loads(bytes(payload).decode())
    except Exception:
        body = None
    good = type(body) is dict and len(body) == len(_KEYS) and all(key in body for key in _KEYS)
    if good:
        step = body["action"] == "STEP"
        good = (
            body["action"] in ("GOTO", "STEP", "SAVE", "END")
            and _int(body["camera_no"], 1, 4)
            and _int(body["preset_no"], 1, 300)
            and _int(body["expires_at_ms"], 946684800000, 4102444800000)
            and _uuid(body["request_id"])
            and ((body["direction"] in _DIRECTIONS) if step else body["direction"] is None)
            and ((body["step"] in ("SMALL", "LARGE")) if step else body["step"] is None)
        )
    if not good:
        raise CameraError("CAMERA_PTZ_PAYLOAD_INVALID")
    return body


def accept(payload, now_ms):
    """主程序验完签名后调用：查 payload 和有效期（now < expires_at <= now + 120 秒）。"""
    body = parse_request(payload)
    if not now_ms < body["expires_at_ms"] <= now_ms + 120000:
        raise CameraError("CAMERA_PTZ_EXPIRED")
    return body


def _code_ok(code):
    allowed = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"
    return type(code) is str and 1 <= len(code) <= 64 and all(c in allowed for c in code)


def handle(app, envelope, payload, verify, utc_ms, encode):
    """主程序收到 CAMERA_PTZ 指令（调度器有 camera_ptz 才会进来）。

    验证照主程序的 _handle_diagnostic：时钟可信、seq >= 下限、验签、payload、有效期，
    任何一步不过只记 app.last_error、不回报。通过后记序号，再交给相机模块；
    结果（相机模块的 report 或当场的失败码）只回报一次，encode 后放进 diagnostic 待发队列。
    相机模块抛错（如板子时间坏了 CAMERA_CLOCK_INVALID）也回 FAILED，不打断主循环。
    """
    try:
        if not app.clock_trusted:
            raise CameraError("CLOCK_UNVERIFIED")
        floor = app._command_floor()
        if envelope.seq < floor:
            raise CameraError("CAMERA_PTZ_SEQUENCE_REPLAY")
        verify(
            envelope,
            app.control_key,
            app.node_id,
            app.control_epoch,
            app.boot_nonce,
            floor,
            "CAMERA_PTZ",
            payload,
        )
        request = accept(payload, utc_ms(app.clock))
        # 序号记录按“试读”记：/ed1/state/control-sequence 两个程序槽共用，2.3.0-ed2 只认四种 kind，
        # 写 CAMERA_PTZ 会让退回旧槽开机报 CONTROL_SEQUENCE_STATE_INVALID；试读的下限同为 seq+1。
        if not app._sequence_accept(envelope, "DIAGNOSTIC_READ", envelope.payload_sha256):
            raise CameraError("COMMAND_SEQUENCE_REJECTED")
    except Exception as error:
        app.last_error = getattr(error, "reason_code", None) or "CAMERA_PTZ_REJECTED"
        return
    sent = []

    def report(status, code, pan, tilt, zoom):
        if sent:
            return
        sent.append(1)
        if status != "OK":
            status = "FAILED"
            if not _code_ok(code):
                code = "CAMERA_INTERNAL_ERROR"
        app._diagnostic_results.append(
            encode(
                {
                    "schema": "HH-CAMERA-PTZ-RESULT-v1",
                    "node": app.node_id,
                    "epoch": envelope.epoch,
                    "nonce": envelope.nonce,
                    "boot_id": app.boot_id,
                    "seq": envelope.seq,
                    "request_id": request["request_id"],
                    "payload_sha256": envelope.payload_sha256,
                    "status": status,
                    "error_code": None if status == "OK" else code,
                    "pan_deg": pan,
                    "tilt_deg": tilt,
                    "zoom": zoom,
                    "observed_at_ms": utc_ms(app.clock),
                }
            )
        )

    try:
        code = app.scheduler.camera_ptz(request, report)
    except Exception as error:
        code = getattr(error, "reason_code", None) or "CAMERA_INTERNAL_ERROR"
    if code is not None:
        report("FAILED", code, None, None, None)


def _clamp(value, low, high):
    return low if value < low else high if value > high else value


def next_position(pan, tilt, zoom, direction, step):
    """当前 (水平, 俯仰, 变倍) + 方向 + 步子 → 目标位置（度、度、倍数）。"""
    pan_step, tilt_step, ratio = STEPS[step]
    if direction in ("LEFT", "RIGHT"):
        pan = (pan + (pan_step if direction == "RIGHT" else -pan_step) * PAN_SIGN) % 360
    elif direction in ("UP", "DOWN"):
        tilt = _clamp(tilt + (tilt_step if direction == "UP" else -tilt_step) * TILT_SIGN, TILT_MIN, TILT_MAX)
    else:
        zoom = _clamp(zoom * ratio if direction == "ZOOM_IN" else zoom / ratio, 1, ZOOM_MAX)
    return pan, tilt, zoom


def _round(value):
    return int(value + 0.5) if value >= 0 else -int(0.5 - value)


def to_device(pan, tilt, zoom):
    """度、度、倍数 → PositionABS 的三个整数参数。加 1.8 是照实测定的：读回的倍数再发出去，变倍不动。"""
    zoom = _round((zoom - 1) * 127 / (ZOOM_MAX - 1) + 1.8)
    return _round(pan) % 360, _round(tilt), _clamp(zoom, 1, 128)


def from_device(pan, tilt, zoom):
    """getStatus 的三个数 → 度、度、倍数。"""
    return pan % 360, tilt, zoom * ZOOM_MAX / 128


def _captured_at(unix_ms):
    from camera_worker import _iso, beijing  # noqa: PLC0415 - 用时再取，camera_worker 会导入本模块

    return _iso(beijing(unix_ms // 1000))


class _Sink:
    """预览收进内存：按收到的段原样存成列表（不拼成一大块、不反复搬），边收边算 sha256。
    超过 MAX_PREVIEW_BYTES 抛错，Snapshot 收拾连接后交回来算拍失败。read 按游标一段段交给 PUT。"""

    def __init__(self):
        self.parts = []
        self.size = 0
        self.hash = hashlib.sha256()
        self.rewind()

    def write(self, part):
        if self.size + len(part) > MAX_PREVIEW_BYTES:
            raise CameraError("PREVIEW_TOO_LARGE")
        if type(part) is not bytes:
            part = bytes(part)
        self.parts.append(part)
        self.hash.update(part)
        self.size += len(part)

    def abort(self):
        self.parts = []
        self.size = 0

    def rewind(self):
        self.index = 0
        self.offset = 0

    def read(self, want):
        """最多 want 字节，不跨段；读完回 b""。"""
        if self.index >= len(self.parts):
            return b""
        part = self.parts[self.index]
        whole = self.offset == 0 and len(part) <= want
        piece = part if whole else part[self.offset : self.offset + want]
        self.offset += len(piece)
        if self.offset >= len(part):
            self.index += 1
            self.offset = 0
        return piece


class PtzJob:
    """一条调球机指令。camera = {address, user, password, wait_ms}；parts = {clock, uplink, socket}；
    now_ms = 对过时的 Unix 毫秒（函数或数值，只在开头取一次，之后按毫秒计数推）；
    report(status, error_code, pan, tilt, zoom) 只调一次。step(budget_ms) 回 True 表示任务结束。
    auth_failed 为真时调用方应锁住这台相机。"""

    def __init__(self, request, camera, parts, now_ms, report):
        self.request = request
        self.camera = camera
        self.clock = parts["clock"]
        self.uplink = parts["uplink"]
        self.socket = parts.get("socket")
        self.report = report
        self.start_tick = self.clock.ticks_ms()
        self.start_ms = now_ms() if callable(now_ms) else now_ms
        left = request["expires_at_ms"] - self.start_ms
        self.report_by = left + REPORT_GRACE_MS  # 都是相对 start_tick 的毫秒
        self.give_up = left + PREVIEW_GRACE_MS
        self.reported = False
        self.auth_failed = False
        self.moved = False
        self.moved_at = 0
        self.settled = False
        self.last = self.before = None
        self.position = None
        self.job = None
        self.wait_until = 0
        self.sink = None
        self.digest = None
        self.captured_at = None
        self.put = None
        self.begins = 0
        action = request["action"]
        if action == "END":
            self.phase = REPORT
        elif action == "STEP":
            self._start(READ)
        elif action == "SAVE":
            self._start(MOVE, set_preset_path(request["preset_no"]))
        else:
            self._start(MOVE, preset_path(request["preset_no"]))

    def _since_start(self):
        return self.clock.ticks_diff(self.clock.ticks_ms(), self.start_tick)

    def step(self, budget_ms):
        clock = self.clock
        begin = clock.ticks_ms()
        first = True
        while self.phase != DONE:
            left = budget_ms - clock.ticks_diff(clock.ticks_ms(), begin)
            if left <= 0 or not self._advance(left, first):
                break
            first = False
        return self.phase == DONE

    def _advance(self, left, first):
        """推一下；回 False = 这次 step 该让出了。"""
        phase = self.phase
        now = self._since_start()
        if phase in (MOVE, WAIT, READ, SNAP) and now >= self.report_by:
            if self.job is not None:
                self.job.abort()
                self.job = None
            self._fail("SNAPSHOT_FAILED" if phase == SNAP else "CAMERA_UNREACHABLE")
            return True
        if phase in (BEGIN, PUT) and now >= self.give_up:
            if self.put is not None:
                self.put.abort()
            self._end()
            return False
        if phase == WAIT:
            if now < self.wait_until:
                return False
            self._start(SNAP if self.settled else READ)
            return True
        if phase == REPORT:
            self._report("OK")
            self.phase = DONE if self.request["action"] in ("SAVE", "END") else BEGIN
            return True
        if phase == BEGIN:
            if first:
                self._begin()
            return False
        if phase == PUT:
            return self._put(left)
        return self._run(left)

    # ---- 球机 ----

    def _start(self, phase, path=None):
        camera = self.camera
        address, user, password = camera["address"], camera["user"], camera["password"]
        if phase == SNAP:
            self.sink = _Sink()
            self.captured_at = _captured_at(self.start_ms + self._since_start())
            self.job = Snapshot(address, user, password, self.sink, self.clock, self.socket)
        elif phase == READ:
            self.job = Status(address, user, password, self.clock, self.socket)
        else:
            self.job = Command(address, user, password, path, self.clock, self.socket)
        self.phase = phase

    def _run(self, left):
        phase = self.phase
        try:
            result = self.job.step(left)
        except Exception:  # noqa: BLE001 - 建 socket 失败、预览太大等盒子侧错误
            result = "BOX_ERROR"
        if result is None:
            return False
        self.job = None
        if type(result) is tuple:
            ok, value = result[0] == "OK", result[1]
        else:
            ok, value = result == "OK", result
        if not ok:
            if value == "AUTH_FAILED":
                self.auth_failed = True
            self._fail("SNAPSHOT_FAILED" if phase == SNAP else _CODES.get(value, "CAMERA_UNREACHABLE"))
        elif phase == MOVE:
            self.moved = True
            if self.request["action"] == "SAVE":
                self._start(READ)
            else:
                self.moved_at = self._since_start()
                # 转预置位不知道原来在哪，多等一会儿再读，免得还没动就当停稳
                self._wait(GOTO_MS if self.request["action"] == "GOTO" else POLL_MS)
        elif phase == READ:
            self._read(value)
        elif phase == SNAP:
            self.digest = self.sink.hash.digest()
            self.phase = REPORT
        return True

    def _read(self, text):
        try:
            device = parse_status(text)
        except CameraError:
            self._fail("PTZ_REJECTED")
            return
        pan, tilt, zoom = from_device(*device)
        self.position = (round(pan, 1), round(tilt, 1), round(zoom, 2))
        request = self.request
        if request["action"] == "SAVE":
            self.phase = REPORT
        elif request["action"] == "STEP" and not self.moved:
            target = next_position(pan, tilt, zoom, request["direction"], request["step"])
            self.before = device
            self._start(MOVE, position_path(*to_device(*target)))
        elif device != self.last or device == self.before:  # 还报着挪动前的位置，不算停稳
            self.last = device
            self._wait(POLL_MS)
            if self.wait_until >= self.moved_at + self.camera["wait_ms"]:
                self.settled = True  # 一直在动也不再读了，到时限就拍
        else:
            self.settled = True
            turning = request["action"] == "STEP" and request["direction"] in ("LEFT", "RIGHT", "UP", "DOWN")
            self._wait(FOCUS_MS["PAN" if turning else "ZOOM"])

    def _wait(self, ms):
        """等 ms，但不超过挪动后 wait_ms。"""
        self.wait_until = min(self._since_start() + ms, self.moved_at + self.camera["wait_ms"])
        self.phase = WAIT

    # ---- 回报 ----

    def _report(self, status, code=None):
        if self.reported:
            return
        self.reported = True
        pan, tilt, zoom = self.position or (None, None, None)
        self.report(status, code, pan, tilt, zoom)

    def _fail(self, code):
        self._report("FAILED", code)
        self._end()

    def _end(self):
        self.phase = DONE
        self.job = self.put = None
        self.sink = None

    # ---- 预览 ----

    def _begin(self):
        self.begins += 1
        size = self.sink.size
        try:
            answer = self.uplink.preview_begin(
                self.request["request_id"],
                self.captured_at,
                size,
                binascii.hexlify(self.digest).decode(),
            )
            if type(answer) is not dict or answer.get("state") != "UPLOAD":
                self._end()  # DONE / REJECTED / 看不懂：都结束
                return
            self.put = self.uplink.start_put(
                answer.get("upload_id"), answer.get("grant"), size, kind="camera-previews"
            )
        except Exception:  # noqa: BLE001 - 平台回绝或网络不通
            self._again(True)
            return
        self.sink.rewind()
        self.phase = PUT

    def _again(self, retry):
        self.put = None
        if retry and self.begins < MAX_BEGINS:
            self.phase = BEGIN
        else:
            self._end()

    def _put(self, left):
        result = self.put.step(self.sink.read, left)
        if result is None:
            return False
        status, reason = result
        if status in (200, 204):
            self._end()
        else:
            # 通行证失效（GRANT_INVALID）、网络等：重新领一次单；内容被拒不再试
            self._again(not status or classify(status, reason) != CONTENT)
        return False
