# 果园摄像头 第 1B 期 上传联调（装相机的 ED2 上用；不用 TF 卡，连正式平台）
# 用正式程序的拍照状态机（camera_worker）和正式上传（camera_uplink）跑一轮：
#   从平台取相机清单 → 当前这个小时立刻算到点 → 拍 → 领上传单 → 传照片。照片传到正式平台，删不掉。
# 先在后台把测试地块、相机、视角、拍照计划设好
# （见仓库 .superpowers/sdd/…/upload-test-report.md“后台要先做的”）。
# 用法（和 camera_1b_check.py 做法一相同，现场盒子仍跑已发布的 2.2.0-ed2）：
#   1. 盒子上 /camtest 里放仓库 firmware/ed1_v2/ 的 6 个文件（最好重新复制一次最新的）：
#      camera_dahua.py、camera_hw.py、camera_store.py、camera_uplink.py、camera_worker.py、net_link.py
#   2. 盒子上已有 /camera_settings.json（相机密码，检查脚本那一步写好的）。
#   3. Thonny 打开本文件，按 F5。最多跑 6 分钟。
#   4. 复制全部输出发回来，然后按盒子复位键（或拔插电），回到正式程序。
# 照片先存在盒子内部闪存 /camup/（不是 TF 卡），传完就删；没传完的留着，下次按 F5 先补传。
# 本脚本不打印任何密码、钥匙、签名、上传通行证；WiFi、盒子编号、设备钥匙都用盒子里存好的。
# ruff: noqa: E402, UP031 - 开关放在最前面给人改；盒子上用 % 格式最省事

# ---- 开关（一般不用改）----
APP_SLOT = ""  # 留空：自动找当前程序槽；找不到时填 "A" 或 "B"
MODULE_DIR = "/camtest"  # 上面 6 个文件从这个文件夹取；空串 = 用已装程序包里的
UPLOAD_ROOT = "/camup"  # 内部闪存上放照片的目录（正式程序用 /sd/cam，互不相干）
RUN_MINUTES = 6  # 最多跑几分钟

import gc
import os
import sys
import time

MIN_FLASH = 1500 * 1024  # 内部闪存剩余少于这个就不跑：闪存里还有盒子的设置和读数队列
FLASH_RESERVE = 512 * 1024  # 拍照时至少给盒子留这么多
PHOTO_ROOM = 300 * 1024  # 按每张一般占这么多算一轮够不够
PHOTO_CAP = 1000 * 1000  # 本次 F5 里单张最大字节数（正式程序是 3MB）；超了这张不传
RESYNC_EVERY_MS = 60000  # 重新对时最多每分钟一次（每次最长卡 30 秒）
PLAN_WAIT_MS = 30000  # 这么久还没取到清单就停
START_WAIT_MS = 20000  # 取到清单后这么久还没开拍就停
LOOP_MS = 100  # 和正式程序主循环一样每圈睡 100 毫秒
RESULTS = []

ADMIN_STEPS = (
    "  后台要先做（都在后台 → 基地页最下面“摄像头”，在“地块”里选测试地块）：\n"
    "    1. 在这台盒子所在的基地里另建一块测试地块（类型是地块；视角只能对着和相机同一基地的地块）\n"
    "    2. “相机”里登记相机：盒子选这台、相机编号、类型（枪机/球机）、型号、局域网地址（192.168.50.x）\n"
    "    3. “视角”里给每台要拍的相机加一个视角（全景，名称随便）；球机要填预置位，球机里没存预置位就先不加\n"
    "    4. “拍照计划”：几点拍勾测试的那个小时即可（平台收图不看它）；交给 AI 的轮次一个都不选\n"
    "  照片要在相机登记之后拍（否则平台回 UNKNOWN_CAMERA）；视角最好在测试那个整点之前加好\n"
    "  （否则这一轮“应到 0 张”，照片照收，但“今天各轮次”里不显示）。相机、视角都设好后再按 F5。"
)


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


def mem_free():
    gc.collect()
    return gc.mem_free() if hasattr(gc, "mem_free") else 0


# ---- 第 0 步：程序槽、相机模块、设置（照 camera_1b_check.py）----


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
        print("  读程序槽状态出错（" + why(error) + "），改为看哪个槽里有程序")
    need = "/application.py" if MODULE_DIR else "/camera_worker.py"
    if path is None or not exists(path + need):
        path = None
        for name in ("A", "B", "candidate"):
            if exists(root + "/apps/" + name + need):
                path = root + "/apps/" + name
                break
    return path


def find_slot_any(cfg):
    root = getattr(cfg, "APP_ROOT", "/ed1").rstrip("/")
    return any(exists(root + "/apps/" + name + "/application.py") for name in ("A", "B", "candidate"))


CAMERA_MODULES = ("camera_hw", "camera_dahua", "camera_store", "camera_uplink", "camera_worker")


