"""ED2 自动换网：什么时候换、换到哪、什么时候换回来；没有设置文件的盒子和以前一样。"""

import importlib
import re
import sys
import types
from pathlib import Path

import pytest
from box_fakes import HOUR, MINUTE, PERIOD, Box, BoxClock, Route, net_switch, offline, snapshot
from test_ed2_application import KEY

camera_uplink = importlib.import_module("camera_uplink")  # box_fakes 已把固件目录放进路径
SECOND = 1000
HOME = {"ssid": "test", "password": "test-password"}  # 装机 WiFi，和 box_fakes 的一样
ORCHARD = {"ssid": "示例果园", "password": "example-pass"}
OLD = {"ssid": "旧果园", "password": "example-pass"}
SIM = {"apn": ""}


def plan(primary="LTE", backup=True, lte=SIM, wifi=ORCHARD, version=3):
    return {"version": version, "primary": primary, "backup": backup, "lte": lte, "wifi": wifi}


class FakeLink:
    """连得上（conf 在 good 里）就过 3 秒回 UP，连不上过 20 秒回原因码。"""

    def __init__(self, rig, kind):
        self.rig, self.kind, self.iface = rig, kind, object()
        self.opened = None
        self.missed = False

    def start(self, conf):
        if any(link.opened is not None for link in self.rig.links.values()):
            self.rig.faults.append("同时开了两种网")
        self.opened, self.began = conf, self.rig.clock.total
        self.rig.log.append((self.rig.clock.total, self.kind, conf.get("ssid", "")))
        self.missed = self.kind == "LTE" and self.rig.card_misses > 0
        self.rig.card_misses -= self.missed

    def stop(self):
        if self.rig.app.client is not None:
            self.rig.faults.append("关网时 app 还连着平台")
        self.opened = None

    def poll(self):
        if self.opened is None:
            return "WAIT"
        age = self.rig.clock.total - self.began
        if self.missed:
            return "WAIT" if age < 10000 else "LTE_NO_SIM"
        if self.opened in self.rig.good:
            return "UP" if age >= 3000 else "WAIT"
        return "WAIT" if age < 20000 else self.kind + "_FAILED"

    def signal(self):
        return 23 if self.kind == "LTE" else -60

    def info(self):
        return ("192.168.60.20",) * 4 if self.poll() == "UP" else None


class App:
    def __init__(self, rig):
        self.client = None
        self.clock_trusted = True
        self.capabilities = {}
        self.retry_due_ms = self.prepare_due_ms = rig.clock.ticks_ms()
        self.retry_delay_ms = 60000
        self.slot = "HEALTHY"
        self.app_slots = types.SimpleNamespace(state=lambda: {"status": self.slot})
        self.camera_busy = False
        self.scheduler = types.SimpleNamespace(
            camera=types.SimpleNamespace(busy=lambda: self.camera_busy))

    def _disconnect(self):
        self.client = None


class Runtime:
    node_id = "test-node-01"

    def __init__(self, rig):
        self.rig = rig
        self.network_mode, self.lte, self.lte_phase = "WIFI", None, "OFF"
        self.network = types.SimpleNamespace(route=Route())
        self.credential_store = types.SimpleNamespace(selected_pending=False, use_previous=False)

    @property
    def network_connected(self):
        return self.link.poll() == "UP"

    def mqtt_factory(self):
        return object()


