# 果园摄像头 第 1B 期 实物检查（装相机的 ED2 上用；不连平台）
# F5 是软重启、不跑 main.py，本脚本自己把相机模块建起来。两种用法：
# 做法一（不装新程序包，现场盒子仍跑已发布的 2.2.0-ed2）：
#   1. Thonny 里在盒子上新建文件夹 /camtest，把仓库 firmware/ed1_v2/ 里这 6 个文件复制进去：
#      camera_dahua.py、camera_hw.py、camera_store.py、camera_uplink.py、camera_worker.py、net_link.py
#      （它们用到的其他模块 control_runtime、network_runtime 和 2.2.0-ed2 里的一样，用盒子上原有的）
#   2. 把 firmware/ed2_checks/camera_settings.example.json 另存到盒子上为 /camera_settings.json，
#      把里面 password 的占位文字换成相机密码。2.2.0-ed2 的正式程序不认这个文件，放着没有影响。
#   3. 把下面 MODULE_DIR 改成 "/camtest"，按 F5。
#   4. 做完按盒子的复位键（或拔插电），回到正式程序。
# 做法二（已装本期程序包）：MODULE_DIR 留空，相机模块用当前程序槽 /ed1/apps/<槽>/ 里那一份；
#   设置用后台盒子页“相机设置”写入（会自动重启盒子），或照做法一第 2 步手写。
# 本脚本不写任何密码：相机密码从盒子上的 /camera_settings.json 读，不显示；WiFi 用盒子里存好的。
# 检查用的照片写在卡上 /sd/camcheck/（正式程序用 /sd/cam/，互不相干），检查完可以整个删掉。
# ruff: noqa: E402, UP031 - 开关放在最前面给人改；盒子上用 % 格式最省事

# ---- 开关（只改这几行）----
# 只在卡被认成不是 FAT（新卡出厂 exFAT）时、且你把开关改成 True 再按 F5 才尝试在盒子上格式化，卡上东西全没。
# 官方 MicroPython 的格式化只会建 FAT12/16，64GB 卡在盒子上格式化不成；要用 USB 读卡器插 Mac，
# 在“磁盘工具”里选整张卡，格式选“MS-DOS (FAT)”、方案选“主引导记录”。
# 装过正式程序、可能存着没传完照片的卡，不要打开这个开关，先用读卡器插 Mac 看能不能读。
FORMAT_CARD = False
TRY_OTHER_SLOTS = False  # 卡挂不上时改成 True：再试 slot 0、1，看卡到底在哪个 slot
BULLETS = ("192.168.50.101", "192.168.50.102")  # 枪机
DOME = "192.168.50.105"  # 球机（插交换机，一直通电）
DOME_PRESETS = (1, 2, 3)  # 先在球机网页里设好这几个预置位
PHOTOS = 100  # 3 台轮流一共取多少张
SHA_SAMPLES = 10  # 抽几张在盒子上复算指纹，并写进 sha256.txt 给电脑复算
PROBE_BUS = 1  # 土壤探头接在哪一路 485（1 或 2）；0 = 不测探头间隔
PROBE_ADDRESS = 1
PROBE_BAUD = 9600
PROBE_EVERY_S = 30
APP_SLOT = ""  # 留空：自动找当前程序槽；找不到时填 "A" 或 "B"
MODULE_DIR = ""  # 做法一填 "/camtest"：6 个文件从这个文件夹取，其余仍用当前程序槽的
UNREACHABLE_TEST = ""  # 填一个没人用的 192.168.50.x 才测“连不通的相机卡多久”；留空不测
RUN_WORKER = True  # 用正式程序的拍照状态机拍一轮（不连平台），看它最长一小步用多久

import gc
import json
import os
import sys
import time

STEP_MS = 300  # 和正式程序一样，每小步最多 300 毫秒
CHECK_ROOT = "/sd/camcheck"
DOME_NO = len(BULLETS) + 1  # 检查用的相机号：枪机 1、2，球机 3
MIN_FREE = 58 * 1000 * 1000 * 1000
SMALL_BYTES = 200 * 1000
RESULTS = []


def num(n):
    text = str(int(n))
    out = ""
    while len(text) > 3:
        out = "," + text[-3:] + out
        text = text[:-3]
    return text + out


def why(error):
    """错误 → 简短说明。不用 str(error)：不让任何内容带出密码。"""
    code = getattr(error, "reason_code", None)
    if type(code) is str:
        return code
    first = error.args[0] if getattr(error, "args", None) else None
    return type(error).__name__ + (" " + str(first) if type(first) is int else "")


def note(item, ok, text):
    RESULTS.append((item, ok, text))
    mark = "通过" if ok is True else ("没通过" if ok is False else "跳过")
    print("  [" + mark + "] " + item + "：" + text)


def title(text):
    print("\n=== " + text + " ===")


def exists(path):
    try:
        os.stat(path)
        return True
    except OSError:
        return False


