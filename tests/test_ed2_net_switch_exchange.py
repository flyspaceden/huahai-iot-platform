"""ED2 向平台报联网状态、取设置，先试后用。平台那头验签名、照数据库的规矩核对报告。"""

import json
import re
import signal

import pytest
from box_fakes import HOUR, KEY, MINUTE, snapshot
from test_ed2_net_switch_failover import (
    HOME,
    OLD,
    ORCHARD,
    SECOND,
    SIM,
    Rig,
    camera_uplink,
    make_box,
    net_switch,
    plan,
)

from huahai_iot_farm import camera_signing, network_secret
from huahai_iot_farm.camera_intake_app import _NetworkReport

NODE = "test-node-01"
VERSION = 29_800_000  # 平台的版本号是 Unix 分钟数这么大
# 固定向量：和 tests/farm/test_network_secret.py 里的一字不差，改一处要改两处
ENC = ("518c93964f7c1d1d43b3f47558b3ff0ef1f50cba649e5c52220132cb3baad803"
       "164e64af5b70f3e7094ab8c4d9f1b28f4ef267f8975dcf5b61d82eef4fcb69fa")
TEXT = ('{"schema":"HH-NETWORK-SETTINGS-v1","version":4,"primary":"LTE","backup":true,"lte":{"apn":""},'
        '"wifi":{"ssid_hex":"e7a4bae4be8b","password_enc":"' + ENC + '"}}')
NEW = {"ssid": "示例果园二", "password": "new-pass-1"}
REASONS = {"WIFI_NOT_FOUND", "WIFI_AUTH_FAILED", "WIFI_FAILED", "WIFI_PASSWORD_MISSING", "LTE_NO_SIM",
           "LTE_NO_SIGNAL", "LTE_CONNECT_FAILED", "PLATFORM_UNREACHABLE", "SETTINGS_INVALID", "POWER_LOST",
           "LAN_SUBNET_CLASH"}


def wire(primary="LTE", backup=True, wifi=ORCHARD, version=VERSION, password=True):
    """后台存的一版；password 是明文，Platform 回给盒子前才遮住。"""
    return {"schema": "HH-NETWORK-SETTINGS-v1", "version": version, "primary": primary, "backup": backup,
            "lte": {"apn": ""}, "wifi": wifi and {
                "ssid_hex": wifi["ssid"].encode().hex(), "password": wifi["password"] if password else None}}


def check(raw):
    """照 157 的 _gateway_network_check：多一个键、约定外的值都不收。"""
    assert len(raw) <= 2048
    value = _NetworkReport.model_validate_json(raw).model_dump(by_alias=True)
    assert set(json.loads(raw)) == set(value)
    assert value["schema"] == "HH-NETWORK-REPORT-v1"
    assert value["link"] in ("LTE", "WIFI") and value["role"] in ("PRIMARY", "BACKUP", "FALLBACK", "LEGACY")
    assert 0 <= value["active_version"] <= 10**9 and value["backup_reason"] in REASONS | {None}
    assert value["trying_version"] is None or 1 <= value["trying_version"] <= 10**9
    assert value["wifi_ssid_hex"] is None or re.fullmatch("([0-9a-f]{2}){1,32}", value["wifi_ssid_hex"])
    assert value["blocked"] in (None, "CREDENTIAL_PENDING", "APP_TRIAL")
    assert value["override"] in (None, "DEVICE_CONFIG")
    if value["rejected"]:
        assert value["rejected"]["version"] >= 1 and value["rejected"]["reason"] in REASONS
    if value["last_switch"]:
        assert value["last_switch"]["reason"] in {
            "PRIMARY_DOWN", "PRIMARY_BACK", "BOTH_DOWN", "LAST_RESORT", "SETTINGS_APPLIED"}
    return value


