# 果园摄像头 球机俯仰、变倍单位实测（装相机的 ED2 上用；不连平台，不拍照）
# 12-20 已测过水平单位是度；俯仰、变倍的单位和范围还不知道，本脚本转几下球机、读回位置来定。
# 用法（盒子跑 2.3.0-ed2 或更新的程序包，相机文件已在程序槽里）：
#   1. Thonny 连上盒子，点“停止”让主程序停下。
#   2. 打开本文件，按 F5。约 3 分钟，球机会上下转、变倍几次，最后转回开头的位置。
#   3. 把最后打印的“抄进 camera_ptz.py”那几行和对照表复制发回来，然后按盒子复位键（或拔插电）。
# 球机地址从盒子上的拍照清单 /ed1/state/camera-plan.json 取（类型是球机的那台），
# 用户名、密码从 /camera_settings.json 取；本脚本不打印密码。认证被拒一次就停，不重试（防锁账号）。
# ruff: noqa: E402, UP031 - 开关放在最前面给人改；盒子上用 % 格式最省事

# ---- 开关（一般不用改）----
APP_SLOT = ""  # 留空：自动找当前程序槽；找不到时填 "A" 或 "B"
CAMERA_NO = 0  # 0 = 清单里第一台球机；有几台球机时填相机编号
WAIT_S = 8  # 每次转动后等几秒再读位置

import binascii
import json
import os
import sys

SETTINGS_PATH = "/camera_settings.json"
PLAN_PATH = "/ed1/state/camera-plan.json"
STATUS_PATH = "/cgi-bin/ptz.cgi?action=getStatus&channel=1"
PORT = 80
CONNECT_TIMEOUT_S = 3
RECV_TIMEOUT_S = 8
REPLY_LIMIT = 16384
TILT_STEP = 3  # 测俯仰比例：从当前位置挪这么多度
SCALES = (1, 10, 100)
ZOOM_FACTOR = 1.25
ZOOM_HUGE = 1000  # 测最大变倍：发这么大的倍数
SCALE_TOLERANCE = 1.0  # 俯仰差值离 3 度超过这么多算没测出
ZOOM_TOLERANCE = 0.1  # 变倍读回和应到的差超过一成算没测出
DEFAULTS = {
    "PAN_SCALE": 1,
    "TILT_SCALE": 1,
    "TILT_MIN": -15,
    "TILT_MAX": 90,
    "ZOOM_MODE": "RATIO",
    "ZOOM_SCALE": 1,
    "ZOOM_MAX": 25,
}
ORDER = ("PAN_SCALE", "TILT_SCALE", "TILT_MIN", "TILT_MAX", "ZOOM_MODE", "ZOOM_SCALE", "ZOOM_MAX")


class ProbeError(Exception):
    """args[0] 是原因码；内容里从不放密码。"""


def code_of(error):
    return error.args[0] if error.args else type(error).__name__


def iround(x):
    return int(x + 0.5) if x >= 0 else -int(-x + 0.5)


def fmt(x):
    if type(x) is str:
        return '"' + x + '"'
    if x == int(x):
        return str(int(x))
    return "%.2f" % x


def abs_path(pan, tilt, zoom):
    return "/cgi-bin/ptz.cgi?action=start&channel=1&code=PositionABS&arg1=%d&arg2=%d&arg3=%d" % (
        pan,
        tilt,
        zoom,
    )


# ---- 读文字回答的 digest GET（camera_dahua 的 Command 只看状态码，不收正文）----


def _exchange(socket_module, address, path, login):
    sock = socket_module.socket()
    try:
        sock.settimeout(CONNECT_TIMEOUT_S)
        try:
            sock.connect((address, PORT))
        except OSError:
            raise ProbeError("UNREACHABLE") from None
        request = (
            "GET " + path + " HTTP/1.0\r\nHost: " + address + "\r\nConnection: close\r\n" + login + "\r\n"
        )
        data = b""
        try:
            sock.sendall(request.encode())
            sock.settimeout(RECV_TIMEOUT_S)
            while len(data) <= REPLY_LIMIT:
                part = sock.recv(1024)
                if not part:
                    break
                data += part
                end = data.find(b"\r\n\r\n")
                if end >= 0:
                    length = _length(data[:end])
                    if length is not None and len(data) - end - 4 >= length:
                        break
        except OSError:
            if data.find(b"\r\n\r\n") < 0:
                raise ProbeError("TIMEOUT") from None
    finally:
        try:  # noqa: SIM105 - MicroPython 没有 contextlib
            sock.close()
        except Exception:
            pass
    end = data.find(b"\r\n\r\n")
    if end < 0:
        raise ProbeError("TIMEOUT")
    try:
        lines = data[:end].decode().split("\r\n")
        code = int(lines[0].split(" ")[1])
        body = data[end + 4 :].decode()
    except (ValueError, IndexError):
        raise ProbeError("BAD_REPLY") from None
    return code, lines[1:], body