def median(values):
    ordered = sorted(values)
    return ordered[len(ordered) // 2] if ordered else 0


# ---- 第 0 步：找到当前程序槽，建模块 ----


def device_config():
    try:
        import device_config as cfg
        return cfg
    except ImportError:
        return None


def find_slot(cfg):
    root = getattr(cfg, "APP_ROOT", "/ed1").rstrip("/")
    if APP_SLOT:
        return root + "/apps/" + APP_SLOT
    path = None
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
        path = picked["path"]
    except Exception as error:
        print("  读程序槽状态出错（" + why(error) + "），改为看哪个槽里有相机模块")
    # 做法一：槽里没有相机文件，只要是个程序槽就行
    need = "/application.py" if MODULE_DIR else "/camera_worker.py"
    if path is None or not exists(path + need):
        path = None
        for name in ("A", "B", "candidate"):
            if exists(root + "/apps/" + name + need):
                path = root + "/apps/" + name
                break
    return path


CAMERA_MODULES = ("camera_hw", "camera_dahua", "camera_store", "camera_uplink", "camera_worker")


def load_modules(path):
    for folder in (path, MODULE_DIR):
        while folder and folder in sys.path:
            sys.path.remove(folder)
    sys.path.insert(0, path)
    if MODULE_DIR:
        sys.path.insert(0, MODULE_DIR)  # 排在程序槽前面：相机文件从这里取
    for name in CAMERA_MODULES + ("net_link", "board_ed2", "template_codec", "network_runtime",
                                  "control_runtime"):
        sys.modules.pop(name, None)
    import camera_dahua
    import camera_hw
    import camera_store
    import camera_uplink
    import camera_worker
    for module in (camera_dahua, camera_hw, camera_store, camera_uplink, camera_worker):
        print("  " + module.__name__ + " 来自 " + str(getattr(module, "__file__", "（看不到路径）")))
    return camera_hw, camera_dahua, camera_store, camera_worker


def _placeholder_password(raw):
    """模板里的占位文字还没换掉：密码不是 8–32 位可见英文字符。不打印文件内容。"""
    try:
        value = json.loads(raw.decode())
        password = value.get("password")
    except Exception:
        return False
    if type(password) is not str:
        return False
    return not (8 <= len(password) <= 32 and all("\x21" <= c <= "\x7e" for c in password))


def read_settings(worker):
    try:
        with open("/camera_settings.json", "rb") as handle:
            raw = handle.read()
    except OSError:
        note("相机设置", False, "盒子上没有 /camera_settings.json：把 camera_settings.example.json "
             "另存为 /camera_settings.json 并填好密码，或在后台盒子页“相机设置”写入")
        return None
    try:
        settings = worker.load_settings(raw)
    except Exception as error:
        if _placeholder_password(raw):
            note("相机设置", False, "/camera_settings.json 里的密码还是模板的占位文字"
                 "（或不是 8–32 位英文、数字、符号）："
                 "在 Thonny 里打开它，把 password 换成相机密码再按 F5")
        else:
            note("相机设置", False, "文件不合格（" + why(error) + "）："
                 "照 camera_settings.example.json 的格式重写，"
                 "或在后台“相机设置”重新写一次")
        return None
    note("相机设置", True, "用户名 " + settings["user"] + "，密码已设（不显示），网口地址 "
         + settings["lan_address"] + "，等对焦 " + str(settings["preset_wait_s"]) + " 秒，dome_relay="
         + str(settings["dome_relay"]).lower())
    if settings["dome_relay"]:
        note("继电器", False, "设置里 dome_relay=true，但现场球机插交换机一直通电："
             "在后台“相机设置”改成不用继电器")
    else:
        note("继电器", None, "dome_relay=false，球机一直通电，不测继电器")
    return settings


# ---- 第 1 步：TF 卡 ----


def find_mkfs():
    fat = None
    try:
        import vfs
        fat = getattr(vfs, "VfsFat", None)
    except ImportError:
        pass
    if fat is None:
        fat = getattr(os, "VfsFat", None)
    return getattr(fat, "mkfs", None) if fat is not None else None


MAC_FORMAT = ("  改用 Mac：卡装进 USB 读卡器插 Mac →“磁盘工具”→ 选整张卡 → 抹掉 → 格式选“MS-DOS (FAT)”、"
              "方案选“主引导记录”→ 插回盒子再按 F5")


def format_card(machine, hw):
    mkfs = find_mkfs()
    if mkfs is None:
        print("  这个固件没有格式化功能。")
        print(MAC_FORMAT)
        return "CARD_UNFORMATTED"
    print("  尝试在盒子上格式化（官方 MicroPython 只会建 FAT12/16，64GB 卡做不成；别断电）……")
    try:
        card = hw.card_object(machine)  # 和挂卡时同一个卡对象（再建一个会报 -259）
        mkfs(card)
        os.mount(card, hw.SD_MOUNT)
    except Exception as error:
        print("  盒子上格式化或挂载没成功：" + why(error) + "（64GB 卡要 FAT32，盒子上的格式化建不出来）")
        print(MAC_FORMAT)
        return "CARD_UNFORMATTED"
    print("  格式化好了、挂上了。请把顶部 FORMAT_CARD 改回 False")
    return "OK"


def raw_mount_error(machine, hw):
    """直接挂一次，拿原始 errno 给人看。挂上了回 None。"""
    try:
        card = hw.card_object(machine)  # 挂卡时建过就用那一个
    except Exception as error:
        return "建 SDCard(slot=" + str(hw.SD_SLOT) + ") 出错 " + why(error)
    try:
        os.mount(card, hw.SD_MOUNT)
    except Exception as error:
        return "os.mount 出错 " + why(error)
    return None


def try_other_slots(machine, hw):
    try:  # noqa: SIM105 - 盒子上没有 contextlib
        hw._drop_card()  # 先放掉挂卡时建的 slot 0 卡对象，不然建别的 slot 也会报 -259
    except Exception:
        pass  # 没建过（建 SDCard 就出错了）或旧版 camera_hw 没有这个函数
    for slot in (0, 1):
        if slot == hw.SD_SLOT:
            continue
        try:
            card = machine.SDCard(slot=slot)
            os.mount(card, hw.SD_MOUNT)
        except Exception as error:
            text = why(error)
            if "-259" in text:
                text += "；-259 可能只是主控被 slot 0 占着（正式程序或上次运行建的卡对象还没放），"
                text += "不代表这个 slot 没卡，先按复位键再跑"
            print("  slot " + str(slot) + "：挂不上（" + text + "）")
            continue
        print("  slot " + str(slot) + "：挂上了。正式程序用的是 slot " + str(hw.SD_SLOT)
              + "，要把 camera_hw.py 的 SD_SLOT 改成 " + str(slot))
        return slot
    return None


def check_card(hw):
    title("1. TF 卡")
    import machine
    try:
        code = hw.mount_card(machine, os)
    except Exception as error:
        code = "CARD_MISSING"
        print("  挂卡出错：" + why(error))
    if code == "CARD_UNFORMATTED" and FORMAT_CARD:
        code = format_card(machine, hw)
        if code != "OK":
            note("TF 卡挂载", False, "slot " + str(hw.SD_SLOT) + "：卡不是 FAT，盒子上没格式化成（见上）")
            return False
    elif code == "CARD_UNFORMATTED":
        note("TF 卡挂载", False, "slot " + str(hw.SD_SLOT) + " 有卡，但不是 FAT（新卡出厂是 exFAT）。"
             "把顶部 FORMAT_CARD 改成 True 再按 F5，会尝试在盒子上格式化（卡上东西全没）；"
             "64GB 卡在盒子上格式化不成（官方固件只建 FAT12/16），照提示用 USB 读卡器插 Mac。"
             "装过正式程序、可能存着没传完照片的卡，不要打开这个开关，先用读卡器插 Mac 看能不能读")
        return False
    elif FORMAT_CARD:
        print("  只有卡被认成“不是 FAT”时才格式化，这次没有格式化。请把顶部 FORMAT_CARD 改回 False")
    missing = ""
    if code != "OK":
        detail = raw_mount_error(machine, hw)
        if detail is None:
            code = "OK"  # 再挂一次挂上了
        else:
            print("  slot " + str(hw.SD_SLOT) + "：" + detail)
            if detail.startswith("建 SDCard"):
                missing = "没检测到卡（建 SDCard 出错多半是没插卡）。装了正式程序的话，先按复位键再跑。"
                print("  " + missing)
    if code != "OK":
        if TRY_OTHER_SLOTS and try_other_slots(machine, hw) is not None:
            note("TF 卡挂载", False, "卡在别的 slot 上（见上），正式程序现在找不到它")
            return False
        note("TF 卡挂载", False, missing + "slot " + str(hw.SD_SLOT) + "：" + code
             + "（错误见上）。查卡有没有插好，或用 USB 读卡器插 Mac 看能不能读；"
             "想看卡在不在别的 slot，把 TRY_OTHER_SLOTS 改成 True")
        return False
    try:
        info = os.statvfs(hw.SD_MOUNT)
        free = info[0] * info[4]
        total = info[0] * info[2]
        sample = os.urandom(4096)
        path = hw.SD_MOUNT + "/camcheck_rw.tmp"
        with open(path, "wb") as handle:
            handle.write(sample)
        with open(path, "rb") as handle:
            back = handle.read()
        os.remove(path)
    except Exception as error:
        note("TF 卡挂载", False, "挂上了但读写出错：" + why(error))
        return False
    if back != sample:
        note("TF 卡挂载", False, "写进去和读出来不一样")
        return False
    text = ("slot " + str(hw.SD_SLOT) + " 挂到 " + hw.SD_MOUNT + "，写读删都正常；总共 %.1f GB，剩余 %.1f GB"
            % (total / 1e9, free / 1e9))
    note("TF 卡挂载", free >= MIN_FREE, text + ("" if free >= MIN_FREE else "（应在 58 GB 以上）"))
    return True


# ---- 第 2 步：网口 ----


def join_wifi(cfg):
    import network
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    if not wlan.isconnected():
        ssid = getattr(cfg, "WIFI_SSID", None)
        if not ssid:
            return wlan, network
        print("  连 WiFi（用盒子里存好的）……")
        try:
            wlan.connect(ssid, getattr(cfg, "WIFI_PASSWORD", ""))
        except Exception as error:
            print("  开始连 WiFi 出错：" + why(error))
        begin = time.ticks_ms()
        while not wlan.isconnected() and time.ticks_diff(time.ticks_ms(), begin) < 20000:
            time.sleep_ms(200)
    return wlan, network


def lan_link(hw, wlan):
    """网口的 open 要的参数：新程序收 net_link 的 WifiLink，旧程序直接收 wlan。"""
    if not hasattr(hw.Lan, "keep_default"):
        return wlan
    from net_link import WifiLink
    return WifiLink(None, time, wlan)


def open_lan(hw, settings, cfg):
    title("2. 网口")
    import machine
    wlan, network = join_wifi(cfg)
    if not wlan.isconnected():
        note("网口", False, "WiFi 没连上（网口要用 WiFi 的 DNS 才开）：查盒子里的 WiFi 设置和信号")
        return None
    print("  WiFi 已连上，盒子 WiFi 地址 " + wlan.ifconfig()[0])
    lan = hw.Lan(network, machine, time, settings["lan_address"])
    code = lan.open(lan_link(hw, wlan))
    begin = time.ticks_ms()
    while code == "NO_LINK" and time.ticks_diff(time.ticks_ms(), begin) < hw.LINK_WAIT_MS:
        time.sleep_ms(200)
        code = "UP" if lan.linked() else "NO_LINK"
    if code == "UP":
        spent = time.ticks_diff(time.ticks_ms(), begin)
        note("网口", True, settings["lan_address"] + " 已接通，用时 " + num(spent) + " ms；默认出口仍是 WiFi")
    elif code == "NO_LINK":
        note("网口", False, "开了但 10 秒内网线没接通：查盒子到交换机的网线和交换机电源")
    else:
        clash = code == "LAN_SUBNET_CLASH"
        note("网口", False, code + ("（WiFi 和网口同网段，改网口地址）" if clash else ""))
    return lan if code in ("UP", "NO_LINK") else None


# ---- 相机：取图、转预置位（和正式程序同一套分小步的写法）----


class MemorySink:
    """卡用不了时：只算字节数和指纹，不存。"""

    def __init__(self):
        import hashlib
        self.hash = hashlib.sha256()
        self.size = 0

    def write(self, chunk):
        self.hash.update(chunk)
        self.size += len(chunk)

    def abort(self):
        pass


class Probe:
    """一只土壤探头：每 PROBE_EVERY_S 秒读一次（功能码 03，从 0 读 2 个），记两次读到之间的间隔。"""

    def __init__(self, uart, crc16):
        frame = bytes((PROBE_ADDRESS, 3, 0, 0, 0, 2))
        self.frame = frame + crc16(frame)
        self.crc16 = crc16
        self.uart = uart
        self.due = time.ticks_ms()
        self.started = self.due
        self.sent = None
        self.last_ok = None
        self.gaps = []
        self.reads = 0
        self.fails = 0

    def poll(self):
        now = time.ticks_ms()
        if self.sent is None:
            if time.ticks_diff(now, self.due) >= 0:
                self.uart.write(self.frame)
                self.sent = now
                self.due = time.ticks_add(self.due, PROBE_EVERY_S * 1000)
                if time.ticks_diff(now, self.due) >= 0:
                    self.due = time.ticks_add(now, PROBE_EVERY_S * 1000)
            return
        if self.uart.any() >= 9:
            data = self.uart.read(9)
            self.sent = None
            if data and len(data) == 9 and self.crc16(data[:7]) == data[7:9]:
                self.reads += 1
                if self.last_ok is not None:
                    self.gaps.append(time.ticks_diff(now, self.last_ok))
                self.last_ok = now
            else:
                self.fails += 1
        elif time.ticks_diff(now, self.sent) >= 1000:
            self.sent = None
            self.fails += 1


class _RecordedSocket:
    """包一层真 socket：记下相机回答的第一行（状态行），别的原样转交。"""

    def __init__(self, real, owner):
        self._real = real
        self._owner = owner
        self._head = b""
        self._done = False

    def settimeout(self, value):
        return self._real.settimeout(value)

    def connect(self, address):
        return self._real.connect(address)

    def sendall(self, data):
        return self._real.sendall(data)

    def recv(self, size):
        part = self._real.recv(size)
        if not self._done and part:
            self._head = (self._head + part)[:256]
            end = self._head.find(b"\r\n")
            if end >= 0 or len(self._head) >= 256:
                self._done = True
                line = self._head[:end] if end >= 0 else self._head
                try:
                    self._owner.status = line.decode()
                except Exception:
                    self._owner.status = repr(line)
        return part

    def close(self):
        return self._real.close()


class StatusSocket:
    """当作 socket 模块交给 Command：最后一次相机回答的状态行存在 status。"""

    def __init__(self):
        import socket
        self._socket = socket
        self.status = None

    def socket(self, *args):
        self.status = None  # 只留最后一次请求的回答
        return _RecordedSocket(self._socket.socket(*args), self)


class Cameras:
    def __init__(self, dahua, store, settings, probe):
        self.dahua = dahua
        self.store = store
        self.user = settings["user"]
        self.password = settings["password"]
        self.probe = probe
        self.locked = []
        self.recorder = None
        self.max_step = 0
        self.index = 0

    def _poll(self):
        if self.probe is not None:
            try:
                self.probe.poll()
            except Exception:
                self.probe.fails += 1

    def _run(self, job):
        result = None
        while result is None:
            begin = time.ticks_ms()
            result = job.step(STEP_MS)
            spent = time.ticks_diff(time.ticks_ms(), begin)
            if spent > self.max_step:
                self.max_step = spent
            self._poll()
        return result

    def wait(self, ms):
        begin = time.ticks_ms()
        while time.ticks_diff(time.ticks_ms(), begin) < ms:
            self._poll()
            time.sleep_ms(20)

    def _lock(self, address, reason):
        if reason == "AUTH_FAILED" and address not in self.locked:
            self.locked.append(address)
            print("  " + address + " 密码不对：这台不再试（大华连错几次会锁账号）。在后台“相机设置”改对再跑；"
                  "密码错时不要反复按 F5")

    def move(self, address, preset):
        if address in self.locked:
            return "AUTH_FAILED"
        path = self.dahua.preset_path(preset)
        self.recorder = StatusSocket()
        result = self._run(self.dahua.Command(address, self.user, self.password, path, time, self.recorder))
        self._lock(address, result)
        return result

    def snap(self, address, camera_no, preset):
        """取一张。回 dict：ok、reason、width、height、size、sha256、ms、photo_id。"""
        if address in self.locked:
            return {"ok": False, "reason": "AUTH_FAILED"}
        self.index += 1
        begin = time.ticks_ms()
        writer = None
        try:
            writer = self.store.begin_photo() if self.store is not None else MemorySink()
            result = self._run(self.dahua.Snapshot(address, self.user, self.password, writer, time))
        except Exception as error:
            if writer is not None:
                writer.abort()
            return {"ok": False, "reason": "卡写不进去 " + why(error)}
        spent = time.ticks_diff(time.ticks_ms(), begin)
        if result[0] != "OK":
            self._lock(address, result[1])
            return {"ok": False, "reason": result[1], "ms": spent}
        info = {"ok": True, "width": result[1], "height": result[2], "ms": spent, "photo_id": None}
        if self.store is None:
            import binascii
            info["size"] = writer.size
            info["sha256"] = binascii.hexlify(writer.hash.digest()).decode()
            return info
        n = self.index
        meta = {"camera_no": camera_no, "preset": preset, "kind": "CHECK",
                "round_at": "2026-01-01T00:00:00+08:00",
                "captured_at": "2026-01-01T%02d:%02d:%02d+08:00" % (n // 3600 % 24, n // 60 % 60, n % 60),
                "width": result[1], "height": result[2]}
        try:
            photo_id = writer.commit(meta)
            saved = self.store._read_json(self.store._q(photo_id, ".json"))
        except Exception as error:
            return {"ok": False, "reason": "卡写不进去 " + why(error), "ms": spent}
        info["photo_id"] = photo_id
        info["size"] = saved["byte_size"]
        info["sha256"] = saved["sha256"]
        return info


def fresh_store(store_module, card_ok):
    if not card_ok:
        return None
    store = store_module.CardStore(root=CHECK_ROOT)
    store.recover()
    for name in store._list(store._path("q")):
        store._remove(store._path("q", name))
    store._remove(store._path("sha256.txt"))
    return store


def open_probe():
    if not PROBE_BUS:
        return None
    try:
        import board_ed2
        from template_codec import crc16
        ports = board_ed2.open_ports()
        uart = ports[PROBE_BUS - 1][1]
        uart.init(baudrate=PROBE_BAUD, bits=8, parity=None, stop=1, timeout=0)
        return Probe(uart, crc16)
    except Exception as error:
        print("  打开第 " + str(PROBE_BUS) + " 路 485 出错：" + why(error))
        return None


# ---- 第 3 步：球机预置位 ----


def check_dome(cams, settings):
    title("3. 球机（一直通电）转 " + str(len(DOME_PRESETS)) + " 个预置位")
    shots = []
    reasons = []  # 每个没成的预置位为什么没成
    for preset in DOME_PRESETS:
        begin = time.ticks_ms()
        moved = cams.move(DOME, preset)
        if moved != "OK":
            status = cams.recorder.status if cams.recorder is not None else None
            hint = ""
            if status and (" 404" in status or " 400" in status or " 501" in status):
                hint = "（相机说不认这个请求，SD4425 的转预置位写法可能不同）"
                reasons.append("REFUSED")
            else:
                reasons.append(moved)
            print("  预置位 %d：转动没成功 %s，用时 %s ms，相机最后回：%s%s" % (
                preset, moved, num(time.ticks_diff(time.ticks_ms(), begin)), status or "没收到状态行", hint))
            shots.append(None)
            if moved in ("UNREACHABLE", "AUTH_FAILED"):
                break
            continue
        cams.wait(settings["preset_wait_s"] * 1000)
        shot = cams.snap(DOME, DOME_NO, preset)
        if not shot["ok"]:
            print("  预置位 " + str(preset) + "：转动 OK，照片没拿到 " + shot["reason"])
            shots.append(None)
            reasons.append(shot["reason"])
            continue
        print("  预置位 %d：转动 OK，照片 %d×%d %s 字节，sha256 %s…（从转动到拍完 %s ms）" % (
            preset, shot["width"], shot["height"], num(shot["size"]), shot["sha256"][:12],
            num(time.ticks_diff(time.ticks_ms(), begin))))
        shots.append(shot)
    got = [s for s in shots if s is not None]
    different = len(set([s["sha256"] for s in got])) == len(got)
    sizes = "、".join([num(s["size"]) for s in got])
    if not got and shots and DOME in cams.locked:
        text = "密码不对，没试下去"
    elif not got and "REFUSED" in reasons:
        text = ("一张都没拿到：球机不认转预置位请求，或球机里没存这几个预置位：先在球机网页里设好预置位 "
                + "、".join([str(p) for p in DOME_PRESETS]) + "（第 4 步拿到球机照片就说明电源、网线没问题）")
    elif not got and reasons and all([r == "UNREACHABLE" for r in reasons]):
        text = "一张都没拿到：连不上球机，查球机电源（交换机口）、网线、地址 " + DOME
    elif not got:
        text = "一张都没拿到（每个预置位的原因见上：" + "、".join(reasons) + "）"
    else:
        text = "拿到 %d/%d 张，字节数 %s；%s" % (len(got), len(DOME_PRESETS), sizes,
                                       "每张都不同" if different else "有两张完全一样（球机可能没转动）")
    note("球机预置位", len(got) == len(DOME_PRESETS) and different, text)


# ---- 第 4 步：连续取图 ----


def check_run(cams, store):
    title("4. 3 台轮流连续取 " + str(PHOTOS) + " 张")
    rotation = [(i + 1, a) for i, a in enumerate(BULLETS)] + [(DOME_NO, DOME)]
    rotation = [(n, a) for n, a in rotation if a not in cams.locked]
    streak = {}
    good = []
    reasons = {}
    memory = []
    taken = 0
    turn = 0
    while taken < PHOTOS and rotation:
        camera_no, address = rotation[turn % len(rotation)]
        turn += 1
        shot = cams.snap(address, camera_no, None)
        taken += 1
        gc.collect()
        free = gc.mem_free() if hasattr(gc, "mem_free") else 0
        memory.append(free)
        if shot["ok"]:
            streak[address] = 0
            good.append((camera_no, address, shot))
            print("  #%3d %s  %d×%d  %s 字节  %s ms  剩余内存 %s KB" % (
                taken, address, shot["width"], shot["height"], num(shot["size"]), num(shot["ms"]),
                num(free // 1024)))
        else:
            streak[address] = streak.get(address, 0) + 1
            reasons[shot["reason"]] = reasons.get(shot["reason"], 0) + 1
            print("  #%3d %s  没拿到 %s  剩余内存 %s KB" % (
                taken, address, shot["reason"], num(free // 1024)))
            if address in cams.locked or streak[address] >= 5:
                print("  " + address + " 连着没拿到，后面不再轮到它")
                rotation = [(n, a) for n, a in rotation if a != address]
    failed = ", ".join([k + " ×" + str(v) for k, v in reasons.items()])
    text = "完整 %d/%d 张" % (len(good), PHOTOS) + ("；没拿到：" + failed if failed else "")
    if good:
        text += "；平均每张 %s ms；相机一小步最长 %s ms" % (
            num(sum([s["ms"] for _, _, s in good]) // len(good)), num(cams.max_step))
    note("连续取图不重启", len(good) == PHOTOS, text)
    check_memory(memory)
    check_size(good)
    if store is not None:
        check_sha(store, good)
    else:
        note("边收边写卡、边算指纹", None, "卡用不了，没测")
    return good


def check_memory(memory):
    if len(memory) < 20 or not memory[0]:
        note("剩余内存", None, "样本太少，没法看趋势")
        return
    first = sum(memory[:10]) // 10
    last = sum(memory[-10:]) // 10
    drop = first - last
    note("剩余内存", drop < 64 * 1024, "开头 10 张平均 %s KB，最后 10 张平均 %s KB，最少 %s KB（%s）" % (
        num(first // 1024), num(last // 1024), num(min(memory) // 1024),
        "没有持续下降" if drop < 64 * 1024 else "下降了 " + num(drop // 1024) + " KB"))


def check_size(good):
    if not good:
        note("照片大小", None, "没有照片")
        return
    small = []
    unknown = []
    parts = []
    for address in sorted(set([a for _, a, _ in good])):
        mine = [s for _, a, s in good if a == address]
        size = median([s["size"] for s in mine])
        width = median([s["width"] for s in mine])
        height = median([s["height"] for s in mine])
        if not width or not height:
            unknown.append(address)
            parts.append("%s 宽高读不到、%s 字节" % (address, num(size)))
            if size < SMALL_BYTES:
                small.append(address)
            continue
        parts.append("%s %d×%d、%s 字节" % (address, width, height, num(size)))
        if size < SMALL_BYTES or not (2400 <= width <= 2720 and 1350 <= height <= 1560):
            small.append(address)
    text = "典型：" + "；".join(parts)
    if small:
        text += "。照片偏小：" + "、".join(small) + " 在相机网页里把抓图设成 400 万像素、画质中档，再跑一次"
    if unknown:
        text += ("。宽高读不到：" + "、".join(unknown)
                 + "（照片开头 64KB 里没找到尺寸段，照样能传，平台会自己算）")
    note("照片大小", not small, text)


def check_sha(store, good):
    import binascii
    import hashlib
    saved = [s for _, _, s in good if s.get("photo_id")]
    if not saved:
        note("边收边写卡、边算指纹", None, "没有存到卡上的照片")
        return
    step = max(1, len(saved) // SHA_SAMPLES)
    picked = [saved[i] for i in range(0, len(saved), step)][:SHA_SAMPLES]
    same = 0
    lines = []
    for shot in picked:
        digest = hashlib.sha256()
        with store.open_photo(shot["photo_id"]) as handle:
            while True:
                chunk = handle.read(4096)
                if not chunk:
                    break
                digest.update(chunk)
        if binascii.hexlify(digest.digest()).decode() == shot["sha256"]:
            same += 1
        lines.append(shot["sha256"] + "  q/" + shot["photo_id"] + ".jpg\n")
    with open(store._path("sha256.txt"), "w") as handle:
        for line in lines:
            handle.write(line)
    note("边收边写卡、边算指纹", same == len(picked),
         "抽 %d 张在盒子上复算，%d 张一致。电脑上复算：卡插 Mac，"
         "cd 到卡里的 camcheck 文件夹，运行 shasum -a 256 -c sha256.txt" % (len(picked), same))


PROBE_ITEM = "相机不卡读数循环（脚本自测）"


def check_probe(probe):
    if probe is None:
        note(PROBE_ITEM, None, "PROBE_BUS=0，没测" if not PROBE_BUS else "485 打不开，没测")
        return
    ran = time.ticks_diff(time.ticks_ms(), probe.started) // 1000
    if probe.reads < 2 and probe.fails == 0:
        note(PROBE_ITEM, None, "拍照只跑了 %d 秒，探头读到 %d 次，不够判断：把 PHOTOS 调大再跑" % (
            ran, probe.reads))
        return
    if probe.reads < 2:
        note(PROBE_ITEM, False, "探头只读到 %d 次、失败 %d 次：查接线、地址 %d、波特率 %d" % (
            probe.reads, probe.fails, PROBE_ADDRESS, PROBE_BAUD))
        return
    longest = max(probe.gaps)
    limit = PROBE_EVERY_S * 1000 + 1000
    note(PROBE_ITEM, longest <= limit,
         "脚本自己的循环里边拍照边读，读到 %d 次、失败 %d 次，最长间隔 %.1f 秒（要 ≤ %d 秒）。"
         "这不是正式调度；正式程序的探头间隔在上传联调时看平台读数" % (
             probe.reads, probe.fails, longest / 1000, limit // 1000))


# ---- 第 5 步：连不通的相机卡多久 ----

CONNECT_LIMIT_MS = 3500  # 连相机最多 3 秒，多给 0.5 秒余量


def check_unreachable(dahua, settings):
    if not UNREACHABLE_TEST:
        note("连不通的相机", None, "顶部 UNREACHABLE_TEST 没填，没测")
        return
    title("5. 连不通的相机（" + UNREACHABLE_TEST + "）")
    job = dahua.Snapshot(UNREACHABLE_TEST, settings["user"], settings["password"], MemorySink(), time)
    longest = 0
    result = None
    while result is None:
        begin = time.ticks_ms()
        result = job.step(STEP_MS)
        spent = time.ticks_diff(time.ticks_ms(), begin)
        if spent > longest:
            longest = spent
    ok = longest <= CONNECT_LIMIT_MS
    note("连不通的相机", ok, "取图结果 %s；连不通的相机一小步最长 %s 毫秒%s" % (
        result[1] if result[0] == "FAIL" else "居然拿到了（这个地址有设备，换一个没人用的）",
        num(longest), "" if ok else "，不合格：固件不守 connect 超时"))


# ---- 第 6 步：正式程序的拍照状态机拍一轮 ----

WORKER_ITEM = "正式程序拍一轮（不连平台）"


class OfflineRuntime:
    """给 CameraWorker 的最小 runtime：刚对过时、不算联网（不取清单、不上传）。"""

    def __init__(self, wlan):
        self.clock = time
        self.wlan = wlan
        self.network_connected = False
        self.last_sync_ms = time.ticks_ms()
        self.sync_due_ms = None


def check_worker(worker, store_module, lan, settings, probe, card_ok):
    title("6. 正式程序的拍照状态机拍一轮（不连平台）")
    if not RUN_WORKER:
        note(WORKER_ITEM, None, "顶部 RUN_WORKER = False，没测")
        return
    if not card_ok:
        note(WORKER_ITEM, None, "卡用不了，没测")
        return
    if settings["dome_relay"]:
        note(WORKER_ITEM, None, "设置里 dome_relay=true，没测")
        return
    import network
    root = CHECK_ROOT + "/worker"
    plan_path = CHECK_ROOT + "/plan.json"
    try:
        try:  # noqa: SIM105 - 盒子上没有 contextlib
            os.mkdir(CHECK_ROOT)
        except OSError:
            pass
        store = store_module.CardStore(root=root)
        store.recover()
        for name in store._list(store._path("q")):
            store._remove(store._path("q", name))
        cameras = [{"slot_no": i + 1, "kind": "BULLET", "lan_address": a, "presets": []}
                   for i, a in enumerate(BULLETS)]
        cameras.append({"slot_no": DOME_NO, "kind": "PTZ", "lan_address": DOME,
                        "presets": list(DOME_PRESETS)})
        with open(plan_path, "w") as handle:
            handle.write(json.dumps({"plan_version": "check", "cameras": cameras,
                                     "schedule": {"capture_hours": list(range(24))}}))
        runtime = OfflineRuntime(network.WLAN(network.STA_IF))
        wall = worker.WallClock(runtime, time)
        state = store_module.empty_state()
        state["clock_set_day"] = "%04d%02d%02d" % worker.beijing(wall.now_ms() // 1000)[:3]  # 不给相机对时
        store.save_state(state)
    except Exception as error:
        note(WORKER_ITEM, False, "准备出错：" + why(error))
        return
    worker.LAST_MINUTE = 60  # 检查时几点都拍；只改这次 F5 里的模块，正式程序不受影响

    def free_bytes():
        info = os.statvfs("/sd")
        return info[0] * info[4]

    parts = {"store": store, "lan": lan, "relay": None, "mount": lambda: "OK", "free_bytes": free_bytes,
             "uplink": None, "plan_path": plan_path, "os": os}
    cam = worker.CameraWorker(runtime, settings, parts, wall)
    cam.set_clocks = False  # 不给相机对时（2.5.3 起看它，更早的程序看 clock_set_day）
    begin = time.ticks_ms()
    started = False
    while time.ticks_diff(time.ticks_ms(), begin) < 180000:
        cam.step()
        if probe is not None:
            try:
                probe.poll()
            except Exception:
                probe.fails += 1
        if cam.phase != worker.IDLE:
            started = True
        elif started or time.ticks_diff(time.ticks_ms(), begin) > 10000:
            break
        time.sleep_ms(100)
    status = cam.status()
    views = len(BULLETS) + len(DOME_PRESETS)
    failed = ", ".join(["相机 %s 预置位 %s %s" % (f["camera_no"], f["preset"], f["reason"])
                        for f in cam.state.get("failures") or []])
    text = "拍到 %d/%d 张；最长一小步 max_step_ms = %s 毫秒" % (status["pending"], views,
                                                     num(status["max_step_ms"]))
    if status["max_step_ms"] > 1000:
        text += "（超过 1 秒：记下来，正式程序里探头间隔会被拉长这么多）"
    if failed:
        text += "；没拍到：" + failed
    if not started:
        text += "；没开拍，最后的错误 " + str(status["last_error"])
    elif cam.phase != worker.IDLE:
        text += "；3 分钟没拍完，停在 " + cam.phase
    note(WORKER_ITEM, status["pending"] == views, text)


# ---- 小结 ----


def summary(settings, good, cfg, hw):
    title("小结")
    for item, ok, text in RESULTS:
        mark = "通过" if ok is True else ("没通过" if ok is False else "跳过")
        print("  " + mark + "  " + item + "：" + text)
    title("上传联调（第 4 步）要用的")
    views = len(BULLETS) + len(DOME_PRESETS)
    print("  后台要登记：枪机 %d 台（%s），球机 1 台（%s），球机视角 = 预置位 %s → 每轮应到 %d 张" % (
        len(BULLETS), "、".join(BULLETS), DOME, "、".join([str(p) for p in DOME_PRESETS]), views))
    if good:
        print("  照片典型 %s 字节；取一张平均 %s ms" % (
            num(median([s["size"] for _, _, s in good])),
            num(sum([s["ms"] for _, _, s in good]) // len(good))))
    key = getattr(cfg, "CONTROL_KEY_HEX", None)
    has_key = type(key) is str and len(key) == 64
    print("  设备钥匙：" + ("有（不显示）" if has_key else "没找到，先装好 device_config.py"))
    print("  TF 卡 slot：" + str(hw.SD_SLOT) + "；设置 dome_relay=" + str(settings["dome_relay"]).lower())
    print("  正式程序的探头间隔：冷重启后，一轮拍照期间看平台上探头读数间隔，最长 ≤ 31 秒")
    print("  改过相机设置要冷重启才生效：后台“相机设置”写完会自己重启；Thonny 按 F5 不算")
    print("  检查完按复位键或拔插电，让正式程序跑起来。卡上 " + CHECK_ROOT + " 是检查用的照片，可以删掉")


def main_check():
    print("果园摄像头 第 1B 期 实物检查（不连平台、不显示密码）")
    title("0. 程序和设置")
    cfg = device_config()
    path = find_slot(cfg)
    if path is None:
        if MODULE_DIR:
            note("程序槽", False, "没找到程序槽：在顶部 APP_SLOT 填 A / B")
        else:
            note("程序槽", False, "没找到装了相机模块的程序槽：照文件开头做法一用 MODULE_DIR，"
                 "或装本期 ED2 程序包，或在顶部 APP_SLOT 填 A / B")
        return
    if MODULE_DIR and not exists(MODULE_DIR + "/camera_worker.py"):
        note("相机文件", False, MODULE_DIR + " 里没有 camera_worker.py："
             "照文件开头做法一把 6 个文件复制进去")
        return
    try:
        hw, dahua, store_module, worker = load_modules(path)
    except Exception as error:
        note("程序槽", False, (MODULE_DIR or path) + " 里的相机模块导入出错：" + why(error))
        return
    note("程序槽", True, path + ("；相机文件来自 " + MODULE_DIR if MODULE_DIR else ""))
    settings = read_settings(worker)
    if settings is None:
        return
    card_ok = check_card(hw)
    lan = open_lan(hw, settings, cfg)
    if lan is None:
        note(PROBE_ITEM, None, "网口没开、没拍照，不测")
        summary(settings, [], cfg, hw)
        return
    try:
        store = fresh_store(store_module, card_ok)
    except Exception as error:
        print("  卡上建 " + CHECK_ROOT + " 出错：" + why(error) + "，照片只在内存里算，不存")
        store = None
    probe = open_probe()
    cams = Cameras(dahua, store, settings, probe)
    check_dome(cams, settings)
    good = check_run(cams, store)
    check_unreachable(dahua, settings)
    check_worker(worker, store_module, lan, settings, probe, card_ok)
    check_probe(probe)
    summary(settings, good, cfg, hw)


main_check()