class Rig:
    """good：能连上的网；reach 设成 False：连得上网，但到不了平台；no_ntp：对不了时的网。

    faults：step 会吞掉所有错，所以假网发现不对先记在这里，run 里再查。"""

    def __init__(self, tmp_path, monkeypatch, current, good, previous=None, start=0, config=HOME,
                 app_ok=None, slots=None, state=None, broken=False):
        monkeypatch.setattr(net_switch, "STATE_PATH", str(tmp_path / "network_settings.json"))
        self.clock, self.good, self.reach, self.log = BoxClock(start), list(good), True, []
        self.card_misses = self.held = self.synced = 0
        self.no_ntp, self.faults = [], []
        config = types.SimpleNamespace(WIFI_SSID=config["ssid"], WIFI_PASSWORD=config["password"],
                                       CONTROL_KEY_HEX=KEY.hex())
        self.links = {kind: FakeLink(self, kind) for kind in ("WIFI", "LTE")}
        self.runtime = Runtime(self)
        self.app = App(self)
        if current is None:  # 开机时 runtime 已经连上装机 WiFi
            self.links["WIFI"].start(HOME)
            self.app.capabilities["wifi_ssid_hex"] = b"test".hex()
        if slots:
            self.app.app_slots = slots(self)
        if state is None:
            state = dict(net_switch.load_state(str(tmp_path / "none")), current=current, previous=previous,
                         app_ok=app_ok)
        self.switch = net_switch.Switch(self.runtime, self.links, self.clock, state, config, self.app,
                                        broken)

    def run(self, amount):
        end = self.clock.total + amount
        while self.clock.total < end:
            now = self.clock.ticks_ms()
            if self.switch.passive() and self.links["WIFI"].opened is None:
                self.links["WIFI"].start(HOME)  # 没有设置文件时由 runtime.prepare 连
            self.switch.step(now)
            link, app = self.switch.link, self.app
            assert self.faults == []
            up = link.info() is not None
            if up and link.opened not in self.no_ntp:
                self.synced = self.clock.total
            app.clock_trusted = self.clock.total - self.synced < 24 * HOUR
            if not app.clock_trusted:
                pass  # 和真的 app 一样：不收不发，也发现不了断线
            elif not self.reach or not up:
                app.client = None
            elif app.client is None and self.clock.ticks_diff(now, app.retry_due_ms) >= 0:
                try:
                    app.client = self.runtime.mqtt_factory()
                except OSError:
                    self.held += 1
            self.clock.sleep_ms(SECOND)
        return self

    @property
    def where(self):
        return self.switch.role, self.switch.link.kind

    def starts(self, since=0):
        return [(kind, name) for at, kind, name in self.log if at >= since]


@pytest.fixture(autouse=True)
def no_platform(monkeypatch):
    monkeypatch.setattr(camera_uplink, "connector", offline)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    return lambda *args, **kwargs: Rig(tmp_path, monkeypatch, *args, **kwargs)


@pytest.fixture
def path(tmp_path, monkeypatch):
    value = str(tmp_path / "network_settings.json")
    monkeypatch.setattr(net_switch, "STATE_PATH", value)
    return value


def store(path, **changes):
    net_switch.save_state(dict(net_switch.load_state(path), **changes), path)


class NoNetSwitch:
    """让 import net_switch 一直失败：主循环会清掉模块缓存、隔 5 分钟再试。"""

    @staticmethod
    def find_spec(name, _path=None, _target=None):
        if name == "net_switch":
            raise ImportError(name)


def make_box(root, monkeypatch, old=False):
    """开机后第一圈就会自己接上换网（box.app.scheduler.net）；old：没有换网模块的旧程序。"""
    box = Box(root, monkeypatch, "ED2")
    if old:
        monkeypatch.delitem(sys.modules, "net_switch")
        monkeypatch.setattr(sys, "meta_path", [NoNetSwitch, *sys.meta_path])
    return box


def test_legacy_box_behaves_as_before(tmp_path, monkeypatch):
    seen = []
    for name in ("old", "new"):
        (tmp_path / name).mkdir()
        box = make_box(tmp_path / name, monkeypatch, old=name == "old")
        box.configure(snapshot("ED2"))
        box.boot()
        box.run_until(10 * MINUTE)
        box.server.online = False
        box.run_until(50 * MINUTE)  # 超过 30 分钟也不走别的路
        box.server.online = True
        box.run_until(130 * MINUTE)
        seen.append((box.runtime.wlan.calls, [at for at, _id in box.server.arrivals], box.server.ntp_calls,
                     len(box.server.hellos), box.resets))
        capabilities, switch = dict(box.app.capabilities), box.app.scheduler.net
        assert (switch is None) == (name == "old") == (capabilities.pop("network_switch_v1", None) is None)
        assert (capabilities.pop("network_refresh_v1", None) is None) == (name == "old")
        capabilities.pop("network_error", None)  # 旧盒子是靠导入失败装出来的，会多报这一项
        seen[-1] += (capabilities,)
    assert seen[0] == seen[1]
    assert switch.role == "LEGACY" and switch.link.iface is box.runtime.wlan
    assert switch.reachable(box.clock.ticks_ms())
    assert box.modem.calls == [] and list(tmp_path.rglob("network_settings.json*")) == []


