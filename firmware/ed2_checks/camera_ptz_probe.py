# 果园摄像头 球机变倍刻度实测 v3（装相机的 ED2 上用；不连平台，不拍照）
# 2026-12-31 已在 25 倍球机上测完，结果在 docs/plans/ORCHARD_CAMERA_PTZ_BOX_ACCEPTANCE_20261221.md 第 3 节；
# 换镜头倍数不同的球机再跑一次：变倍一档一档发、等停稳再读，量出发的数和读回的数怎么对应。
# 不用上网：电脑用 USB 接盒子，盒子用网口连球机，WiFi 和 4G 都不用。
# 用法（盒子跑 2.3.0-ed2 或更新的程序包，相机文件已在程序槽里；球机通电满 2 分钟再开始）：
#   1. Thonny 连上盒子，点“停止”让主程序停下。
#   2. 打开本文件，按 F5。约 3 到 5 分钟，球机会一档一档变焦、上下转几次，最后转到预置位。
#   3. 把打印的全部内容复制发回来，然后按盒子复位键（或拔插电）。
# 球机地址从盒子上的拍照清单 /ed1/state/camera-plan.json 取（类型是球机的那台），
# 用户名、密码从 /camera_settings.json 取；本脚本不打印密码。认证被拒一次就停，不重试（防锁账号）。
# ruff: noqa: E402, UP031 - 开关放在最前面给人改；盒子上用 % 格式最省事

# ---- 开关（一般不用改）----
APP_SLOT = ""  # 留空：自动找当前程序槽；找不到时填 "A" 或 "B"
CAMERA_NO = 0  # 0 = 清单里第一台球机；有几台球机时填相机编号
DOME_ADDRESS = ""  # 留空：从拍照清单取；清单读不出来时才填球机地址，例如 "192.168.50.x"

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
POLL_S = 1.5  # 转动后每隔这么久读一次位置，连着两次一样算停稳
POLL_MAX = 20
ZOOM_UP = (1, 2, 4, 8, 10, 16, 32, 64, 100, 122, 128)
ZOOM_DOWN = (64, 16, 8, 2)  # 往回缩再测几档：看来回停的位置一不一样
TILTS = (30, 0, -10, 0, 90, 0)
TILT_ZOOM = 8  # 测俯仰时变倍发这个数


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
    return str(int(x)) if x == int(x) else "%.3f" % x


def abs_path(pan, tilt, zoom):
    return "/cgi-bin/ptz.cgi?action=start&channel=1&code=PositionABS&arg1=%d&arg2=%d&arg3=%d" % (
        pan,
        tilt,
        zoom,
    )


# ---- 读文字回答的 digest GET（camera_dahua 的 Command 只看状态码，不收正文）----


def _exchange(socket_module, address, path, login):
    try:
        sock = socket_module.socket()
    except OSError:
        raise ProbeError("NO_SOCKET") from None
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


def parse_zoom_value(text):
    """status.ZoomValue=…：只打出来对照，不是倍数（2.2 倍时报 158）；没有就回 None。"""
    for line in text.split("\n"):
        line = line.strip()
        if line.startswith("status.ZoomValue="):
            try:
                return float(line.split("=", 1)[1])
            except ValueError:
                return None
    return None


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
        return DOME_ADDRESS, user, password, []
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
    return dome["lan_address"], user, password, sorted(dome.get("presets") or [])


# ---- 实测 ----


class Probe:
    def __init__(self, get, sleep):
        self.get = get
        self.sleep = sleep
        self.pan = 0

    def settle(self):
        """等到停稳。回 (位置, ZoomValue, 读到过的位置们, 秒数, 停稳没有)。"""
        trail = []
        for count in range(1, POLL_MAX + 1):
            self.sleep(POLL_S)
            text = self.get(STATUS_PATH)
            trail.append(parse_status(text))
            if count > 1 and trail[-1] == trail[-2]:
                return trail[-1], parse_zoom_value(text), trail, count * POLL_S, True
        return trail[-1], parse_zoom_value(text), trail, POLL_MAX * POLL_S, False

    def move(self, name, path, axis):
        """转一次、等停稳、打印一行；axis 是要看过程的那一项（1 俯仰，2 变倍）。"""
        try:
            self.get(path)
        except ProbeError as error:
            if not rejected(error):
                raise
            print("  %s → 被拒 %s" % (name, code_of(error)))
            return
        now, zoom_value, trail, seconds, still = self.settle()
        print(
            "  %s → 水平 %s 俯仰 %s 变倍 %s ZoomValue %s，%s 秒%s，过程 %s"
            % (
                name,
                fmt(now[0]),
                fmt(now[1]),
                fmt(now[2]),
                "没有" if zoom_value is None else fmt(zoom_value),
                fmt(seconds),
                "" if still else "还没停稳",
                " ".join(fmt(at[axis]) for at in trail),
            )
        )

    def measure(self):
        print("\n=== 变倍：从小到大，再往回 ===")
        for zoom in ZOOM_UP + ZOOM_DOWN:
            self.move("变倍发 %d" % zoom, abs_path(self.pan, 0, zoom), 2)
        print("\n=== 俯仰：转开再转回 0 ===")
        for tilt in TILTS:
            self.move("俯仰发 %d" % tilt, abs_path(self.pan, tilt, TILT_ZOOM), 1)


def probe(settings_path, plan_path, dahua, socket_module, sleep):
    """读设置和清单、实测、转到预置位。测完回 True；一开始就读不到位置或认证被拒回 False。"""
    inputs = read_inputs(settings_path, plan_path)
    if inputs is None:
        return False
    address, user, password, presets = inputs

    def get(path):
        return http_get(dahua, address, user, password, path, socket_module)

    work = Probe(get, sleep)
    try:
        text = get(STATUS_PATH)
        start = parse_status(text)
    except ProbeError as error:
        print("  [没通过] 读球机位置：" + code_of(error) + _hint(code_of(error)))
        return False
    print("\n=== 球机报的原文 ===")
    print("\n".join("  " + line.strip() for line in text.split("\n") if line.strip()))
    work.pan = iround(start[0]) % 360  # 359.5 取整成 360 时回到 0
    done = True
    try:
        work.measure()
    except ProbeError as error:
        code = code_of(error)
        print("  [没通过] 实测中途出错：" + code + _hint(code))
        if code == "AUTH_FAILED":
            return False  # 不再发任何请求
        done = False
    print("\n=== 收尾 ===")
    try:
        if presets:  # 平时拍完一轮就停在最后一个预置位
            work.move("转到预置位 %d" % presets[-1], dahua.preset_path(presets[-1]), 1)
        else:
            zoom = min(128, max(1, iround(start[2] * 1.0335 - 3.5)))  # 读回的刻度 → 该发的数（12-31 实测）
            back = abs_path(work.pan, iround(start[1]), zoom)
            work.move("转回开头附近", back, 1)
    except ProbeError as error:
        print(
            "  [没通过] 转回去："
            + code_of(error)
            + ("；不要紧，下次拍照会先转到预置位" if presets else "；请在球机网页里转回去")
        )
        return False
    return done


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
    print("果园摄像头 球机变倍刻度实测 v3（不连平台，不显示密码）")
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
        print("\n=== 跑完了，请把上面全部内容复制发回来，然后按盒子复位键 ===")
