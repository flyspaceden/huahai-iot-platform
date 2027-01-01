"""整台盒子换网：真的主程序、换网、相机一起跑，网络和平台是假的。

每条都看平台那头：读数一条不少、编号连着、盒子身份没变、照片没丢。
"""

import hashlib
import importlib
import io
import json
import re
import subprocess
import sys
import tarfile
import types
from pathlib import Path

import box_fakes
import pytest
import test_ed2_camera_worker as orchard_fakes
from box_fakes import HOUR, KEY, MINUTE, NODE, snapshot
from test_ed2_net_switch_exchange import VERSION, Platform, wire
from test_ed2_net_switch_failover import HOME, ORCHARD, camera_uplink, net_switch, plan

from huahai_iot.app_release import ReleaseRecord, build_release_offer

ROOT = Path(__file__).resolve().parents[1]
FIRMWARE = ROOT / "firmware/ed1_v2"
FIELD_COMMIT = "24660609"  # 按它打的包和现场的 2.3.0-ed2 指纹一样
PROGRAM = tuple(path.stem for path in FIRMWARE.glob("*.py") if path.stem != "app_slots")
PHOTOS = 13  # 每轮 3 台枪机各 1 张、球机 10 个预置位
CHANNELS = 5
ROUND = 2 * CHANNELS  # 两只探头各读一次
DARK_MS = 90 * 1000  # 换网时最多多久没有读数


class Air(box_fakes.Server):
    """现场有哪些网、平台收到了什么。wifi：名称 -> 密码；internet：连得上网但出不去时改成 False。"""

    def __init__(self, clock, quota=None):
        super().__init__(clock, quota)
        self.wifi = {HOME["ssid"]: HOME["password"]}
        self.sim = True
        self.internet = True
        self.refuse = False  # 平台不收这台盒子（只用来装“新程序连不上”）
        self.wlan = self.modem = None
        self.identities, self.via, self.faults = set(), [], []

    @property
    def link(self):
        wifi, lte = self.wlan.isconnected(), self.modem.isconnected()
        if wifi and lte:
            self.faults.append("同时连着两种网")
        return "WIFI" if wifi else "LTE" if lte else None

    @property
    def online(self):
        return self.internet and self.link is not None

    @online.setter
    def online(self, _value):
        pass

    def client(self, *args, **kwargs):
        self.identities.add(repr((args[0], kwargs.get("user"), kwargs.get("password"))))
        return AirClient(self)

    def telemetry(self, body):
        self.via.append((self.clock.total, self.link))
        super().telemetry(body)


class AirClient(box_fakes.Client):
    """消息通道绑在建立时的那种网上：换了网，旧通道就不通了。"""

    def _alive(self):
        server = self.server
        if server.refuse:
            raise OSError(111)
        if not server.online or server.link != self.link:
            server.clock.sleep_ms(10000)
            raise OSError(110)
        super()._alive()

    def connect(self):
        self.link = self.server.link
        super().connect()

    def check_msg(self):
        if self.server.link == self.link:
            super().check_msg()


class Wlan(box_fakes.Wlan):
    """记住要连的名称和密码，路由器回来会自己连上；连上要 3 秒。"""

    def __init__(self, server, unused=False):
        super().__init__(server, unused)
        self.want, self.since = None, 0
        server.wlan = self

    def active(self, value=None):
        if value is False:
            self.want = None
        return super().active(value)

    def connect(self, ssid, password):
        super().connect(ssid, password)
        self.want, self.since = (ssid, password), self.server.clock.total

    def disconnect(self):
        super().disconnect()
        self.want = None

    def isconnected(self):
        return bool(self.want and self.server.wifi.get(self.want[0]) == self.want[1]
                    and self.server.clock.total - self.since >= 3000)

    def status(self, name=None):
        if name == "rssi" or self.want is None:
            return super().status(name)
        name, password = self.want
        if self.server.wifi.get(name) == password or self.server.clock.total - self.since < 3000:
            return 0
        return 202 if name in self.server.wifi else 201