class Platform:
    """收图服务那一头。garble 可以把回答改坏；status 不是 200 时回绝。"""

    def __init__(self):
        self.key = camera_signing.derive_upload_key(KEY)
        self.desired = None
        self.reports, self.raw, self.answers = [], [], []
        self.status, self.garble = 200, lambda answer: answer
        self.reachable = lambda: True

    def connector(self, _runtime, **options):
        assert options["limit_ms"] <= 5000

        def connect():
            if not self.reachable():
                raise OSError(113)
            return Stream(self)

        return connect

    def answer(self, request):
        head, body = request.split(b"\r\n\r\n", 1)
        lines = head.decode().split("\r\n")
        method, path, _version = lines[0].split(" ")
        headers = dict(line.lower().split(": ", 1) for line in lines[1:])
        assert path.endswith(f"/{path.split('/')[-2]}/network-settings")
        node = path.split("/")[-2]
        nonce, signed_at = headers["x-hh-nonce"], int(headers["x-hh-signed-at"])
        camera_signing.verify(self.key, headers["x-hh-signature"], method, path, node, signed_at, nonce,
                              body, now_ms=signed_at)
        report = check(body)
        self.reports.append(report)
        self.raw.append(body)
        if self.status != 200:
            return self.status, b'{"error":{"reason_code":"GATEWAY_NOT_IN_SERVICE"}}'
        wanted, version, text = self.desired, 0, None
        if wanted:
            version = wanted["version"]
            if (version > report["active_version"] and report["blocked"] is None
                    and version != (report["rejected"] or {}).get("version")):
                text = self.text(wanted, node, nonce)
        self.answers.append(json.dumps({
            "ack": network_secret.ack(self.key, node, nonce, version, text), "desired_version": version,
            "settings": text}).encode())
        return 200, self.garble(self.answers[-1])

    def text(self, settings, node, nonce):
        wifi = settings["wifi"]
        if wifi:
            enc = wifi["password"] and network_secret.mask_password(
                self.key, node, nonce, settings["version"], wifi["password"])
            wifi = {"ssid_hex": wifi["ssid_hex"], "password_enc": enc}
        return json.dumps(dict(settings, wifi=wifi))


class Stream:
    def __init__(self, platform):
        self.platform, self.sent, self.reply = platform, b"", None

    def write_all(self, data):
        self.sent += data

    def read_exact(self, size):
        if self.reply is None:
            status, body = self.platform.answer(self.sent)
            self.reply = f"HTTP/1.1 {status} X\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body
        value, self.reply = self.reply[:size], self.reply[size:]
        if len(value) < size:
            raise OSError(104)
        return value

    def close(self):
        pass


@pytest.fixture(autouse=True)
def no_endless_wait():
    """这里的测试一直跑到盒子换好网为止；换不成时两分钟就报错，不把整个 CI 拖到超时。"""
    def stop(*_):
        pytest.fail("两分钟还没等到")

    before = signal.signal(signal.SIGALRM, stop)
    signal.alarm(120)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, before)


@pytest.fixture
def platform(monkeypatch):
    value = Platform()
    monkeypatch.setattr(camera_uplink, "connector", value.connector)
    return value


@pytest.fixture
def rig(tmp_path, monkeypatch, platform):
    def build(current, good, **kwargs):
        box = Rig(tmp_path, monkeypatch, current, good, **kwargs)
        platform.reachable = lambda: box.reach and box.switch.link.poll() == "UP"
        return box
    return build


def saved():
    return net_switch.load_state(net_switch.STATE_PATH)


def test_ack_matches_platform_vectors():
    key = bytes.fromhex("0623297ebfefdff88069d3a055d63350cd9a489d4f9696d840586d6d9ea334db")
    nonce = "AbCdEfGhIjKlMnOpQrStUv"
    assert net_switch.ack_of(key, NODE, nonce, 4, TEXT) == (
        "b3d4b00ba266fe48fc60323f8ee92f9c2bca52e694e5e622a9f5c5d967891680")
    assert net_switch.ack_of(key, NODE, nonce, 0, None) == (
        "62a957bbf0cf40669886776b608d1a06648b6c98a3ed3a2155dc93005bed6ea9")
    opened = net_switch.open_settings(TEXT, key, NODE, nonce, 4)
    assert opened["wifi"] == {"ssid_hex": "e7a4bae4be8b", "password": "example-pass"}


