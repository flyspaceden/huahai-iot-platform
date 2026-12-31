# 果园摄像头 球机俯仰、变倍单位实测（装相机的 ED2 上用；不连平台，不拍照）
# 12-20 已测过水平单位是度；俯仰、变倍的单位和范围还不知道，本脚本转几下球机、读回位置来定。
# 不用上网：电脑用 USB 接盒子，盒子用网口连球机，WiFi 和 4G 都不用。
# 用法（盒子跑 2.3.0-ed2 或更新的程序包，相机文件已在程序槽里；球机通电满 2 分钟再开始）：
#   1. Thonny 连上盒子，点“停止”让主程序停下。
#   2. 打开本文件，按 F5。约 3 分钟，球机会上下转、变倍几次，最后转回开头的位置。
#   3. 把最后打印的“抄进 camera_ptz.py”那几行和对照表复制发回来，然后按盒子复位键（或拔插电）。
# 球机地址从盒子上的拍照清单 /ed1/state/camera-plan.json 取（类型是球机的那台），
# 用户名、密码从 /camera_settings.json 取；本脚本不打印密码。认证被拒一次就停，不重试（防锁账号）。
# ruff: noqa: E402, UP031 - 开关放在最前面给人改；盒子上用 % 格式最省事

# ---- 开关（一般不用改）----
APP_SLOT = ""  # 留空：自动找当前程序槽；找不到时填 "A" 或 "B"
CAMERA_NO = 0  # 0 = 清单里第一台球机；有几台球机时填相机编号
DOME_ADDRESS = ""  # 留空：从拍照清单取；清单读不出来时才填球机地址，例如 "192.168.50.x"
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
LAN_DNS = "223.5.5.5"  # 网口必须填一个域名服务器；本脚本不查域名，用不到
REPLY_LIMIT = 16384
TILT_STEP = 3  # 测俯仰比例：从当前位置挪这么多度
SCALES = (1, 10, 100)
ZOOM_FACTOR = 1.25
ZOOM_DOWN_FROM = 16  # 开头变倍到这么大就往小测比例
ZOOM_MAX_TRIES = (1000, 100, 50, 40, 30, 25, 20)  # 测最大变倍：从很大的倍数发起，被拒就换小一点
TILT_DOWN_TRIES = (-90, -45, -30, -20, -15, -10, -5, 0)  # 测俯仰上下限：被拒就换近一点
TILT_UP_TRIES = (90, 85, 80, 75, 70, 60, 45)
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


def rejected(error):
    """球机回 4xx（认证失败除外，那个早已变成 AUTH_FAILED）：多半是参数超范围，可以接着测。"""
    return code_of(error).startswith("HTTP_4")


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
    if DOME_ADDRESS:
        print("  球机：地址 %s（脚本顶部填的）；用户名 %s，密码已设（不显示）" % (DOME_ADDRESS, user))
        return DOME_ADDRESS, user, password
    try:
        with open(plan_path) as handle:
            cameras = json.loads(handle.read())["cameras"]
        domes = sorted((c for c in cameras if c.get("kind") == "PTZ"), key=lambda c: c["slot_no"])
    except Exception:
        print("  [没通过] 拍照清单：" + plan_path + " 读不出来；在脚本顶部 DOME_ADDRESS 填球机地址再跑")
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
        self.zoom_guess = 1  # 变倍比例测出前按倍数发；测出后改成实测比例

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

    def attempt(self, what, before, tilt_arg, zoom_arg, settle=False):
        """转一次；球机回 4xx（多半是参数超范围）记成“被拒”、回 None，接着测别的。认证失败照样抛出。"""
        try:
            return self.move(tilt_arg, zoom_arg, settle)
        except ProbeError as error:
            if not rejected(error):
                raise
            self.row(what, "%d,%d" % (tilt_arg, zoom_arg), before, code_of(error), "被拒")
            return None

    def tilt_scale(self):
        for scale in SCALES:
            _, tilt, zoom = self.status()
            step = -TILT_STEP if tilt > 40 else TILT_STEP
            arg = iround((tilt + step) * scale)
            what = "俯仰比例 %d" % scale
            now = self.attempt(what, tilt, arg, iround(zoom * self.zoom_guess))
            if now is None:
                continue
            after = now[1]
            self.row(what, arg, tilt, after, "差 %s 度（要 %d）" % (fmt(after - tilt), step))
            if abs((after - tilt) - step) <= SCALE_TOLERANCE:
                self.found["TILT_SCALE"] = scale  # 对上就定，不再试更大的比例
                return

    def _tilt_end(self, degrees_list, zoom):
        scale = self.found["TILT_SCALE"]
        first = True
        for degrees in degrees_list:
            before = self.status()[1]
            arg = iround(degrees * scale)
            what = "俯仰到头 %d" % degrees
            now = self.attempt(what, before, arg, iround(zoom * self.zoom_guess), settle=True)
            if now is None:
                first = False
                continue
            note = "停在 %s 度" % fmt(now[1])
            if not first:
                note += "（更远的被拒，真实上下限可能更远一点）"
            self.row(what, arg, before, now[1], note)
            return now[1]
        return None

    def tilt_limits(self):
        if "TILT_SCALE" not in self.found:
            return
        zoom = self.status()[2]
        low = self._tilt_end(TILT_DOWN_TRIES, zoom)
        high = self._tilt_end(TILT_UP_TRIES, zoom)
        if low is not None:
            self.found["TILT_MIN"] = low
        if high is not None:
            self.found["TILT_MAX"] = high

    def zoom_scale(self):
        tilt_scale = self.found.get("TILT_SCALE", 1)
        for scale in SCALES:
            _, tilt, zoom = self.status()
            if zoom >= ZOOM_DOWN_FROM:  # 已近最大：往小测，免得到头读不出比例
                target = zoom / ZOOM_FACTOR
                if iround(target) == iround(zoom):
                    target = iround(zoom) - 1  # 参数只能是整数：按倍数发时 ÷1.25 可能和原来一样
            else:
                target = zoom * ZOOM_FACTOR
                if iround(target) == iround(zoom):
                    target = iround(zoom) + 1
            arg = iround(target * scale)
            expect = arg / scale
            what = "变倍比例 %d" % scale
            now = self.attempt(what, zoom, iround(tilt * tilt_scale), arg)
            if now is None:
                continue
            after = now[2]
            self.row(what, arg, zoom, after, "应到 %s 倍" % fmt(expect))
            if expect > 0 and abs(after - expect) / expect <= ZOOM_TOLERANCE:
                self.found["ZOOM_SCALE"] = scale
                self.found["ZOOM_MODE"] = "RATIO" if scale == 1 else "SCALED"
                self.zoom_guess = scale
                return

    def zoom_max(self):
        scale = self.found.get("ZOOM_SCALE")
        if scale is None:
            return
        first = True
        for ratio in ZOOM_MAX_TRIES:
            _, tilt, zoom = self.status()
            arg = ratio * scale
            now = self.attempt(
                "最大变倍", zoom, iround(tilt * self.found.get("TILT_SCALE", 1)), arg, settle=True
            )
            if now is None:
                first = False
                continue
            note = "停在 %s 倍" % fmt(now[2]) + ("" if first else "（更大的被拒，真实最大可能更大一点）")
            self.row("最大变倍", arg, zoom, now[2], note)
            self.found["ZOOM_MAX"] = now[2]
            return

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
    work.pan = iround(start[0]) % 360  # 359.5 取整成 360 时回到 0
    print("  开头位置：水平 %s，俯仰 %s，变倍 %s" % tuple(fmt(v) for v in start))
    try:
        # 先测变倍比例：测俯仰时 arg3 要按实测比例发，否则变倍×10 的球机会把 arg3=1（0.1 倍）拒掉；
        # 测变倍时俯仰按比例 1 发，真实比例更大也只是往 0 度靠，不会超范围
        for step in (work.zoom_scale, work.tilt_scale, work.tilt_limits, work.zoom_max):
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
        return "（连不上球机：刚通电要等 2 分钟；再查网线、交换机和球机地址）"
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


