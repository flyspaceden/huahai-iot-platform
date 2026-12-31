"""球机变倍刻度实测脚本 firmware/ed2_checks/camera_ptz_probe.py 的主机测试：
假球机（假 socket 回放大华的回答）照 12-31 实测的样子报位置，看脚本等没等停稳、打印得对不对。"""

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


def zoom_read(sent):
    """12-31 真球机：变倍发 1–128，读回 0.512 的整数倍，5.12 到 128。"""
    ticks = 250 if sent >= 128 else max(10, 9 + 240 * (sent - 1) // 127)
    return round(ticks * 0.512, 3)


class Dome:
    """假球机：照 12-31 实测，变倍读回见 zoom_read；俯仰 -15 到 90。
    每读一次位置朝目标走一半，差得很小就到位。"""

    PRESETS = {1: (239, 0, 5.12), 2: (359, 0, 5.12), 3: (119, 0, 8.192)}

    def __init__(self, always_401=False, drop_at=(), refuse=(), never_still=False):
        self.at = [119, -5.12, 11.264]
        self.goal = list(self.at)
        self.always_401 = always_401
        self.drop_at = drop_at  # 第几次连接连不上
        self.refuse = refuse  # 变倍发这些数时回 400
        self.never_still = never_still
        self.connects = 0
        self.requests = []
        self.moves = []

    def socket(self, *args):
        return Conn(self)

    def walk(self):
        for n in range(3):
            gap = self.goal[n] - self.at[n]
            self.at[n] = self.goal[n] if abs(gap) < 4 else self.at[n] + gap / 2
        if self.never_still:
            self.at[2] = 20 + len(self.requests) / 1000

    def answer(self, request):
        self.requests.append(request)
        path = request.split(" ", 2)[1]
        if "Authorization: Digest" not in request or self.always_401:
            return UNAUTHORIZED
        args = dict(part.split("=") for part in path.split("?", 1)[1].split("&"))
        if args["action"] == "getStatus":
            self.walk()
            pan, tilt, zoom = self.at
            value = round(100 + 1156 * (zoom - 5.12) / 122.88)
            return ok(
                f"status.MoveStatus=Idle\r\nstatus.Postion[0]={pan:f}\r\nstatus.Postion[1]={tilt:f}\r\n"
                f"status.Postion[2]={zoom:f}\r\nstatus.ZoomValue={value}\r\n"
            )
        if args["code"] == "GotoPreset":
            self.moves.append(("预置位", int(args["arg2"])))
            self.goal = list(self.PRESETS[int(args["arg2"])])
            return ok("OK\r\n")
        move = (int(args["arg1"]), int(args["arg2"]), int(args["arg3"]))
        if move[2] in self.refuse:
            return b"HTTP/1.1 400 Bad Request\r\nContent-Length: 6\r\n\r\nError\n"
        self.moves.append(move)
        self.goal = [move[0], min(90, max(-15, move[1])), zoom_read(move[2])]
        return ok("OK\r\n")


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
                    {"slot_no": 3, "kind": "PTZ", "lan_address": DOME, "presets": [1, 3, 2]},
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


def test_probe_prints_settled_zoom_for_every_step(tmp_path, capsys):
    result, waits = run(tmp_path, Dome())
    out = capsys.readouterr().out
    assert result is True
    assert "status.MoveStatus=Idle" in out  # 原文照打
    for sent in script.ZOOM_UP + script.ZOOM_DOWN:
        want = script.fmt(zoom_read(sent))
        assert f"变倍发 {sent} → 水平 119 俯仰 0 变倍 {want} ZoomValue" in out
    assert "俯仰发 -10 → 水平 119 俯仰 -10 变倍 11.264" in out
    assert "还没停稳" not in out and "被拒" not in out
    assert sum(waits) < 300  # 5 分钟以内


def test_probe_ends_at_last_preset(tmp_path):
    dome = Dome()
    run(tmp_path, dome)
    assert dome.moves[-1] == ("预置位", 3)
    assert dome.at == [119, 0, 8.192]


def test_probe_goes_on_after_rejected_step(tmp_path, capsys):
    result, _ = run(tmp_path, Dome(refuse=(1, 128)))
    out = capsys.readouterr().out
    assert result is True
    assert "变倍发 1 → 被拒 HTTP_400" in out and "变倍发 128 → 被拒 HTTP_400" in out
    assert "变倍发 2 → 水平" in out and "俯仰发 90 → 水平 119 俯仰 90" in out


def test_probe_says_when_dome_never_settles(tmp_path, capsys):
    _, waits = run(tmp_path, Dome(never_still=True))
    assert "还没停稳" in capsys.readouterr().out
    moves = len(script.ZOOM_UP + script.ZOOM_DOWN + script.TILTS) + 1
    assert len(waits) == moves * script.POLL_MAX  # 每档有上限，不会一直等


def test_probe_returns_to_preset_when_box_runs_out_of_sockets(tmp_path, capsys):
    dome = Dome()
    make, calls = dome.socket, []

    def socket(*args):
        calls.append(1)
        if len(calls) == 21:
            raise OSError(23)
        return make(*args)

    dome.socket = socket
    result, _ = run(tmp_path, dome)
    assert result is False
    assert "NO_SOCKET" in capsys.readouterr().out
    assert dome.moves[-1] == ("预置位", 3)


def test_probe_never_prints_password(tmp_path, capsys):
    run(tmp_path, Dome())
    assert PASSWORD not in capsys.readouterr().out


def test_probe_stops_after_one_auth_failure(tmp_path, capsys):
    dome = Dome(always_401=True)
    result, _ = run(tmp_path, dome)
    out = capsys.readouterr().out
    assert result is False
    assert len(dome.requests) == 2  # 不带认证一次、带认证一次，被拒就停
    assert "AUTH_FAILED" in out
    assert PASSWORD not in out
    assert dome.moves == []


def test_probe_returns_to_preset_after_mid_probe_error(tmp_path, capsys):
    dome = Dome(drop_at=(21,))
    result, _ = run(tmp_path, dome)
    out = capsys.readouterr().out
    assert result is False
    assert "UNREACHABLE" in out and "变倍发 1 → 水平" in out  # 已测到的照样打出来了
    assert dome.moves[-1] == ("预置位", 3)


class Clock:
    def __init__(self):
        self.now = 0

    def ticks_ms(self):
        return self.now

    def ticks_diff(self, new, old):
        return new - old

    def sleep_ms(self, ms):
        self.now += ms


class Board:
    """假盒子：记下引脚和网口的操作；一连 WiFi、一开 4G 就报错。"""

    STA_IF = 0
    PHY_CH182 = 9

    def __init__(self, linked_after=300, broken=False):
        self.clock = Clock()
        self.linked_after = linked_after
        self.broken = broken
        self.log = []
        board = self

        class Pin:
            OUT = 1

            def __init__(self, number, mode=None, value=None):
                self.number = number
                if value is not None:
                    board.log.append((number, value))

            def value(self, value):
                board.log.append((self.number, value))

        self.Pin = Pin

    def WLAN(self, interface):  # noqa: N802 - 跟盒子上的名字一样
        board = self

        class Wlan:
            def active(self, on):
                board.log.append(("wifi", on))

            def connect(self, *args):
                raise AssertionError("不该连 WiFi")

        return Wlan()

    def LTE(self):  # noqa: N802
        raise AssertionError("不该开 4G")

    def LAN(self, **options):  # noqa: N802
        if self.broken:
            raise OSError(-1)
        board = self
        self.options = options

        class Lan:
            def ifconfig(self, value):
                board.log.append(("lan", value))

            def active(self, on):
                board.log.append(("lan", on))

            def isconnected(self):
                return board.clock.now >= board.linked_after

        return Lan()


def open_lan(tmp_path, board):
    hw = load("camera_hw", FIRMWARE / "camera_hw.py")
    return script._open_lan(files(tmp_path)[0], hw, board, board, board.clock)


def test_lan_opens_without_wifi_or_4g(tmp_path, capsys):
    board = Board()
    assert open_lan(tmp_path, board) is True
    assert board.log == [
        ("wifi", False),
        (40, 1),
        (14, 1),
        (16, 0),
        (16, 1),
        ("lan", ("192.168.50.2", "255.255.255.0", "0.0.0.0", "223.5.5.5")),
        ("lan", True),
    ]
    assert board.options["phy_type"] == board.PHY_CH182 and board.options["phy_addr"] == 1
    assert "已接通" in capsys.readouterr().out


def test_lan_reports_missing_cable_and_open_failure(tmp_path, capsys):
    assert open_lan(tmp_path, Board(linked_after=10**9)) is False
    assert "网线没接通" in capsys.readouterr().out
    assert open_lan(tmp_path, Board(broken=True)) is False
    assert "网口打不开" in capsys.readouterr().out


def test_probe_uses_typed_address_when_plan_is_missing(tmp_path, capsys, monkeypatch):
    settings, _ = files(tmp_path)
    missing = str(tmp_path / "none.json")
    assert script.probe(settings, missing, dahua, Dome(), lambda s: None) is False
    assert "DOME_ADDRESS" in capsys.readouterr().out
    monkeypatch.setattr(script, "DOME_ADDRESS", DOME)
    dome = Dome()
    assert script.probe(settings, missing, dahua, dome, lambda s: None) is True
    assert dome.moves[-1] == (119, -5, 8)  # 没有清单就不知道预置位，转回开头附近；读回 11.264 要发 8
    assert PASSWORD not in capsys.readouterr().out