def altered(change):
    """有人在中间改了返回内容；没带设置的不动。"""
    def garble(raw):
        answer = json.loads(raw)
        if answer["settings"]:
            change(answer)
        return json.dumps(answer).encode()

    return garble


def swap_name(answer):
    old, new = ORCHARD["ssid"].encode().hex(), "坏人的网".encode().hex()
    assert old in answer["settings"]
    answer["settings"] = answer["settings"].replace(old, new)


def swap_password(answer):
    head, tail = answer["settings"].split('"password_enc": "')
    answer["settings"] = head + '"password_enc": "' + ("0" if tail[0] != "0" else "1") + tail[1:]


def cut_settings(answer):
    answer["settings"] = answer["settings"][:-1]


def drop_settings(answer):
    answer["settings"] = None


def raise_version(answer):
    """这一版的回执拿去配另一个版本号。"""
    answer["desired_version"] += 1
    answer["settings"] = answer["settings"].replace(str(VERSION), str(VERSION + 1))


def unpack_settings(answer):
    """设置不是一段文本。"""
    answer["settings"] = json.loads(answer["settings"])


CHANGES = [swap_name, swap_password, cut_settings, drop_settings, raise_version, unpack_settings]


@pytest.mark.parametrize("change", CHANGES)
def test_altered_settings_are_never_taken(rig, platform, change):
    box = rig(plan(backup=False, wifi=None), [SIM, ORCHARD]).run(MINUTE)
    platform.desired = wire("WIFI", True)
    platform.garble = altered(change)
    box.run(20 * MINUTE)
    state = box.switch.state
    assert state["trying"] is state["rejected"] is None and state["current"]["version"] == 3
    assert box.starts() == [("LTE", "")]
    platform.garble = lambda raw: raw  # 没当成“设置不对”，内容对了照样收
    box.run(15 * MINUTE)
    assert saved()["current"] == plan("WIFI", version=VERSION)


def test_reply_to_another_request_is_not_taken(rig, platform):
    """录下上一次的整段回答再放一遍：随机数不是这次的，不收、也不算连得上平台。"""
    box = rig(plan(backup=False, wifi=None), [SIM, ORCHARD])
    platform.desired = wire("WIFI", True)
    box.switch._accept = lambda *_args: None
    box.run(MINUTE)
    old = platform.answers[-1]
    assert json.loads(old)["settings"]
    del box.switch._accept
    platform.garble = lambda _raw: old
    contact = []
    box.switch.note_contact = lambda *_args: contact.append(1)
    box.app.client = None
    box.runtime.mqtt_factory = lambda: None
    before = len(platform.reports)
    box.run(4 * MINUTE)
    assert len(platform.reports) > before and contact == []
    assert box.switch.state["trying"] is box.switch.state["rejected"] is None


def test_reply_holds_no_plain_password(rig, platform):
    box = rig(plan(backup=False, wifi=None), [SIM, NEW]).run(MINUTE)
    platform.desired = wire("WIFI", True, NEW)
    box.run(15 * MINUTE)
    assert saved()["current"]["wifi"] == NEW
    for raw in platform.answers:
        assert NEW["password"].encode() not in raw and NEW["password"].encode().hex().encode() not in raw


@pytest.mark.parametrize("enc", ["", "zz", "ab" * 63, "ab" * 65, "ab" * 64, 5])
def test_signed_but_unusable_password_is_rejected(rig, platform, enc):
    """回执对、内容解不开：是平台那头写错了，照“设置不对”报。"""
    box = rig(plan(backup=False, wifi=None), [SIM]).run(MINUTE)
    platform.desired = wire("WIFI", True)
    real = platform.text

    def text(*args):
        value = json.loads(real(*args))
        value["wifi"]["password_enc"] = enc
        return json.dumps(value)

    platform.text = text
    box.run(12 * MINUTE)
    assert box.switch.state["rejected"] == {"version": VERSION, "reason": "SETTINGS_INVALID"}


