"""上传联调脚本 firmware/ed2_checks/camera_1b_upload.py 的主机冒烟：真 camera_worker + 真 camera_store，
假时钟、假相机（经假 socket 回放大华的回答）、假平台、假内部闪存（临时目录 + 可改的剩余空间）。"""

import calendar
import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
FIRMWARE = ROOT / "firmware/ed1_v2"
sys.path.insert(0, str(FIRMWARE))


def load(name, path):
    spec = importlib.util.spec_from_file_location("ed2_upload_check_test_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


worker_module = load("camera_worker", FIRMWARE / "camera_worker.py")
store_module = sys.modules["camera_store"]
# worker_module 抓图时读这份 camera_dahua 的 MAX_BYTES；脚本却按名字去 sys.modules 里找来改。
# 更早的测试跑 main.py 时会把 camera_* 从 sys.modules 弹掉或换成另一份，所以这里先记下来，跑的时候放回去
dahua_module = sys.modules["camera_dahua"]
assert worker_module.Snapshot is dahua_module.Snapshot
Refused = worker_module.Refused
script = load("camera_1b_upload", ROOT / "firmware/ed2_checks/camera_1b_upload.py")

PASSWORD = "Test-Pass-0001"
GRANT = "G" * 43
# 假时钟 0 毫秒 = 北京时间 2026-12-20 14:10:00；拍照计划里没有 14 点
UNIX0_MS = calendar.timegm((2026, 12, 20, 6, 10, 0)) * 1000
ROUND_14 = "2026-12-20T14:00:00+08:00"
BULLETS = {1: "192.168.50.101", 2: "192.168.50.102"}
DOME = (3, "192.168.50.105")
SCHEDULE = {"ai_hours": [9], "capture_hours": [7, 9], "night_end": "06:00", "night_start": "19:00"}
CHALLENGE = 'WWW-Authenticate: Digest realm="Login to cam", qop="auth", nonce="abc123", opaque="op42"'
KB = 1024


def plan_of(cameras):
    return {"cameras": cameras, "schedule": SCHEDULE, "timezone": "Asia/Shanghai", "plan_version": "v1"}


BULLET_PLAN = [{"kind": "BULLET", "lan_address": a, "presets": [], "slot_no": n} for n, a in BULLETS.items()]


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
        return (UNIX0_MS + self.ms) // 1000


def jpeg(seed, size=3000):
    sof = bytes([0xFF, 0xC0, 0x00, 0x11, 0x08, 0x05, 0xA0, 0x0A, 0x00]) + b"\x03" * 10  # 2560 x 1440
    head = b"\xff\xd8" + sof + b"\xff\xda\x00\x08" + seed.encode().ljust(6, b"\x00")[:6]
    return head + bytes((i * 7 + len(seed)) % 251 for i in range(size - len(head) - 2)) + b"\xff\xd9"


class Conn:
    """一台假大华相机：先回 401 要认证；带认证后抓图给 JPEG；球机转预置位回 400（没存预置位）。"""

    def __init__(self, site):
        self.site = site
        self.reply = b""

    def settimeout(self, seconds):
        pass

    def connect(self, address):
        self.address = address[0]
        self.site.connects.append(address[0])

    def sendall(self, data):
        text = data.decode()
        path = text.split(" ")[1]
        if "Authorization: Digest" not in text:
            self.reply = ("HTTP/1.1 401 Unauthorized\r\n" + CHALLENGE + "\r\n\r\n").encode()
        elif "GotoPreset" in path:
            self.reply = b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n"
        elif self.address in self.site.huge:
            self.reply = b"HTTP/1.1 200 OK\r\nContent-Length: 2000000\r\n\r\n"  # 超过本次 F5 的 1MB 上限
        else:
            self.site.shots += 1
            body = jpeg(f"shot-{self.site.shots}")
            self.reply = f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body

    def recv(self, size):
        self.site.clock.ms += 5
        part, self.reply = self.reply[:size], self.reply[size:]
        return part

    def close(self):
        pass


class Put:
    def __init__(self, platform, upload_id, size):
        self.platform, self.upload_id, self.size = platform, upload_id, size
        self.code = None

    def abort(self):
        pass

    def step(self, read_chunk, budget_ms):
        data = b""
        while len(data) < self.size:
            data += read_chunk(min(4096, self.size - len(data)))
        if self.platform.later_puts > 0:
            self.platform.later_puts -= 1
            return (503, None)
        item = self.platform.uploads[self.upload_id]
        assert hashlib.sha256(data).hexdigest() == item["sha256"] and len(data) == item["byte_size"]
        self.platform.received.append(item)
        return (204, None)


class Platform:
    def __init__(self, plan, claim_refusal=None):
        self.plan_value = plan
        self.claim_refusal = claim_refusal
        self.later_puts = 0
        self.plans = 0
        self.uploads = {}
        self.received = []
        self.failures = []

    def plan(self):
        self.plans += 1
        return json.loads(json.dumps(self.plan_value))

    def claim(self, items, failures):
        if self.claim_refusal is not None:
            raise Refused(*self.claim_refusal)
        self.failures.extend(failures)
        answers = []
        for n, item in enumerate(items):
            upload_id = f"00000000-0000-4000-8000-{len(self.uploads) + n:012d}"
            self.uploads[upload_id] = dict(item)
            answers.append({"state": "UPLOAD", "upload_id": upload_id, "grant": GRANT})
        return {"items": answers, "failures_recorded": len(failures)}

    def start_put(self, upload_id, grant, size):
        return Put(self, upload_id, size)


class Lan:
    def open(self, wlan):
        return "UP"

    def keep_wifi_default(self, wlan):
        return None

    def check_subnet(self, wlan):
        return None


class Site:
    def __init__(self, tmp_path, plan, free_kb=50 * 1024, claim_refusal=None):
        self.clock = Clock()
        self.connects = []
        self.huge = set()  # 这些地址的相机回超过上限的照片
        self.shots = 0
        self.free_kb = free_kb
        self.root = tmp_path / "camup"
        self.platform = Platform(plan, claim_refusal)
        self.runtime = SimpleNamespace(clock=self.clock, last_sync_ms=0, sync_due_ms=None,
                                       network_connected=True, wlan=object())
        names = ("remove", "mkdir", "stat", "listdir", "rename", "rmdir")
        self.os = SimpleNamespace(**{n: getattr(os, n) for n in names},
                                  statvfs=lambda path: (1024, 1024, 100000, self.free_kb, self.free_kb))
        raw = json.dumps({"schema": "HH-CAMERA-SETTINGS-v1", "user": "admin", "password": PASSWORD,
                          "lan_address": "192.168.50.100", "dome_relay": False, "preset_wait_s": 2})
        self.settings = worker_module.load_settings(raw)
        self.parts = {"store": None, "lan": Lan(), "relay": None, "mount": None, "free_bytes": None,
                      "uplink": self.platform, "socket": SimpleNamespace(socket=lambda *args: Conn(self)),
                      "plan_path": None, "os": os}

    def run(self):
        previous = sys.modules.get("camera_dahua")
        sys.modules["camera_dahua"] = dahua_module  # 让脚本改的就是 worker_module 用的那份
        try:
            return script.run_session(worker_module, store_module, self.runtime, self.settings, self.parts,
                                      os_module=self.os, root=str(self.root), limit_ms=6 * 60000)
        finally:
            if previous is None:
                sys.modules.pop("camera_dahua", None)
            else:
                sys.modules["camera_dahua"] = previous

    def files(self, folder):
        path = self.root / folder
        return sorted(p.name for p in path.rglob("*") if p.is_file()) if path.exists() else []


def test_empty_plan_tells_what_to_set_in_admin(tmp_path, capsys):
    site = Site(tmp_path, plan_of([]))
    summary = site.run()
    out = capsys.readouterr().out
    assert summary["ended"] == "NO_VIEWS"
    assert "后台要先做" in out and "测试地块" in out
    assert site.connects == [] and site.platform.received == []


def test_two_bullets_shot_and_uploaded_then_cleaned(tmp_path, capsys):
    dome = {"kind": "PTZ", "lan_address": DOME[1], "presets": [1], "slot_no": DOME[0]}
    site = Site(tmp_path, plan_of(BULLET_PLAN + [dome]))
    summary = site.run()
    out = capsys.readouterr().out

    assert summary["ended"] == "DONE"
    assert (summary["shot"], summary["sent"], summary["views"]) == (2, 2, 3)
    got = sorted((item["camera_no"], item["preset"], item["round_at"]) for item in site.platform.received)
    assert got == [(1, None, ROUND_14), (2, None, ROUND_14)]  # 14 点不在拍照计划里也立刻拍
    assert [(f["camera_no"], f["preset"], f["reason"]) for f in site.platform.failures] == [(3, 1, "TIMEOUT")]
    assert "传上了（204）" in out and "HTTP/1.1 400" in out and "球机里多半没存这个预置位" in out
    assert summary["removed"] == 2 and summary["kept"] == 0
    assert site.files("done") == [] and site.files("q") == [] and site.files("tmp") == []
    assert PASSWORD not in out and GRANT not in out
    # 只改这次 F5 里的模块：跑完原样放回
    assert worker_module.LAST_MINUTE == 50 and worker_module.due_round.__name__ == "due_round"
    assert store_module.MIN_FREE == 100 * 1024 * 1024


def test_platform_refusal_prints_reason_and_keeps_photos(tmp_path, capsys):
    site = Site(tmp_path, plan_of(BULLET_PLAN), claim_refusal=(403, "GATEWAY_NOT_IN_SERVICE"))
    summary = site.run()
    out = capsys.readouterr().out
    assert summary["ended"] == "REFUSED"
    assert "HTTP 403，原因码 GATEWAY_NOT_IN_SERVICE" in out
    assert summary["shot"] == 2 and summary["sent"] == 0 and summary["kept"] == 2
    assert len([n for n in site.files("q") if n.endswith(".jpg")]) == 2
    assert site.clock.ms < 60000  # 再等也没用，不跑满 6 分钟


def test_low_flash_does_not_run(tmp_path, capsys):
    site = Site(tmp_path, plan_of(BULLET_PLAN), free_kb=1000)
    summary = site.run()
    assert summary == {"ended": "NO_SPACE"}
    assert "少于 1,500 KB 就不跑" in capsys.readouterr().out
    assert site.platform.plans == 0 and not site.root.exists()


def test_crossing_the_hour_uploads_only_one_round(tmp_path):
    """14:59:58 开跑，第一张 PUT 回 503 退避 1 分钟拖过整点；15 点在“几点拍”里也不再开第二轮。"""
    plan = plan_of(BULLET_PLAN)
    plan["schedule"] = dict(SCHEDULE, capture_hours=[7, 9, 15])
    site = Site(tmp_path, plan)
    site.clock.ms = (49 * 60 + 58) * 1000  # 14:10:00 + 49 分 58 秒 = 14:59:58
    site.platform.later_puts = 1
    summary = site.run()
    assert summary["ended"] == "DONE"
    assert sorted((item["camera_no"], item["round_at"]) for item in site.platform.received) == [
        (1, ROUND_14), (2, ROUND_14)]
    assert site.shots == 2


def test_flash_for_views_uses_same_measure_as_each_photo(tmp_path, capsys):
    """开跑前按“一张最大 + 留给盒子的 + 每个视角一般大小”算：够开跑但放不下这一轮就不拍。"""
    site = Site(tmp_path, plan_of(BULLET_PLAN), free_kb=1800)  # 过了 1,500 KB 的门槛
    summary = site.run()
    assert summary["ended"] == "NO_SPACE_FOR_VIEWS"
    assert site.shots == 0 and site.platform.received == []


def test_started_at_end_of_59_says_hour_passed(tmp_path, capsys):
    """14:59:59 开跑，取清单用了 1.5 秒、取到时已过整点：这次不拍，提示过了整点再按 F5，
    不打印“最后的错误 None”。"""
    site = Site(tmp_path, plan_of(BULLET_PLAN))
    site.clock.ms = (49 * 60 + 59) * 1000  # 14:10:00 + 49 分 59 秒 = 14:59:59
    fetch = site.platform.plan

    def slow_plan():
        site.clock.ms += 1500
        return fetch()

    site.platform.plan = slow_plan
    summary = site.run()
    out = capsys.readouterr().out
    assert summary["ended"] == "HOUR_PASSED"
    assert "过了整点，这次不拍，请过了整点再按 F5" in out and "None" not in out
    assert site.shots == 0


def test_too_large_is_judged_per_view(tmp_path, capsys):
    """1号照片超过 1MB，之后上传又出过别的错（全局错误码被盖掉）：1号照样说超过上限。"""
    site = Site(tmp_path, plan_of(BULLET_PLAN))
    site.huge.add(BULLETS[1])
    site.platform.later_puts = 1  # 2号第一次 PUT 回 503，状态机最后的错误码不再是 PHOTO_TOO_LARGE
    summary = site.run()
    out = capsys.readouterr().out
    assert summary["shot"] == 1 and summary["sent"] == 1
    assert "1号：没拍到（照片超过 1000000 字节，这次不传）" in out
    assert "2号：拍到" in out