def test_whole_box_moves_to_lte_and_keeps_every_reading(tmp_path, monkeypatch, path):
    store(path, current=plan("WIFI", wifi=HOME))
    box = make_box(tmp_path, monkeypatch)
    box.configure(snapshot("ED2"))
    box.boot()
    before = len(box.runtime.wlan.calls)
    box.run_until(10 * MINUTE)
    assert box.runtime.wlan.calls[before:] == []  # 开机时已经连着，直接接手
    box.runtime.wlan.unused = True
    box.run_until(20 * MINUTE)
    assert box.app.scheduler.net.role == "BACKUP"
    assert (box.runtime.network_mode, box.runtime.lte_phase) == ("LTE", "READY")
    assert box.runtime.lte is box.modem and "wifi_ssid_hex" not in box.server.hellos[-1]["capabilities"]
    assert box.app.client is not None and box.resets == []
    moments = sorted({item["observed_at_ms"] for item in box.server.stored.values()})
    assert max(b - a for a, b in zip(moments, moments[1:], strict=False)) < 45000


def test_box_first_installed_with_lte_never_needs_wifi(tmp_path, monkeypatch, path):
    """装机网页选了 4G：WiFi 两行写的是占位，联网设置记着占位的指纹。占位照网页源码里的取。"""
    source = (Path(__file__).parents[1] / "admin-web/src/boxWifi.ts").read_text()
    unused = re.search(r"WIFI_UNUSED: Wifi = \{ ssid: '(.+?)', password: '(.+?)' \}", source).groups()
    chosen = plan(backup=False, wifi=None, version=1)
    mark = net_switch.config_wifi_mark(types.SimpleNamespace(WIFI_SSID=unused[0], WIFI_PASSWORD=unused[1]))
    store(path, current=chosen, config_mark=mark)
    box = make_box(tmp_path, monkeypatch)
    box.wifi, box.no_wifi = unused, True
    box.configure(snapshot("ED2"))
    box.boot()
    box.run_until(3 * MINUTE)
    switch = box.app.scheduler.net
    assert (switch.role, box.runtime.network_mode) == ("PRIMARY", "LTE") and box.app.client is not None
    assert switch.override is None and switch.state["current"] == chosen
    assert "wifi_ssid_hex" not in box.server.hellos[-1]["capabilities"]
    assert net_switch._ssid_hex(switch._saved_wifi()) is None  # 平台看不到占位名称
    box.server.online = False  # 4G 断一阵：占位连不上，绕一圈还是回到 4G
    box.run_until(60 * MINUTE)
    box.server.online = True
    box.run_until(3 * HOUR)
    assert box.runtime.network_mode == "LTE" and box.app.client is not None
    box.wifi, box.no_wifi = ("test", "test-password"), False  # 以后只改了装机 WiFi：盒子要认
    box.boot()
    assert box.app.scheduler.net.override == "DEVICE_CONFIG" and box.runtime.network_mode == "WIFI"


def test_primary_down_five_minutes_switches_to_backup(rig):
    box = rig(plan("WIFI"), [ORCHARD, SIM]).run(10 * MINUTE)
    assert box.where == ("PRIMARY", "WIFI")
    box.good.remove(ORCHARD)
    box.app.camera_busy = True  # 照片传到一半断网会一直忙，不等它
    box.run(5 * MINUTE - SECOND)
    assert box.where == ("PRIMARY", "WIFI")
    box.run(5 * SECOND)
    assert box.where == ("BACKUP", "LTE")
    box.run(MINUTE)
    assert box.app.client is not None
    state = net_switch.load_state(net_switch.STATE_PATH)
    assert state["switch_count"] == 1
    assert state["last_switch"].pop("at") > 1700000000
    assert state["last_switch"] == {"reason": "PRIMARY_DOWN", "from": "WIFI", "to": "LTE"}


def test_connected_link_without_platform_counts_as_down(rig):
    box = rig(plan(), [ORCHARD, SIM]).run(10 * MINUTE)
    box.reach = False
    box.run(6 * MINUTE)
    assert box.where == ("BACKUP", "WIFI")