def test_reports_every_ten_minutes_with_exact_keys(rig, platform):
    rig(plan(version=VERSION), [ORCHARD, SIM]).run(HOUR)
    assert 6 <= len(platform.reports) <= 8
    assert platform.reports[-1] == {
        "schema": "HH-NETWORK-REPORT-v1", "active_version": VERSION, "trying_version": None,
        "rejected": None, "link": "LTE", "role": "PRIMARY", "signal": 23,
        "wifi_ssid_hex": ORCHARD["ssid"].encode().hex(), "backup_ok": None, "backup_reason": None,
        "switch_count": 0, "last_switch": None, "blocked": None, "override": None}


def test_signed_ack_counts_as_contact_when_message_channel_is_down(rig, platform):
    box = rig(plan(), [ORCHARD, SIM]).run(MINUTE)

    def refuse():
        raise OSError(111)

    box.runtime.mqtt_factory = refuse
    box.app.client = None
    box.run(HOUR)
    assert box.where == ("PRIMARY", "LTE") and box.switch.reachable()
    platform.status = 503
    box.run(12 * MINUTE)
    assert box.switch.state["switch_count"] >= 1  # 回绝不算连得上


@pytest.mark.parametrize("status", [200, 403, 404, 503, None])
def test_legacy_box_reports_and_nothing_else_changes(tmp_path, monkeypatch, status):
    platform, seen = Platform(), []
    platform.status = status
    platform.reachable = lambda: status is not None
    for name in ("old", "new"):
        (tmp_path / name).mkdir()
        box = make_box(tmp_path / name, monkeypatch, old=name == "old")
        monkeypatch.setattr(camera_uplink, "connector", platform.connector)
        box.boot()
        assert (box.app.scheduler.net is None) == (name == "old")
        box.run_until(65 * MINUTE)
        seen.append((box.runtime.wlan.calls, box.server.ntp_calls, len(box.server.hellos), box.resets))
    assert seen[0] == seen[1] and box.app.scheduler.net.role == "LEGACY"
    if status is not None:
        assert 6 <= len(platform.reports) <= 8
        assert platform.reports[-1]["role"] == "LEGACY" and platform.reports[-1]["active_version"] == 0
        assert platform.reports[-1]["wifi_ssid_hex"] == b"test".hex()


def test_commit_only_after_signed_ack_on_new_link(rig, platform):
    box = rig(None, [HOME, SIM]).run(MINUTE)
    platform.desired = wire()
    box.good.append(ORCHARD)
    box.run(9 * MINUTE)
    assert saved()["current"] is None
    while box.switch.link.kind != "LTE":
        box.run(SECOND)
    assert box.switch.state["trying"]["version"] == VERSION  # 还没收到回执，不算数
    box.run(2 * MINUTE)
    state = saved()
    assert state["current"] == plan(version=VERSION) and state["trying"] is None
    assert state["config_mark"] == net_switch.config_wifi_mark(box.switch.config)
    assert state["last_switch"]["reason"] == "SETTINGS_APPLIED" and state["switch_count"] == 1
    assert box.where == ("PRIMARY", "LTE") and box.app.client is not None
    trying = [r for r in platform.reports if r["trying_version"] == VERSION]
    assert [r["link"] for r in trying][-2:] == ["WIFI", "LTE"]
    last = platform.reports[-1]
    assert (last["active_version"], last["trying_version"], last["backup_ok"]) == (VERSION, None, True)