class Lte(box_fakes.Lte):
    def __init__(self, server, calls=None):
        super().__init__(server, calls)
        server.modem = self

    def connect_unb(self):
        self.works = self.server.sim
        super().connect_unb()

    def isconnected(self):
        return self.up and self.server.sim

    def status(self):
        return 6 if self.isconnected() else 0


class OrchardClock:
    """假果园直接改 ms；这里接到整台盒子的时钟上。"""

    def __init__(self, clock):
        self.clock = clock

    @property
    def ms(self):
        return self.clock.total

    @ms.setter
    def ms(self, value):
        self.clock.sleep_ms(value - self.clock.total)

    def __getattr__(self, name):
        return getattr(self.clock, name)


class PhotoService:
    """平台收图那头，要有网才到得了；传一半换了网，这张算没传成。"""

    def __init__(self, air, platform):
        self.air, self.platform = air, platform

    def _reach(self):
        if not self.air.online:
            self.air.clock.sleep_ms(5000)
            raise orchard_fakes.worker_module.Refused(0, None, "CONNECT_FAILED")

    def plan(self):
        self._reach()
        return self.platform.plan()

    def claim(self, items, failures):
        self._reach()
        return self.platform.claim(items, failures)

    def start_put(self, *args):
        put, air, link = self.platform.start_put(*args), self.air, self.air.link

        def step(read, budget):
            if not air.online or air.link != link:
                return 0, None
            return put.step(read, budget)

        return types.SimpleNamespace(step=step, abort=put.abort, code=None)


class OldLan:
    """2.3.0 的相机程序调网口时交的是 WiFi 网卡，不是“在用的网”。"""

    def __init__(self, lan):
        self.lan, self.link = lan, types.SimpleNamespace(kind="WIFI")

    def open(self, _wlan):
        return self.lan.open(self.link)

    def check_subnet(self, _wlan):
        return self.lan.check_subnet(self.link)

    def keep_wifi_default(self, _wlan):
        return self.lan.keep_default(self.link)


