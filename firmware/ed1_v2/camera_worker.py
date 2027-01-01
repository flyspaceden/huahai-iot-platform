"""ED2 相机：按清单定时拍照、存卡、断电续拍、积压补传。只打进 ED2 的程序包。

两条互不阻塞的线，每次 step 先推拍照、时间片有剩再推上传（约定 G）：
拍照 IDLE →（合继电器）→ LAN → NEXT → MOVE / WAIT / SHOOT … → CLOCK →（断继电器）→ IDLE；
上传 取清单 / 领单 → 逐张 PUT。等开机、等对焦、等退避都是“到点再来”，不占时间。
调球机任务（camera_ptz.PtzJob）和拍照互斥：拍照中来的指令回 BUSY_ROUND；任务排队或进行中
不开始新一轮、不推上传线，任务（含传预览）做完再接着来。
相机密码只交给 camera_dahua 算摘要；状态、错误码、上传内容里都没有它。
"""

import binascii
import hashlib
import json

from camera_dahua import Command, Snapshot, clock_path, preset_path
from camera_store import CardError, CardStore
from camera_uplink import CONTENT, LATER, RECLAIM, RESIGN, RESYNC, SPLIT, Refused, classify
from network_runtime import CLOCK_TRUST_MS

SCHEMA = "HH-CAMERA-SETTINGS-v1"
# 平台的 config_control_service.CAMERA_REFRESH，一字不差：拍照安排有变，马上来取清单
REFRESH = b'{"schema":"HH-CAMERA-REFRESH-v1"}'
PLAN_PATH = "/ed1/state/camera-plan.json"
STEP_BUDGET_MS = 300
SECOND = 1000
MINUTE = 60 * SECOND
PLAN_EVERY_MS = 10 * MINUTE  # 平台叫不到时，改了拍照时间也在 10 分钟内生效
PLAN_RETRY_MS = 5 * MINUTE
REFRESH_GAP_MS = 20 * SECOND  # 平台连着叫也最多这么久取一次
PLAN_SOON_MS = MINUTE  # 平台说相机或视角对不上：1 分钟后重取清单
BACKOFF_MIN_MS = MINUTE
BACKOFF_MAX_MS = 30 * MINUTE
LINK_WAIT_MS = 10 * SECOND
LAN_RETRY_WAIT_MS = 5 * SECOND
DOME_RETRY_MS = 5 * SECOND
DOME_GRACE_MS = 60 * SECOND  # 过了 dome_boot_s + 60 秒还连不上，球机这一轮全记 UNREACHABLE
CARD_RETRY_MS = 10 * MINUTE
SUBNET_CHECK_MS = MINUTE  # 多久只读比一次网段（任何阶段）
LAST_MINUTE = 50  # 过了拍照时间 50 分钟还没拍就算错过；下一个拍照时间先到就按下一个
NOW_MINUTES = 15  # “马上拍一次”过了这么久还没开始就不拍了
MAX_FAILURES = 64
MAX_BATCH = 20
MAX_TRIES = 3
MAX_PHOTO_BYTES = 3000000
REBASE_MS = 60 * MINUTE
ITEM_FIELDS = ("camera_no", "preset", "kind", "round_at", "captured_at", "byte_size", "sha256")
_SETTING_KEYS = ("schema", "user", "password", "lan_address", "dome_relay", "relay_do", "dome_boot_s",
                 "preset_wait_s")
_CODE_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"

IDLE = "IDLE"
LAN = "LAN"
NEXT = "NEXT"
MOVE = "PRESET_MOVE"
WAIT = "WAIT"
SNAP = "SNAP"
SHOOT = "SHOOT"
CLOCK = "CLOCK"


class CameraError(Exception):
    """只带 reason_code；不调内置错误类的 __init__（盒子上没有）。"""

    def __init__(self, reason_code):
        self.reason_code = reason_code


def _code(error):
    """错误 → 状态里的错误码。只取我们自己的码，不用 str(error)（不能带出密码）。"""
    for name in ("reason_code", "code"):
        value = getattr(error, name, None)
        if type(value) is str and 1 <= len(value) <= 64 and all(c in _CODE_CHARS for c in value):
            return value
    return "CAMERA_INTERNAL_ERROR"


# ---- 设置文件（约定 A，规则和 admin-web/src/boxCamera.ts 完全一样）----


def _visible(value, low, high):
    return type(value) is str and low <= len(value) <= high and all("\x21" <= c <= "\x7e" for c in value)


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def _lan_address(value):
    if type(value) is not str:
        return False
    parts = value.split(".")
    if len(parts) != 4:
        return False
    for part in parts:
        if not 1 <= len(part) <= 3 or not part.isdigit() or (len(part) > 1 and part[0] == "0"):
            return False
        if int(part) > 255:
            return False
    return 0 < int(parts[3]) < 255


def load_settings(text):
    """解析 /camera_settings.json；不合格抛 CameraError(CAMERA_SETTINGS_INVALID)。

    结果多带一个 version = 文件原始字节 sha256 的前 16 位，用来解开认证锁。
    """
    raw = text.encode() if type(text) is str else bytes(text)
    try:
        value = json.loads(raw.decode())
    except Exception:
        value = None
    if type(value) is not dict or any(key not in _SETTING_KEYS for key in value):
        raise CameraError("CAMERA_SETTINGS_INVALID")
    relay = value.get("dome_relay")
    good = (
        value.get("schema") == SCHEMA
        and _visible(value.get("user"), 1, 32)
        and _visible(value.get("password"), 8, 32)
        and _lan_address(value.get("lan_address"))
        and type(relay) is bool
        and _integer(value.get("preset_wait_s"), 2, 30)
        and (not relay or (value.get("relay_do") in (1, 2) and type(value.get("relay_do")) is int
                           and _integer(value.get("dome_boot_s"), 0, 300)))
    )
    if not good:
        raise CameraError("CAMERA_SETTINGS_INVALID")
    settings = dict(value)
    settings["version"] = binascii.hexlify(hashlib.sha256(raw).digest()).decode()[:16]
    return settings