def test_whole_box_applies_settings_and_keeps_reading(tmp_path, monkeypatch):
    platform = Platform()
    box = make_box(tmp_path, monkeypatch)
    monkeypatch.setattr(camera_uplink, "connector", platform.connector)
    box.configure(snapshot("ED2"))
    box.boot().run_until(5 * MINUTE)
    platform.desired = wire(wifi=HOME, password=False)
    box.run_until(20 * MINUTE)
    assert box.app.scheduler.net.role == "PRIMARY" and box.runtime.network_mode == "LTE" and box.modem.up
    last = platform.reports[-1]
    assert (last["active_version"], last["link"], last["backup_ok"]) == (VERSION, "LTE", True)
    assert saved()["current"]["wifi"] == HOME and box.app.client is not None and box.resets == []
    moments = sorted({item["observed_at_ms"] for item in box.server.stored.values()})
    assert moments[-1] - moments[0] > 18 * MINUTE
    assert max(b - a for a, b in zip(moments, moments[1:], strict=False)) < 45000


@pytest.mark.parametrize("garble", [
    lambda raw: raw[:40],
    lambda raw: b"<html>login</html>",
    lambda raw: raw.replace(b'"ack": "', b'"ack": "0')[:-1] + b"}",
    *map(altered, CHANGES[2:]),
])
def test_bad_ack_truncated_or_non_json_reply_never_commits(rig, platform, garble):
    box = rig(plan("WIFI", False, None), [ORCHARD, SIM]).run(MINUTE)
    platform.desired = wire(backup=False, wifi=None)
    while box.switch.link.kind != "LTE":
        box.run(SECOND)
    platform.garble = garble
    box.run(7 * MINUTE)
    state = saved()
    assert state["current"]["version"] == 3 and state["trying"] is None
    assert state["rejected"] == {"version": VERSION, "reason": "PLATFORM_UNREACHABLE"}
    assert box.where == ("PRIMARY", "WIFI") and box.app.client is not None


def test_wrong_wifi_password_reverts_and_reports_reason(rig, platform):
    box = rig(plan(backup=False, wifi=None), [SIM]).run(MINUTE)
    platform.desired = wire("WIFI", False, NEW)
    box.run(15 * MINUTE)
    assert box.where == ("PRIMARY", "LTE") and box.app.client is not None
    assert platform.reports[-1]["rejected"] == {"version": VERSION, "reason": "WIFI_FAILED"}
    tries = [("WIFI", NEW["ssid"])] * 2  # 偶然一次没连上不算数
    assert box.starts() == [("LTE", ""), *tries, ("LTE", "")]


def test_failed_trial_returns_legacy_box_to_its_own_wifi(rig, platform):
    box = rig(None, [HOME]).run(MINUTE)
    platform.desired = wire(backup=False, wifi=None)
    box.run(20 * MINUTE)
    assert box.switch.passive() and box.runtime.network_mode == "WIFI" and box.app.client is not None
    assert platform.reports[-1]["rejected"]["reason"] == "LTE_CONNECT_FAILED"
    assert box.app.capabilities["wifi_ssid_hex"] == b"test".hex()
    assert saved()["current"] is None


def test_backup_failure_still_commits_primary_and_reports_backup_reason(rig, platform):
    box = rig(plan(backup=False, wifi=None), [SIM]).run(MINUTE)
    platform.desired = wire(wifi=NEW)
    box.run(15 * MINUTE)
    last = platform.reports[-1]
    assert (last["active_version"], last["backup_ok"], last["backup_reason"]) == (
        VERSION, False, "WIFI_FAILED")
    assert box.where == ("PRIMARY", "LTE") and box.switch.state["switch_count"] == 0


def test_same_network_is_not_reconnected(rig, platform):
    box = rig(plan(backup=False, wifi=None), [SIM]).run(MINUTE)
    platform.desired = wire(backup=False, wifi=None)
    box.run(15 * MINUTE)
    assert platform.reports[-1]["active_version"] == VERSION and box.starts() == [("LTE", "")]
    assert box.app.client is not None