class Site:
    """现场一台 ED2：两路探头、相机、WiFi 和 4G，加上平台。power_on 之后 run。"""

    def __init__(self, root, monkeypatch, photos=False):
        for name, value in (("Server", Air), ("Wlan", Wlan), ("Lte", Lte)):
            monkeypatch.setattr(box_fakes, name, value)
        self.monkeypatch = monkeypatch
        self.box = box = box_fakes.Box(root, monkeypatch, "ED2")
        self.air, self.clock = box.server, box.clock
        box.configure(snapshot("ED2"))
        self.platform = Platform()
        self.platform.reachable = self.reachable
        monkeypatch.setattr(camera_uplink, "connector", self.platform.connector)
        self.photos = self._orchard(root) if photos else None
        self.taken, self.boots = 0, []
        self.slots = None
        self.programs = {"new": ({name: sys.modules.get(name) for name in PROGRAM}, box_fakes.application,
                                 box_fakes.network_runtime, orchard_fakes.worker_module)}

    def reachable(self):
        if self.air.online and not self.air.refuse:
            return True
        self.clock.sleep_ms(5000)
        return False

    def _orchard(self, root):
        orchard = orchard_fakes.Orchard(root, OrchardClock(self.clock))
        hours = dict(orchard_fakes.PLAN["schedule"], capture_hours=list(range(24)))
        orchard.platform.plan_doc = dict(orchard_fakes.PLAN, schedule=hours)
        orchard.plan_path.write_text(json.dumps(orchard.platform.plan_doc))
        self.photo_platform = orchard.platform
        orchard.platform = PhotoService(self.air, orchard.platform)
        self.lan = orchard.lan
        return orchard

    def _attach_camera(self, runtime):
        if self.photos is None:
            return None
        self.photos.runtime = self.lan.runtime = runtime
        return self.photos.attach()

    # ---- 开机、跑、断电 ----

    def _load(self, name):
        """换成这一版程序的模块。"""
        modules, application, network_runtime, worker = self.programs[name]
        for module in PROGRAM:
            sys.modules.pop(module, None)
            if modules.get(module) is not None:
                sys.modules[module] = modules[module]
        sys.modules["camera_worker"] = types.SimpleNamespace(attach=self._attach_camera)
        self.monkeypatch.setattr(box_fakes, "application", application)
        self.monkeypatch.setattr(box_fakes, "network_runtime", network_runtime)
        self.monkeypatch.setattr(orchard_fakes, "worker_module", worker)
        if self.photos:
            self.photos.lan = self.lan if name == "new" else OldLan(self.lan)

    def power_on(self):
        """断电再开、重启都走这里；按程序槽决定跑哪一版。"""
        name = "new"
        if self.slots is not None:
            state = self.slots.state()
            if state["pending_slot"] is not None:
                state = self.slots.trial_boot()
            name = {"1.0.0": "old", "2.0.0": "new"}[state["pending_version"] or state["active_version"]]
            self.air.refuse = self.new_is_broken and name == "new"
        self._load(name)
        self.boots.append((self.clock.total, name))
        self.air.outbound.clear()
        self.air.wlan = self.air.modem = None
        self.box.boot()
        if self.slots is not None:
            self.box.app.download_transport = self.box.app.app_slots.transport = self.downloads
        self._count(0)
        return self

    def _count(self, before):
        """开机后还没对上时间时读的，盒子不知道几点读的，本来就不留。"""
        if self.box.app.clock_trusted:
            self.taken += CHANNELS * (self._reads() - before)

    def _reads(self):
        return sum(len(uart.requests) for uart in self.box.machine.uarts.values())

    def run(self, amount, until=lambda: False):
        end, resets = self.clock.total + amount, len(self.box.resets)
        while self.clock.total < end and not until():
            before = self._reads()
            self.box.app.step(self.clock.ticks_ms())
            self._count(before)
            self.clock.sleep_ms(100)
            if len(self.box.resets) > resets:
                resets = len(self.box.resets)
                self.clock.sleep_ms(3000)
                self.power_on()
        assert self.air.faults == []
        return self

    def wait(self, until, limit):
        self.run(limit, until)
        assert until(), "等了这么久还没到"
        return self

    # ---- 平台看到的 ----

    def report(self):
        return self.platform.reports[-1]

    def use(self, settings):
        """在平台上存一份联网设置，等盒子用上。"""
        self.platform.desired = settings
        return self.wait(lambda: self.platform.reports and
                         self.report()["active_version"] == settings["version"], 40 * MINUTE)

    def arriving(self, link, since):
        """since 之后的读数是不是都从这种网来的。"""
        links = {via for at, via in self.air.via if at >= since}
        return links == {link}

    def assert_nothing_lost(self, dark=DARK_MS):
        """停下探头，等补传完，再到平台上数。dark：两次读数最多隔多久（重启要多给）。"""
        self.wait(lambda: self.box.app.client is not None, 90 * MINUTE)
        for child in self.box.app.scheduler._schedulers:
            child.devices = []
        self.run(15 * MINUTE)
        stored = self.air.stored
        # 读数几秒写一次盘，断电、重启的那一刻可能丢掉刚读的一轮；别的一条都不能少
        assert 0 <= self.taken - len(stored) <= (len(self.boots) - 1) * ROUND and stored
        parts = [re.fullmatch("ed1v2-([0-9a-f]{32})-([0-9]+)", name).groups() for name in stored]
        streams = {stream: sorted(int(number) for name, number in parts if name == stream)
                   for stream, _number in parts}
        assert len(streams) == len(self.boots)  # 每次开机用新的编号前缀，从 0 数起
        assert all(numbers == list(range(len(numbers))) for numbers in streams.values())
        for channel in {item["channel_id"] for item in stored.values()}:
            times = sorted(item["observed_at_ms"] for item in stored.values()
                           if item["channel_id"] == channel)
            assert max(b - a for a, b in zip(times, times[1:], strict=False)) <= dark
        assert {hello["node"] for hello in self.air.hellos} == {NODE} and len(self.air.identities) == 1
        assert self.box.app.clock_trusted

    def assert_every_photo_arrived(self, rounds):
        """每一轮 13 个画面都到了平台，没有报失败的，卡上也没有剩下没传的。"""
        got = [(item["round_at"], item["camera_no"], item["preset"])
               for item in self.photo_platform.uploads.values()
               if self.photo_platform.key(item) in self.photo_platform.received]
        assert self.photo_platform.failures == [] and self.photos.queued() == []
        assert len(set(got)) == rounds * PHOTOS and len(self.photo_platform.received) == rounds * PHOTOS


