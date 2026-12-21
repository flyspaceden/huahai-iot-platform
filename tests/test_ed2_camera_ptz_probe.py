"""球机单位实测脚本 firmware/ed2_checks/camera_ptz_probe.py 的主机测试：
假球机（假 socket 回放大华的回答）按给定比例解释 PositionABS 的三个参数，看脚本定出的常量对不对。"""

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIRMWARE = ROOT / "firmware/ed1_v2"
sys.path.insert(0, str(FIRMWARE))


def load(name, path):
    spec = importlib.util.spec_from_file_location("ed2_ptz_probe_test_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dahua = load("camera_dahua", FIRMWARE / "camera_dahua.py")
script = load("camera_ptz_probe", ROOT / "firmware/ed2_checks/camera_ptz_probe.py")

PASSWORD = "Test-Pass-0001"
DOME = "192.168.50.105"
CHALLENGE = 'WWW-Authenticate: Digest realm="Login to cam", qop="auth", nonce="abc123", opaque="op42"'
UNAUTHORIZED = ("HTTP/1.1 401 Unauthorized\r\n" + CHALLENGE + "\r\n\r\n").encode()


def ok(text):
    body = text.encode()
    return b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body


class Conn:
    def __init__(self, dome):
        self.dome = dome
        self.sent = b""
        self.reply = None

    def settimeout(self, seconds):
        pass

    def connect(self, address):
        assert address == (DOME, 80)

    def sendall(self, data):
        self.sent += data

    def recv(self, size):
        if self.reply is None:
            self.reply = self.dome.answer(self.sent.decode())
        part, self.reply = self.reply[:size], self.reply[size:]
        return part

    def close(self):
        pass


class Dome:
    """假球机：真实位置用度和倍数记，getStatus 报度和倍数；
    PositionABS 的参数按比例换算后再到位（超出范围停在边上）。"""

    def __init__(self, tilt_scale=10, zoom_scale=1, pan=120, tilt=20, zoom=1, always_401=False):
        self.tilt_scale = tilt_scale
        self.zoom_scale = zoom_scale
        self.pan, self.tilt, self.zoom = pan, tilt, zoom
        self.always_401 = always_401
        self.requests = []
        self.moves = []

    def socket(self, *args):
        return Conn(self)

    def answer(self, request):
        self.requests.append(request)
        path = request.split(" ", 2)[1]
        if "Authorization: Digest" not in request or self.always_401:
            return UNAUTHORIZED
        if "action=getStatus" in path:
            return ok(
                f"status.Postion[0]={self.pan}\r\nstatus.Postion[1]={self.tilt}\r\n"
                f"status.Postion[2]={self.zoom}\r\nstatus.MoveStatus=Idle\r\n"
            )
        if "code=PositionABS" in path:
            args = dict(part.split("=") for part in path.split("?", 1)[1].split("&"))
            a1, a2, a3 = int(args["arg1"]), int(args["arg2"]), int(args["arg3"])
            self.moves.append((a1, a2, a3))
            self.pan = a1 % 360
            self.tilt = min(90, max(-15, a2 / self.tilt_scale))
            self.zoom = min(25, max(1, a3 / self.zoom_scale))
            return ok("OK\r\n")
        return b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n"


def files(tmp_path):
    settings = tmp_path / "camera_settings.json"
    settings.write_text(
        json.dumps(
            {
                "schema": "HH-CAMERA-SETTINGS-v1",
                "user": "admin",
                "password": PASSWORD,
                "lan_address": "192.168.50.2",
                "dome_relay": False,
                "preset_wait_s": 8,
            }
        )
    )
    plan = tmp_path / "camera-plan.json"
    plan.write_text(
        json.dumps(
            {
                "cameras": [
                    {"slot_no": 1, "kind": "BULLET", "lan_address": "192.168.50.101", "presets": []},
                    {"slot_no": 3, "kind": "PTZ", "lan_address": DOME, "presets": [1]},
                ]
            }
        )
    )
    return str(settings), str(plan)


def run(tmp_path, dome):
    settings, plan = files(tmp_path)
    waits = []
    result = script.probe(settings, plan, dahua, dome, waits.append)
    return result, waits


def test_probe_finds_tilt_scale_and_zoom_mode(tmp_path, capsys):
    result, waits = run(tmp_path, Dome(tilt_scale=10, zoom_scale=1))
    out = capsys.readouterr().out
    assert "TILT_SCALE = 10\n" in out
    assert 'ZOOM_MODE = "RATIO"\n' in out
    assert "ZOOM_SCALE = 1\n" in out
    assert "PAN_SCALE = 1\n" in out
    assert "TILT_MIN = -15\n" in out
    assert "TILT_MAX = 90\n" in out
    assert "ZOOM_MAX = 25\n" in out
    assert result["TILT_SCALE"] == 10 and result["ZOOM_MODE"] == "RATIO"
    assert waits and all(w == 8 for w in waits)


def test_probe_finds_scaled_zoom(tmp_path, capsys):
    run(tmp_path, Dome(tilt_scale=1, zoom_scale=10, tilt=85, zoom=4))
    out = capsys.readouterr().out
    assert "TILT_SCALE = 1\n" in out
    assert 'ZOOM_MODE = "SCALED"\n' in out
    assert "ZOOM_SCALE = 10\n" in out
    assert "ZOOM_MAX = 25\n" in out


def test_probe_restores_start_position(tmp_path):
    dome = Dome(tilt_scale=10, zoom_scale=1, pan=120, tilt=20, zoom=3)
    run(tmp_path, dome)
    assert dome.moves[-1] == (120, 200, 3)  # 开头读到 120°、20°、3 倍，按实测比例发回去
    assert (dome.pan, dome.tilt, dome.zoom) == (120, 20, 3)


def test_probe_never_prints_password(tmp_path, capsys):
    run(tmp_path, Dome())
    assert PASSWORD not in capsys.readouterr().out


def test_probe_stops_after_one_auth_failure(tmp_path, capsys):
    dome = Dome(always_401=True)
    result, _ = run(tmp_path, dome)
    out = capsys.readouterr().out
    assert result is None
    assert len(dome.requests) == 2  # 不带认证一次、带认证一次，被拒就停
    assert "AUTH_FAILED" in out
    assert PASSWORD not in out
    assert "PositionABS" not in "".join(dome.requests)
