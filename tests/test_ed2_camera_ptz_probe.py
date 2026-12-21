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
        self.dome.connects += 1
        if self.dome.connects in self.dome.drop_at:
            raise OSError(113)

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

    def __init__(
        self,
        tilt_scale=10,
        zoom_scale=1,
        pan=120,
        tilt=20,
        zoom=1,
        always_401=False,
        strict=False,
        drop_at=(),
    ):
        self.tilt_scale = tilt_scale
        self.zoom_scale = zoom_scale
        self.pan, self.tilt, self.zoom = pan, tilt, zoom
        self.always_401 = always_401
        self.strict = strict  # True：参数超范围回 400，不停在边上
        self.drop_at = drop_at  # 第几次连接连不上
        self.connects = 0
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
            tilt, zoom = a2 / self.tilt_scale, a3 / self.zoom_scale
            if self.strict and not (-15 <= tilt <= 90 and 1 <= zoom <= 25):
                return b"HTTP/1.1 400 Bad Request\r\nContent-Length: 6\r\n\r\nError\n"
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


def constants(out):
    return out.split("=== 抄进 camera_ptz.py ===", 1)[1]


def test_probe_keeps_measuring_when_camera_rejects_out_of_range(tmp_path, capsys):
    for tilt_scale in (1, 10):
        dome = Dome(tilt_scale=tilt_scale, zoom_scale=1, pan=120, tilt=20, zoom=2, strict=True)
        result, _ = run(tmp_path, dome)
        out = capsys.readouterr().out
        block = constants(out)
        assert f"TILT_SCALE = {tilt_scale}\n" in block
        assert 'ZOOM_MODE = "RATIO"\n' in block and "ZOOM_SCALE = 1\n" in block
        assert "TILT_MIN = -15\n" in block and "TILT_MAX = 90\n" in block
        assert "ZOOM_MAX = 25\n" in block
        assert "没测出" not in block
        assert "被拒" in out
        assert dome.moves[-1] == (120, 20 * tilt_scale, 2)
        assert (dome.pan, dome.tilt, dome.zoom) == (120, 20, 2)
        assert result["TILT_SCALE"] == tilt_scale


def test_probe_measures_zoom_downward_near_max(tmp_path, capsys):
    dome = Dome(tilt_scale=10, zoom_scale=10, zoom=24, strict=True)
    run(tmp_path, dome)
    block = constants(capsys.readouterr().out)
    assert 'ZOOM_MODE = "SCALED"\n' in block and "ZOOM_SCALE = 10\n" in block
    assert dome.moves[-1][2] == 240


def test_probe_start_pan_near_360_wraps(tmp_path):
    dome = Dome(pan=359.5)
    run(tmp_path, dome)
    assert all(move[0] == 0 for move in dome.moves)


def test_probe_restores_after_mid_probe_error(tmp_path, capsys):
    # 每次请求连两次（不带认证、带认证）。先测变倍（到第 8 次连接），俯仰比例 10 在第 20 次连接时测出，
    # 第 21 次（测上下限前读位置）连不上
    dome = Dome(tilt_scale=10, zoom_scale=1, pan=120, tilt=20, zoom=3, drop_at=(21,))
    result, _ = run(tmp_path, dome)
    out = capsys.readouterr().out
    assert "UNREACHABLE" in out
    assert dome.moves[-1] == (120, 200, 3)
    assert (dome.pan, dome.tilt, dome.zoom) == (120, 20, 3)
    assert result is not None and result["TILT_SCALE"] == 10


def test_probe_measures_zoom_scale_before_tilt(tmp_path, capsys):
    # 变倍×10、开头 1 倍、超范围回 400：先测俯仰时按倍数发 arg3=1（=0.1 倍）会被拒，俯仰就测不出
    dome = Dome(tilt_scale=10, zoom_scale=10, pan=120, tilt=20, zoom=1.0, strict=True)
    result, _ = run(tmp_path, dome)
    block = constants(capsys.readouterr().out)
    assert "TILT_SCALE = 10\n" in block
    assert 'ZOOM_MODE = "SCALED"\n' in block and "ZOOM_SCALE = 10\n" in block
    assert "TILT_MIN = -15\n" in block and "TILT_MAX = 90\n" in block and "ZOOM_MAX = 25\n" in block
    assert "没测出" not in block
    assert dome.moves[-1] == (120, 200, 10)
    assert (dome.pan, dome.tilt, dome.zoom) == (120, 20, 1)
    assert result["TILT_SCALE"] == 10