def test_rejected_version_is_not_fetched_again(rig, platform):
    box = rig(plan(), [ORCHARD, SIM]).run(MINUTE)
    platform.desired = wire(wifi=NEW, password=False)  # 名称变了又没给密码
    box.run(12 * MINUTE)
    assert saved()["rejected"] == {"version": VERSION, "reason": "WIFI_PASSWORD_MISSING"}
    assert platform.reports[-1]["rejected"]["version"] == VERSION
    before = len(box.log)
    box.switch._accept(json.dumps(platform.desired), VERSION, 0)  # 平台万一又发来
    box.run(30 * MINUTE)
    assert len(box.log) == before and box.switch.state["trying"] is None
    platform.desired = wire(password=False, version=VERSION + 1)  # 名称没变，沿用存着的
    box.run(15 * MINUTE)
    assert saved()["current"] == plan(version=VERSION + 1) and saved()["rejected"] is None


@pytest.mark.parametrize("reason", ["CREDENTIAL_PENDING", "APP_TRIAL"])
def test_no_settings_accepted_while_blocked(rig, platform, reason):
    box = rig(plan(), [ORCHARD, SIM])
    if reason == "APP_TRIAL":
        box.app.slot = "TRIAL_BOOT"
    else:
        box.runtime.credential_store.use_previous = True
    platform.desired = wire()
    box.run(25 * MINUTE)
    assert platform.reports[-1]["blocked"] == reason and box.switch.state["trying"] is None
    box.app.slot, box.runtime.credential_store.use_previous = "HEALTHY", False
    box.run(15 * MINUTE)
    assert saved()["current"]["version"] == VERSION


@pytest.mark.parametrize("works", [True, False])
def test_mqtt_held_during_trial_and_resumed_after(rig, platform, works):
    box = rig(plan("WIFI", False, None), [ORCHARD, SIM] if works else [ORCHARD]).run(MINUTE)
    factory = box.runtime.mqtt_factory
    platform.desired = wire(backup=False, wifi=None)
    while box.switch._trial is None:
        box.run(SECOND)
    while box.switch._trial is not None:
        assert box.app.client is None
        with pytest.raises(OSError):
            box.runtime.mqtt_factory()
        box.run(SECOND)
    assert box.runtime.mqtt_factory == factory
    box.run(10 * SECOND)
    assert box.app.client is not None


def test_trial_waits_for_camera_to_finish(rig, platform):
    box = rig(plan("WIFI", False, None), [ORCHARD, SIM]).run(MINUTE)
    platform.desired = wire(backup=False, wifi=None)
    box.app.camera_busy = True
    while box.switch.state["trying"] is None:
        box.run(SECOND)
    box.run(14 * MINUTE)
    assert box.where == ("PRIMARY", "WIFI")
    box.run(3 * MINUTE)  # 最多等 15 分钟
    assert box.where == ("PRIMARY", "LTE") and saved()["current"]["version"] == VERSION


def test_restart_while_waiting_for_camera_keeps_waiting(rig, platform):
    box = rig(plan("WIFI", False, None), [ORCHARD, SIM]).run(MINUTE)
    platform.desired = wire(backup=False, wifi=None)
    box.app.camera_busy = True
    while box.switch.state["trying"] is None:
        box.run(SECOND)
    state = saved()
    assert state["trying"]["version"] == VERSION and state["rejected"] is None
    box = rig(state["current"], [ORCHARD, SIM], state=state)
    box.app.camera_busy = True
    box.run(5 * MINUTE)
    assert box.where == ("PRIMARY", "WIFI") and platform.reports[-1]["rejected"] is None
    box.app.camera_busy = False
    box.run(2 * MINUTE)
    assert box.where == ("PRIMARY", "LTE") and saved()["current"]["version"] == VERSION
    assert saved()["trying"] is saved()["rejected"] is None