def _length(head):
    for line in head.decode().split("\r\n")[1:]:
        if line.lower().startswith("content-length"):
            try:
                return int(line.split(":", 1)[1])
            except ValueError:
                return None
    return None


def http_get(dahua, address, user, password, path, socket_module):
    """先不带认证要一次，401 后带 digest 再要一次；带了仍 401/403 就抛 AUTH_FAILED，绝不再试。"""
    code, heads, body = _exchange(socket_module, address, path, "")
    if code == 401:
        asked = [h for h in heads if h.lower().startswith("www-authenticate") and "digest" in h.lower()]
        cnonce = binascii.hexlify(os.urandom(8)).decode()
        login = dahua.digest_header(asked, user, password, "GET", path, cnonce)
        if not login:
            raise ProbeError("AUTH_FAILED")
        code, heads, body = _exchange(socket_module, address, path, "Authorization: " + login + "\r\n")
    if code in (401, 403):
        raise ProbeError("AUTH_FAILED")
    if code != 200:
        raise ProbeError("HTTP_%d" % code)
    return body


def parse_status(text):
    """status.Postion[0..2]=… → (水平, 俯仰, 变倍)；大华拼成 Postion，也认 Position。"""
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
        raise ProbeError("STATUS_UNREADABLE")
    return found[0], found[1], found[2]


# ---- 读设置和清单（不打印密码）----


def read_inputs(settings_path, plan_path):
    try:
        with open(settings_path) as handle:
            settings = json.loads(handle.read())
        user, password = settings["user"], settings["password"]
        if type(user) is not str or type(password) is not str or not user or not password:
            raise ValueError
    except Exception:
        print("  [没通过] 相机设置：" + settings_path + " 读不出用户名和密码，先在后台“相机设置”写入")
        return None
    try:
        with open(plan_path) as handle:
            cameras = json.loads(handle.read())["cameras"]
        domes = sorted((c for c in cameras if c.get("kind") == "PTZ"), key=lambda c: c["slot_no"])
    except Exception:
        print("  [没通过] 拍照清单：" + plan_path + " 读不出来；让主程序跑一会儿取到清单再试")
        return None
    if CAMERA_NO:
        domes = [c for c in domes if c["slot_no"] == CAMERA_NO]
    if not domes:
        print("  [没通过] 拍照清单里没有" + ("编号 %d 的" % CAMERA_NO if CAMERA_NO else "") + "球机")
        return None
    dome = domes[0]
    print(
        "  球机：相机编号 %d，地址 %s；用户名 %s，密码已设（不显示）"
        % (dome["slot_no"], dome["lan_address"], user)
    )
    return dome["lan_address"], user, password


# ---- 实测 ----