def load_modules(path):
    for folder in (path, MODULE_DIR):
        while folder and folder in sys.path:
            sys.path.remove(folder)
    sys.path.insert(0, path)
    if MODULE_DIR:
        sys.path.insert(0, MODULE_DIR)  # 排在程序槽前面：相机文件从这里取
    for name in CAMERA_MODULES + ("net_link", "network_runtime", "control_runtime"):
        sys.modules.pop(name, None)
    import camera_dahua
    import camera_hw
    import camera_store
    import camera_uplink
    import camera_worker
    for module in (camera_dahua, camera_hw, camera_store, camera_uplink, camera_worker):
        print("  " + module.__name__ + " 来自 " + str(getattr(module, "__file__", "（看不到路径）")))
    return camera_hw, camera_store, camera_worker


def read_settings(worker):
    try:
        with open("/camera_settings.json", "rb") as handle:
            raw = handle.read()
    except OSError:
        note("相机设置", False, "盒子上没有 /camera_settings.json："
             "先照 camera_1b_check.py 开头做法一第 2 步写好")
        return None
    try:
        settings = worker.load_settings(raw)
    except Exception as error:
        note("相机设置", False, "文件不合格（" + why(error) + "）：照 camera_settings.example.json 的格式重写"
             "（密码 8–32 位英文、数字、符号）")
        return None
    note("相机设置", True, "用户名 " + settings["user"] + "，密码已设（不显示），网口地址 "
         + settings["lan_address"] + "，等对焦 " + str(settings["preset_wait_s"]) + " 秒")
    return settings


def check_identity(cfg):
    """只看有没有，不显示内容。"""
    key = getattr(cfg, "CONTROL_KEY_HEX", None)
    good_key = type(key) is str and len(key) == 64 and all(c in "0123456789abcdefABCDEF" for c in key)
    node = getattr(cfg, "NODE_ID", None)
    if getattr(cfg, "UPLOAD_ENABLED", None) is not True:
        note("盒子身份", False, "device_config 里 UPLOAD_ENABLED 不是 True：这台盒子还没开通上传")
        return False
    if not good_key or type(node) is not str or not node:
        note("盒子身份", False, "device_config 里没有设备钥匙或盒子编号：先装好 device_config.py")
        return False
    note("盒子身份", True, "盒子编号、设备钥匙都有（不显示）；上传专用钥匙由设备钥匙现算，和正式程序一样")
    return True


# ---- 第 1、2 步：WiFi、对时、网口 ----

_NOT_USED = object()  # 不读 MQTT 身份：联调只连收图服务，不连 MQTT


def build_runtime(cfg):
    import network_runtime
    try:
        return network_runtime.Runtime(cfg, credential_store=_NOT_USED)
    except TypeError:  # 旧版 Runtime 没有这个参数
        return network_runtime.Runtime(cfg)