def test_clock_sync_is_not_platform_contact(tmp_path, monkeypatch, path):
    store(path, current=plan("WIFI", wifi=HOME))
    box = make_box(tmp_path, monkeypatch).boot()
    switch = box.app.scheduler.net
    switch._contact = box.app.client = None
    before = len(box.server.ntp_calls)
    box.runtime.sync_due_ms = box.clock.ticks_ms()
    box.runtime.prepare()
    assert len(box.server.ntp_calls) == before + 1
    assert not switch.reachable(box.clock.ticks_ms())
    box.runtime.transport_success()
    assert switch.reachable(box.clock.ticks_ms())


def on_backup(rig, **kwargs):
    """主用 4G 断了，正在用备用 WiFi。"""
    box = rig(plan(), [ORCHARD, SIM], **kwargs).run(10 * MINUTE)
    box.good.remove(SIM)
    box.run(6 * MINUTE)
    assert box.where == ("BACKUP", "WIFI")
    return box


def test_retries_primary_hourly_and_returns(rig):
    box = on_backup(rig)
    since = box.clock.total
    box.run(150 * MINUTE)
    assert box.starts(since) == [("LTE", ""), ("WIFI", "示例果园")] * 2
    # 没试通的不算换网：页面上“几点换的”还是真正换的那次
    assert box.where == ("BACKUP", "WIFI") and box.switch.state["switch_count"] == 1
    box.good.append(SIM)
    box.card_misses = 1  # 头一次没读到卡，再开一次就好
    box.run(HOUR)
    assert box.where == ("PRIMARY", "LTE") and box.app.client is not None
    assert box.switch.state["last_switch"]["reason"] == "PRIMARY_BACK"
    assert box.switch.state["switch_count"] == 2


def flapped(rig, **kwargs):
    """换回主用 10 分钟又断，再到备用。"""
    box = on_backup(rig, **kwargs)
    box.good.append(SIM)
    while box.where != ("PRIMARY", "LTE") or box.app.client is None:
        box.run(SECOND)
    box.run(10 * MINUTE)
    box.good.remove(SIM)
    box.run(6 * MINUTE)
    assert box.where == ("BACKUP", "WIFI")
    box.good.append(SIM)
    return box


def test_flap_within_30_minutes_waits_six_hours(rig):
    box = flapped(rig)
    since = box.clock.total
    box.run(6 * HOUR - 2 * MINUTE)
    assert box.starts(since) == []
    box.run(5 * MINUTE)
    assert box.where == ("PRIMARY", "LTE")


def test_both_down_rotates_every_five_minutes_without_reboot(rig):
    box = rig(plan(), [ORCHARD, SIM]).run(10 * MINUTE)
    box.app.reboot_callback = box.runtime.reboot = lambda: pytest.fail("不该重启")
    box.reach, box.app.camera_busy = False, True
    kinds = []
    for _ in range(5):
        box.run(5 * MINUTE + 5 * SECOND)
        kinds.append(box.switch.link.kind)
    assert kinds == ["WIFI", "LTE", "WIFI", "LTE", "WIFI"]
    assert box.switch.state["last_switch"]["reason"] == "BOTH_DOWN"
    box.reach = True
    box.run(MINUTE)
    assert box.app.client is not None


def test_no_backup_goes_to_last_resort_after_30_minutes(rig):
    previous = plan("WIFI", True, {"apn": "old.apn"}, OLD, 2)
    box = rig(plan(backup=False, wifi=None), [SIM], previous).run(10 * MINUTE)
    box.good.clear()
    box.app.camera_busy = True
    since = box.clock.total
    box.run(29 * MINUTE)
    assert set(box.starts(since)) == {("LTE", "")} and box.where == ("PRIMARY", "LTE")
    box.good.append(HOME)
    since = box.clock.total
    box.run(5 * MINUTE)
    assert box.starts(since)[-4:] == [("LTE", ""), ("WIFI", "旧果园"), ("LTE", ""), ("WIFI", "test")]
    assert box.where == ("FALLBACK", "WIFI") and box.app.client is not None
    assert box.switch.state["last_switch"]["reason"] == "LAST_RESORT"
    box.app.camera_busy = False
    box.good.append(SIM)
    since = box.clock.total
    box.run(50 * MINUTE)
    assert box.starts(since) == []
    box.run(15 * MINUTE)
    assert box.where == ("PRIMARY", "LTE")