class Probe:
    def __init__(self, get, sleep, wait_s):
        self.get = get
        self.sleep = sleep
        self.wait_s = wait_s
        self.rows = []
        self.found = {"PAN_SCALE": 1}  # 12-20 已实测水平单位是度
        self.pan = 0
        self.zoom_guess = 1  # 测俯仰时变倍还不知道比例，先按倍数发

    def status(self):
        return parse_status(self.get(STATUS_PATH))

    def move(self, tilt_arg, zoom_arg, settle=False):
        self.get(abs_path(self.pan, tilt_arg, zoom_arg))
        self.sleep(self.wait_s)
        now = self.status()
        for _ in range(2 if settle else 0):  # 转到头、变倍到头可能慢：读到两次一样才算停住
            self.sleep(self.wait_s)
            again = self.status()
            if again == now:
                break
            now = again
        return now

    def row(self, what, sent, before, after, note):
        self.rows.append((what, sent, before, after, note))

    def tilt_scale(self):
        best = None
        for scale in SCALES:
            _, tilt, zoom = self.status()
            step = -TILT_STEP if tilt > 40 else TILT_STEP
            arg = iround((tilt + step) * scale)
            after = self.move(arg, iround(zoom * self.zoom_guess))[1]
            error = abs((after - tilt) - step)
            self.row("俯仰比例 %d" % scale, arg, tilt, after, "差 %s 度（要 %d）" % (fmt(after - tilt), step))
            if best is None or error < best[0]:
                best = (error, scale)
        if best[0] <= SCALE_TOLERANCE:
            self.found["TILT_SCALE"] = best[1]

    def tilt_limits(self):
        scale = self.found.get("TILT_SCALE")
        if scale is None:
            return
        _, _, zoom = self.status()
        ends = []
        for degrees in (-90, 90):
            before = self.status()[1]
            after = self.move(iround(degrees * scale), iround(zoom * self.zoom_guess), settle=True)[1]
            self.row(
                "俯仰到头 %d" % degrees, iround(degrees * scale), before, after, "停在 %s 度" % fmt(after)
            )
            ends.append(after)
        self.found["TILT_MIN"] = min(ends)
        self.found["TILT_MAX"] = max(ends)

    def zoom_scale(self):
        tilt_scale = self.found.get("TILT_SCALE", 1)
        best = None
        for scale in SCALES:
            _, tilt, zoom = self.status()
            target = zoom * ZOOM_FACTOR
            if iround(target) == iround(zoom):
                target = iround(zoom) + 1  # 参数只能是整数：按倍数发时 ×1.25 可能和原来一样
            arg = iround(target * scale)
            expect = arg / scale
            after = self.move(iround(tilt * tilt_scale), arg)[2]
            error = abs(after - expect) / expect
            self.row("变倍比例 %d" % scale, arg, zoom, after, "应到 %s 倍" % fmt(expect))
            if best is None or error < best[0]:
                best = (error, scale)
        if best[0] <= ZOOM_TOLERANCE:
            self.found["ZOOM_SCALE"] = best[1]
            self.found["ZOOM_MODE"] = "RATIO" if best[1] == 1 else "SCALED"
            self.zoom_guess = best[1]

    def zoom_max(self):
        scale = self.found.get("ZOOM_SCALE")
        if scale is None:
            return
        _, tilt, zoom = self.status()
        arg = ZOOM_HUGE * scale
        after = self.move(iround(tilt * self.found.get("TILT_SCALE", 1)), arg, settle=True)[2]
        self.row("最大变倍", arg, zoom, after, "停在 %s 倍" % fmt(after))
        self.found["ZOOM_MAX"] = after

    def restore(self, start):
        pan, tilt, zoom = start
        tilt_arg = iround(tilt * self.found.get("TILT_SCALE", 1))
        zoom_arg = iround(zoom * self.found.get("ZOOM_SCALE", self.zoom_guess))
        after = self.move(tilt_arg, zoom_arg)
        self.row(
            "转回开头",
            "%d,%d,%d" % (self.pan, tilt_arg, zoom_arg),
            "%s,%s,%s" % tuple(fmt(v) for v in start),
            "%s,%s,%s" % tuple(fmt(v) for v in after),
            "",
        )


def report(probe):
    print("\n=== 对照表（发的参数 → 读回的位置）===")
    for what, sent, before, after, note in probe.rows:
        print(
            "  %-10s 发 %-12s 原来 %-14s 读回 %-14s %s"
            % (
                what,
                sent,
                fmt(before) if type(before) is not str else before,
                fmt(after) if type(after) is not str else after,
                note,
            )
        )
    print("\n=== 抄进 camera_ptz.py ===")
    result = {}
    for name in ORDER:
        value = probe.found.get(name, DEFAULTS[name])
        result[name] = value
        print(name + " = " + fmt(value) + ("" if name in probe.found else "  # 没测出，用的默认值"))
    return result


def probe(settings_path, plan_path, dahua, socket_module, sleep, wait_s=WAIT_S):
    """读设置和清单、实测、转回开头、打印常量。认证被拒或一开始就读不到位置回 None。"""
    inputs = read_inputs(settings_path, plan_path)
    if inputs is None:
        return None
    address, user, password = inputs

    def get(path):
        return http_get(dahua, address, user, password, path, socket_module)

    work = Probe(get, sleep, wait_s)
    try:
        start = work.status()
    except ProbeError as error:
        print("  [没通过] 读球机位置：" + code_of(error) + _hint(code_of(error)))
        return None
    work.pan = iround(start[0])
    print("  开头位置：水平 %s，俯仰 %s，变倍 %s" % tuple(fmt(v) for v in start))
    try:
        for step in (work.tilt_scale, work.tilt_limits, work.zoom_scale, work.zoom_max):
            step()
    except ProbeError as error:
        code = code_of(error)
        print("  [没通过] 实测中途出错：" + code + _hint(code))
        if code == "AUTH_FAILED":
            return None  # 不再发任何请求
    try:
        work.restore(start)
    except ProbeError as error:
        print("  [没通过] 转回开头：" + code_of(error) + "；请在球机网页里手动转回去")
        if code_of(error) == "AUTH_FAILED":
            return None
    return report(work)