def test_power_cut_in_the_middle_of_trial_is_reported(rig, platform):
    box = rig(plan("WIFI", False, None), [ORCHARD]).run(MINUTE)
    platform.desired = wire(backup=False, wifi=None)
    while box.switch.link.kind != "LTE":
        box.run(SECOND)
    assert box.switch.report()["rejected"] is None  # 还在试，不能先报没成
    state = saved()
    box = rig(state["current"], [ORCHARD, SIM], state=state).run(3 * MINUTE)
    assert box.where == ("PRIMARY", "WIFI") and box.starts() == [("WIFI", ORCHARD["ssid"])]
    assert platform.reports[-1]["rejected"] == {"version": VERSION, "reason": "POWER_LOST"}


def test_unreadable_settings_file_is_replaced_by_platform_settings(rig, platform):
    box = rig(None, [SIM], broken=True)
    platform.desired = wire(backup=False, wifi=None)
    box.run(40 * MINUTE)
    assert box.where == ("PRIMARY", "LTE") and saved()["current"]["version"] == VERSION


def fail_saves(monkeypatch, times):
    """换上新版的那次存盘头几次写不进去；别的照常。"""
    real, tries = net_switch.save_state, []

    def save(state, *args):
        if state["trying"] is None and (state["current"] or {}).get("version") == VERSION:
            tries.append(1)
            if len(tries) <= times:
                raise OSError(28)
        real(state, *args)

    monkeypatch.setattr(net_switch, "save_state", save)
    return tries


def test_new_settings_do_not_count_until_saved(rig, platform, monkeypatch):
    tries = fail_saves(monkeypatch, 1)
    box = rig(plan("WIFI", False, None), [ORCHARD, SIM]).run(MINUTE)
    platform.desired = wire(backup=False, wifi=None)
    while not tries:
        box.run(SECOND)
    assert box.switch.report()["active_version"] == 3 and box.switch.report()["trying_version"] == VERSION
    box.run(3 * SECOND)
    assert len(tries) == 1
    box.run(MINUTE)
    assert len(tries) == 2 and saved()["current"]["version"] == VERSION
    assert box.where == ("PRIMARY", "LTE") and platform.reports[-1]["active_version"] == VERSION


def test_settings_that_cannot_be_saved_go_back_to_old(rig, platform, monkeypatch):
    tries = fail_saves(monkeypatch, 99)
    box = rig(plan("WIFI", False, None), [ORCHARD, SIM]).run(MINUTE)
    platform.desired = wire(backup=False, wifi=None)
    box.run(20 * MINUTE)
    assert len(tries) == 2 and box.where == ("PRIMARY", "WIFI") and box.app.client is not None
    assert {report["active_version"] for report in platform.reports} == {3}
    assert platform.reports[-1]["rejected"] == {"version": VERSION, "reason": "SETTINGS_INVALID"}
    assert saved()["current"]["version"] == 3 and saved()["trying"] is None


def test_interval_counts_from_end_of_request(rig, platform, monkeypatch):
    box = rig(plan("WIFI", False, None), [ORCHARD]).run(MINUTE)
    begins, ends = [], []

    class Slow:
        def network(self, _report):
            begins.append(box.clock.total)
            box.clock.sleep_ms(40 * SECOND)
            ends.append(box.clock.total)
            raise OSError(110)

    box.switch._uplink = Slow()
    box.runtime.mqtt_factory = lambda: None  # 消息通道连不上：每分钟探一次
    box.app.client = None
    box.run(4 * MINUTE)
    assert len(begins) >= 2
    assert min(b - a for a, b in zip(ends, begins[1:], strict=False)) >= MINUTE


def test_slots_file_is_not_read_while_waiting_for_camera(rig, platform):
    box = rig(plan("WIFI", False, None), [ORCHARD, SIM]).run(MINUTE)
    platform.desired = wire(backup=False, wifi=None)
    box.app.camera_busy = True
    while box.switch.state["trying"] is None:
        box.run(SECOND)
    reads, real = [], box.app.app_slots.state
    box.app.app_slots.state = lambda: reads.append(1) or real()
    box.run(5 * MINUTE)
    assert len(reads) <= 2  # 只有报状态时读