def connect(cfg, worker):
    title("1. 连 WiFi、对网络时间（和正式程序同一个 network_runtime）")
    try:
        runtime = build_runtime(cfg)
        print("  连 WiFi、对时（用盒子里存好的 WiFi，最多等 20 多秒）……")
        runtime.prepare()
    except Exception as error:
        note("WiFi 和对时", False, "建网络出错：" + why(error))
        return None
    if not runtime.network_connected:
        note("WiFi 和对时", False, "WiFi 没连上：查盒子里的 WiFi 设置和信号")
        return None
    if runtime.last_sync_ms is None:
        note("WiFi 和对时", False, "WiFi 连上了但网络时间没对上（阿里云和 pool.ntp.org 都没回）："
             "没对上时间不拍、不传")
        return None
    now = worker.beijing(worker.WallClock(runtime, runtime.clock).now_ms() // 1000)
    note("WiFi 和对时", True, "WiFi 地址 %s；北京时间 %04d-%02d-%02d %02d:%02d:%02d" % (
        (runtime.wlan.ifconfig()[0],) + tuple(now[:6])))
    return runtime


def lan_link(hw, wlan):
    """网口的 open 要的参数：新程序收 net_link 的 WifiLink，旧程序直接收 wlan。"""
    if not hasattr(hw.Lan, "keep_default"):
        return wlan
    from net_link import WifiLink
    return WifiLink(None, time, wlan)


def open_lan(hw, lan, runtime, settings):
    title("2. 网口")
    code = lan.open(lan_link(hw, runtime.wlan))
    begin = time.ticks_ms()
    while code == "NO_LINK" and time.ticks_diff(time.ticks_ms(), begin) < hw.LINK_WAIT_MS:
        time.sleep_ms(200)
        code = "UP" if lan.linked() else "NO_LINK"
    if code == "UP":
        note("网口", True, settings["lan_address"] + " 已接通；默认出口仍是 WiFi")
        return True
    if code == "NO_LINK":
        note("网口", False, "开了但 10 秒内网线没接通：查盒子到交换机的网线和交换机电源"
             "（照样往下跑，拍不到会记原因）")
        return True
    note("网口", False, code + ("（WiFi 和网口同网段，改网口地址）" if code == "LAN_SUBNET_CLASH" else ""))
    return False


# ---- 记下每一步的结果（不碰通行证、签名）----


class _RecordedSocket:
    """包一层相机 socket：记下连哪台、转哪个预置位、相机回答的第一行。别的原样转交。"""

    def __init__(self, real, owner):
        self._real = real
        self._owner = owner
        self._entry = {"address": None, "preset": None, "status": None}
        self._head = b""

    def settimeout(self, value):
        return self._real.settimeout(value)

    def connect(self, address):
        self._entry["address"] = address[0]
        self._owner.add(self._entry)
        return self._real.connect(address)

    def sendall(self, data):
        line = bytes(data[:200]).split(b"\r\n")[0]  # 只看请求行；认证头里也没有密码
        if b"GotoPreset" in line and b"&arg2=" in line:
            try:  # noqa: SIM105 - 盒子上没有 contextlib
                self._entry["preset"] = int(line.split(b"&arg2=")[1].split(b"&")[0].decode())
            except Exception:  # noqa: S110 - 认不出就不记
                pass
        return self._real.sendall(data)

    def recv(self, size):
        part = self._real.recv(size)
        if self._entry["status"] is None and part:
            self._head = (self._head + part)[:256]
            end = self._head.find(b"\r\n")
            if end >= 0 or len(self._head) >= 256:
                line = self._head[:end] if end >= 0 else self._head
                try:
                    self._entry["status"] = line.decode()
                except Exception:
                    self._entry["status"] = repr(line)
        return part

    def close(self):
        return self._real.close()


class StatusSocket:
    """当作 socket 模块交给相机请求：留最近 40 次连接的（地址、预置位、回答第一行）。"""

    def __init__(self, inner=None):
        if inner is None:
            import socket as inner
        self._inner = inner
        self.entries = []

    def add(self, entry):
        self.entries.append(entry)
        if len(self.entries) > 40:
            self.entries.pop(0)

    def socket(self, *args):
        return _RecordedSocket(self._inner.socket(*args), self)

    def last_preset(self, address, preset):
        for entry in reversed(self.entries):
            if entry["address"] == address and entry["preset"] == preset:
                return entry["status"]
        return None


class _PutRecorder:
    def __init__(self, job, owner, sha):
        self.job = job
        self.owner = owner
        self.sha = sha

    @property
    def code(self):
        return self.job.code

    def abort(self):
        self.job.abort()

    def step(self, read_chunk, budget_ms):
        result = self.job.step(read_chunk, budget_ms)
        if result is not None:
            self.owner.put_done(self.sha, result, self.job.code)
        return result


class Recorder:
    """包住真 Uplink：记下清单、领单结果、每张 PUT 的结果。通行证、签名不记不打。"""

    def __init__(self, uplink, refused, classify):
        self.uplink = uplink
        self.refused = refused
        self.classify = classify
        self.plan_state = None  # None 还没取；"OK"；("REFUSED", status, reason, code)
        self.plan_hour = None  # 取到清单那一刻的北京时间小时
        self.claims = {}  # sha256 → 领单结果文字
        self.puts = {}  # sha256 → PUT 结果文字
        self.ok = []  # 传上了的 sha256
        self.uploads = {}  # upload_id → sha256
        self.failures_sent = []
        self.refusals = []  # (哪一步, status, reason, code)
        self.fatal = None  # 再等也没用的拒绝

    def _refused(self, step, error):
        self.refusals.append((step, error.status, error.reason, error.code))
        if error.status == 403 or (error.status == 503 and error.reason == "NOT_READY") or (
            error.status == 401 and self.classify(error.status, error.reason) == "LATER"
        ):
            self.fatal = (step, error.status, error.reason)

    def plan(self):
        try:
            plan = self.uplink.plan()
        except self.refused as error:
            self.plan_state = ("REFUSED", error.status, error.reason, error.code)
            self._refused("取清单", error)
            raise
        self.plan_state = "OK"
        return plan

    def claim(self, items, failures):
        try:
            answer = self.uplink.claim(items, failures)
        except self.refused as error:
            self._refused("领单", error)
            text = "领单被拒 " + refusal_text(error.status, error.reason, error.code)
            for item in items:
                self.claims[item.get("sha256")] = text
            raise
        self.failures_sent.extend(failures)
        results = answer.get("items") if type(answer) is dict else None
        if type(results) is list and len(results) == len(items):
            for item, result in zip(items, results):  # noqa: B905 - 盒子上的 zip 没有 strict
                sha = item.get("sha256")
                state = result.get("state") if type(result) is dict else None
                if state == "UPLOAD":
                    self.uploads[result.get("upload_id")] = sha
                    self.claims[sha] = "领到上传单"
                elif state == "DONE":
                    self.claims[sha] = "平台已有这张（DONE），不用再传"
                    self.ok.append(sha)
                elif state == "REJECTED":
                    reason = result.get("reason")
                    self.claims[sha] = "被拒 " + str(reason) + "：" + advice(None, reason)
                else:
                    self.claims[sha] = "看不懂的回答"
        return answer

    def start_put(self, upload_id, grant, size):
        return _PutRecorder(self.uplink.start_put(upload_id, grant, size), self, self.uploads.get(upload_id))

    def put_done(self, sha, result, code):
        status, reason = result
        if status in (200, 204):
            self.puts[sha] = "传上了（%d）" % status
            if sha not in self.ok:
                self.ok.append(sha)
            return
        error = self.refused(status, reason, code)
        self._refused("传照片", error)
        self.puts[sha] = "没传上 " + refusal_text(status, reason, code)


ACTIONS = {
    "CONTENT": "照片内容和领单时说的不一样，这张作废重领（最多 3 次）",
    "SPLIT": "整批不合格，拆成一张一张重发",
    "RECLAIM": "通行证失效，重新领单",
    "RESYNC": "签名过期（盒子时间不对），重新对时后再发",
    "RESIGN": "随机数问题，换一个立刻重发",
    "LATER": "照片留着，1 分钟起退避再试",
}

ADVICE = {
    "GATEWAY_NOT_IN_SERVICE": "平台不收这台盒子的图：后台还没给这台盒子登记在用的相机；"
                              "或盒子、基地、公司不是在用；或服务器上没有这台盒子的上传钥匙（要我们在服务器上查）",
    "BAD_SIGNATURE": "签名不对：盒子的设备钥匙或编号和服务器上的对不上，要我们在服务器上核对，盒子不用改",
    "SIGNATURE_EXPIRED": "盒子时间和平台差太多，重新对时后再跑",
    "BAD_NONCE": "随机数不合格（盒子会换一个重发）",
    "NONCE_REPLAYED": "随机数用过（盒子会换一个重发）",
    "NOT_READY": "平台还没给这家公司配后台任务账号（建照片记录要用），后台设不了，要我们在服务器上处理",
    "UNAVAILABLE": "平台暂时收不了（磁盘或数据库），过一会儿再跑",
    "VALIDATION_FAILED": "请求内容不合格（盒子会拆开单张重发）",
    "GRANT_INVALID": "通行证失效（盒子会重新领单）",
    "UNKNOWN_CAMERA": "后台没有这个编号的在用相机：相机编号要和清单一致；相机要在拍照之前登记",
    "UNKNOWN_VIEW": "这台相机（球机是这个预置位）没有启用的视角：在后台“视角”里加上或启用",
    "BAD_ROUND": "拍摄时间不在轮次整点后 1 小时内（多半是跨了整点）：过了整点再按一次 F5",
    "BAD_TIME": "照片时间和平台差太多：盒子时间不对",
    "TOO_LARGE": "照片超过 3MB",
    "SIZE_MISMATCH": "照片字节数和领单时说的不一样",
    "SHA256_MISMATCH": "照片指纹和领单时说的不一样",
    "NOT_JPEG": "平台认不出是 JPEG",
}


def advice(status, reason):
    if reason in ADVICE:
        return ADVICE[reason]
    if status == 403:
        return ADVICE["GATEWAY_NOT_IN_SERVICE"]
    if status == 404:
        return "平台没有这个地址（收图服务没放行或路径不对），要我们在服务器上查"
    if status and status >= 500:
        return "平台出错或暂时不可用，过一会儿再跑"
    return "见上"


def refusal_text(status, reason, code):
    if not status:
        if code in (None, "HTTP_CONNECTION_LOST", "HTTP_DNS_FAILED", "HTTP_TIMEOUT"):
            return "没连上平台（" + str(code or "网络错误") + "）：查 WiFi，照片留着下次补传"
        return "盒子或平台的回答不对（" + str(code) + "）：把输出发回来"
    from_box = ACTIONS.get(_classify(status, reason) if _classify is not None else "LATER", "")
    return "HTTP %d，原因码 %s（%s）；盒子怎么办：%s" % (
        status, reason or "没有", advice(status, reason), from_box)


_classify = None  # camera_uplink.classify，run_session 里填上


# ---- 内部闪存上的照片目录 ----


def flash_needed(views):
    """开跑前要的闪存：和每张开拍前的检查（PHOTO_CAP + FLASH_RESERVE）同一个口径，再加这一轮每张一般占的。"""
    return PHOTO_CAP + FLASH_RESERVE + views * PHOTO_ROOM


def flash_free(os_module, path="/"):
    info = os_module.statvfs(path)
    return info[0] * info[4]


def make_store(store_module, root, os_module):
    """CardStore 放在内部闪存的 root 下；每拍好一张记下来（相机号、预置位、字节数、宽高、指纹）。
    只在这个对象上换掉 begin_photo / commit（闭包，不建子类），CardStore 本身不改。"""
    store = store_module.CardStore(root=root, os_module=os_module)
    store.shots = []
    store.too_large = []  # (相机号, 预置位, 轮次)：照片超过 PHOTO_CAP、没拍到的视角
    plain_begin = store.begin_photo

    def begin_photo():
        if flash_free(os_module) < PHOTO_CAP + FLASH_RESERVE:  # 不让一张照片把闪存写满
            raise store_module._card_error("CARD_FULL")
        writer = plain_begin()
        plain_commit = writer.commit

        def commit(meta):
            photo_id = plain_commit(meta)
            info = store._read_json(store._q(photo_id, ".json")) or {}
            store.shots.append({"camera_no": meta.get("camera_no"), "preset": meta.get("preset"),
                                "round_at": meta.get("round_at"), "photo_id": photo_id,
                                "byte_size": info.get("byte_size"), "sha256": info.get("sha256"),
                                "width": meta.get("width"), "height": meta.get("height")})
            return photo_id

        writer.commit = commit
        return writer

    store.begin_photo = begin_photo
    return store


def cleanup(store, os_module):
    """删掉已传完的（done/ 下）和写了一半的（tmp/ 下）；没传完的（q/ 下）留着。回 (删了几张, 留下几张)。"""
    removed = 0
    done = store._path("done")
    for day in store._list(done):
        folder = done + "/" + day
        for name in store._list(folder):
            store._remove(folder + "/" + name)
            removed += 1
        try:  # noqa: SIM105 - 盒子上没有 contextlib
            os_module.rmdir(folder)
        except OSError:
            pass
    for name in store._list(store._path("tmp")):
        store._remove(store._path("tmp", name))
    return removed, len(store.pending(1000))


# ---- 第 3 步起：真拍照状态机 + 真上传 ----


def _count_views(plan):
    return sum(1 if c["kind"] == "BULLET" else len(c["presets"]) for c in plan["cameras"])


def _print_plan(plan, hour):
    cameras = plan["cameras"]
    schedule = plan.get("schedule") or {}
    capture = schedule.get("capture_hours") or []
    ai = schedule.get("ai_hours") or []
    print("  清单里 %d 台相机、%d 个视角；几点拍 %s；交给 AI 的轮次 %s" % (
        len(cameras), _count_views(plan), capture, ai))
    for camera in sorted(cameras, key=lambda c: c["slot_no"]):
        kind = "枪机" if camera["kind"] == "BULLET" else "球机"
        presets = "、".join([str(p) for p in camera["presets"]])
        extra = "" if camera["kind"] == "BULLET" else "，预置位 " + presets
        print("    %d号 %s %s%s" % (camera["slot_no"], kind, camera["lan_address"], extra))
    if hour not in capture:
        print("  现在 %d 点不在“几点拍”里：本脚本照样让这个小时立刻算到点；"
              "平台收图不看“几点拍”，不会因此拒绝" % hour)
    if hour in ai:
        print("  现在 %d 点在“交给 AI 的轮次”里：平台会把这一轮标成 AI 轮次"
              "（第 1 期只是标记，没有 AI 分析）" % hour)


def _left(cam):
    return bool(cam.queue) or cam.put is not None or cam.pending_count > 0 or bool(cam.state.get("failures"))


def drive(cam, worker, runtime, recorder, os_module, limit_ms, resync, hour):
    """主循环：每圈 step 一次再睡 100 毫秒。回结束原因。"""
    clock = runtime.clock
    begin = clock.ticks_ms()
    plan_at = None
    started = False
    resynced = None
    while True:
        now = clock.ticks_ms()
        if clock.ticks_diff(now, begin) >= limit_ms:
            return "TIME"
        due = runtime.sync_due_ms
        if (resync is not None and due is not None and clock.ticks_diff(now, due) >= 0
                and (resynced is None or clock.ticks_diff(now, resynced) >= RESYNC_EVERY_MS)):
            resynced = now
            resync()  # 平台说签名过期时 worker 会把对时提前
        cam.step()
        if plan_at is None and recorder.plan_state is not None:
            plan_at = clock.ticks_ms()
            recorder.plan_hour = cam._beijing_now()[3]  # 取到清单那一刻是几点（判断是不是已过整点）
            if recorder.plan_state != "OK":
                return "PLAN_REFUSED"
            if cam.plan is None:
                return "PLAN_INVALID"
            _print_plan(cam.plan, hour)
            views = _count_views(cam.plan)
            if not views:
                return "NO_VIEWS"
            if flash_free(os_module) < flash_needed(views):
                return "NO_SPACE_FOR_VIEWS"
        if cam.phase != worker.IDLE or cam.state.get("round_done"):
            started = True  # 一轮在拍，或已拍完（开跑前清掉了 round_done）
        if plan_at is None:
            if clock.ticks_diff(clock.ticks_ms(), begin) > PLAN_WAIT_MS:
                return "NO_PLAN"
        else:
            if recorder.fatal is not None and cam.phase == worker.IDLE:
                return "REFUSED"
            if started and cam.phase == worker.IDLE and not _left(cam):
                return "DONE"
            if not started and clock.ticks_diff(clock.ticks_ms(), plan_at) > START_WAIT_MS:
                return "NOT_STARTED"
        clock.sleep_ms(LOOP_MS)


def _view_report(cam, worker, recorder, store, sockets, round_at):
    """每个视角拍没拍到、每张传没传上。回 (拍到几张, 传上几张, 应拍几张)。"""
    targets = worker._targets(cam.plan)
    failures = [f for f in recorder.failures_sent + list(cam.state.get("failures") or [])
                if f.get("round_at") == round_at]
    shot_count = 0
    sent_count = 0
    for camera_no, preset, address in targets:
        label = "%d号%s" % (camera_no, "" if preset is None else " 预置位 %d" % preset)
        shots = [s for s in store.shots
                 if s["camera_no"] == camera_no and s["preset"] == preset and s["round_at"] == round_at]
        if shots:
            shot = shots[-1]
            shot_count += 1
            sha = shot["sha256"]
            sent = sha in recorder.ok
            sent_count += 1 if sent else 0
            print("  %s：拍到 %s×%s，%s 字节；领单：%s；上传：%s" % (
                label, shot["width"], shot["height"], num(shot["byte_size"] or 0),
                recorder.claims.get(sha, "还没领"), recorder.puts.get(sha, "传上了" if sent else "还没传")))
            continue
        reasons = [f["reason"] for f in failures if f["camera_no"] == camera_no and f.get("preset") == preset]
        if reasons:
            text = "没拍到，原因码 " + reasons[-1]
            status = sockets.last_preset(address, preset) if preset is not None else None
            if status:
                text += "；转预置位时球机回：" + status
                if " 400" in status:
                    text += "（球机里多半没存这个预置位，先在球机网页里设好，或先不给球机加视角）"
            if _sent(recorder, camera_no, preset, round_at):
                text += "（已报给平台）"
            print("  %s：%s" % (label, text))
        else:
            big = (camera_no, preset, round_at) in store.too_large
            print("  %s：没拍到（%s）" % (label, "照片超过 %d 字节，这次不传" % PHOTO_CAP if big
                                       else "这一轮没轮到它，或跨了整点"))
    return shot_count, sent_count, len(targets)


def _sent(recorder, camera_no, preset, round_at):
    return any(f["camera_no"] == camera_no and f.get("preset") == preset and f.get("round_at") == round_at
               for f in recorder.failures_sent)


def run_session(worker, store_module, runtime, settings, parts, os_module=os, root=UPLOAD_ROOT,
                limit_ms=RUN_MINUTES * 60000, resync=None):
    """不用卡跑一轮：照片放内部闪存 root 下。parts 照 camera_worker._real_parts 的样子（uplink 是真 Uplink）。
    回一个小结 dict（主机测试用）。"""
    global _classify
    title("3. 内部闪存")
    free = flash_free(os_module)
    if free < MIN_FLASH:
        note("内部闪存", False, "只剩 %s KB，少于 %s KB 就不跑（闪存里还有盒子的设置和读数队列）："
             "在 Thonny 里删掉 %s 等不用的文件再按 F5" % (num(free // 1024), num(MIN_FLASH // 1024), root))
        return {"ended": "NO_SPACE"}
    note("内部闪存", True, "剩 %s KB；照片放 %s，传完就删" % (num(free // 1024), root))

    clock = runtime.clock
    wall = worker.WallClock(runtime, clock)
    store = make_store(store_module, root, os_module)
    plan_path = root + "/plan.json"
    dahua = sys.modules.get("camera_dahua")
    saved = (worker.LAST_MINUTE, worker.due_round, store_module.KEEP_FREE, store_module.MIN_FREE,
             getattr(dahua, "MAX_BYTES", None))
    original_due = worker.due_round
    first = [None]  # 这次 F5 拍的那一轮

    def due_now(utc_seconds, times, state):
        # 只在这次 F5 的模块里：开跑那个小时立刻算到点、整个小时都能拍；一次 F5 只拍一轮，
        # 跨过整点后哪怕新小时在“几点拍”里也不再开第二轮
        if first[0] is not None:
            return None
        round_at = original_due(utc_seconds, [start_hour[0] * 60], state)
        if round_at is not None and int(round_at[11:13]) == start_hour[0]:
            first[0] = round_at
            return round_at
        return None

    start_hour = [None]

    cam = None
    summary = {"ended": None}
    memory_before = mem_free()
    try:
        store.recover()
        state = store.load_state()
        today = worker.beijing(wall.now_ms() // 1000)
        start_hour[0] = today[3]
        # 每次 F5 都重拍这个小时；认证锁和还没报给平台的“没拍到”留着。今天已算对过相机时间，不给相机对时
        state.update({"round_at": None, "done_targets": [], "round_done": None,
                      "clock_set_day": "%04d%02d%02d" % today[:3]})
        store.save_state(state)
        try:  # noqa: SIM105 - 盒子上没有 contextlib
            os_module.remove(plan_path)  # 每次都从平台重取清单
        except OSError:
            pass
        left_over = len(store.pending(1000))
        if left_over:
            print("  上次没传完的照片 %d 张，这次先补传" % left_over)
        worker.LAST_MINUTE = 60
        worker.due_round = due_now
        store_module.KEEP_FREE = FLASH_RESERVE
        store_module.MIN_FREE = FLASH_RESERVE
        if dahua is not None:
            dahua.MAX_BYTES = PHOTO_CAP
        _classify = worker.classify
        recorder = Recorder(parts["uplink"], worker.Refused, worker.classify)
        sockets = StatusSocket(parts.get("socket"))
        mine = dict(parts)
        mine.update({"store": store, "mount": lambda: "OK", "free_bytes": lambda: flash_free(os_module),
                     "plan_path": plan_path, "os": os_module, "uplink": recorder,
                     "socket": sockets})
        cam = worker.CameraWorker(runtime, settings, mine, wall)
        cam.set_clocks = False  # 不给相机对时（2.5.3 起看它，更早的程序看 clock_set_day）
        plain_shot = cam._shot

        def shot(result):
            # 记下哪个视角因超过上限没拍到：报告按视角自己的结果说，不看全局的 last_error
            if result[0] != "OK" and result[1] == "TOO_LARGE":
                target = cam.round["remaining"][0]
                store.too_large.append((target[0], target[1], cam.round["round_at"]))
            plain_shot(result)

        cam._shot = shot  # 只换这个对象上的，CameraWorker 本身不改

        title("4. 正式程序拍一轮、传平台（最多 %d 分钟）" % (limit_ms // 60000))
        hour = today[3]
        if today[4] >= 54:
            print("  现在 %d:%02d，快到整点：跨了整点这一轮就停，可能只拍一半（一次 F5 只拍一轮）；"
                  "建议过了整点再按 F5" % (hour, today[4]))
        ended = drive(cam, worker, runtime, recorder, os_module, limit_ms, resync, hour)
        if ended == "NOT_STARTED" and first[0] is None and recorder.plan_hour not in (None, hour):
            ended = "HOUR_PASSED"  # :59 末尾开跑，取到清单时已过整点：一次 F5 只拍开跑那个小时
        summary["ended"] = ended
        _report(ended, cam, worker, recorder, store, sockets, os_module, summary)
    except Exception as error:
        summary["ended"] = summary["ended"] or "ERROR"
        note("上传联调", False, "脚本出错：" + why(error))
    finally:
        if cam is not None:
            try:
                cam._drop_put()  # 关掉正在传的照片文件
                if cam.round is not None:
                    cam._give_up_round()  # 删写了一半的照片
            except Exception:  # noqa: S110 - 收尾出错不能盖住上面的结果
                pass
        worker.LAST_MINUTE, worker.due_round, store_module.KEEP_FREE, store_module.MIN_FREE = saved[:4]
        if dahua is not None:
            dahua.MAX_BYTES = saved[4]
        try:
            removed, kept = cleanup(store, os_module)
            summary["removed"], summary["kept"] = removed, kept
            print("  内部闪存收尾：删掉已传完的 %d 张；没传完的留下 %d 张"
                  "（下次按 F5 先补传；不想要就删掉 %s）" % (removed, kept, root))
        except Exception as error:
            print("  内部闪存收尾出错：" + why(error) + "，可以在 Thonny 里手动删掉 " + root)
        print("  剩余内存：开始 %s KB，结束 %s KB" % (num(memory_before // 1024), num(mem_free() // 1024)))
    return summary


def _print_leftovers(recorder, store):
    """上次留下的照片补传了几张，以及每次被拒或没连上的原因。"""
    mine = [s["sha256"] for s in store.shots]
    older = [sha for sha in recorder.claims if sha not in mine]
    if older:
        done = len([sha for sha in older if sha in recorder.ok])
        print("  上次留下的照片补传：%d 张，传上 %d 张" % (len(older), done))
    for step, code, reason, box_code in recorder.refusals:
        print("  %s 被拒或没连上：%s" % (step, refusal_text(code, reason, box_code)))


def _report(ended, cam, worker, recorder, store, sockets, os_module, summary):
    status = cam.status()
    summary["max_step_ms"] = status["max_step_ms"]
    if ended == "PLAN_REFUSED":
        _, code, reason, box_code = recorder.plan_state
        note("取相机清单", False, refusal_text(code, reason, box_code))
        if code == 403:
            print(ADMIN_STEPS)
        return
    if ended == "NO_PLAN":
        note("取相机清单", False, "30 秒没取到清单（最后的错误 %s）：查 WiFi、盒子时间"
             % status["last_error"])
        return
    if ended == "PLAN_INVALID":
        note("取相机清单", False, "平台回的清单盒子看不懂（%s）：把输出发回来" % status["last_error"])
        return
    note("取相机清单", True, "取到了")
    if ended == "HOUR_PASSED":
        note("拍照", False, "过了整点，这次不拍，请过了整点再按 F5")
        _print_leftovers(recorder, store)  # 这 20 秒里补传了上次的照片也照样报
        return
    if ended == "NO_VIEWS":
        note("清单里的视角", False, "一个视角都没有：盒子没东西可拍（球机没存预置位时不要给它加视角）")
        print(ADMIN_STEPS)
        return
    if ended == "NO_SPACE_FOR_VIEWS":
        need = flash_needed(_count_views(cam.plan))
        note("内部闪存", False, "闪存放不下这一轮：要 %s KB（单张最大 %s KB + 留给盒子 %s KB"
             " + 每个视角 %d KB）；先少加几个视角，或在 Thonny 里删掉不用的文件" % (
                 num(need // 1024), num(PHOTO_CAP // 1024), num(FLASH_RESERVE // 1024), PHOTO_ROOM // 1024))
        return
    round_at = cam.state.get("round_at")
    print("  这一轮：%s" % round_at)
    shot, sent, views = _view_report(cam, worker, recorder, store, sockets, round_at)
    summary.update({"shot": shot, "sent": sent, "views": views})
    note("拍照", shot == views, "拍到 %d/%d 张；最长一小步 max_step_ms = %s 毫秒" % (
        shot, views, num(status["max_step_ms"])))
    _print_leftovers(recorder, store)
    ok = shot > 0 and sent == shot
    text = "传上 %d/%d 张" % (sent, shot)
    if ended == "DONE" and ok:
        text += "。去后台 → 基地页最下面“摄像头” → 地块选测试地块，照片墙里应能看到"
    elif ended == "REFUSED":
        text += "；平台拒绝了，再等也没用，照上面的原因处理"
    elif ended == "NOT_STARTED":
        text += "；取到清单 20 秒还没开拍（最后的错误 %s）" % status["last_error"]
    elif ended == "TIME":
        text += "；跑满了时间还没传完（最后的错误 %s），没传完的下次按 F5 补传" % status["last_error"]
    note("上传", ok and ended == "DONE", text)
    if status["last_error"]:
        print("  状态机最后的错误码：" + str(status["last_error"]))


def main_upload():
    print("果园摄像头 第 1B 期 上传联调（不用 TF 卡，连正式平台，不显示密码和钥匙）")
    title("0. 程序和设置")
    if not (UPLOAD_ROOT[:1] == "/" and UPLOAD_ROOT.count("/") == 1 and len(UPLOAD_ROOT) > 1
            and UPLOAD_ROOT not in ("/ed1", "/sd", "/camtest")):
        note("开关", False, "UPLOAD_ROOT 要是根目录下一个专用文件夹，例如 /camup")
        return
    cfg = device_config()
    if cfg is None:
        note("盒子身份", False, "盒子上没有 device_config.py：这台盒子还没装好，不能连平台")
        return
    path = find_slot(cfg)
    if path is None:
        if not MODULE_DIR and find_slot_any(cfg):
            note("相机文件", False, "程序槽里没有相机文件（现场是 2.2.0-ed2）："
                 "把顶部 MODULE_DIR 改回 \"/camtest\"")
        else:
            note("程序槽", False, "没找到程序槽：在顶部 APP_SLOT 填 A / B")
        return
    if MODULE_DIR and not exists(MODULE_DIR + "/camera_worker.py"):
        note("相机文件", False, MODULE_DIR + " 里没有 camera_worker.py："
             "照文件开头第 1 步把 6 个文件复制进去")
        return
    try:
        hw, store_module, worker = load_modules(path)
    except Exception as error:
        note("程序槽", False, (MODULE_DIR or path) + " 里的相机模块导入出错：" + why(error))
        return
    note("程序槽", True, path + ("；相机文件来自 " + MODULE_DIR if MODULE_DIR else ""))
    fresh = (hasattr(worker, "_real_parts") and hasattr(worker, "SUBNET_CHECK_MS")
             and hasattr(hw, "card_object"))
    if not fresh:
        note("相机文件", False, (MODULE_DIR or path) + " 里的相机文件是旧版："
             "重新复制仓库 firmware/ed1_v2/ 的 6 个文件")
        return
    settings = read_settings(worker)
    if settings is None or not check_identity(cfg):
        return
    runtime = connect(cfg, worker)
    if runtime is None:
        return
    try:
        # 和正式程序同一处建 Uplink（盒子编号、上传专用钥匙、连接）、网口
        parts = worker._real_parts(runtime, settings, worker.WallClock(runtime, runtime.clock))
    except Exception as error:
        note("建上传", False, "出错：" + why(error))
        return
    if not open_lan(hw, parts["lan"], runtime, settings):
        return
    run_session(worker, store_module, runtime, settings, parts, resync=runtime.prepare)


if sys.implementation.name == "micropython":  # 主机测试只导入、不跑
    try:
        main_upload()
    finally:
        print("\n=== 跑完了，请把上面全部内容复制发回来，然后按盒子复位键 ===")