def test_last_resort_tries_backup_and_skips_blank_wifi(rig):
    box = rig(plan(), [ORCHARD, SIM], plan("WIFI", False, None, OLD, 2),
              config={"ssid": "填写现场Wi-Fi", "password": "填写"}).run(10 * MINUTE)
    box.reach = False
    box.run(29 * MINUTE + 30 * SECOND)
    since = box.clock.total
    box.run(12 * MINUTE)
    assert box.starts(since)[:3] == [("LTE", ""), ("WIFI", "示例果园"), ("WIFI", "旧果园")]
    box.good.append(OLD)
    box.run(10 * MINUTE)
    box.reach = True
    box.run(MINUTE)
    assert box.app.client is not None


def test_does_not_retry_primary_while_busy(rig):
    box = on_backup(rig)
    box.good.append(SIM)
    box.app.camera_busy = True
    box.run(HOUR + 5 * MINUTE)
    assert box.where == ("BACKUP", "WIFI") and box.switch.busy()
    box.app.camera_busy, box.app.slot = False, "TRIAL_BOOT"
    box.run(HOUR)
    assert box.switch.busy() and box.where == ("BACKUP", "WIFI")
    box.app.slot = "HEALTHY"
    box.run(MINUTE)
    assert box.where == ("PRIMARY", "LTE") and not box.switch.busy()


def test_failed_try_after_six_hours_goes_back_to_hourly(rig):
    box = flapped(rig)
    box.good.remove(SIM)
    since = box.clock.total
    box.run(6 * HOUR + 5 * MINUTE)
    assert box.starts(since) == [("LTE", ""), ("WIFI", "示例果园")]
    box.good.append(SIM)
    box.run(HOUR)
    assert box.where == ("PRIMARY", "LTE")


def test_after_last_resort_goes_back_to_rotating_for_30_minutes(rig):
    box = rig(plan(), [ORCHARD, SIM, OLD, HOME], plan("WIFI", False, None, OLD, 2)).run(10 * MINUTE)
    box.reach = False
    while box.starts()[-1:] != [("WIFI", "test")]:  # 退路的最后一个
        box.run(SECOND)
    since = box.clock.total
    box.run(33 * MINUTE)
    assert box.starts(since)[:6] == [("LTE", ""), ("WIFI", "示例果园")] * 3
    assert ("WIFI", "旧果园") not in box.starts(since)
    box.run(20 * MINUTE)
    assert ("WIFI", "旧果园") in box.starts(since)


def test_late_contact_of_old_network_does_not_count_for_primary(rig):
    box = on_backup(rig)
    while box.switch._probe is None:
        box.run(SECOND)
    box.switch.note_contact()  # 刚决定试主用，旧网上的请求这时才成功
    box.run(5 * MINUTE)
    assert box.where == ("BACKUP", "WIFI") and box.switch.state["switch_count"] == 1
    assert box.switch.state["last_switch"]["reason"] == "PRIMARY_DOWN"


def test_poll_that_always_fails_still_switches_in_time(rig, monkeypatch):
    box = rig(plan("WIFI"), [ORCHARD, SIM]).run(10 * MINUTE)

    def broken():
        raise OSError(5)

    monkeypatch.setattr(box.links["WIFI"], "poll", broken)
    monkeypatch.setattr(box.links["WIFI"], "info", lambda: None)
    assert box.run(SECOND).switch.error == "OSError"
    box.run(6 * MINUTE)
    assert box.where == ("BACKUP", "LTE") and box.app.client is not None


def test_primary_that_cannot_sync_clock_switches_after_a_day(rig):
    box = rig(plan(), [ORCHARD, SIM])
    box.no_ntp = [SIM]
    box.run(24 * HOUR - MINUTE)
    assert box.where == ("PRIMARY", "LTE") and box.starts() == [("LTE", "")]
    box.run(8 * MINUTE)
    assert box.where == ("BACKUP", "WIFI") and box.app.client is not None and box.app.clock_trusted
    box.run(6 * HOUR)
    # 时钟又能管一天，回主用照常；一天最多来回一次
    assert box.where == ("PRIMARY", "LTE") and box.app.client is not None
    assert box.switch.state["switch_count"] == 2