@pytest.fixture
def site(tmp_path, monkeypatch):
    kept = {name: sys.modules.get(name) for name in PROGRAM}
    yield lambda **options: Site(tmp_path, monkeypatch, **options)
    for name, module in kept.items():
        sys.modules.pop(name, None)
        if module is not None:
            sys.modules[name] = module


# ---- 换网 ----


def test_wifi_to_lte_change_keeps_readings_and_photos(site):
    here = site(photos=True).power_on().run(55 * MINUTE)
    assert len(here.photo_platform.received) == PHOTOS and here.arriving("WIFI", 0)
    here.platform.desired = wire(backup=False, wifi=None)
    here.run(6 * MINUTE)  # 整点又在拍：换网要等它拍完
    here.wait(lambda: here.report()["active_version"] == VERSION, 30 * MINUTE)
    changed = here.clock.total
    assert (here.report()["link"], here.report()["role"]) == ("LTE", "PRIMARY")
    here.wait(lambda: here.clock.total >= 2 * HOUR + 20 * MINUTE, 3 * HOUR)
    assert here.arriving("LTE", changed + MINUTE)
    assert "wifi_ssid_hex" not in here.air.hellos[-1]["capabilities"]
    here.assert_nothing_lost()
    here.assert_every_photo_arrived(3)
    assert len(here.boots) == 1


def test_wrong_password_falls_back_and_reports(site):
    here = site().power_on().run(5 * MINUTE)
    here.air.wifi[ORCHARD["ssid"]] = ORCHARD["password"]
    here.platform.desired = wire("WIFI", False, dict(ORCHARD, password="wrong-pass"))
    here.wait(lambda: here.platform.reports[-1]["rejected"], 30 * MINUTE)
    assert here.report()["rejected"] == {"version": VERSION, "reason": "WIFI_AUTH_FAILED"}
    assert here.report()["active_version"] == 0 and here.report()["trying_version"] is None
    tries = here.air.wlan.calls.count(("connect", ORCHARD["ssid"], "wrong-pass"))
    here.run(30 * MINUTE)  # 同一版不再试
    assert here.air.wlan.calls.count(("connect", ORCHARD["ssid"], "wrong-pass")) == tries
    here.assert_nothing_lost()
    assert len(here.boots) == 1


def test_power_cut_mid_trial_boots_on_old_settings(site):
    here = site().power_on().run(5 * MINUTE)
    here.platform.desired = wire(backup=False, wifi=None)
    here.wait(lambda: ("connect_unb",) in here.air.modem.calls, 30 * MINUTE)
    here.air.internet = False  # 4G 拨上了还没连到平台
    here.run(5000)
    here.power_on()  # 这时断电
    here.air.internet = True
    since = here.clock.total
    here.run(30 * MINUTE)
    assert here.arriving("WIFI", since)
    assert here.report()["rejected"] == {"version": VERSION, "reason": "POWER_LOST"}
    assert here.report()["active_version"] == 0
    here.assert_nothing_lost(dark=3 * MINUTE)
    assert len(here.boots) == 2