def test_newer_version_arriving_during_trial_is_tried_next(rig, platform):
    box = rig(plan("WIFI", False, None), [ORCHARD, SIM, NEW]).run(MINUTE)
    platform.desired = wire(backup=False, wifi=None)
    while box.switch._trial is None:
        box.run(SECOND)
    platform.desired = wire("WIFI", False, NEW, VERSION + 1)
    box.run(5 * MINUTE)
    assert saved()["current"]["version"] == VERSION + 1 and saved()["previous"]["version"] == VERSION


def test_report_never_contains_password(rig, platform):
    box = rig(plan(), [ORCHARD, SIM], previous=plan("WIFI", False, None, OLD, 2)).run(MINUTE)
    platform.desired = wire("WIFI", True, NEW)
    box.run(15 * MINUTE)
    platform.desired = wire("WIFI", True, NEW, VERSION + 1, password=False)
    box.good.append(NEW)
    box.run(HOUR)
    assert len(platform.raw) >= 10
    assert {r["rejected"]["version"] for r in platform.reports if r["rejected"]} == {VERSION, VERSION + 1}
    for raw in platform.raw:
        for wifi in (HOME, ORCHARD, OLD, NEW):
            assert wifi["password"].encode() not in raw


def test_odd_history_in_file_is_dropped_not_reported(tmp_path):
    path = str(tmp_path / "state.json")
    state = dict(net_switch.load_state(path), current=plan(), rejected={"version": 4, "reason": "OTHER"},
                 last_switch={"at": 1, "reason": "PRIMARY_DOWN"})
    net_switch.save_state(state, path)
    loaded = net_switch.load_state(path)
    assert loaded["current"] == plan() and loaded["rejected"] is loaded["last_switch"] is None


def test_platform_notice_fetches_settings_right_away(tmp_path, monkeypatch, platform):
    from huahai_iot.config_control_service import NETWORK_REFRESH

    assert net_switch.REFRESH == NETWORK_REFRESH
    monkeypatch.setattr(net_switch, "STATE_PATH", str(tmp_path / "network_settings.json"))
    box = make_box(tmp_path, monkeypatch)
    monkeypatch.setattr(camera_uplink, "connector", platform.connector)
    box.configure(snapshot("ED2"))
    box.boot().run_until(5 * MINUTE)
    assert box.server.hellos[-1]["capabilities"]["network_refresh_v1"] is True
    before = len(platform.reports)
    platform.desired = wire(wifi=HOME, password=False)
    for _ in range(5):  # 重复、连着来的只算一次
        box.server.send(f"huahai/control/v1/devices/{box.app.node_id}/desired", net_switch.REFRESH)
    box.run_until(5 * MINUTE + 10 * SECOND)
    fetched = [r for r in platform.reports[before:] if not r["active_version"] and not r["trying_version"]]
    assert len(fetched) == 1
    box.run_until(6 * MINUTE)
    assert platform.reports[-1]["active_version"] == VERSION
    assert box.app.scheduler.net.role == "PRIMARY" and box.runtime.network_mode == "LTE"
    assert box.app.last_error is None


@pytest.mark.parametrize("case", ["blocked", "server_error"])
def test_notice_does_not_make_box_ask_in_vain(rig, platform, monkeypatch, case):
    """平台给不了设置时，每 30 秒通知一次也不能让盒子每 30 秒白问一次。"""
    box = rig(None, [HOME, SIM]).run(MINUTE)
    if case == "blocked":
        monkeypatch.setattr(box.switch, "blocked", lambda: "CREDENTIAL_PENDING")
    else:
        platform.status = 500
    before = len(platform.reports)
    for _ in range(20):
        box.switch.refresh()
        box.run(30 * SECOND)
    assert len(platform.reports) - before <= (1 if case == "blocked" else 4)
