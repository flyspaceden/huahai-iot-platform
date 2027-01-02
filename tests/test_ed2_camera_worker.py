"""ED2 相机拍照轮次和上传队列：在“假果园”里按假时钟跑整轮。

假果园 = 可快进的假时钟 + 临时目录当 TF 卡 + 3 台假枪机和 1 台假球机（经假 socket 回放大华的回答）
+ 假继电器 + 假平台（同 (相机号, 预置位, 拍摄时刻, sha256) 已传过的回 DONE，记下收到的每张）。
"""

import calendar
import hashlib
import importlib.util
import json
import os
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware/ed1_v2"
sys.path.insert(0, str(FIRMWARE))


def load(name):
    spec = importlib.util.spec_from_file_location("ed2_camera_worker_test_" + name, FIRMWARE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


worker_module = load("camera_worker")
store_module = sys.modules["camera_store"]  # 和 worker 用同一个 CardError 类
Refused = sys.modules["camera_uplink"].Refused

PASSWORD = "Test-Pass-0001"
ROUND_9 = "2026-12-18T09:00:00+08:00"
# 假时钟 0 毫秒 = 北京时间 2026-12-18 08:59:00
UNIX0_MS = calendar.timegm((2026, 12, 18, 0, 59, 0)) * 1000
TLS_MS = 300
CONNECT_FAIL_MS = 3000
GB = 1024 * 1024 * 1024
BULLETS = {1: "192.168.50.101", 2: "192.168.50.102", 3: "192.168.50.103"}
DOME_NO, DOME_ADDRESS, PRESETS = 4, "192.168.50.105", list(range(1, 11))
PLAN = {
    "cameras": [{"kind": "BULLET", "lan_address": a, "presets": [], "slot_no": n} for n, a in BULLETS.items()]
    + [{"kind": "PTZ", "lan_address": DOME_ADDRESS, "presets": PRESETS, "slot_no": DOME_NO}],
    "schedule": {"ai_hours": [11, 15], "capture_hours": [7, 9, 11, 13, 15, 17],
                 "night_end": "06:00", "night_start": "19:00"},
    "timezone": "Asia/Shanghai",
    "plan_version": "v1",
}
CHALLENGE = 'WWW-Authenticate: Digest realm="Login to cam", qop="auth", nonce="abc123", opaque="op42"'


# 本机 os.sync() 要刷整台电脑的盘、很慢；卡上的写入顺序不靠它，测试里省掉
CARD_OS = SimpleNamespace(**{n: getattr(os, n) for n in ("remove", "mkdir", "stat", "listdir", "rename",
                                                          "rmdir")})


class PowerCut(BaseException):
    """断电：不是 Exception，worker 接不住，直接丢掉 worker 对象。"""


def at(hhmm):
    hour, minute = (int(x) for x in hhmm.split(":"))
    return ((hour - 8) * 60 + minute - 59) * 60 * 1000


class Clock:
    def __init__(self):
        self.ms = 0

    def ticks_ms(self):
        return self.ms

    def ticks_diff(self, end, start):
        return end - start

    def ticks_add(self, value, delta):
        return value + delta

    def sleep_ms(self, amount):
        self.ms += amount

    def gmtime(self, seconds=0):
        return (1970, 1, 1, 0, 0, 0, 3, 1)

    def time(self):
        return (UNIX0_MS + self.ms) // 1000  # 盒子上只有整秒


WRAP = 1 << 30


class WrapClock(Clock):
    """照盒子上的毫秒计数：2^30 转一圈，ticks_diff 落在 ±2^29（约 6.2 天）之内。"""

    def ticks_ms(self):
        return self.ms % WRAP

    def ticks_diff(self, end, start):
        return (end - start + WRAP // 2) % WRAP - WRAP // 2

    def ticks_add(self, value, delta):
        return (value + delta) % WRAP


def jpeg(seed, size=3000):
    sof = bytes([0xFF, 0xC0, 0x00, 0x11, 0x08, 0x05, 0xA0, 0x0A, 0x00]) + b"\x03" * 10  # 2560 x 1440
    head = b"\xff\xd8" + sof + b"\xff\xda\x00\x08" + seed.encode().ljust(6, b"\x00")[:6]
    return head + bytes((i * 7 + len(seed)) % 251 for i in range(size - len(head) - 2)) + b"\xff\xd9"


class Camera:
    def __init__(self, orchard, number, address):
        self.orchard = orchard
        self.number = number
        self.address = address
        self.down = False
        self.wrong_password = False
        self.relay_powered = False
        self.reject_presets = False  # 转预置位回 HTTP 400
        self.connects = []  # 每次连接（连不上也算）的时刻
        self.requests = []  # (时刻, 路径, 带认证)
        self.shots = 0

    def reachable(self):
        if self.down:
            return False
        if not self.relay_powered:
            return True
        since = self.orchard.relay.on_since
        return since is not None and self.orchard.clock.ms - since >= 90000

    def authorized(self, path=None):
        return [r for r in self.requests if r[2] and (path is None or r[1].startswith(path))]


class Conn:
    def __init__(self, orchard):
        self.orchard = orchard
        self.camera = None
        self.reply = b""

    def settimeout(self, seconds):
        pass

    def connect(self, address):
        camera = self.orchard.cameras.get(address[0])
        if camera is not None:
            camera.connects.append(self.orchard.clock.ms)
        if camera is None or not camera.reachable():
            self.orchard.clock.ms += CONNECT_FAIL_MS
            raise OSError(113)
        self.camera = camera

    def sendall(self, data):
        camera = self.camera
        text = data.decode()
        path = text.split(" ")[1]
        signed = "Authorization: Digest" in text
        camera.requests.append((self.orchard.clock.ms, path, signed))
        if not signed or camera.wrong_password:
            self.reply = ("HTTP/1.1 401 Unauthorized\r\n" + CHALLENGE + "\r\n\r\n").encode()
            return
        if path.startswith("/cgi-bin/snapshot.cgi"):
            camera.shots += 1
            body = jpeg(f"{camera.number}-{camera.shots}")
            top = "HTTP/1.1 200 OK\r\nContent-Type: image/jpeg\r\n"
        elif "getStatus" in path:  # 调球机读位置
            body = b"status.Postion[0]=10\r\nstatus.Postion[1]=5\r\nstatus.Postion[2]=5.12\r\n"
            top = "HTTP/1.1 200 OK\r\n"
        elif camera.reject_presets and "GotoPreset" in path:
            body = b"Error\r\nBad Request!\r\n"
            top = "HTTP/1.1 400 Bad Request\r\n"
        else:
            body = b"OK\r\n"
            top = "HTTP/1.1 200 OK\r\n"
        self.reply = (top + f"Content-Length: {len(body)}\r\n\r\n").encode() + body

    def recv(self, size):
        self.orchard.clock.ms += 5
        part, self.reply = self.reply[:size], self.reply[size:]
        return part

    def close(self):
        pass


class Relay:
    known = True

    def __init__(self, clock):
        self.clock = clock
        self.events = []
        self.on_since = None

    def on(self):
        self.events.append((self.clock.ms, "on"))
        self.on_since = self.clock.ms

    def off(self):
        self.events.append((self.clock.ms, "off"))
        self.on_since = None


class Lan:
    """照 camera_hw.Lan：没开过时要 WiFi 连着（拿 DNS）才开得起来，开了以后一直开着。"""

    def __init__(self, runtime):
        self.runtime = runtime
        self.up = False
        self.keeps = 0  # keep_default 被调了几次（真的会改默认出口）
        self.checks = 0  # check_subnet 被调了几次（只读）
        self.clash = False  # WiFi 换到了网口的网段
        self.clashed_at = None  # 关掉网口的时刻
        self.clashed_kind = None  # 撞的时候在用哪种网
        self.links = []  # 每次调用交进来的网

    def open(self, link):
        self.links.append(link)
        if self.clashed_kind == link.kind:
            return "LAN_SUBNET_CLASH"
        if not self.up and not self.runtime.network_connected:
            return link.kind + "_DOWN"
        self.up = True
        return "UP"

    def _close_if_clash(self, link):
        if self.up and self.clash:
            self.up = False
            self.clashed_at = self.runtime.clock.ms
            self.clashed_kind = link.kind
            return "LAN_SUBNET_CLASH"
        return None

    def keep_default(self, link):
        self.links.append(link)
        self.keeps += 1
        return self._close_if_clash(link)

    def check_subnet(self, link):
        self.links.append(link)
        self.checks += 1
        return self._close_if_clash(link)


class Put:
    def __init__(self, platform, upload_id, size):
        self.platform = platform
        self.upload_id = upload_id
        self.size = size
        self.connected = False
        self.code = None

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
        platform.puts.append(self.upload_id)
        if platform.later_puts > 0:
            platform.later_puts -= 1
            return (503, None)
        item = platform.uploads[self.upload_id]
        assert hashlib.sha256(data).hexdigest() == item["sha256"] and len(data) == item["byte_size"]
        platform.received[platform.key(item)] = data
        platform.order.append(item["captured_at"])
        if platform.cut_after_put == len(platform.received):
            platform.cut_after_put = None
            raise PowerCut
        return (204, None)


class Platform:
    def __init__(self, clock):
        self.clock = clock
        self.received = {}
        self.order = []
        self.failures = []
        self.claims = []
        self.uploads = {}
        self.puts = []
        self.done_answers = 0
        self.later_puts = 0
        self.cut_after_put = None
        self.plans = 0
        self.plan_doc = PLAN  # 平台上当前的清单（测试里可改）
        self.previews = {}  # 调球机预览：upload_id → 领单内容
        self.preview_bytes = []

    @staticmethod
    def key(item):
        return (item["camera_no"], item["preset"], item["captured_at"], item["sha256"])

    def plan(self):
        self.plans += 1
        self.clock.ms += TLS_MS
        return json.loads(json.dumps(self.plan_doc))

    def claim(self, items, failures):
        self.clock.ms += TLS_MS
        self.claims.append(list(items))
        self.failures.extend(failures)
        answers = []
        for item in items:
            if self.key(item) in self.received:
                self.done_answers += 1
                answers.append({"state": "DONE", "upload_id": str(uuid.uuid4())})
                continue
            upload_id = str(uuid.uuid4())
            self.uploads[upload_id] = dict(item)
            answers.append({"state": "UPLOAD", "upload_id": upload_id, "grant": "g" * 43})
        return {"items": answers, "failures_recorded": len(failures)}

    def start_put(self, upload_id, grant, size, kind="camera-uploads"):
        if kind == "camera-previews":
            return PreviewPut(self, upload_id, size)
        return Put(self, upload_id, size)

    def preview_begin(self, request_id, captured_at, byte_size, sha256):
        self.clock.ms += TLS_MS
        upload_id = str(uuid.uuid4())
        self.previews[upload_id] = {"request_id": request_id, "byte_size": byte_size, "sha256": sha256}
        return {"state": "UPLOAD", "upload_id": upload_id, "grant": "g" * 43}


class PreviewPut(Put):
    def step(self, read_chunk, budget_ms):
        if not self.connected:
            self.platform.clock.ms += TLS_MS
            self.connected = True
            return None
        data = b""
        while len(data) < self.size:
            data += read_chunk(min(4096, self.size - len(data)))
        assert hashlib.sha256(data).hexdigest() == self.platform.previews[self.upload_id]["sha256"]
        self.platform.preview_bytes.append(len(data))
        return (204, None)


class Orchard:
    def __init__(self, root, clock=None):
        (root / "sd").mkdir(parents=True)  # 挂载点 /sd
        self.root = root
        self.clock = clock or Clock()
        self.runtime = SimpleNamespace(clock=self.clock, last_sync_ms=0, sync_due_ms=None,
                                       network_connected=True, wlan=object())
        self.relay = Relay(self.clock)
        self.lan = Lan(self.runtime)
        self.platform = Platform(self.clock)
        self.cameras = {a: Camera(self, n, a) for n, a in BULLETS.items()}
        self.cameras[DOME_ADDRESS] = Camera(self, DOME_NO, DOME_ADDRESS)
        self.card_code = "OK"
        self.store = store_module.CardStore(root=str(root / "sd" / "cam"), os_module=CARD_OS)
        self.settings_path = root / "camera_settings.json"
        self.plan_path = root / "camera-plan.json"
        self.plan_path.write_text(json.dumps(PLAN))
        self.durations = []
        self.write_settings()

    def camera(self, number):
        return next(c for c in self.cameras.values() if c.number == number)

    def write_settings(self, **changes):
        settings = {"schema": "HH-CAMERA-SETTINGS-v1", "user": "admin", "password": PASSWORD,
                    "lan_address": "192.168.50.100", "dome_relay": False, "preset_wait_s": 8}
        settings.update(changes)
        self.settings_path.write_text(json.dumps(settings))
        self.camera(DOME_NO).relay_powered = settings["dome_relay"]

    def attach(self):
        parts = {
            "store": self.store,
            "lan": self.lan,
            "relay": self.relay,
            "mount": lambda: self.card_code,
            "free_bytes": lambda: 10 * GB,
            "uplink": self.platform,
            "socket": SimpleNamespace(socket=lambda *args: Conn(self)),
            "plan_path": str(self.plan_path),
            "os": os,
        }
        return worker_module.attach(self.runtime, str(self.settings_path), parts)

    def run(self, worker, until_ms, stop=None):
        """主循环：每圈 step 一次再睡 100 毫秒。"""
        while self.clock.ms < until_ms:
            if stop is not None and stop():
                return
            started = self.clock.ms
            worker.step(started)
            self.durations.append(self.clock.ms - started)
            self.clock.ms += 100

    def wifi_drops_before_round(self, worker):
        """开机时 WiFi 连着（网口提前打开），09:00 前断掉。"""
        self.run(worker, at("08:59") + 50000)
        self.runtime.network_connected = False

    def queued(self):
        return sorted(n for n in os.listdir(self.root / "sd" / "cam" / "q") if n.endswith(".jpg"))

    def snapshots(self):
        return sum(len(c.authorized("/cgi-bin/snapshot.cgi")) for c in self.cameras.values())


@pytest.fixture
def make_orchard(tmp_path):
    count = [0]

    def make(clock=None):
        count[0] += 1
        return Orchard(tmp_path / f"orchard{count[0]}", clock)

    return make


@pytest.fixture
def orchard(make_orchard):
    return make_orchard()


def failures_of(platform, round_at):
    found = [f for f in platform.failures if f["round_at"] == round_at]
    return sorted((f["camera_no"], f["preset"], f["reason"]) for f in found)


def test_full_round_bullets_during_dome_boot(orchard):
    orchard.write_settings(dome_relay=True, relay_do=1, dome_boot_s=90)
    worker = orchard.attach()
    orchard.run(worker, at("09:10"))

    relay_on = orchard.relay.events[0]
    assert relay_on[1] == "on" and orchard.relay.events[-1][1] == "off"
    bullet_times = [r[0] for n in BULLETS for r in orchard.camera(n).requests if "snapshot" in r[1]]
    dome_times = orchard.camera(DOME_NO).connects
    assert relay_on[0] <= min(bullet_times) and max(bullet_times) < relay_on[0] + 90000
    assert min(dome_times) >= relay_on[0] + 90000

    received = orchard.platform.received
    assert len(received) == 13
    views = [(1, None), (2, None), (3, None)] + [(DOME_NO, p) for p in PRESETS]
    assert sorted((k[0], k[1]) for k in received) == views
    items = list(orchard.platform.uploads.values())
    assert {item["round_at"] for item in items} == {ROUND_9}
    assert all("2026-12-18T09:00:00" <= item["captured_at"] < "2026-12-18T09:50:00" for item in items)
    done = orchard.root / "sd" / "cam" / "done" / "20261218"
    on_card = {hashlib.sha256((done / name).read_bytes()).hexdigest() for name in os.listdir(done)}
    assert on_card == {k[3] for k in received}
    assert worker.status()["pending"] == 0 and orchard.queued() == []


def test_relay_off_mode_skips_relay_and_wait(orchard):
    worker = orchard.attach()
    orchard.run(worker, at("09:10"))

    assert orchard.relay.events == []
    last_bullet = max(r[0] for r in orchard.camera(3).requests if "snapshot" in r[1])
    first_dome = min(r[0] for r in orchard.camera(DOME_NO).requests)
    assert 0 < first_dome - last_bullet < 1000
    assert len(orchard.platform.received) == 13


def test_wrong_password_tried_once_until_settings_change(orchard):
    bad = orchard.camera(2)
    bad.wrong_password = True
    worker = orchard.attach()
    orchard.run(worker, at("09:10"))
    assert len(bad.authorized()) == 1
    assert (2, None, "AUTH_FAILED") in failures_of(orchard.platform, ROUND_9)
    assert PASSWORD not in json.dumps(worker.status())

    orchard.clock.ms = at("11:00")
    orchard.run(worker, at("11:10"))
    assert len(bad.authorized()) == 1
    assert (2, None, "AUTH_FAILED") in failures_of(orchard.platform, "2026-12-18T11:00:00+08:00")

    orchard.write_settings(password="Test-Pass-0002")  # 重新写过密码：设置版本变了
    worker = orchard.attach()
    orchard.clock.ms = at("13:00")
    orchard.run(worker, at("13:10"))
    assert len(bad.authorized()) == 2


def test_camera_clock_is_set_after_every_round(orchard):
    """当天第一轮没连上的相机，下一轮恢复后就对上时；白天断过电的也一样。"""
    def set_times(number):
        found = orchard.camera(number).authorized("/cgi-bin/global.cgi?action=setCurrentTime")
        return [path.split("time=")[1][:15] for _, path, _ in found]

    orchard.camera(2).down = True
    worker = orchard.attach()
    orchard.run(worker, at("09:10"))
    assert set_times(1) == ["2026-12-18%2009"] and set_times(2) == []

    orchard.camera(2).down = False
    orchard.clock.ms = at("11:00")
    orchard.run(worker, at("11:10"))
    assert set_times(1) == ["2026-12-18%2009", "2026-12-18%2011"]
    assert set_times(2) == ["2026-12-18%2011"]


def test_dead_camera_does_not_block_others_and_relay_released(orchard):
    orchard.write_settings(dome_relay=True, relay_do=1, dome_boot_s=90)
    orchard.camera(3).down = True
    orchard.camera(DOME_NO).down = True
    worker = orchard.attach()
    orchard.run(worker, at("09:10"))

    assert sorted((k[0], k[1]) for k in orchard.platform.received) == [(1, None), (2, None)]
    assert failures_of(orchard.platform, ROUND_9) == sorted(
        [(3, None, "UNREACHABLE")] + [(DOME_NO, p, "UNREACHABLE") for p in PRESETS]
    )
    assert orchard.relay.events[-1][1] == "off" and orchard.relay.on_since is None


def test_power_cut_mid_round_resumes_without_duplicates(orchard, monkeypatch):
    worker = orchard.attach()
    orchard.wifi_drops_before_round(worker)
    real_save = orchard.store.save_state
    cut = []

    def save_state(state):
        # 第 5 张已改名进 q/、还没记进 state.json 时断电（Review Focus 2）
        if len(orchard.queued()) == 5 and not cut:
            cut.append(True)
            raise PowerCut
        real_save(state)

    monkeypatch.setattr(orchard.store, "save_state", save_state)
    with pytest.raises(PowerCut):
        orchard.run(worker, at("09:10"))
    assert orchard.snapshots() == 5
    monkeypatch.setattr(orchard.store, "save_state", real_save)

    worker = orchard.attach()
    orchard.run(worker, at("09:10"))
    assert orchard.snapshots() == 13  # 只拍剩下 8 张
    assert len(orchard.queued()) == 13

    orchard.runtime.network_connected = True
    orchard.platform.cut_after_put = 3  # 第 3 张传完、mark_sent 前断电
    with pytest.raises(PowerCut):
        orchard.run(worker, at("09:20"))
    worker = orchard.attach()
    orchard.run(worker, at("09:30"))
    assert orchard.platform.done_answers == 1
    assert len(orchard.platform.received) == 13 and len(orchard.platform.puts) == 13
    assert orchard.queued() == []


def test_backlog_uploads_oldest_first_after_wifi_returns(orchard):
    worker = orchard.attach()
    orchard.wifi_drops_before_round(worker)
    for hour in ("09", "11", "13"):
        orchard.clock.ms = at(hour + ":00")
        orchard.run(worker, at(hour + ":10"))
    assert len(orchard.queued()) == 39 and orchard.platform.claims == []

    orchard.runtime.network_connected = True
    orchard.run(worker, at("13:30"))
    assert len(orchard.platform.order) == 39
    assert orchard.platform.order == sorted(orchard.platform.order)
    sizes = [len(batch) for batch in orchard.platform.claims]
    assert max(sizes) <= 20 and sizes[0] == 20


def test_untrusted_clock_or_bad_card_never_shoots(make_orchard):
    untrusted = make_orchard()
    untrusted.runtime.last_sync_ms = None
    worker = untrusted.attach()
    untrusted.run(worker, at("09:10"))
    assert all(c.requests == [] for c in untrusted.cameras.values())
    assert untrusted.platform.claims == [] and untrusted.platform.plans == 0

    no_card = make_orchard()
    no_card.card_code = "CARD_MISSING"
    worker = no_card.attach()
    no_card.run(worker, at("09:10"))
    assert all(c.requests == [] for c in no_card.cameras.values())
    assert failures_of(no_card.platform, ROUND_9) == sorted(
        [(n, None, "CARD_FULL") for n in BULLETS] + [(DOME_NO, p, "CARD_FULL") for p in PRESETS]
    )


def test_step_respects_budget(orchard):
    worker = orchard.attach()
    orchard.run(worker, at("09:10"))
    assert len(orchard.platform.received) == 13
    # 300 毫秒时间片 + 一次连接（和平台建 TLS）；假相机每收一段 5 毫秒，最多超一段
    assert max(orchard.durations) <= worker_module.STEP_BUDGET_MS + TLS_MS + 5
    assert worker.status()["max_step_ms"] == max(orchard.durations)  # 实物上看的就是这个数


def test_put_later_twice_reclaims_with_fresh_grant(orchard):
    orchard.platform.later_puts = 2
    worker = orchard.attach()
    orchard.run(worker, at("09:30"))
    puts = orchard.platform.puts
    assert puts[0] == puts[1] and puts[2] != puts[1]  # 第二次 LATER 后重新领单换了通行证
    assert len(orchard.platform.received) == 13


def test_wall_clock_has_millisecond_precision(orchard):
    wall = worker_module.WallClock(orchard.runtime, orchard.clock)
    orchard.clock.ms = 1234
    first = wall.now_ms()
    orchard.clock.ms = 1484
    assert wall.now_ms() - first == 250
    assert abs(first - (UNIX0_MS + 1234)) < 1000


def test_load_settings_matches_admin_rules(orchard):
    good = {"schema": "HH-CAMERA-SETTINGS-v1", "user": "admin", "password": PASSWORD,
            "lan_address": "192.168.50.100", "dome_relay": False, "preset_wait_s": 8}
    text = json.dumps(good)
    settings = worker_module.load_settings(text)
    assert settings["version"] == hashlib.sha256(text.encode()).hexdigest()[:16]
    worker_module.load_settings(json.dumps({**good, "dome_relay": True, "relay_do": 2, "dome_boot_s": 0}))
    bad = [
        {"password": "has space1"}, {"password": "short7c"}, {"password": "x" * 33}, {"user": ""},
        {"lan_address": "192.168.50.255"}, {"lan_address": "192.168.50.0"}, {"lan_address": "192.168.050.1"},
        {"preset_wait_s": 1}, {"preset_wait_s": 31}, {"preset_wait_s": "8"}, {"preset_wait_s": 8.0},
        {"preset_wait_s": True}, {"dome_relay": 1}, {"dome_relay": True, "dome_boot_s": 90},
        {"dome_relay": True, "relay_do": 3, "dome_boot_s": 90},
        {"dome_relay": True, "relay_do": 1, "dome_boot_s": 301},
        {"schema": "other"}, {"extra": 1},
    ]
    for change in bad:
        with pytest.raises(worker_module.CameraError) as caught:
            worker_module.load_settings(json.dumps({**good, **change}))
        assert caught.value.reason_code == "CAMERA_SETTINGS_INVALID"
    orchard.settings_path.unlink()
    assert orchard.attach() is None


def test_wifi_down_before_lan_ever_opened_reports_unreachable(orchard):
    orchard.runtime.network_connected = False  # 夜里掉电重启，第一轮前 WiFi 就没连上
    worker = orchard.attach()
    orchard.run(worker, at("09:51"))
    assert all(c.requests == [] for c in orchard.cameras.values())
    orchard.runtime.network_connected = True
    orchard.run(worker, at("10:00"))
    assert failures_of(orchard.platform, ROUND_9) == sorted(
        [(n, None, "UNREACHABLE") for n in BULLETS] + [(DOME_NO, p, "UNREACHABLE") for p in PRESETS]
    )


def test_card_fails_mid_round_reports_rest_as_card_full(orchard, monkeypatch):
    real = orchard.store.begin_photo
    calls = []

    def begin_photo():
        calls.append(1)
        if len(calls) == 3:
            raise store_module.CardError()  # 第 3 张开拍前卡失效
        return real()

    monkeypatch.setattr(orchard.store, "begin_photo", begin_photo)
    worker = orchard.attach()
    orchard.run(worker, at("09:20"))  # 卡出过错，10 分钟后才重挂，已拍的两张那时才传
    assert sorted((k[0], k[1]) for k in orchard.platform.received) == [(1, None), (2, None)]
    assert failures_of(orchard.platform, ROUND_9) == sorted(
        [(3, None, "CARD_FULL")] + [(DOME_NO, p, "CARD_FULL") for p in PRESETS]
    )


def test_one_socket_error_only_costs_that_view(orchard):
    worker = orchard.attach()
    made = []

    def socket(*args):
        made.append(1)
        if len(made) == 5:
            raise OSError(12)  # 盒子一时分不出 socket
        return Conn(orchard)

    worker.socket = SimpleNamespace(socket=socket)
    orchard.run(worker, at("09:10"))
    failures = failures_of(orchard.platform, ROUND_9)
    assert len(failures) == 1 and failures[0][2] == "TIMEOUT"
    assert len(orchard.platform.received) == 12


def test_dome_rejecting_preset_counts_as_timeout(orchard):
    # 球机回 400（Command 现在回 REJECTED）：照片线照旧记 TIMEOUT，不锁相机、不算死机
    orchard.camera(DOME_NO).reject_presets = True
    worker = orchard.attach()
    orchard.run(worker, at("09:10"))
    assert failures_of(orchard.platform, ROUND_9) == [(DOME_NO, p, "TIMEOUT") for p in PRESETS]
    assert sorted((k[0], k[1]) for k in orchard.platform.received) == [(1, None), (2, None), (3, None)]
    dome_moves = [r for r in orchard.camera(DOME_NO).authorized("/cgi-bin/ptz.cgi")]
    assert len(dome_moves) == len(PRESETS)


def test_card_error_round_not_reshot_after_remount(orchard, monkeypatch):
    real = orchard.store.begin_photo
    calls = []

    def begin_photo():
        calls.append(1)
        if len(calls) == 13 + 3:
            raise store_module.CardError()  # 11:00 那轮第 3 张开拍前卡出错
        return real()

    monkeypatch.setattr(orchard.store, "begin_photo", begin_photo)
    worker = orchard.attach()
    orchard.run(worker, at("09:10"))
    orchard.clock.ms = at("11:00")
    orchard.run(worker, at("11:40"))  # 10 分钟后空闲时重挂卡
    round_11 = "2026-12-18T11:00:00+08:00"
    assert len(calls) == 13 + 3
    reported = {(f[0], f[1]) for f in failures_of(orchard.platform, round_11)}
    assert len(reported) == 11
    shot = {(item["camera_no"], item["preset"]) for item in orchard.platform.uploads.values()
            if item["round_at"] == round_11}
    assert shot == {(1, None), (2, None)} and not shot & reported
    assert len(orchard.platform.received) == 15 and len(orchard.platform.failures) == 11


def test_idle_never_touches_default_route(orchard):
    worker = orchard.attach()
    orchard.clock.ms = at("10:00")  # 10 点不拍
    orchard.run(worker, at("10:00") + 100)  # 第一圈取清单（连平台前定一次出口）
    assert orchard.platform.plans == 1
    orchard.lan.keeps = 0
    orchard.run(worker, at("10:00") + 100 + 1000 * 100)  # 空闲 1000 圈
    assert orchard.lan.keeps == 0 and orchard.platform.claims == []


def test_week_without_wifi_does_not_lock_upload(make_orchard, monkeypatch):
    orchard = make_orchard(WrapClock())
    worker = orchard.attach()

    def refuse(items, failures):
        orchard.clock.ms += TLS_MS
        raise Refused(503, None, None)

    monkeypatch.setattr(orchard.platform, "claim", refuse)
    orchard.run(worker, at("09:20"))  # 拍了 13 张，平台一直 503，退避中
    assert len(orchard.queued()) == 13 and orchard.platform.plans >= 1
    plans = orchard.platform.plans  # 清单 10 分钟取一次（退避中不取）
    monkeypatch.undo()

    orchard.runtime.network_connected = False
    orchard.run(worker, orchard.clock.ms + 1000)
    worker.card_ok = False  # 断网期间卡也出过一次错
    worker.card_tried = orchard.clock.ticks_ms()
    orchard.clock.ms += (1 << 29) + 7 * 3600 * 1000  # 毫秒计数转过半圈（断了 6 天多），到 21 点多
    orchard.runtime.network_connected = True
    orchard.runtime.last_sync_ms = orchard.clock.ticks_ms()  # 重连后对过时
    orchard.run(worker, orchard.clock.ms + 3 * 60 * 1000)
    assert worker.card_ok
    assert orchard.platform.plans == plans + 1
    assert len(orchard.platform.received) == 13 and orchard.queued() == []


def test_subnet_clash_mid_round_stops_camera_connects(orchard):
    worker = orchard.attach()
    orchard.run(worker, at("09:10"), stop=lambda: len(orchard.platform.uploads) >= 2)
    orchard.lan.clash = True  # 拍到一半 WiFi 换到了 192.168.50.x 的路由器
    orchard.run(worker, at("09:10"))

    clashed_at = orchard.lan.clashed_at
    assert clashed_at is not None
    late = [t for c in orchard.cameras.values() for t in c.connects if t >= clashed_at]
    assert late == []  # 关了网口以后一台相机都不再连
    shot = {(k[0], k[1]) for k in orchard.platform.received}
    reported = failures_of(orchard.platform, ROUND_9)
    assert reported and all(r[2] == "UNREACHABLE" for r in reported)
    assert len(shot) + len(reported) == 13 and not shot & {(r[0], r[1]) for r in reported}
    assert worker.status()["last_error"] == "LAN_SUBNET_CLASH"

    orchard.clock.ms = at("11:00")
    connects = sum(len(c.connects) for c in orchard.cameras.values())
    orchard.run(worker, at("11:10"))
    assert sum(len(c.connects) for c in orchard.cameras.values()) == connects  # 没换网就不再开网口
    assert len(failures_of(orchard.platform, "2026-12-18T11:00:00+08:00")) == 13


def test_idle_subnet_clash_found_within_a_minute(orchard):
    worker = orchard.attach()
    orchard.clock.ms = at("10:00")
    orchard.run(worker, at("10:00") + 100)
    orchard.lan.keeps = 0
    orchard.lan.clash = True
    changed = orchard.clock.ms
    orchard.run(worker, changed + 1000 * 100)  # 空闲 1000 圈
    assert orchard.lan.keeps == 0
    assert orchard.lan.clashed_at is not None and orchard.lan.clashed_at - changed <= 61000
    assert orchard.lan.checks <= 3
    assert worker.status()["last_error"] == "LAN_SUBNET_CLASH"


def test_subnet_clash_found_mid_round_while_upload_backs_off(orchard, monkeypatch):
    """一轮进行中（等球机开机）、上传在退避里不领单：只读比网段照样约 60 秒内发现撞网段。"""
    orchard.write_settings(dome_relay=True, relay_do=1, dome_boot_s=300)
    claims = []

    def refuse(items, failures):
        claims.append(orchard.clock.ms)
        orchard.clock.ms += TLS_MS
        raise Refused(503, None, None)

    monkeypatch.setattr(orchard.platform, "claim", refuse)
    worker = orchard.attach()
    orchard.run(worker, at("09:10"), stop=lambda: len(claims) >= 3)  # 退避已到 4 分钟
    assert worker.phase != worker_module.IDLE
    keeps = orchard.lan.keeps
    orchard.lan.clash = True
    changed = orchard.clock.ms
    orchard.run(worker, changed + 2 * 60 * 1000)

    assert len(claims) == 3 and orchard.lan.keeps == keeps  # 这段时间没领单、没改出口
    assert orchard.lan.clashed_at is not None and orchard.lan.clashed_at - changed <= 61000
    assert orchard.camera(DOME_NO).connects == []  # 剩下的球机视角不再去连
    reasons = {(f["camera_no"], f["preset"], f["reason"]) for f in worker.state["failures"]
               if f["round_at"] == ROUND_9}
    assert reasons == {(DOME_NO, p, "UNREACHABLE") for p in PRESETS}
    assert worker.phase == worker_module.IDLE and worker.status()["last_error"] == "LAN_SUBNET_CLASH"


def test_card_write_back_failure_is_not_mounted(orchard, monkeypatch):
    """卡挂上了但写回进度报 CardError：不算挂好，这一轮不拍。"""
    def broken(state):
        raise store_module.CardError()

    monkeypatch.setattr(orchard.store, "save_state", broken)
    worker = orchard.attach()
    assert worker._ensure_card(True) is False and not worker.card_ok
    orchard.run(worker, at("09:05"))
    assert orchard.snapshots() == 0


def test_keep_wifi_clash_alone_ends_round(orchard, monkeypatch):
    """只有连平台前的 keep_default 报撞网段（只读比网段一直不报）：worker 照样当场结束这一轮。"""
    worker = orchard.attach()
    orchard.run(worker, at("09:10"), stop=lambda: len(orchard.platform.uploads) >= 2)
    monkeypatch.setattr(orchard.lan, "check_subnet", lambda link: None)
    orchard.lan.clash = True
    orchard.run(worker, at("09:10"))

    clashed_at = orchard.lan.clashed_at
    assert clashed_at is not None
    assert [t for c in orchard.cameras.values() for t in c.connects if t >= clashed_at] == []
    reported = failures_of(orchard.platform, ROUND_9)
    assert reported and all(r[2] == "UNREACHABLE" for r in reported)
    assert worker.phase == worker_module.IDLE and worker.status()["last_error"] == "LAN_SUBNET_CLASH"


def test_settings_trailing_blanks_accepted_and_change_version():
    """后台每次写设置都在末尾加不同的空格/制表符：盒子照样认，设置版本跟着变（认证锁能解）。"""
    body = json.dumps({"schema": "HH-CAMERA-SETTINGS-v1", "user": "admin", "password": PASSWORD,
                       "lan_address": "192.168.50.100", "dome_relay": False, "preset_wait_s": 8})
    first = worker_module.load_settings(body + " \t" * 16 + "\n")
    second = worker_module.load_settings(body + "\t " * 16 + "\n")
    assert first["password"] == second["password"] == PASSWORD
    assert first["version"] != second["version"]


# ---- 调球机任务（第 1C 期 Task 4）：和整点拍照互斥 ----


def ptz_request(orchard, action="GOTO", camera_no=DOME_NO, life_ms=60000):
    return {"action": action, "camera_no": camera_no, "direction": None,
            "expires_at_ms": UNIX0_MS + orchard.clock.ms + life_ms, "preset_no": 3,
            "request_id": str(uuid.uuid4()), "step": None}


def run_ptz(orchard, worker, limit_ms=300000):
    """一圈一圈跑到调球机任务结束（含传预览），回结束时刻。"""
    end = orchard.clock.ms + limit_ms
    while worker.status()["ptz"] is not None:
        assert orchard.clock.ms < end
        worker.step(orchard.clock.ms)
        orchard.clock.ms += 100
    return orchard.clock.ms


def bullet_shots(orchard):
    return sorted(r[0] for n in BULLETS for r in orchard.camera(n).authorized("/cgi-bin/snapshot.cgi"))


def test_ptz_during_round_replies_busy_and_round_completes(orchard):
    worker = orchard.attach()
    orchard.run(worker, at("09:10"), stop=lambda: len(orchard.platform.uploads) >= 2)
    assert worker.phase != worker_module.IDLE
    reports = []
    assert worker.ptz_submit(ptz_request(orchard), lambda *a: reports.append(a)) == "BUSY_ROUND"
    assert worker.status()["ptz"] is None
    orchard.run(worker, at("09:10"))
    assert reports == [] and len(orchard.platform.received) == 13
    assert orchard.platform.previews == {}


def test_round_waits_for_running_ptz_job(orchard):
    worker = orchard.attach()
    orchard.clock.ms = at("10:59") + 55000
    orchard.run(worker, orchard.clock.ms + 100)  # 挂卡、取清单
    reports = []
    request = ptz_request(orchard, life_ms=120000)
    assert worker.ptz_submit(request, lambda *a: reports.append(a)) is None
    assert worker.status()["ptz"] == "GOTO"
    finished = run_ptz(orchard, worker)

    assert finished > at("11:00")  # 到整点时任务还在做
    assert reports == [("OK", None, 10.0, 5.0, 1.0)]
    assert len(orchard.platform.preview_bytes) == 1
    assert bullet_shots(orchard) == []  # 任务结束前一张都没拍
    assert worker.status()["max_step_ms"] <= worker_module.STEP_BUDGET_MS + TLS_MS + 5
    orchard.run(worker, at("11:20"))
    assert bullet_shots(orchard)[0] >= finished
    round_11 = [i for i in orchard.platform.uploads.values() if i["round_at"] == "2026-12-18T11:00:00+08:00"]
    assert len(round_11) == 13 and all(i["captured_at"] < "2026-12-18T11:50:00" for i in round_11)


def test_relay_powered_dome_rejected(orchard):
    orchard.write_settings(dome_relay=True, relay_do=1, dome_boot_s=90)
    worker = orchard.attach()
    orchard.clock.ms = at("10:00")
    orchard.run(worker, at("10:00") + 1000)
    assert worker.ptz_submit(ptz_request(orchard), lambda *a: None) == "RELAY_POWERED"
    orchard.run(worker, at("10:01"))
    assert orchard.relay.events == [] and orchard.camera(DOME_NO).connects == []


def test_unknown_camera_rejected_and_plan_refetch_soon(orchard):
    worker = orchard.attach()
    orchard.clock.ms = at("10:00")
    orchard.run(worker, at("10:00") + 1000)
    assert orchard.platform.plans == 1
    assert worker.ptz_submit(ptz_request(orchard, camera_no=2), lambda *a: None) == "UNKNOWN_CAMERA"  # 枪机
    orchard.run(worker, at("10:01") + 2000)
    assert orchard.platform.plans == 2  # 1 分钟后重取，不等 10 分钟
    assert all(c.connects == [] for c in orchard.cameras.values())


def test_auth_locked_camera_rejected(orchard):
    orchard.camera(DOME_NO).wrong_password = True
    worker = orchard.attach()
    orchard.clock.ms = at("10:00")
    orchard.run(worker, at("10:00") + 1000)
    reports = []
    assert worker.ptz_submit(ptz_request(orchard), lambda *a: reports.append(a)) is None
    run_ptz(orchard, worker)
    assert reports == [("FAILED", "CAMERA_AUTH_FAILED", None, None, None)]
    tries = len(orchard.camera(DOME_NO).authorized())
    assert tries == 1
    assert worker.ptz_submit(ptz_request(orchard), lambda *a: reports.append(a)) == "CAMERA_AUTH_FAILED"
    orchard.run(worker, at("10:05"))
    assert len(orchard.camera(DOME_NO).authorized()) == tries and len(reports) == 1


def test_photo_upload_paused_during_ptz_and_resumes(orchard):
    worker = orchard.attach()
    orchard.wifi_drops_before_round(worker)
    orchard.run(worker, at("09:10"))
    assert len(orchard.queued()) == 13
    orchard.clock.ms = at("09:20")
    orchard.runtime.network_connected = True
    orchard.run(worker, at("09:40"), stop=lambda: worker.put is not None and orchard.platform.received)
    put, handle = worker.put, worker.put_file  # 一张照片传到一半（已连上平台）
    aborted = []
    put.abort = lambda: aborted.append(1)
    puts, claims = len(orchard.platform.puts), len(orchard.platform.claims)
    reports = []
    assert worker.ptz_submit(ptz_request(orchard), lambda *a: reports.append(a)) is None
    worker.step(orchard.clock.ms)
    assert aborted == [1] and handle.closed and worker.put is None and worker.put_file is None
    assert worker.queue and worker.queue[0][1] == put.upload_id  # 单还在
    run_ptz(orchard, worker)
    assert reports[0][0] == "OK"
    assert len(orchard.platform.puts) == puts and len(orchard.platform.claims) == claims
    orchard.run(worker, at("09:40"))
    assert len(orchard.platform.received) == 13 and len(orchard.platform.order) == 13  # 每张只收一次
    assert put.upload_id in orchard.platform.puts and orchard.queued() == []


def test_due_round_not_started_replies_busy(orchard):
    worker = orchard.attach()
    orchard.clock.ms = at("08:59") + 59950
    orchard.run(worker, at("08:59") + 59990)  # 08:59:59.95，空闲
    orchard.clock.ms = at("09:00") + 1500  # 墙钟按整秒起底，误差不到 1 秒
    assert worker.phase == worker_module.IDLE
    reports = []
    assert worker.ptz_submit(ptz_request(orchard), lambda *a: reports.append(a)) == "BUSY_ROUND"
    orchard.run(worker, at("09:10"))
    assert reports == [] and len(orchard.platform.received) == 13


def test_ptz_waits_for_lan_link(make_orchard, monkeypatch):
    for link_after, first_at_least in ((3000, 3000), (None, 10000)):
        orchard = make_orchard()
        worker = orchard.attach()
        orchard.clock.ms = at("10:00")
        orchard.runtime.network_connected = False  # 网口没提前打开
        orchard.run(worker, at("10:00") + 1000)
        orchard.runtime.network_connected = True
        assert not worker.lan_open
        submitted = orchard.clock.ms

        def open_lan(link, submitted=submitted, link_after=link_after, orchard=orchard):
            linked = link_after is not None and orchard.clock.ms - submitted >= link_after
            return "UP" if linked else "NO_LINK"

        monkeypatch.setattr(orchard.lan, "open", open_lan)
        reports = []
        assert worker.ptz_submit(ptz_request(orchard), lambda *a, got=reports: got.append(a)) is None
        run_ptz(orchard, worker)
        first = orchard.camera(DOME_NO).connects[0] - submitted
        assert first_at_least <= first < first_at_least + 1000
        assert reports[0][0] == "OK"  # 假球机不看网线


def test_expired_queued_job_dropped_without_report(orchard):
    worker = orchard.attach()
    orchard.clock.ms = at("10:00")
    orchard.run(worker, at("10:00") + 1000)
    reports = []
    assert worker.ptz_submit(ptz_request(orchard, life_ms=1000), lambda *a: reports.append(a)) is None
    orchard.clock.ms += 2000
    orchard.run(worker, orchard.clock.ms + 1000)
    assert worker.status()["ptz"] is None
    assert reports == [] and orchard.camera(DOME_NO).connects == []


def test_plan_refetched_every_ten_minutes(orchard):
    assert worker_module.PLAN_EVERY_MS == 10 * 60 * 1000
    worker = orchard.attach()
    orchard.clock.ms = at("10:00")
    orchard.run(worker, at("10:00") + 1000)
    assert orchard.platform.plans == 1
    changed = json.loads(json.dumps(PLAN))
    changed["schedule"]["capture_hours"].append(10)
    changed["plan_version"] = "v2"
    orchard.platform.plan_doc = changed
    orchard.run(worker, at("10:10"))
    assert orchard.platform.plans == 1 and bullet_shots(orchard) == []
    orchard.run(worker, at("10:10") + 10000)
    assert orchard.platform.plans == 2
    shots = bullet_shots(orchard)
    assert shots and shots[0] < at("10:10") + 10000  # 新清单一到，这一轮马上开始


def test_ptz_module_import_failure_keeps_rounds(orchard, monkeypatch):
    """盒子上 camera_ptz 导入出错：这条指令回 CAMERA_INTERNAL_ERROR，整点拍照照常。"""
    monkeypatch.setitem(sys.modules, "camera_ptz", None)  # 再导入就抛 ImportError
    load("camera_worker")  # camera_worker 本身导入时不碰 camera_ptz
    worker = orchard.attach()
    orchard.clock.ms = at("10:59") + 55000
    orchard.run(worker, orchard.clock.ms + 100)
    reports = []
    assert worker.ptz_submit(ptz_request(orchard), lambda *a: reports.append(a)) is None
    run_ptz(orchard, worker)
    assert reports == [("FAILED", "CAMERA_INTERNAL_ERROR", None, None, None)]
    orchard.run(worker, at("11:20"))
    round_11 = [i for i in orchard.platform.uploads.values() if i["round_at"] == "2026-12-18T11:00:00+08:00"]
    assert len(round_11) == 13


def test_repeated_unknown_camera_does_not_postpone_plan_fetch(orchard):
    worker = orchard.attach()
    orchard.clock.ms = at("10:00")
    orchard.run(worker, at("10:00") + 1000)
    assert orchard.platform.plans == 1
    for _ in range(3):  # 每 30 秒按一次
        assert worker.ptz_submit(ptz_request(orchard, camera_no=2), lambda *a: None) == "UNKNOWN_CAMERA"
        orchard.run(worker, orchard.clock.ms + 30000)
    assert orchard.platform.plans == 2  # 第一次按后约 1 分钟就取了，没被后面几次往后推


# ---- 跟着在用的网 ----


def test_worker_without_net_switch_still_uses_wifi(orchard):
    worker = orchard.attach()
    orchard.run(worker, at("09:03"))
    assert len(orchard.platform.received) == 13
    assert orchard.lan.links
    assert all(link.kind == "WIFI" and link.iface is orchard.runtime.wlan for link in orchard.lan.links)


def test_worker_uses_link_in_use_and_waits_for_lte(orchard):
    orchard.runtime.link = lte = SimpleNamespace(kind="LTE")
    orchard.runtime.network_connected = False
    worker = orchard.attach()
    orchard.run(worker, at("09:01"))
    assert worker.status()["last_error"] == "LTE_DOWN"
    assert worker.phase != worker_module.IDLE and worker.state["failures"] == []  # 等 4G，不算网口坏

    orchard.runtime.network_connected = True
    orchard.run(worker, at("09:04"))
    assert len(orchard.platform.received) == 13
    assert all(link is lte for link in orchard.lan.links)


def test_busy_true_while_shooting_uploading_or_ptz(orchard):
    worker = orchard.attach()
    orchard.run(worker, at("08:59") + 5000)
    assert worker.busy() is False

    orchard.run(worker, at("09:03"), stop=lambda: worker.phase != worker_module.IDLE)
    assert worker.phase != worker_module.IDLE and worker.busy() is True
    # 拍完了、还在传
    orchard.run(worker, at("09:05"), stop=lambda: worker.phase == worker_module.IDLE and worker.put)
    assert worker.phase == worker_module.IDLE and worker.put is not None and worker.busy() is True
    orchard.run(worker, at("09:05"))
    assert worker.busy() is False

    assert worker.ptz_submit(ptz_request(orchard), lambda *a: None) is None
    assert worker.busy() is True
    run_ptz(orchard, worker)
    assert worker.busy() is False


def test_round_shoots_on_lte_after_wifi_clash(orchard):
    worker = orchard.attach()
    orchard.lan.clash = True
    orchard.run(worker, at("09:03"))
    assert orchard.lan.clashed_kind == "WIFI"
    assert not worker.lan_open and orchard.snapshots() == 0

    orchard.lan.clash = False
    orchard.runtime.link = SimpleNamespace(kind="LTE")  # 换到 4G
    orchard.clock.ms = at("11:00")
    orchard.run(worker, at("11:03"))
    assert worker.lan_open and len(orchard.platform.received) == 13


def test_busy_false_when_only_waiting_for_network(orchard):
    worker = orchard.attach()
    orchard.run(worker, at("09:05"), stop=lambda: worker.phase == worker_module.IDLE and worker.put)
    assert worker.put is not None and worker.busy() is True
    orchard.runtime.network_connected = False  # 传到一半断网
    assert worker.busy() is False
    orchard.runtime.network_connected = True
    assert worker.busy() is True


def test_busy_false_while_round_waits_for_network_to_open_lan(orchard):
    orchard.runtime.network_connected = False  # 网口没开过，又没网
    worker = orchard.attach()
    orchard.run(worker, at("09:01"))
    assert worker.phase != worker_module.IDLE and worker.busy() is False
    orchard.runtime.network_connected = True
    orchard.run(worker, at("09:04"), stop=lambda: worker.lan_open)
    assert worker.phase != worker_module.IDLE
    orchard.runtime.network_connected = False  # 网口开了，断网也照拍
    assert worker.busy() is True


def test_link_change_checks_subnet_at_once(orchard):
    address = [None]
    wifi, lte = (SimpleNamespace(kind=kind, info=lambda: address[0]) for kind in ("WIFI", "LTE"))
    orchard.runtime.link = wifi
    worker = orchard.attach()
    orchard.clock.ms = at("10:00")
    orchard.run(worker, at("10:00") + 5000)
    checks = orchard.lan.checks
    orchard.run(worker, at("10:00") + 10000)
    assert orchard.lan.checks == checks  # 没换网：60 秒一次

    orchard.runtime.link = lte
    orchard.lan.clash = True
    orchard.run(worker, at("10:00") + 15000)
    assert orchard.lan.clashed_at is None  # 新的网还没地址：查不了
    address[0] = ("192.168.50.7", "255.255.255.0", "192.168.50.1", "192.168.50.1")
    now = orchard.clock.ms
    orchard.run(worker, now + 1000)
    assert orchard.lan.clashed_at == now and not worker.lan_open


# ---- 拍照时间到分钟、“马上拍一次”（2.5.2-ed2）----


def unix(hhmm, day=18):
    return calendar.timegm((2026, 12, day, 0, 0, 0)) + (int(hhmm[:2]) - 8) * 3600 + int(hhmm[3:]) * 60


def use_times(orchard, *times, **extra):
    minutes = [int(t[:2]) * 60 + int(t[3:]) for t in times]
    plan = json.loads(json.dumps(PLAN))
    plan["schedule"].update(capture_hours=[m // 60 for m in minutes if m % 60 == 0], capture_minutes=minutes, **extra)
    plan["plan_version"] = json.dumps(plan["schedule"])
    orchard.platform.plan_doc = plan


def rounds_of(orchard):
    return sorted({item["round_at"][11:16] for item in orchard.platform.uploads.values()})


def test_due_round_by_minute():
    due, times = worker_module.due_round, [495, 510, 1435]  # 8:15、8:30、23:55
    assert due(unix("08:14") + 59, times, {}) is None
    assert due(unix("08:15") + 7, times, {}) == "2026-12-18T08:15:00+08:00"
    assert due(unix("08:30"), times, {}) == "2026-12-18T08:30:00+08:00"  # 下一个到了就按下一个
    assert due(unix("09:20"), times, {}) is None  # 过了 50 分钟
    assert due(unix("00:10", 19), times, {}) == "2026-12-18T23:55:00+08:00"  # 跨零点
    done = {"round_done": "2026-12-18T08:30:00+08:00"}
    assert due(unix("08:40"), times, done) is None
    assert due(unix("08:40"), [495], done) is None  # 刚拍过 8:30，再把它删掉：不回头拍 8:15
    assert due(unix("08:40"), times, {"round_done": "2027-12-18T08:30:00+08:00"}) is not None  # 坏记录不挡
    assert due(unix("08:40"), [], {}) is None


def test_round_end_uses_same_clock_as_round_at():
    for day, hhmm in ((18, "08:15"), (31, "23:55"), (1, "00:00")):
        seconds = unix(hhmm, day)
        assert worker_module._unix(worker_module._minute_iso(seconds)) == seconds
    for seconds in (951782400, 1709136000, 1740787200, 1798732800):  # 闰日、三月初、元旦前后
        assert worker_module._unix(worker_module._minute_iso(seconds)) == seconds


def test_minute_times_are_shot_and_uploaded(orchard):
    use_times(orchard, "09:05", "09:15", "10:00")
    worker = orchard.attach()
    orchard.run(worker, at("10:10"))
    assert rounds_of(orchard) == ["09:05", "09:15", "10:00"]
    assert len(orchard.platform.received) == 39


def test_old_plan_with_hours_only_still_works(orchard):
    worker = orchard.attach()  # PLAN 里没有 capture_minutes
    orchard.run(worker, at("09:10"))
    assert rounds_of(orchard) == ["09:00"]


def test_bad_minutes_keep_the_old_plan(orchard):
    use_times(orchard, "09:05", capture_now=61)
    worker = orchard.attach()
    orchard.run(worker, at("09:10"))
    assert rounds_of(orchard) == ["09:00"] and worker.last_error == "CAMERA_PLAN_INVALID"


def test_capture_now_shoots_within_seconds_of_refresh_and_only_once(orchard):
    use_times(orchard, "11:00")
    worker = orchard.attach()
    app = SimpleNamespace(capabilities={}, seen=[])
    app._handle_desired = app.seen.append
    worker_module.listen(app, worker)
    assert app.capabilities == {"camera_times_v1": True}
    orchard.run(worker, at("09:03") + 20000)
    assert orchard.platform.plans == 1 and orchard.snapshots() == 0
    use_times(orchard, "11:00", capture_now=unix("09:03"))
    app._handle_desired(b"other")
    app._handle_desired(worker_module.REFRESH)
    orchard.run(worker, at("09:03") + 30000)
    assert app.seen == [b"other"] and orchard.platform.plans == 2 and orchard.snapshots() >= 1
    orchard.run(worker, at("09:30"))
    assert rounds_of(orchard) == ["09:03"] and len(orchard.platform.received) == 13
    again = orchard.attach()  # 断电重启，清单里还带着那一次：不重拍
    orchard.run(again, at("09:40"))
    assert len(orchard.platform.received) == 13


def test_capture_now_just_before_a_due_time_keeps_both_rounds(orchard):
    use_times(orchard, "09:04", capture_now=unix("09:03"))
    orchard.plan_path.write_text(json.dumps(orchard.platform.plan_doc))
    worker = orchard.attach()
    orchard.clock.ms = at("09:03") + 50000
    orchard.run(worker, at("09:20"))
    assert rounds_of(orchard) == ["09:03", "09:04"] and len(orchard.platform.received) == 26


def test_stale_capture_now_is_ignored(orchard):
    use_times(orchard, "11:00", capture_now=unix("09:00"))
    orchard.plan_path.write_text(json.dumps(orchard.platform.plan_doc))
    worker = orchard.attach()
    orchard.clock.ms = at("09:16")
    orchard.run(worker, at("09:20"))
    assert orchard.snapshots() == 0


def test_stuck_round_gives_way_to_the_next_time(orchard):
    """断网开不了网口：上一轮到下一个拍照时间就结束，网来了拍的是下一轮。"""
    use_times(orchard, "09:05", "09:15")
    worker = orchard.attach()
    orchard.run(worker, at("09:04"))
    orchard.lan.up = worker.lan_open = False
    orchard.runtime.network_connected = False
    orchard.run(worker, at("09:16"))
    orchard.runtime.network_connected = True
    orchard.run(worker, at("09:25"))
    assert rounds_of(orchard) == ["09:15"]
    assert len(failures_of(orchard.platform, "2026-12-18T09:05:00+08:00")) == 13