def test_router_off_switches_to_lte_then_back(site):
    here = site(photos=True).power_on().use(wire("WIFI", True, HOME)).run(5 * MINUTE)
    here.air.wifi.clear()
    off = here.clock.total
    here.wait(lambda: here.air.via[-1][1] == "LTE", 8 * MINUTE)
    assert here.clock.total - off >= 5 * MINUTE  # 断一下不换
    here.wait(lambda: here.report()["role"] == "BACKUP", 2 * MINUTE)
    assert here.report()["last_switch"]["reason"] == "PRIMARY_DOWN"
    here.run(20 * MINUTE)
    here.air.wifi[HOME["ssid"]] = HOME["password"]
    here.wait(lambda: here.report()["role"] == "PRIMARY", 70 * MINUTE)
    assert here.report()["last_switch"]["reason"] == "PRIMARY_BACK"
    here.wait(lambda: here.air.via[-1][1] == "WIFI", MINUTE)
    here.wait(lambda: here.clock.total % HOUR >= 20 * MINUTE, HOUR)
    rounds = here.clock.total // HOUR + 1
    here.assert_nothing_lost()
    here.assert_every_photo_arrived(rounds)
    assert len(here.boots) == 1


def test_both_links_down_then_last_resort(site):
    here = site()
    here.air.wifi[ORCHARD["ssid"]] = ORCHARD["password"]
    here.power_on().use(wire("WIFI", True, ORCHARD)).run(5 * MINUTE)
    del here.air.wifi[ORCHARD["ssid"]]  # 新路由器坏了、4G 也没了，只剩装机时的 WiFi
    here.air.sim = False
    down = here.clock.total
    here.wait(lambda: here.report()["role"] == "FALLBACK", 60 * MINUTE)
    assert here.clock.total - down >= 30 * MINUTE
    assert here.report()["last_switch"]["reason"] == "LAST_RESORT"
    assert here.report()["active_version"] == VERSION  # 设置还是原来那份
    here.air.sim = True
    here.air.wifi[ORCHARD["ssid"]] = ORCHARD["password"]
    here.wait(lambda: here.report()["role"] == "PRIMARY", 70 * MINUTE)
    here.assert_nothing_lost()
    assert len(here.boots) == 1


def test_lte_only_site_without_wifi(site):
    here = site()
    here.air.wifi.clear()
    net_switch.save_state(dict(net_switch.load_state(net_switch.STATE_PATH),
                               current=plan(backup=False, wifi=None)), net_switch.STATE_PATH)
    here.power_on().wait(lambda: here.air.stored, 3 * MINUTE)
    here.run(2 * HOUR)
    assert here.arriving("LTE", 0) and here.report()["role"] == "PRIMARY"
    assert here.report()["switch_count"] == 0
    here.assert_nothing_lost()
    assert len(here.boots) == 1


def test_broken_settings_file_on_lte_only_site(site):
    here = site()
    here.power_on().use(wire(backup=False, wifi=None)).run(5 * MINUTE)
    here.air.wifi.clear()
    Path(net_switch.STATE_PATH).write_bytes(b'{"schema": "HH-NETWORK-ST')
    here.platform.reports.clear()
    here.power_on()
    since = here.clock.total
    here.wait(lambda: any(at > since for at, _via in here.air.via), 60 * MINUTE)
    assert here.arriving("LTE", since)
    here.use(here.platform.desired).run(10 * MINUTE)  # 平台把设置补给它
    here.power_on()  # 再断一次电，直接就是 4G
    since = here.clock.total
    here.wait(lambda: any(at > since for at, _via in here.air.via), 3 * MINUTE).run(5 * MINUTE)
    assert here.arriving("LTE", since)
    # 开机就没网的那 30 多分钟对不上时间，读数本来就不留；连上以后的一条不少
    here.assert_nothing_lost(dark=35 * MINUTE)


# ---- 新程序连不上，退回 2.3.0-ed2 ----