def _open_lan(settings_path, hw, network, machine, clock):
    """只开网口连球机。不用 camera_hw.Lan：它要等 WiFi 连上才肯开；步骤和引脚跟它一样。"""
    try:
        with open(settings_path) as handle:
            address = json.loads(handle.read())["lan_address"]
    except Exception:
        print("  [没通过] " + settings_path + " 里读不出网口地址")
        return False
    network.WLAN(network.STA_IF).active(False)  # 不连 WiFi，也免得和网口撞网段
    Pin, pins = machine.Pin, hw.LAN_PINS
    try:
        Pin(pins["power"], Pin.OUT, value=1)
        Pin(pins["enable"], Pin.OUT, value=1)
        reset = Pin(pins["reset"], Pin.OUT, value=0)
        clock.sleep_ms(10)
        reset.value(1)
        clock.sleep_ms(50)
        lan = network.LAN(
            mdc=Pin(pins["mdc"]),
            mdio=Pin(pins["mdio"]),
            power=None,
            phy_type=network.PHY_CH182,
            phy_addr=pins["phy_addr"],
        )
        lan.ifconfig((address, hw.LAN_MASK, "0.0.0.0", LAN_DNS))
        lan.active(True)
    except Exception as error:
        print("  [没通过] 网口打不开：" + repr(error) + "；盒子断电再通电，重跑一次")
        return False
    begin = clock.ticks_ms()
    while not lan.isconnected():
        if clock.ticks_diff(clock.ticks_ms(), begin) >= hw.LINK_WAIT_MS:
            print("  [没通过] 网线没接通：查盒子网口的灯、网线，和交换机有没有通电")
            return False
        clock.sleep_ms(200)
    print("  网口 " + address + " 已接通（不用 WiFi 和 4G）")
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
    for name in ("camera_dahua", "camera_hw"):  # 没软重启又按 F5：丢掉上次导入的旧模块
        sys.modules.pop(name, None)
    import camera_dahua
    import camera_hw

    print("  相机文件来自 " + path)
    import socket
    import time

    import machine
    import network

    if not _open_lan(SETTINGS_PATH, camera_hw, network, machine, time):
        return
    probe(SETTINGS_PATH, PLAN_PATH, camera_dahua, socket, time.sleep)


if sys.implementation.name == "micropython":  # 主机测试只导入、不跑
    try:
        main_probe()
    finally:
        print("\n=== 跑完了，请把上面的常量和对照表复制发回来，然后按盒子复位键 ===")
