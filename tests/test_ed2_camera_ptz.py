"""ED2 调球机任务：假球机（假 socket 回放大华回答）+ 假平台 + 可快进的假时钟。"""

import calendar
import hashlib
import importlib.util
import json
import sys
import uuid
from pathlib import Path

import pytest

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware/ed1_v2"
sys.path.insert(0, str(FIRMWARE))


def load(name):
    spec = importlib.util.spec_from_file_location("ed2_camera_ptz_test_" + name, FIRMWARE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ptz = load("camera_ptz")
dahua = sys.modules["camera_dahua"]

ADDRESS = "192.168.50.105"
PASSWORD = "Test-Pass-0001"
UNIX0_MS = calendar.timegm((2026, 12, 21, 4, 0, 0)) * 1000  # 北京时间 12:00:00
TLS_MS = 300
CONNECT_FAIL_MS = 3000
REQUEST_ID = "3f2b8c1e-5d4a-4e7b-9c1d-2a3b4c5d6e7f"
CHALLENGE = 'WWW-Authenticate: Digest realm="Login to cam", qop="auth", nonce="abc123", opaque="op42"'


class Clock:
    def __init__(self):
        self.ms = 0

    def ticks_ms(self):
        return self.ms

    def ticks_diff(self, end, start):
        return end - start

    def ticks_add(self, value, delta):
        return value + delta


def jpeg(size=60000):
    head = b"\xff\xd8\xff\xc0\x00\x11\x08\x05\xa0\x0a\x00" + b"\x03" * 10
    return head + bytes(i % 251 for i in range(size - len(head) - 2)) + b"\xff\xd9"


def zoom_read(sent):
    """12-31 真球机：变倍发 1–128，读回 0.512 的整数倍，5.12 是 1 倍、128 是 25 倍。"""
    ticks = 250 if sent >= 128 else max(10, 9 + 240 * (sent - 1) // 127)
    return round(ticks * 0.512, 3)


class Dome:
    """zoom 是球机读回的刻度，不是倍数。"""

    def __init__(self, clock, pan=239.0, tilt=0.0, zoom=5.12):
        self.clock = clock
        self.position = [pan, tilt, zoom]
        self.down = False
        self.silent = False  # 连得上但一直不回
        self.wrong_password = False
        self.reject_moves = False
        self.photo_size = 60000
        self.recv_bytes = None  # 每次 recv 最多给多少字节（默认按调用方要的）
        self.requests = []  # (时刻, 路径, 带认证)
        self.connects = 0

    def authorized(self):
        return [r for r in self.requests if r[2]]

    def answer(self, path):
        if path.startswith("/cgi-bin/snapshot.cgi"):
            return "200 OK", jpeg(self.photo_size)
        if "getStatus" in path:
            pan, tilt, zoom = self.position
            text = f"status.Postion[0]={pan}\r\nstatus.Postion[1]={tilt}\r\nstatus.Postion[2]={zoom}\r\n"
            return "200 OK", text.encode()
        if self.reject_moves and ("PositionABS" in path or "GotoPreset" in path):
            return "400 Bad Request", b"Error\r\n"
        if "PositionABS" in path:
            args = dict(part.split("=") for part in path.split("?", 1)[1].split("&"))
            self.position = [int(args["arg1"]), int(args["arg2"]), zoom_read(int(args["arg3"]))]
        return "200 OK", b"OK\r\n"


class Conn:
    def __init__(self, dome):
        self.dome = dome
        self.reply = b""

    def settimeout(self, seconds):
        pass

    def connect(self, address):
        dome = self.dome
        assert address == (ADDRESS, 80)
        dome.connects += 1
        if dome.down:
            dome.clock.ms += CONNECT_FAIL_MS
            raise OSError(113)

    def sendall(self, data):
        text = data.decode()
        path = text.split(" ")[1]
        signed = "Authorization: Digest" in text
        self.dome.requests.append((self.dome.clock.ms, path, signed))
        if self.dome.silent:
            return
        if not signed or self.dome.wrong_password:
            self.reply = ("HTTP/1.1 401 Unauthorized\r\n" + CHALLENGE + "\r\n\r\n").encode()
            return
        top, body = self.dome.answer(path)
        self.reply = f"HTTP/1.1 {top}\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body

    def recv(self, size):
        self.dome.clock.ms += 5
        if self.dome.silent:
            raise OSError(11)
        size = min(size, self.dome.recv_bytes or size)
        part, self.reply = self.reply[:size], self.reply[size:]
        return part

    def close(self):
        pass


class Sockets:
    def __init__(self, dome):
        self.dome = dome

    def socket(self):
        return Conn(self.dome)


class Put:
    def __init__(self, platform, upload_id, size):
        self.platform = platform
        self.upload_id = upload_id
        self.size = size
        self.connected = False

    def abort(self):
        pass

    def step(self, read_chunk, budget_ms):
        platform = self.platform
        if not self.connected:
            platform.clock.ms += TLS_MS
            self.connected = True
            return None
        data = b""
        while len(data) < self.size:
            data += read_chunk(min(4096, self.size - len(data)))
        platform.events.append(("put", platform.clock.ms, self.upload_id))
        if platform.put_answer is not None:
            return platform.put_answer
        if platform.fail_first_put:
            platform.fail_first_put = None
            return (401, "GRANT_INVALID")
        begun = platform.begins[-1]
        assert len(data) == begun["byte_size"] and hashlib.sha256(data).hexdigest() == begun["sha256"]
        platform.received.append(data)
        return (204, None)


class Platform:
    def __init__(self, clock):
        self.clock = clock
        self.events = []
        self.begins = []
        self.received = []
        self.put_answer = None  # 例如 (503, None)：PUT 一直失败
        self.begin_state = "UPLOAD"
        self.fail_first_put = None

    def preview_begin(self, request_id, captured_at, byte_size, sha256):
        self.clock.ms += TLS_MS
        assert type(byte_size) is int and type(request_id) is str
        self.begins.append(
            {"request_id": request_id, "captured_at": captured_at, "byte_size": byte_size, "sha256": sha256}
        )
        self.events.append(("begin", self.clock.ms))
        if self.begin_state != "UPLOAD":
            return {"state": self.begin_state}
        return {"state": "UPLOAD", "upload_id": str(uuid.uuid4()), "grant": "g" * 43}

    def start_put(self, upload_id, grant, size, kind="camera-uploads"):
        assert kind == "camera-previews"
        return Put(self, upload_id, size)


class Rig:
    def __init__(self, action="GOTO", direction=None, step=None, preset_no=2, expires_in=60000, **dome):
        self.clock = Clock()
        self.dome = Dome(self.clock, **dome)
        self.platform = Platform(self.clock)
        self.reports = []
        self.request = {
            "action": action,
            "camera_no": 4,
            "direction": direction,
            "step": step,
            "expires_at_ms": UNIX0_MS + expires_in,
            "preset_no": preset_no,
            "request_id": REQUEST_ID,
        }
        self.durations = []

    def report(self, status, error_code, pan, tilt, zoom):
        self.reports.append((status, error_code, pan, tilt, zoom))
        self.platform.events.append(("report", self.clock.ms))

    def run(self, limit_ms=300000):
        camera = {"address": ADDRESS, "user": "admin", "password": PASSWORD, "wait_ms": 5000}
        parts = {"clock": self.clock, "socket": Sockets(self.dome), "uplink": self.platform}
        job = ptz.PtzJob(self.request, camera, parts, lambda: UNIX0_MS + self.clock.ms, self.report)
        while self.clock.ms < limit_ms:
            begin = self.clock.ms
            done = job.step(300)
            self.durations.append(self.clock.ms - begin)
            if done:
                return job
            self.clock.ms += 50  # 主循环别的活
        raise AssertionError("任务没结束")

    def kinds(self):
        return [event[0] for event in self.platform.events]


def payload(**changes):
    body = {
        "action": "STEP",
        "camera_no": 4,
        "direction": "LEFT",
        "step": "SMALL",
        "expires_at_ms": UNIX0_MS + 60000,
        "preset_no": 1,
        "request_id": REQUEST_ID,
    }
    body.update(changes)
    return json.dumps(body).encode()


def test_parse_request_exact_keys():
    good = ptz.parse_request(payload())
    assert good["action"] == "STEP" and good["direction"] == "LEFT" and good["camera_no"] == 4
    extra = json.loads(payload())
    extra["x"] = 1
    missing = json.loads(payload())
    del missing["preset_no"]
    bad = [
        json.dumps(extra).encode(),
        json.dumps(missing).encode(),
        payload(direction=None),
        payload(action="GOTO"),  # GOTO 带 direction
        payload(action="GOTO", direction=None, step="SMALL"),
        payload(camera_no=5),
        payload(camera_no=True),
        payload(preset_no=301),
        payload(request_id=REQUEST_ID.upper()),
        payload(request_id="not-a-uuid"),
        payload(direction="SPIN"),
        payload(expires_at_ms="soon"),
        payload(step=["SMALL"]),
        payload(direction={"a": 1}),
        b"[]",
        b"\xff",
    ]
    for raw in bad:
        with pytest.raises(dahua.CameraError) as caught:
            ptz.parse_request(raw)
        assert caught.value.reason_code == "CAMERA_PTZ_PAYLOAD_INVALID"
    goto = ptz.parse_request(payload(action="GOTO", direction=None, step=None))
    assert goto["direction"] is None and goto["step"] is None


def test_next_position_small_and_large():
    assert ptz.next_position(355, 0, 5, "RIGHT", "SMALL") == (0, 0, 5)
    assert ptz.next_position(2, 0, 5, "LEFT", "LARGE") == (342, 0, 5)
    assert ptz.next_position(0, 30, 5, "UP", "SMALL") == (0, 27, 5)  # 90 是垂直朝下
    assert ptz.next_position(0, 85, 5, "DOWN", "LARGE") == (0, ptz.TILT_MAX, 5)
    assert ptz.next_position(0, -13, 5, "UP", "SMALL") == (0, ptz.TILT_MIN, 5)
    assert ptz.next_position(0, 0, 5, "ZOOM_IN", "SMALL") == (0, 0, 6.25)
    assert ptz.next_position(0, 0, 20, "ZOOM_IN", "LARGE") == (0, 0, ptz.ZOOM_MAX)
    assert ptz.next_position(0, 0, 1, "ZOOM_OUT", "SMALL") == (0, 0, 1)
    assert ptz.to_device(234.4, -3.6, 1)[:2] == (234, -4)
    assert ptz.to_device(359.6, 0, 1)[0] == 0
    assert ptz.from_device(360.0, -4, 128) == (0.0, -4, 25)


# 2026-12-31 真球机：PositionABS 第三个参数 → getStatus 读回的变倍
MEASURED = {
    2: 5.12,
    4: 7.168,
    8: 11.264,
    10: 13.312,
    16: 18.944,
    32: 34.304,
    64: 65.536,
    100: 100.352,
    122: 121.344,
    128: 128,
}


@pytest.mark.parametrize("sent,read", MEASURED.items())
def test_zoom_matches_real_dome(sent, read):
    assert zoom_read(sent) == read  # 假球机和真球机一样
    assert ptz.to_device(0, 0, ptz.from_device(0, 0, read)[2])[2] == sent


def test_every_zoom_position_holds_or_moves_the_right_way():
    for sent in range(1, 129):
        now = zoom_read(sent)
        zoom = ptz.from_device(0, 0, now)[2]

        def after(direction, step, zoom=zoom):
            return zoom_read(ptz.to_device(*ptz.next_position(0, 0, zoom, direction, step))[2])

        assert after("LEFT", "SMALL") == now  # 只转方向，变倍不动
        for step in ("SMALL", "LARGE"):
            assert after("ZOOM_IN", step) > now or now == 128
            assert after("ZOOM_OUT", step) < now or now == 5.12


def test_goto_reports_ok_with_position_then_uploads_preview():
    rig = Rig()
    rig.run()
    assert rig.reports == [("OK", None, 239.0, 0.0, 1.0)]
    assert rig.kinds() == ["report", "begin", "put"]
    paths = [r[1] for r in rig.dome.authorized()]
    assert paths[:3] == [dahua.preset_path(2), dahua.STATUS_PATH, dahua.STATUS_PATH]
    assert paths[3].startswith(dahua.SNAPSHOT_PATH) and len(paths) == 4
    begun = rig.platform.begins[0]
    assert begun["request_id"] == REQUEST_ID and begun["byte_size"] == 60000
    assert begun["captured_at"].startswith("2026-12-21T12:00:") and begun["captured_at"].endswith("+08:00")
    assert rig.platform.received == [jpeg()]
    # 两次读到一样的位置算停稳，再留时间对焦；最晚不超过 wait_ms（这里 5 秒）
    move_at, shot_at = rig.dome.authorized()[0][0], rig.dome.authorized()[3][0]
    assert 4900 <= shot_at - move_at <= 5500


def test_turning_shoots_soon_after_it_stops():
    rig = Rig("STEP", "LEFT", "LARGE")
    rig.run()
    times = {r[1].split("?")[0] + r[1][-8:]: r[0] for r in rig.dome.authorized()}
    moved = next(r[0] for r in rig.dome.authorized() if "PositionABS" in r[1])
    assert max(times.values()) - moved < 4000  # 以前固定等满 wait_ms


def test_dome_still_moving_waits_no_longer_than_wait_ms():
    rig = Rig()
    answer = rig.dome.answer

    def moving(path):
        if "getStatus" in path:
            rig.dome.position[0] += 1
        return answer(path)

    rig.dome.answer = moving
    rig.run()
    moved, shot = rig.dome.authorized()[0][0], rig.dome.authorized()[-1]
    assert shot[1].startswith(dahua.SNAPSHOT_PATH) and 4900 <= shot[0] - moved <= 5500


def test_step_moves_from_current_position():
    rig = Rig(action="STEP", direction="LEFT", step="SMALL", pan=239.0, tilt=0.0, zoom=11.264)
    rig.run()
    paths = [r[1] for r in rig.dome.authorized()]
    assert paths[:3] == [dahua.STATUS_PATH, dahua.position_path(234, 0, 8), dahua.STATUS_PATH]
    assert rig.reports == [("OK", None, 234.0, 0.0, 2.2)]
    assert rig.kinds() == ["report", "begin", "put"]


def test_step_zoom_in_from_one_still_moves():
    rig = Rig(action="STEP", direction="ZOOM_IN", step="SMALL", pan=10.0, tilt=0.0, zoom=5.12)
    rig.run()
    assert dahua.position_path(10, 0, 3) in [r[1] for r in rig.dome.authorized()]
    assert rig.reports == [("OK", None, 10.0, 0.0, 1.2)]


def test_save_sets_preset_and_reports_position_without_preview():
    rig = Rig(action="SAVE")
    rig.run()
    paths = [r[1] for r in rig.dome.authorized()]
    assert paths == [dahua.set_preset_path(2), dahua.STATUS_PATH]
    assert rig.reports == [("OK", None, 239.0, 0.0, 1.0)]
    assert rig.platform.begins == []


def test_end_reports_ok_without_touching_camera():
    rig = Rig(action="END")
    rig.run()
    assert rig.reports == [("OK", None, None, None, None)]
    assert rig.dome.connects == 0 and rig.dome.requests == []
    assert rig.platform.begins == []


def test_camera_rejects_move_reports_ptz_rejected():
    rig = Rig(action="STEP", direction="UP", step="LARGE")
    rig.dome.reject_moves = True
    rig.run()
    assert rig.reports == [("FAILED", "PTZ_REJECTED", 239.0, 0.0, 1.0)]
    assert rig.platform.begins == []


def test_unreachable_reports_camera_unreachable():
    rig = Rig()
    rig.dome.down = True
    rig.run()
    assert rig.reports == [("FAILED", "CAMERA_UNREACHABLE", None, None, None)]
    assert rig.platform.begins == []


def test_auth_failure_reports_once_no_retry():
    rig = Rig()
    rig.dome.wrong_password = True
    job = rig.run()
    assert rig.reports == [("FAILED", "CAMERA_AUTH_FAILED", None, None, None)]
    assert len(rig.dome.authorized()) == 1
    assert job.auth_failed is True
    assert PASSWORD not in repr(rig.reports)


def test_unreadable_status_reports_ptz_rejected():
    rig = Rig(action="SAVE")
    rig.dome.answer = lambda path: ("200 OK", b"OK\r\n")
    rig.run()
    assert rig.reports == [("FAILED", "PTZ_REJECTED", None, None, None)]


def test_preview_too_large_reports_snapshot_failed_with_position():
    rig = Rig()
    rig.dome.photo_size = ptz.MAX_PREVIEW_BYTES + 10000
    rig.run()
    assert rig.reports == [("FAILED", "SNAPSHOT_FAILED", 239.0, 0.0, 1.0)]
    assert rig.platform.begins == []


def test_result_sent_before_preview_and_preview_failure_keeps_result():
    rig = Rig()
    rig.platform.put_answer = (503, None)
    rig.run()
    assert rig.reports == [("OK", None, 239.0, 0.0, 1.0)]
    report_at = [e[1] for e in rig.platform.events if e[0] == "report"][0]
    assert UNIX0_MS + report_at <= rig.request["expires_at_ms"] + 10000
    assert rig.kinds()[0] == "report"
    assert 1 <= len(rig.platform.begins) <= 2


def test_grant_invalid_begins_again_once():
    rig = Rig()
    rig.platform.put_answer = (401, "GRANT_INVALID")
    rig.run()
    assert len(rig.platform.begins) == 2
    assert rig.reports == [("OK", None, 239.0, 0.0, 1.0)]


def test_begin_done_or_rejected_ends_job():
    for state in ("DONE", "REJECTED"):
        rig = Rig()
        rig.platform.begin_state = state
        rig.run()
        assert rig.kinds() == ["report", "begin"]


def test_slow_move_reports_before_deadline():
    rig = Rig(expires_in=2000)
    rig.dome.silent = True
    rig.run()
    assert rig.reports == [("FAILED", "CAMERA_UNREACHABLE", None, None, None)]
    report_at = UNIX0_MS + rig.platform.events[0][1]
    expires = rig.request["expires_at_ms"]
    assert expires + 5000 <= report_at <= expires + 10000


def test_preview_given_up_after_deadline():
    rig = Rig(expires_in=1000)
    rig.platform.put_answer = None
    original = Put.step

    def never(self, read_chunk, budget_ms):
        self.platform.clock.ms += 100
        return None

    Put.step = never
    try:
        rig.run()
    finally:
        Put.step = original
    assert rig.reports[0][0] == "OK"
    assert rig.clock.ms <= 1000 + 110000 + 1000


@pytest.mark.parametrize(
    "action,direction,step", [("GOTO", None, None), ("STEP", "RIGHT", "LARGE"), ("SAVE", None, None)]
)
def test_each_step_under_budget(action, direction, step):
    rig = Rig(action=action, direction=direction, step=step)
    rig.run()
    assert rig.reports and rig.reports[0][0] == "OK"
    assert max(rig.durations) <= 300


def test_preview_in_many_odd_chunks_uploads_identical_bytes():
    rig = Rig()
    rig.dome.recv_bytes = 1000  # 段比 PUT 的 4096 小，PUT 要跨段读
    rig.dome.photo_size = 123457
    rig.run()
    assert rig.reports[0][0] == "OK"
    assert rig.platform.received == [jpeg(123457)]
    assert rig.platform.begins[0]["sha256"] == hashlib.sha256(jpeg(123457)).hexdigest()


def test_reupload_after_grant_invalid_sends_whole_preview_again():
    rig = Rig()
    rig.platform.fail_first_put = True
    rig.run()
    assert len(rig.platform.begins) == 2 and rig.platform.received == [jpeg()]


@pytest.mark.parametrize(
    "direction,args,position",
    [
        ("LEFT", (115, 20, 8), (115.0, 20.0, 2.2)),
        ("RIGHT", (125, 20, 8), (125.0, 20.0, 2.2)),
        ("UP", (120, 17, 8), (120.0, 17.0, 2.2)),
        ("DOWN", (120, 23, 8), (120.0, 23.0, 2.2)),
        ("ZOOM_IN", (120, 20, 11), (120.0, 20.0, 2.7)),
        ("ZOOM_OUT", (120, 20, 6), (120.0, 20.0, 1.8)),
    ],
)
def test_each_direction_moves_the_right_way(direction, args, position):
    rig = Rig(action="STEP", direction=direction, step="SMALL", pan=120.0, tilt=20.0, zoom=11.264)
    rig.run()
    moves = [r[1] for r in rig.dome.authorized() if "PositionABS" in r[1]]
    assert moves == [dahua.position_path(*args)]
    assert rig.reports == [("OK", None) + position]


def test_dome_reporting_old_position_is_not_taken_as_stopped():
    """球机慢半拍才报新位置：不能把挪动前的位置当停稳。"""
    rig = Rig("STEP", "LEFT", "LARGE")
    answer, old, moved = rig.dome.answer, list(rig.dome.position), []

    def late(path):
        if "PositionABS" in path:
            moved.append(rig.dome.clock.ms)
        if "getStatus" in path and moved and rig.dome.clock.ms < moved[0] + 2500:
            pan, tilt, zoom = old
            return "200 OK", f"status.Postion[0]={pan}\r\nstatus.Postion[1]={tilt}\r\nstatus.Postion[2]={zoom}\r\n".encode()
        return answer(path)

    rig.dome.answer = late
    rig.run()
    shot = rig.dome.authorized()[-1]
    assert shot[1].startswith(dahua.SNAPSHOT_PATH) and moved[0] + 3000 < shot[0] <= moved[0] + 5500