def package(version):
    payload = ("program " + version).encode()
    manifest = {
        "schema": "HH-APP-PACKAGE-v1", "version": version,
        "files": [{"path": "application.py", "size": len(payload),
                   "sha256": hashlib.sha256(payload).hexdigest()}],
        "total_size": len(payload), "target_hardware": "ED2-V1",
        "vendor_firmware_min": "0.1.1", "vendor_firmware_max": "0.1.1",
        "config_schema_min": "HH-CONFIG-v1", "config_schema_max": "HH-CONFIG-v1",
        "min_launcher_version": "1.0.0",
    }
    raw = json.dumps(manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    return manifest, raw, payload


class Downloads:
    def __init__(self):
        self.package, self.calls = None, []

    def fetch(self, path, _grant=None):
        self.calls.append(path)
        return self.package[1] if path.endswith("/manifest") else self.package[2]


@pytest.fixture
def upgraded(site, tmp_path, monkeypatch):
    """跑着 2.3.0-ed2 的盒子，平台下发新程序；新程序在这台盒子上连不上平台。"""
    done = subprocess.run(["git", "archive", FIELD_COMMIT, "firmware/ed1_v2"], cwd=ROOT, capture_output=True)
    if done.returncode:
        pytest.skip("这份代码没有带历史")
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
        archive.extractall(tmp_path / "field", filter="data")
    here = site(photos=True)
    for name in PROGRAM:
        sys.modules.pop(name, None)
    monkeypatch.syspath_prepend(str(tmp_path / "field/firmware/ed1_v2"))
    application, network_runtime, worker, multi_bus = map(importlib.import_module, (
        "application", "network_runtime", "camera_worker", "multi_bus"))
    monkeypatch.setattr(multi_bus, "CAMERA_SETTINGS", str(tmp_path / "camera_settings.json"))
    modules = {name: sys.modules.get(name) for name in PROGRAM}
    here.programs["old"] = modules, application, network_runtime, worker
    here.downloads = Downloads()
    here.new_is_broken = True
    slots = importlib.import_module("app_slots").AppSlots(
        str(tmp_path), here.downloads, hardware="ED2-V1", vendor_firmware="0.1.1",
        config_schema="HH-CONFIG-v1", launcher_version="1.0.0", node_id=NODE)
    here.downloads.package = package("1.0.0")
    slots.install(here.downloads.package[0], manifest_raw=here.downloads.package[1])
    slots.trial_boot()
    slots.mark_healthy()
    here.downloads.package = package("2.0.0")
    here.downloads.calls.clear()
    here.slots = slots

    def offer(seq):
        """平台下发 2.0.0，等盒子答；回它答的状态。"""
        manifest, raw, _payload = here.downloads.package
        digest = hashlib.sha256(raw).hexdigest()
        release = ReleaseRecord("release-2", "2.0.0", manifest, raw, digest, "a" * 64)
        here.wait(lambda: here.box.app.client is not None, 10 * MINUTE)
        before = len(here.air.acks)
        here.air.send(f"huahai/control/v1/devices/{NODE}/desired", build_release_offer(
            control_key=KEY, node=NODE, control_epoch=1, nonce=here.box.app.boot_nonce, seq=seq,
            release=release).raw)
        here.wait(lambda: len(here.air.acks) > before, 5 * MINUTE)
        return here.air.acks[-1]["status"]

    here.offer = offer
    here.power_on().run(10 * MINUTE)
    assert offer(2) == "REBOOT_PENDING"
    here.wait(lambda: here.boots[-1][1] == "new", MINUTE)
    here.wait(lambda: here.boots[-1][1] == "old", 45 * MINUTE)
    return here


def test_new_program_without_platform_returns_to_old_and_is_not_sent_again(upgraded):
    here = upgraded
    boots = [at for at, _name in here.boots]
    assert [name for _at, name in here.boots] == ["old", "new", "old"]
    assert 20 * MINUTE <= boots[2] - boots[1] <= 25 * MINUTE
    downloads = len(here.downloads.calls)
    assert here.offer(3) == "ROLLED_BACK"  # 平台再发同一版，只回“已退回”
    here.run(2 * HOUR)
    assert len(here.downloads.calls) == downloads and len(here.boots) == 3
    here.assert_nothing_lost(dark=3 * MINUTE)


def test_camera_and_sensors_work_after_returning_to_old_program(upgraded):
    here = upgraded
    since = here.clock.total
    here.wait(lambda: here.clock.total >= 2 * HOUR + 20 * MINUTE, 3 * HOUR)
    assert here.arriving("WIFI", since)
    here.assert_nothing_lost(dark=3 * MINUTE)
    here.assert_every_photo_arrived(3)