# ---- 时间（约定 C：北京时间 = UTC + 8 小时）----


def clock_trusted(runtime, clock):
    """和 network_runtime 同一个判断：对过网络时间、且距今不到 CLOCK_TRUST_MS。"""
    synced = getattr(runtime, "last_sync_ms", None)
    if synced is None:
        return False
    return 0 <= clock.ticks_diff(clock.ticks_ms(), synced) < CLOCK_TRUST_MS


def beijing(utc_seconds):
    """Unix 秒 → 北京时间 (年, 月, 日, 时, 分, 秒)。自己算，不靠板上 gmtime 的纪元。"""
    days, rest = divmod(int(utc_seconds) + 8 * 3600, 86400)
    hour, rest = divmod(rest, 3600)
    minute, second = divmod(rest, 60)
    z = days + 719468
    era = z // 146097
    doe = z - era * 146097
    yoe = (doe - doe // 1460 + doe // 36524 - doe // 146096) // 365
    doy = doe - (365 * yoe + yoe // 4 - yoe // 100)
    mp = (5 * doy + 2) // 153
    day = doy - (153 * mp + 2) // 5 + 1
    month = mp + 3 if mp < 10 else mp - 9
    year = yoe + era * 400 + (1 if month <= 2 else 0)
    return (year, month, day, hour, minute, second)


def _iso(t):
    return "{:04d}-{:02d}-{:02d}T{:02d}:{:02d}:{:02d}+08:00".format(*t[:6])


def _minute_iso(utc_seconds):
    return _iso(beijing(utc_seconds - utc_seconds % 60))


def due_round(utc_seconds, times, state):
    """当前该拍的轮次（ISO 文本），没有就回 None。times = 当天第几分钟；只看刚过的那一个，错过不补拍。"""
    if not times:
        return None
    minute = (utc_seconds // 60 + 480) % 1440
    age = min([(minute - t) % 1440 for t in times])
    if age >= LAST_MINUTE:
        return None
    round_at = _minute_iso(utc_seconds - age * 60)
    # 删掉刚拍过的那个时间后，刚过的变成更早的一个：它已经过去了，不拍。记录比现在还晚的是坏的，不认
    if round_at <= (state.get("round_done") or "") <= _minute_iso(utc_seconds):
        return None
    return round_at


def _times(plan):
    """拍照时间（当天第几分钟）。旧平台的清单只有整点。"""
    schedule = plan["schedule"]
    minutes = schedule.get("capture_minutes")
    return [h * 60 for h in schedule["capture_hours"]] if minutes is None else minutes


def _unix(iso):
    """"2026-12-18T09:15:00+08:00" → Unix 秒。"""
    year, month, day = int(iso[0:4]), int(iso[5:7]), int(iso[8:10])
    if month <= 2:
        year -= 1
        month += 12
    days = 365 * year + year // 4 - year // 100 + year // 400 + (153 * (month - 3) + 2) // 5 + day - 719469
    return days * 86400 + (int(iso[11:13]) - 8) * 3600 + int(iso[14:16]) * 60


def _unix_seconds(clock):
    epoch = clock.gmtime(0)[0]
    raw = clock.time()
    if epoch not in (1970, 2000) or type(raw) is not int:
        raise CameraError("CAMERA_CLOCK_INVALID")
    return raw + (946684800 if epoch == 2000 else 0)


class WallClock:
    """毫秒级 Unix 时间：每次对过网络时间后取一次整秒做底，之后加毫秒计数的差。
    MicroPython 的 time.time() 只有整秒，PutJob 量时间片要毫秒。"""

    def __init__(self, runtime, clock):
        self.runtime = runtime
        self.clock = clock
        self._synced = None
        self._base = None
        self._ref = None

    def now_ms(self):
        synced = self.runtime.last_sync_ms
        if synced is None:
            raise CameraError("CAMERA_CLOCK_UNTRUSTED")
        clock = self.clock
        now = clock.ticks_ms()
        since = None if self._base is None else clock.ticks_diff(now, self._ref)
        if since is None or synced != self._synced or since < 0 or since >= REBASE_MS:
            self._base = _unix_seconds(clock) * 1000
            self._ref = now
            self._synced = synced
        return self._base + clock.ticks_diff(now, self._ref)


# ---- 清单 ----


def _check_plan(plan):
    try:
        hours = plan["schedule"]["capture_hours"]
        cameras = plan["cameras"]
        ok = type(cameras) is list and type(hours) is list and all(_integer(h, 0, 23) for h in hours)
        minutes, now = plan["schedule"].get("capture_minutes"), plan["schedule"].get("capture_now")
        ok = ok and (minutes is None or type(minutes) is list and all(_integer(m, 0, 1439) for m in minutes))
        ok = ok and (now is None or _integer(now, 946684800, 4102444800) and now % 60 == 0)
        for camera in cameras:
            ok = ok and (
                _integer(camera["slot_no"], 1, 999)
                and camera["kind"] in ("BULLET", "PTZ")
                and _lan_address(camera["lan_address"])
                and type(camera["presets"]) is list
                and all(_integer(p, 1, 999) for p in camera["presets"])
            )
    except Exception:
        ok = False
    return ok


def _targets(plan):
    """枪机按相机号从小到大，再是球机的预置位从小到大：[(相机号, 预置位或 None, 地址)]。"""
    cameras = sorted(plan["cameras"], key=lambda c: c["slot_no"])
    result = [(c["slot_no"], None, c["lan_address"]) for c in cameras if c["kind"] == "BULLET"]
    for camera in cameras:
        if camera["kind"] == "PTZ":
            for preset in sorted(camera["presets"]):
                result.append((camera["slot_no"], preset, camera["lan_address"]))
    return result


# ---- 装起来 ----


def _real_parts(runtime, settings, wall):
    import os  # noqa: PLC0415

    import machine  # noqa: PLC0415 - 只在盒子上
    from camera_hw import Lan, Relay, mount_card  # noqa: PLC0415
    from camera_uplink import Uplink, connector, upload_key  # noqa: PLC0415

    def free_bytes():
        info = os.statvfs("/sd")
        return info[0] * info[4]

    key = upload_key(binascii.unhexlify(runtime.config.CONTROL_KEY_HEX))
    return {
        "store": CardStore(),
        "lan": Lan(runtime.network, machine, runtime.clock, settings["lan_address"]),
        "relay": Relay(machine, settings["relay_do"]) if settings["dome_relay"] else None,
        "mount": lambda: mount_card(machine, os),
        "free_bytes": free_bytes,
        "uplink": Uplink(runtime.node_id, key, wall.now_ms, None, connector(runtime)),
        "socket": None,
        "plan_path": PLAN_PATH,
        "os": os,
    }


def attach(runtime, settings_path="/camera_settings.json", parts=None):
    """没有设置文件回 None（不开网口、不动 DO 和卡）；设置不合格抛 CameraError。"""
    try:
        with open(settings_path, "rb") as handle:
            raw = handle.read()
    except OSError:
        return None
    settings = load_settings(raw)
    wall = WallClock(runtime, runtime.clock)
    if parts is None:
        parts = _real_parts(runtime, settings, wall)
    return CameraWorker(runtime, settings, parts, wall)


def listen(app, camera):
    """平台叫来取清单时转给相机；hello 里写明拍照时间支持到分钟、支持“马上拍一次”。"""
    old = app._handle_desired
    app._handle_desired = lambda raw: camera.refresh() if raw == REFRESH else old(raw)
    app.capabilities["camera_times_v1"] = True


class CameraWorker:
    def __init__(self, runtime, settings, parts, wall):
        self.runtime = runtime
        self.clock = runtime.clock
        self.settings = settings
        self.version = settings["version"]
        self.wall = wall
        self.store = parts["store"]
        self.lan = parts["lan"]
        self.mount = parts["mount"]
        self.free_bytes = parts["free_bytes"]
        self.uplink = parts["uplink"]
        self.socket = parts.get("socket")
        self.plan_path = parts.get("plan_path", PLAN_PATH)
        self.os = parts.get("os")
        if self.os is None:
            import os  # noqa: PLC0415
            self.os = os
        relay = parts.get("relay") if settings["dome_relay"] else None
        self.last_error = None
        if relay is not None and not getattr(relay, "known", True):
            self.last_error = "RELAY_PIN_UNKNOWN"  # 引脚不知道：球机按一直通电处理
            relay = None
        self.relay = relay
        self.boot_ms = settings.get("dome_boot_s", 0) * SECOND if relay is not None else 0
        self.preset_wait_ms = settings["preset_wait_s"] * SECOND
        self.state = {"round_at": None, "done_targets": [], "failures": [], "auth_locked": {},
                      "clock_set_day": None}
        self.card_ok = False
        self.card_tried = None
        self.pending_count = 0
        self.last_photo = None
        self.phase = IDLE
        self.round = None
        self.plan = self._load_plan()
        self.plan_due = None  # (起点, 等多久)；None = 现在就取
        self.up_wait = None
        self.backoff = BACKOFF_MIN_MS
        self.queue = []
        self.put = None
        self.put_file = None
        self.put_later = (None, 0)
        self.split_left = 0
        self.lan_open = False
        self.lan_try = None
        self.subnet_check = None
        self.subnet_link = None  # 上次比网段时在用的网
        self.state_loaded = False
        self.max_step_ms = 0  # 这次开机 step 最长用了多少毫秒（实物上看主循环被卡多久）
        self.ptz = None  # 调球机任务 {request, report, address, job}

    # ---- 对外 ----

    def status(self):
        return {
            "phase": self.phase,
            "round_at": self.round["round_at"] if self.round else self.state.get("round_at"),
            "pending": self.pending_count,
            "last_error": self.last_error,
            "last_photo": self.last_photo,
            "max_step_ms": self.max_step_ms,
            "ptz": self.ptz["request"]["action"] if self.ptz else None,
        }

    def busy(self):
        """正在拍、正在传一张或正在调球机：换网前先等它做完。
        没网时干等着的不算忙（传到一半的照片、等网来开网口的轮次），否则会拦住换网。"""
        if self.ptz is not None:
            return True
        online = getattr(self.runtime, "network_connected", False)
        if self.phase == IDLE:
            return self.put is not None and bool(online)
        waiting = self.phase == LAN or (self.phase == WAIT and self.round["after"] == LAN)
        return bool(online) or self.lan_open or not waiting

    def ptz_submit(self, request, report):
        """收调球机指令：不连网，当场回 None（已排队）或失败码（调用方直接回报 FAILED）。"""
        if self.phase != IDLE or self.ptz is not None or self._round_waiting():
            return "BUSY_ROUND"
        if self.settings.get("dome_relay"):
            return "RELAY_POWERED"
        camera_no = request["camera_no"]
        cameras = self.plan["cameras"] if self.plan else ()
        found = [c for c in cameras if c["slot_no"] == camera_no and c["kind"] == "PTZ"]
        if not found:
            due = self.plan_due  # 只提前、不推后：连着按也不会一直把取清单往后拖
            if due is not None and not self._since(due[0], due[1] - PLAN_SOON_MS):
                self.plan_due = (self._now(), PLAN_SOON_MS)
            return "UNKNOWN_CAMERA"
        if self._locked(camera_no):
            return "CAMERA_AUTH_FAILED"
        self.ptz = {"request": request, "report": report, "address": found[0]["lan_address"], "job": None}
        return None

    def _round_waiting(self):
        """到点的轮次还没开始（下一圈就开始）：照片优先，免得连着的指令把这一轮推过时限。"""
        plan = self.plan
        if not plan or not plan["cameras"] or not clock_trusted(self.runtime, self.clock):
            return False
        return self._next_round()[0] is not None

    def _next_round(self):
        """(该开始的轮次或 None, 是不是后台点的“马上拍一次”)：到点的先拍；两种各记各的拍完没有。"""
        now, state = self.wall.now_ms() // 1000, self.state
        round_at = due_round(now, _times(self.plan), state)
        if round_at is not None:
            return round_at, False
        asked = self.plan["schedule"].get("capture_now")
        if asked is None or not 0 <= now - asked < NOW_MINUTES * 60:
            return None, False
        round_at = _minute_iso(asked)
        done = round_at in (state.get("round_done"), state.get("now_done"))
        return (None if done else round_at), True

    def refresh(self):
        """平台说拍照安排有变：马上取清单，不等 10 分钟，也不等上传的退避。"""
        due = self.plan_due
        if due is not None and self._since(due[0], REFRESH_GAP_MS):
            self.plan_due = None
            self.up_wait = None

    def step(self, now_ms=None):
        start = self.clock.ticks_ms()
        if self.ptz is not None:
            try:
                self._ptz_step(start)
            except Exception as error:
                self.last_error = _code(error)
                self._ptz_done("CAMERA_INTERNAL_ERROR")
            self._note_spent(start)
            return
        try:
            if not self.card_ok and self.phase == IDLE:
                self._ensure_card(False)  # 一轮中途不重挂、不整理（会删正在收的 .part、换掉进度）
            self._shoot(start)
        except Exception as error:
            self.last_error = _code(error)
            self._give_up_round()
        try:
            if self._elapsed(start) < STEP_BUDGET_MS:
                self._upload(start)
        except Exception as error:
            self.last_error = _code(error)
            self._drop_put()
        self._note_spent(start)

    def _note_spent(self, start):
        spent = self._elapsed(start)
        if spent > self.max_step_ms:
            self.max_step_ms = spent

    # ---- 调球机任务 ----

    def _ptz_step(self, start):
        ptz = self.ptz
        if ptz["job"] is None:
            request = ptz["request"]
            if self.wall.now_ms() >= request["expires_at_ms"]:
                self.ptz = None  # 排队时已过期：不动球机、不回报（平台自己记过期）
                return
            if not self.lan_open or ptz.get("since") is not None:
                code = self.lan.open(self._link())
                if code in ("UP", "NO_LINK"):
                    self.lan_open = True
                else:
                    self.last_error = code
                if code == "NO_LINK":  # 刚开的网口等网线通 10 秒（不占时间片），还不通也去试
                    if ptz.get("since") is None:
                        ptz["since"] = self._now()
                    if not self._since(ptz["since"], LINK_WAIT_MS):
                        return
            if self.lan_open:
                self._keep_default()  # 传预览要连平台；这里查出撞网段会关网口
            if not self.lan_open:
                self._ptz_done("CAMERA_UNREACHABLE")
                return
            if self.put is not None:
                # 暂停的照片 PUT 先关掉（连接撑不过任务，也省内存）；单留在 queue，任务完照常重传
                self._drop_put()
            settings = self.settings
            camera = {"address": ptz["address"], "user": settings["user"], "password": settings["password"],
                      "wait_ms": self.preset_wait_ms}
            parts = {"clock": self.clock, "uplink": self.uplink, "socket": self.socket}
            # 用时才导入：camera_ptz 在盒子上导入出错只让这条指令回 CAMERA_INTERNAL_ERROR，整点拍照照常
            from camera_ptz import PtzJob  # noqa: PLC0415

            ptz["job"] = PtzJob(request, camera, parts, self.wall.now_ms, ptz["report"])
        left = STEP_BUDGET_MS - self._elapsed(start)
        if left > 0 and ptz["job"].step(left):
            self._ptz_done(None)

    def _ptz_done(self, code):
        """任务结束；没回报过的用 code 回 FAILED。球机拒绝了密码就照拍照线一样锁住这台。"""
        ptz, self.ptz = self.ptz, None
        if ptz is None:
            return
        job = ptz["job"]
        if job is not None and job.auth_failed:
            self._lock(ptz["request"]["camera_no"])
        if code and (job is None or not job.reported):
            ptz["report"]("FAILED", code, None, None, None)

    # ---- 小工具 ----

    def _link(self):
        """现在用的网。没有 net_switch 时就是 WiFi。"""
        link = getattr(self.runtime, "link", None)
        if link is None:
            # 用时才导入：有 net_switch 时走不到这里
            from net_link import WifiLink  # noqa: PLC0415

            link = WifiLink(None, self.clock, self.runtime.wlan)
        return link

    def _now(self):
        return self.clock.ticks_ms()

    def _elapsed(self, start):
        return self.clock.ticks_diff(self._now(), start)

    def _passed(self, deadline):
        return deadline is None or self.clock.ticks_diff(self._now(), deadline) >= 0

    def _since(self, start, ms):
        """从 start 起过了 ms 没有。差值为负 = 毫秒计数已转过半圈（约 6.2 天没看），也算过了。"""
        passed = self.clock.ticks_diff(self._now(), start)
        return passed < 0 or passed >= ms

    def _due(self, wait):
        """wait = (起点, 等多久) 或 None（现在就该做）。"""
        return wait is None or self._since(wait[0], wait[1])

    def _later(self, ms):
        return self.clock.ticks_add(self._now(), ms) if hasattr(self.clock, "ticks_add") else self._now() + ms

    def _beijing_now(self):
        return beijing(self.wall.now_ms() // 1000)

    def _save(self):
        if not self.card_ok:
            return
        try:
            self.store.save_state(self.state)
        except CardError as error:
            self._card_lost(error)

    def _card_lost(self, error):
        self.card_ok = False
        self.card_tried = self._now()
        self.last_error = _code(error)

    def _ensure_card(self, force):
        """挂卡 + 开机整理 + 读进度。卡上的进度和卡坏时记在内存里的失败、认证锁合并。"""
        if self.card_ok:
            return True
        if not force and self.card_tried is not None and not self._since(self.card_tried, CARD_RETRY_MS):
            return False
        self.card_tried = self._now()
        code = self.mount()
        if code != "OK":
            self.last_error = code
            return False
        try:
            self.store.recover()
            loaded = self.store.load_state()
            names = set(self.store._list(self.store._path("q")))
        except OSError as error:
            self.last_error = _code(error) if isinstance(error, CardError) else "CARD_FULL"
            return False
        memory = self.state
        if self.state_loaded:
            # 这次开机读过卡：内存里的进度是卡上那份往后接着记的，比卡上的新，整份写回去。
            # 用卡上的旧进度会让已结束的轮次（报过 CARD_FULL 的）被重拍、报过的失败再报一次。
            loaded = memory
        else:
            loaded["failures"] = (list(loaded.get("failures") or []) + memory["failures"])[-MAX_FAILURES:]
            locks = dict(loaded.get("auth_locked") or {})
            locks.update(memory["auth_locked"])
            loaded["auth_locked"] = locks
            # ISO 文本按字典序比就是按时间比：新的那个轮次结束记录留下
            if memory.get("round_done") and memory["round_done"] > (loaded.get("round_done") or ""):
                loaded["round_done"] = memory["round_done"]
            if memory.get("now_done"):
                loaded["now_done"] = memory["now_done"]
        self.state = loaded
        self.state_loaded = True
        self.pending_count = sum(1 for n in names if n.endswith(".jpg") and n[:-4] + ".json" in names)
        self.card_ok = True
        self._save()
        return self.card_ok  # 写回进度失败时 _save 已把卡记成坏的

    def _load_plan(self):
        try:
            with open(self.plan_path) as handle:
                plan = json.loads(handle.read())
        except Exception:
            return None
        return plan if _check_plan(plan) else None

    def _store_plan(self, plan):
        temporary = self.plan_path + ".tmp"
        try:
            with open(temporary, "w") as handle:
                handle.write(json.dumps(plan))
            try:  # noqa: SIM105 - 盒子上没有 os.replace：删旧再改名
                self.os.remove(self.plan_path)
            except OSError:
                pass
            self.os.rename(temporary, self.plan_path)
        except OSError:
            self.last_error = "CAMERA_PLAN_SAVE_FAILED"

    # ---- 拍照这条线 ----

    def _shoot(self, start):
        self._watch_subnet()  # 每个阶段都比：一轮中途上传退避、不领单时也能发现撞网段
        for _ in range(64):
            left = STEP_BUDGET_MS - self._elapsed(start)
            if left <= 0:
                return
            phase = self.phase
            if phase == IDLE:
                self._prime_lan()
                moved = self._begin_round()
            elif phase == LAN:
                moved = self._open_lan()
            elif phase == NEXT:
                moved = self._next_target()
            elif phase == WAIT:
                moved = self._passed(self.round["until"])
                if moved:
                    self.phase = self.round["after"]
            elif phase == SNAP:
                moved = self._start_snapshot()
            else:
                moved = self._run_job(left)
            if not moved:
                return

    def _wait(self, ms, after):
        self.round["until"] = self._later(ms)
        self.round["after"] = after
        self.phase = WAIT

    def _begin_round(self):
        plan = self.plan
        if not plan or not plan["cameras"] or not clock_trusted(self.runtime, self.clock):
            return False
        round_at, asked = self._next_round()
        if round_at is None:
            return False
        targets = _targets(plan)
        start = _unix(round_at)
        at = (start // 60 + 480) % 1440
        times = _times(plan)
        # 到点的轮次：最多拍到下一个拍照时间；“马上拍一次”拍完再轮到它，不被打断
        minutes = LAST_MINUTE if asked else min([LAST_MINUTE] + [(t - at) % 1440 or 1440 for t in times])
        self.round = {"round_at": round_at, "start": start, "end": start + minutes * 60, "asked": asked, "remaining": [], "dead": {}, "job": None, "writer": None,
                      "retried": False,
                      "lan_since": None, "need_relay": False, "until": None, "after": None, "clocks": None}
        if not self._ensure_card(True) or not self.store.ensure_space(self.free_bytes):
            if self.card_ok:
                self.last_error = "CARD_FULL"
            for target in targets:
                self._record(target, "CARD_FULL")
            self._end_round()
            return False
        state = self.state
        if state.get("round_at") != round_at:
            state["round_at"] = round_at
            state["done_targets"] = []
            self._save()
        done = set((item[0], item[1]) for item in state["done_targets"]) | self._queued_views(round_at)
        remaining = [t for t in targets if (t[0], t[1]) not in done]
        self.round["remaining"] = remaining
        if not remaining:
            self.phase = NEXT
            return True
        # 继电器等网口通了再合（见 _open_lan）：网一直不来时不让球机白白通电
        self.round["need_relay"] = self.relay is not None and any(t[1] is not None for t in remaining)
        self.round["dome_ready"] = None
        self.round["dome_give_up"] = None
        self.phase = LAN
        return True

    def _queued_views(self, round_at):
        """q/ 里已有这一轮的照片（断在改名之后、记进度之前），也算拍过，不重拍。"""
        found = set()
        store = self.store
        days = [beijing(self.round[key]) for key in ("start", "end")]  # 可能跨零点
        days = ["{:04d}{:02d}{:02d}".format(*day) for day in days]
        for name in store._list(store._path("q")):
            if name[:8] in days and name.endswith(".json"):
                info = store._read_json(store._path("q", name))
                if info is not None and info.get("round_at") == round_at:
                    found.add((info.get("camera_no"), info.get("preset")))
        return found

    def _prime_lan(self):
        """时间可信、网连着时提前把网口打开并一直开着：之后到点时断网了也照拍。"""
        if self.lan_open or not self._due(self.lan_try):
            return
        runtime = self.runtime
        if not getattr(runtime, "network_connected", False) or not clock_trusted(runtime, self.clock):
            return
        self.lan_try = (self._now(), LAN_RETRY_WAIT_MS)
        if self.lan.open(self._link()) in ("UP", "NO_LINK"):
            self.lan_open = True

    def _watch_subnet(self):
        """网口开着时每分钟只读比一次网段（不改默认出口，任何阶段都比）：在用的网换到网口网段就关网口，
        进行中的轮次由 _subnet_clash 结束。换了网就不等这 1 分钟，新的网一有地址马上比。"""
        link = getattr(self.runtime, "link", None)
        if not self.lan_open:
            self.subnet_link = link  # 开网口时自己会比
            return
        if link is not None and link is not self.subnet_link:
            if link.info() is None:
                return
            self.subnet_link = link
        elif not self._due(self.subnet_check):
            return
        self.subnet_check = (self._now(), SUBNET_CHECK_MS)
        if self.lan.check_subnet(self._link()) == "LAN_SUBNET_CLASH":
            self._subnet_clash()

    def _keep_default(self):
        """连平台前定出口；这时查出撞网段（网口已被关）就叫停进行中的轮次。"""
        if self.lan.keep_default(self._link()) == "LAN_SUBNET_CLASH":
            self._subnet_clash()

    def _subnet_clash(self):
        """网口因撞网段被关（换到另一种网才再开）：再连 192.168.50.x 会经在用的网发给新网段上的别的设备。
        进行中的轮次剩下的视角记 UNREACHABLE 并结束。"""
        self.lan_open = False
        self.last_error = "LAN_SUBNET_CLASH"
        round_ = self.round
        if round_ is None:
            return
        job, round_["job"] = round_["job"], None
        if job is not None:
            job.abort()
        for target in round_["remaining"]:
            self._record(target, "UNREACHABLE")
        round_["remaining"] = []
        self._end_round()

    def _open_lan(self):
        code = self.lan.open(self._link())
        round_ = self.round
        if code in ("UP", "NO_LINK"):
            self.lan_open = True
        if code == "UP" or (code == "NO_LINK" and round_["lan_since"] is not None
                            and self._since(round_["lan_since"], LINK_WAIT_MS)):
            self.phase = NEXT  # 网线还没通也去试：连不上就记 UNREACHABLE
            if round_["need_relay"]:
                round_["need_relay"] = False
                self.relay.on()
                round_["dome_ready"] = self._later(self.boot_ms)
                round_["dome_give_up"] = self._later(self.boot_ms + DOME_GRACE_MS)
            return True
        if code == "NO_LINK":
            if round_["lan_since"] is None:
                round_["lan_since"] = self._now()
            self._wait(500, LAN)
            return False
        if code in ("WIFI_DOWN", "LTE_DOWN"):  # 网口要在用的网连上才开：等它，不算网口坏
            self.last_error = code
            if self._window_over():
                for target in round_["remaining"]:  # 实在打不开：剩下的报 UNREACHABLE，不一声不响
                    self._record(target, "UNREACHABLE")
                round_["remaining"] = []
                self._end_round()
            else:
                self._wait(LAN_RETRY_WAIT_MS, LAN)
            return False
        self.last_error = code  # LAN_UNAVAILABLE / LAN_SUBNET_CLASH
        for target in round_["remaining"]:
            self._record(target, "UNREACHABLE")
        round_["remaining"] = []
        self._end_round()
        return False

    def _window_over(self):
        now = self.wall.now_ms() // 1000
        return not self.round["start"] - 5 * 60 <= now < self.round["end"]

    def _locked(self, camera_no):
        return self.state["auth_locked"].get(str(camera_no)) == self.version

    def _lock(self, camera_no):
        self.state["auth_locked"][str(camera_no)] = self.version
        self._save()

    def _next_target(self):
        round_ = self.round
        if not round_["remaining"]:
            return self._clock_or_end()
        if self._window_over():
            self._end_round()  # 错过的不补拍、不报原因
            return False
        target = round_["remaining"][0]
        camera_no, preset = target[0], target[1]
        if self._locked(camera_no):
            self._done_target("AUTH_FAILED")
            return True
        if camera_no in round_["dead"]:
            self._done_target(round_["dead"][camera_no])
            return True
        if preset is None:
            self._start_snapshot()
            return True
        if round_["dome_ready"] is not None and not self._passed(round_["dome_ready"]):
            self._wait(self.clock.ticks_diff(round_["dome_ready"], self._now()), NEXT)
            return False
        round_["job"] = Command(target[2], self.settings["user"], self.settings["password"],
                                preset_path(preset), self.clock, self.socket)
        self.phase = MOVE
        return True

    def _start_snapshot(self):
        round_ = self.round
        camera_no, preset, address = round_["remaining"][0]
        try:
            writer = self.store.begin_photo()
        except CardError as error:
            self._card_failure(error)  # 这一张和剩下的各报 CARD_FULL
            return False
        round_["writer"] = writer
        round_["captured_at"] = _iso(self._beijing_now())
        round_["job"] = Snapshot(address, self.settings["user"], self.settings["password"], writer,
                                 self.clock, self.socket)
        self.phase = SHOOT
        return True

    def _run_job(self, left):
        round_ = self.round
        try:
            result = round_["job"].step(left)
        except CardError as error:
            self._card_failure(error)
            return False
        except Exception as error:  # noqa: BLE001 - 盒子侧出错（建 socket 失败等）：只算这一个视角 TIMEOUT
            self.last_error = _code(error)
            result = ("FAIL", "BOX_ERROR") if self.phase == SHOOT else "BOX_ERROR"
        if result is None:
            return False
        round_["job"] = None
        phase = self.phase
        self.phase = NEXT
        if phase == MOVE:
            self._moved(result)
        elif phase == SHOOT:
            self._shot(result)
        else:
            self._clock_set(result)
        return True

    def _moved(self, result):
        round_ = self.round
        camera_no = round_["remaining"][0][0]
        if result == "OK":
            self._wait(self.preset_wait_ms, SNAP)
        elif result == "UNREACHABLE" and round_["dome_give_up"] is not None and not self._passed(
            round_["dome_give_up"]
        ):
            self._wait(DOME_RETRY_MS, NEXT)  # 球机可能还在开机
        elif result in ("UNREACHABLE", "AUTH_FAILED"):
            if result == "AUTH_FAILED":
                self._lock(camera_no)
            round_["dead"][camera_no] = result
            self._done_target(result)
        else:
            self._done_target("TIMEOUT")

    def _shot(self, result):
        round_ = self.round
        writer, round_["writer"] = round_["writer"], None
        camera_no, preset, _address = round_["remaining"][0]
        if result[0] == "OK":
            meta = {"camera_no": camera_no, "preset": preset, "kind": "DAY_ROUND",
                    "round_at": round_["round_at"], "captured_at": round_["captured_at"],
                    "width": result[1], "height": result[2]}
            try:
                writer.commit(meta)
            except CardError as error:
                self._card_failure(error)
                return
            self.pending_count += 1
            self.last_photo = {"camera_no": camera_no, "preset": preset, "byte_size": writer.size,
                               "width": result[1], "height": result[2]}
            self._done_target(None)
            return
        reason = result[1]
        if reason == "TIMEOUT" and not round_["retried"]:
            round_["retried"] = True
            self.phase = SNAP  # 不完整当场重抓 1 次
            return
        if reason == "TOO_LARGE":
            self.last_error = "PHOTO_TOO_LARGE"  # 不传、不报原因
            self._done_target(None)
            return
        if reason == "AUTH_FAILED":
            self._lock(camera_no)
        if reason in ("AUTH_FAILED", "UNREACHABLE"):
            round_["dead"][camera_no] = reason
        self._done_target(reason if reason in ("AUTH_FAILED", "UNREACHABLE") else "TIMEOUT")

    def _done_target(self, reason):
        round_ = self.round
        target = round_["remaining"].pop(0)
        round_["retried"] = False
        if reason is None:
            self.state["done_targets"].append([target[0], target[1]])
            self._save()
        else:
            self._record(target, reason)

    def _record(self, target, reason):
        """记一条待上报的失败，同时算这个视角这一轮做完了（断电续拍不重来）。"""
        state = self.state
        state["failures"].append({"camera_no": target[0], "preset": target[1],
                                  "round_at": self.round["round_at"], "reason": reason})
        state["failures"] = state["failures"][-MAX_FAILURES:]
        if state.get("round_at") == self.round["round_at"]:
            state["done_targets"].append([target[0], target[1]])
        self._save()

    def _card_failure(self, error):
        round_ = self.round
        writer, round_["writer"] = round_["writer"], None
        if writer is not None:
            writer.abort()
        round_["job"] = None
        self._card_lost(error)
        for target in round_["remaining"]:
            self._record(target, "CARD_FULL")
        round_["remaining"] = []
        self._end_round()

    def _clock_or_end(self):
        """每天第一轮拍完后给每台没锁、这一轮连得上的相机对一次时；继电器这时还合着。"""
        round_ = self.round
        day = round_["round_at"][0:4] + round_["round_at"][5:7] + round_["round_at"][8:10]
        if round_["clocks"] is None:
            if self.state.get("clock_set_day") == day or not self.plan:
                round_["clocks"] = []
            else:
                cameras = sorted(self.plan["cameras"], key=lambda c: c["slot_no"])
                round_["clocks"] = [(c["slot_no"], c["lan_address"]) for c in cameras
                                    if not self._locked(c["slot_no"]) and c["slot_no"] not in round_["dead"]]
                round_["clock_day"] = day
        if not round_["clocks"]:
            if round_.get("clock_day"):
                self.state["clock_set_day"] = round_["clock_day"]
            self._end_round()
            return False
        camera_no, address = round_["clocks"][0]
        round_["job"] = Command(address, self.settings["user"], self.settings["password"],
                                clock_path(self._beijing_now()), self.clock, self.socket)
        self.phase = CLOCK
        return True

    def _clock_set(self, result):
        camera_no = self.round["clocks"].pop(0)[0]
        if result == "AUTH_FAILED":
            self._lock(camera_no)
        if result != "OK":
            self.last_error = "CAMERA_CLOCK_SET_FAILED"

    def _end_round(self):
        """拍完、出错、错过，任何一种结束都断开继电器。"""
        round_ = self.round
        if self.relay is not None:
            self.relay.off()
        if round_ is not None:
            writer = round_.get("writer")
            if writer is not None:
                writer.abort()
            self.state["now_done" if round_["asked"] else "round_done"] = round_["round_at"]
        self.round = None
        self.phase = IDLE
        self._save()

    def _give_up_round(self):
        if self.round is None:
            if self.relay is not None:
                self.relay.off()
            self.phase = IDLE
            return
        try:
            self._end_round()
        except Exception:
            self.round = None
            self.phase = IDLE
            if self.relay is not None:
                self.relay.off()

    # ---- 上传这条线 ----

    def _upload(self, start):
        runtime = self.runtime
        if not getattr(runtime, "network_connected", False) or not clock_trusted(runtime, self.clock):
            # 断网时不留退避：断上 6 天多毫秒计数转过半圈，退避的到点会显得还在很久以后
            self.up_wait = None
            self.backoff = BACKOFF_MIN_MS
            return
        if self.put is None and not self._passed(self.up_wait):
            return
        if self.put is None and self._due(self.plan_due):
            self._fetch_plan()
            return
        if self.queue:
            if self.put is None:
                self._keep_default()
            self._put_step(start)
            return
        self._claim()

    def _back_off(self, code=None):
        if code:
            self.last_error = code
        self.up_wait = self._later(self.backoff)
        self.backoff = min(self.backoff * 2, BACKOFF_MAX_MS)

    def _succeeded(self):
        self.backoff = BACKOFF_MIN_MS
        self.up_wait = None

    def _fetch_plan(self):
        self._keep_default()
        try:
            plan = self.uplink.plan()
        except Refused as error:
            self.plan_due = (self._now(), PLAN_RETRY_MS)
            if classify(error.status, error.reason) == RESYNC:
                self.runtime.sync_due_ms = self._now()
            self.last_error = error.code or "CAMERA_PLAN_REFUSED"
            return
        self.plan_due = (self._now(), PLAN_EVERY_MS)
        if not _check_plan(plan):
            self.last_error = "CAMERA_PLAN_INVALID"
            return
        if self.plan is None or self.plan.get("plan_version") != plan.get("plan_version"):
            self._store_plan(plan)
        self.plan = plan

    def _claim(self):
        size = 1 if self.split_left > 0 else MAX_BATCH
        # 没有待传的就不翻卡上的目录（每圈 100 毫秒都会走到这里）
        batch = self.store.pending(size) if self.card_ok and self.pending_count > 0 else []
        failures = self.state["failures"][:size]
        if self.split_left > 0 and batch:
            failures = []
        if not batch and not failures:
            self.split_left = 0
            return
        # 真要连平台才定出口：空闲时每圈都改默认出口会搅乱 MQTT 等别的连接
        self._keep_default()
        items = [{key: info.get(key) for key in ITEM_FIELDS} for _photo, info in batch]
        answer = None
        for attempt in (0, 1):
            try:
                answer = self.uplink.claim(items, failures)
                break
            except Refused as error:
                action = SPLIT if error.status == 413 else classify(error.status, error.reason)
                if action == RESIGN and attempt == 0:
                    continue  # 换随机数立即再发一次
                self._claim_refused(action, error, batch, failures)
                return
        results = answer.get("items")
        if type(results) is not list or len(results) != len(batch):
            self._back_off("HTTP_RESPONSE_INVALID")
            return
        self._succeeded()
        odd = False
        if self.split_left > 0:
            self.split_left -= 1
        self.state["failures"] = self.state["failures"][len(failures):]
        if failures:
            self._save()
        for (photo_id, info), result in zip(batch, results):  # noqa: B905 - MicroPython 没有 strict
            state = result.get("state") if type(result) is dict else None
            if state == "UPLOAD":
                grant = (photo_id, result.get("upload_id"), result.get("grant"), info.get("byte_size"))
                self.queue.append(grant)
            elif state == "DONE":
                self._sent(photo_id)
            elif state == "REJECTED":
                reason = result.get("reason")
                self.last_error = "CAMERA_REJECTED"
                if reason in ("UNKNOWN_CAMERA", "UNKNOWN_VIEW"):
                    self.plan_due = (self._now(), PLAN_SOON_MS)
                self._sent(photo_id)
            else:
                odd = True
                self._tried(photo_id)
        if odd:  # 看不懂的回答：算这张失败一次并退避，不每圈重领
            self._back_off("HTTP_RESPONSE_INVALID")

    def _tried(self, photo_id):
        """这张又没传成：tries + 1，超过 3 次丢掉，不能挡住后面的。"""
        try:
            tries = self.store.bump_tries(photo_id)
        except OSError as error:
            self._card_lost(error)
            self.queue = []
            return
        if tries > MAX_TRIES:
            self.last_error = "CAMERA_PHOTO_DROPPED"
            self._sent(photo_id)

    def _claim_refused(self, action, error, batch, failures):
        if action == SPLIT:
            if len(batch) + len(failures) > 1:
                self.split_left = len(batch) + len(failures)  # 拆成单条重发
                return
            # 单条仍不行：丢掉，不能挡住后面的
            self.last_error = "CAMERA_ITEM_INVALID"
            if batch:
                self._sent(batch[0][0])
            else:
                self.state["failures"] = self.state["failures"][1:]
                self._save()
            if self.split_left > 0:
                self.split_left -= 1
            return
        if action == RESYNC:
            self.runtime.sync_due_ms = self._now()  # 下一圈立即对时
            self.up_wait = self._later(BACKOFF_MIN_MS)
            self.last_error = "SIGNATURE_EXPIRED"
            return
        self._back_off(error.code or error.reason or "CAMERA_UPLOAD_LATER")

    def _sent(self, photo_id):
        try:
            self.store.mark_sent(photo_id)
        except OSError as error:
            self._card_lost(error)
            self.queue = []
            return
        self.pending_count = max(0, self.pending_count - 1)

    def _drop_put(self):
        put, self.put = self.put, None
        if put is not None:
            put.abort()
        handle, self.put_file = self.put_file, None
        if handle is not None:
            try:  # noqa: SIM105
                handle.close()
            except OSError:
                pass

    def _put_step(self, start):
        photo_id, upload_id, grant, size = self.queue[0]
        if self.put is None:
            if not self.card_ok:
                self.queue = []
                return
            try:
                self.put = self.uplink.start_put(upload_id, grant, size)
            except Refused as error:
                self.queue.pop(0)
                self._tried(photo_id)
                self._back_off(error.code or "CAMERA_GRANT_INVALID")
                return
            try:
                self.put_file = self.store.open_photo(photo_id)
            except OSError as error:
                self._drop_put()
                self.queue = []
                self._card_lost(error)
                return
        try:
            result = self.put.step(self.put_file.read, max(1, STEP_BUDGET_MS - self._elapsed(start)))
        except OSError as error:  # 读卡出错：流已关
            self._drop_put()
            self.queue = []
            self._card_lost(error)
            return
        if result is None:
            return
        code = self.put.code
        self._drop_put()
        status, reason = result
        if status in (200, 204):
            self.queue.pop(0)
            self.put_later = (None, 0)
            self._succeeded()
            self._sent(photo_id)
            return
        if status == 0 and code == "PHOTO_READ_SHORT":
            action = CONTENT
        else:
            action = classify(status, reason) if status else LATER
        if action == CONTENT:
            self.queue.pop(0)  # 平台已作废这张单
            self._tried(photo_id)
            return
        if action == RECLAIM:
            self.queue = []
            return
        if action == RESYNC:
            self.runtime.sync_due_ms = self._now()
            self.queue = []
            self.up_wait = self._later(BACKOFF_MIN_MS)
            return
        # LATER：同一张连续两次就重新领单换通行证，否则照旧单退避再来
        same, count = self.put_later
        count = count + 1 if same == photo_id else 1
        if count >= 2:
            self.queue = []
            count = 0
        self.put_later = (photo_id, count)
        self._back_off(code or reason or "CAMERA_UPLOAD_LATER")