def _hint(code):
    if code == "AUTH_FAILED":
        return "（认证被拒，已停，不再重试：查 /camera_settings.json 的用户名密码，或在球机网页看是否被锁）"
    if code in ("UNREACHABLE", "TIMEOUT"):
        return "（连不上球机：查网线、交换机，和清单里的地址）"
    return ""


# ---- 盒子上：找程序槽里的 camera_dahua、开网口 ----


def _exists(path):
    try:
        os.stat(path)
        return True
    except OSError:
        return False


def _slot(cfg):
    root = getattr(cfg, "APP_ROOT", "/ed1").rstrip("/")
    if APP_SLOT:
        return root + "/apps/" + APP_SLOT
    try:
        import main

        picked = main.select_slot(
            root,
            getattr(cfg, "HARDWARE", "ED2-V1"),
            getattr(cfg, "VENDOR_FIRMWARE", main.DEFAULT_VENDOR_FIRMWARE),
            getattr(cfg, "CONFIG_SCHEMA", main.DEFAULT_CONFIG_SCHEMA),
            getattr(cfg, "LAUNCHER_VERSION", main.LAUNCHER_VERSION),
            getattr(cfg, "MANUAL_OPERATOR_PROFILE", False),
        )
        if _exists(picked["path"] + "/camera_dahua.py"):
            return picked["path"]
    except Exception:
        pass
    for name in ("A", "B", "candidate"):
        if _exists(root + "/apps/" + name + "/camera_dahua.py"):
            return root + "/apps/" + name
    return None


def _open_lan(cfg, hw):
    import time

    import machine
    import network

    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    if not wlan.isconnected() and getattr(cfg, "WIFI_SSID", None):
        print("  连 WiFi（用盒子里存好的）……")
        try:  # noqa: SIM105 - MicroPython 没有 contextlib
            wlan.connect(cfg.WIFI_SSID, getattr(cfg, "WIFI_PASSWORD", ""))
        except Exception:
            pass
        begin = time.ticks_ms()
        while not wlan.isconnected() and time.ticks_diff(time.ticks_ms(), begin) < 20000:
            time.sleep_ms(200)
    if not wlan.isconnected():
        print("  [没通过] WiFi 没连上（网口要用 WiFi 的 DNS 才开）")
        return False
    try:
        with open(SETTINGS_PATH) as handle:
            lan_address = json.loads(handle.read())["lan_address"]
    except Exception:
        print("  [没通过] " + SETTINGS_PATH + " 里读不出网口地址")
        return False
    lan = hw.Lan(network, machine, time, lan_address)
    code = lan.open(wlan)
    begin = time.ticks_ms()
    while code == "NO_LINK" and time.ticks_diff(time.ticks_ms(), begin) < hw.LINK_WAIT_MS:
        time.sleep_ms(200)
        code = "UP" if lan.linked() else "NO_LINK"
    if code != "UP":
        print("  [没通过] 网口：" + code)
        return False
    print("  网口 " + lan_address + " 已接通")
    return True


def main_probe():
    print("果园摄像头 球机俯仰、变倍单位实测（不连平台，不显示密码）")
    try:
        import device_config as cfg
    except ImportError:
        cfg = None
    path = _slot(cfg)
    if path is None:
        print("  [没通过] 程序槽里没有 camera_dahua.py：在顶部 APP_SLOT 填 A / B")
        return
    if path in sys.path:
        sys.path.remove(path)
    sys.path.insert(0, path)
    import camera_dahua
    import camera_hw

    print("  相机文件来自 " + path)
    if not _open_lan(cfg, camera_hw):
        return
    import socket
    import time

    probe(SETTINGS_PATH, PLAN_PATH, camera_dahua, socket, time.sleep)


if sys.implementation.name == "micropython":  # 主机测试只导入、不跑
    try:
        main_probe()
    finally:
        print("\n=== 跑完了，请把上面的常量和对照表复制发回来，然后按盒子复位键 ===")