def test_no_network_can_sync_clock_does_not_keep_switching(rig):
    box = rig(plan(), [ORCHARD, SIM])
    box.no_ntp = [SIM, ORCHARD, HOME]
    box.run(25 * HOUR)
    since = box.clock.total
    box.run(5 * HOUR)
    assert not box.switch.reachable()
    assert 5 <= len(box.starts(since)) <= 20  # 每小时把几种网走一遍，不是每 5 分钟换一次
    box.no_ntp = []
    box.run(MINUTE)
    assert box.app.client is not None and box.switch.reachable()
    box.run(2 * HOUR)
    assert box.where == ("PRIMARY", "LTE")


def test_platform_outage_rotates_as_usual_and_recovers(rig):
    box = rig(plan(), [ORCHARD, SIM]).run(MINUTE)
    box.reach = False
    box.run(2 * HOUR)
    since = box.clock.total
    box.run(HOUR)
    assert 9 <= len(box.starts(since)) <= 14 and not box.switch._slow
    box.reach = True
    box.run(MINUTE)
    assert box.app.client is not None


def test_unreadable_settings_file_tries_lte_after_30_minutes(rig):
    box = rig(None, [], broken=True).run(29 * MINUTE)
    assert box.where == ("LEGACY", "WIFI") and box.switch.passive()
    box.run(40 * MINUTE)  # 4G 也不通：回装机 WiFi，过 30 分钟再来
    assert box.starts()[:4] == [("WIFI", "test"), ("LTE", "")] * 2
    box.good.append(SIM)
    box.run(35 * MINUTE)
    assert box.where == ("FALLBACK", "LTE") and box.app.client is not None
    box.run(2 * HOUR)  # 每小时照样试一次装机 WiFi，不通就回来
    assert box.where == ("FALLBACK", "LTE") and box.app.client is not None
    box.good[:] = [HOME]
    box.run(10 * MINUTE)
    assert box.where == ("LEGACY", "WIFI") and box.switch.passive() and box.app.client is not None
    since = box.clock.total
    box.run(3 * HOUR)
    assert box.starts(since) == []


def test_missing_settings_file_never_tries_lte(rig):
    box = rig(None, []).run(3 * HOUR)
    assert {kind for kind, _name in box.starts()} == {"WIFI"}


def test_whole_box_with_unreadable_file_reaches_platform_by_lte(tmp_path, monkeypatch, path):
    box = make_box(tmp_path, monkeypatch)
    with open(path, "w") as handle:
        handle.write("{")
    box.boot()
    box.runtime.wlan.unused = True
    box.app._disconnect()  # 假平台不管走哪种网，WiFi 断了要自己断开
    box.run_until(36 * MINUTE)
    switch = box.app.scheduler.net
    assert (switch.role, box.runtime.network_mode) == ("FALLBACK", "LTE")
    assert box.app.client is not None and box.resets == []
    with open(path) as handle:
        assert handle.read() == "{"  # 换成空的，重启后就不知道要试 4G 了


@pytest.mark.parametrize("failures", [1, 2])
def test_read_error_at_boot_never_overwrites_good_file(tmp_path, monkeypatch, path, failures):
    store(path, current=plan("WIFI", wifi=HOME))
    with open(path, "rb") as handle:
        before = handle.read()
    box, real, calls = make_box(tmp_path, monkeypatch), net_switch._read_state, []

    def read(name):
        calls.append(name)
        if len(calls) <= failures:
            raise OSError(5)
        return real(name)

    monkeypatch.setattr(net_switch, "_read_state", read)
    box.boot().run_until(15 * MINUTE)
    switch = box.app.scheduler.net
    assert switch.role == ("PRIMARY" if failures == 1 else "LEGACY") and box.app.client is not None
    if failures == 1:
        assert net_switch.load_state(path)["current"] == plan("WIFI", wifi=HOME)
    else:  # 这次按装机 WiFi 连，好文件留给下次开机
        switch._save()
        with open(path, "rb") as handle:
            assert handle.read() == before


def test_waits_at_most_15_minutes_for_camera(rig):
    box = on_backup(rig)
    box.good.append(SIM)
    box.app.camera_busy = True
    box.run(HOUR + 10 * MINUTE)
    assert box.where == ("BACKUP", "WIFI")
    box.run(10 * MINUTE)
    assert box.where == ("PRIMARY", "LTE")


def test_only_one_link_active_at_a_time(rig):
    # FakeLink.start 里每次都查别的网关着
    box = rig(plan(), [], plan("WIFI", True, {"apn": "old.apn"}, OLD, 2)).run(3 * HOUR)
    assert {kind for _at, kind, _name in box.log} == {"WIFI", "LTE"}


@pytest.mark.parametrize("before", [20 * MINUTE, 90 * MINUTE, PERIOD // 2 + 20 * MINUTE])
def test_timers_survive_tick_wraparound(rig, before):
    box = on_backup(rig, start=PERIOD - before)
    since = box.clock.total
    box.run(150 * MINUTE)
    assert len(box.starts(since)) == 4
    box = flapped(rig, start=PERIOD - before)
    since = box.clock.total
    box.run(6 * HOUR - 2 * MINUTE)
    assert box.starts(since) == []
    box.run(5 * MINUTE)
    assert box.where == ("PRIMARY", "LTE")


def test_nothing_jumps_after_eight_days_on_one_network(rig):
    box = rig(plan(), [ORCHARD, SIM]).run(MINUTE)
    for _ in range(8 * 24 * 60):
        box.switch.step(box.clock.ticks_ms())
        box.clock.sleep_ms(MINUTE)
    assert box.where == ("PRIMARY", "LTE") and box.starts() == [("LTE", "")]
    box.run(5 * SECOND).good.remove(SIM)
    box.run(5 * MINUTE - 5 * SECOND)
    assert box.where == ("PRIMARY", "LTE")
    box.run(10 * SECOND)
    assert box.where == ("BACKUP", "WIFI")


def test_device_config_change_overrides_current(tmp_path, monkeypatch, path):
    store(path, current=plan(), config_mark="0" * 64)
    box = make_box(tmp_path, monkeypatch).boot()
    switch = box.app.scheduler.net
    assert switch.override == "DEVICE_CONFIG" and switch.role == "PRIMARY"
    saved = net_switch.load_state(path)
    assert saved["current"] == net_switch.legacy_settings(box.runtime.config)
    assert saved["previous"] == plan()
    assert saved["config_mark"] == net_switch.config_wifi_mark(box.runtime.config)
    assert box.boot().app.scheduler.net.override is None  # 下次开机不再算改过


def test_link_change_updates_runtime_and_reconnects_app(rig):
    box = rig(plan(), [ORCHARD, SIM])
    app, runtime = box.app, box.runtime
    while box.links["LTE"].poll() != "UP":
        assert runtime.lte_phase == "OFF"
        box.run(SECOND)
    box.switch.step(box.clock.ticks_ms())
    now = box.clock.ticks_ms()
    assert (runtime.network_mode, runtime.lte_phase) == ("LTE", "READY")
    assert runtime.lte is box.links["LTE"].iface and runtime.link is box.links["LTE"]
    assert runtime.network.route.default is box.links["LTE"].iface  # 上网出口跟着换
    assert app.retry_due_ms == app.prepare_due_ms == now and app.retry_delay_ms == 1000
    assert "wifi_ssid_hex" not in app.capabilities
    box.good.remove(SIM)
    box.run(6 * MINUTE)
    assert (runtime.network_mode, runtime.lte_phase) == ("WIFI", "OFF")
    assert runtime.network.route.default is box.links["WIFI"].iface
    assert app.capabilities["wifi_ssid_hex"] == "示例果园".encode().hex()


def test_errors_never_leave_step_and_save_failure_still_switches(rig, monkeypatch):
    box = rig(plan(), [ORCHARD])

    def broken(*_args):
        raise OSError(28)

    monkeypatch.setattr(net_switch, "save_state", broken)
    box.app._disconnect = broken
    box.run(7 * MINUTE)
    assert box.where == ("BACKUP", "WIFI") and box.app.client is not None
    monkeypatch.setattr(box.links["WIFI"], "poll", broken)
    box.switch.step(box.clock.ticks_ms())
    assert box.switch.error == "OSError"
