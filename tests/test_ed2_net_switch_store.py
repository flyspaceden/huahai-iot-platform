"""ED2 联网设置文件：断电、坏文件、平台给的设置怎么校验。用临时目录当盒子的根目录。"""

import importlib
import os
import types

import pytest
from test_ed2_application import FIRMWARE, load

net_switch = load("net_switch")
SSID = "示例果园"
SAVED = {"ssid": SSID, "password": "example-pass"}
CURRENT = {"version": 3, "primary": "WIFI", "backup": False, "lte": None, "wifi": SAVED}
EMPTY = {
    "schema": "HH-NETWORK-STATE-v1", "current": None, "previous": None, "trying": None, "rejected": None,
    "config_mark": None, "switch_count": 0, "last_switch": None, "app_ok": None,
}


def settings(ssid=SSID, password=None, **changes):
    value = {
        "schema": "HH-NETWORK-SETTINGS-v1", "version": 4, "primary": "LTE", "backup": True,
        "lte": {"apn": ""}, "wifi": {"ssid_hex": ssid.encode().hex(), "password": password},
    }
    value.update(changes)
    return value


def refused(value, saved=None):
    with pytest.raises(net_switch.SwitchError) as caught:
        net_switch.check_settings(value, saved)
    return caught.value.reason_code


@pytest.fixture
def path(tmp_path):
    return str(tmp_path / "network_settings.json")


def write(path, text):
    with open(path, "w") as handle:
        handle.write(text)


def test_missing_or_broken_file_gives_empty_state(path):
    assert net_switch.load_state(path) == EMPTY
    net_switch.save_state(dict(EMPTY, current=CURRENT), path)
    with open(path) as handle:
        whole = handle.read()
    for text in ("", whole[:len(whole) // 2], "[]", whole.replace("STATE-v1", "STATE-v9"),
                 whole.replace('"app_ok"', '"other"'), whole.replace('"ssid"', '"name"')):
        write(path, text)
        assert net_switch.load_state(path) == EMPTY
    os.remove(path)
    write(path + ".tmp", whole[:len(whole) // 2])  # 只剩没写完的临时文件
    assert net_switch.load_state(path) == EMPTY
    assert not os.path.exists(path + ".tmp")  # 里面有密码，不留


def test_whole_temporary_file_is_used_only_when_settings_file_is_gone(path):
    state = dict(EMPTY, current=CURRENT)

    def cut_in_the_middle(_source, target):  # 先删了旧文件，还没改名就断电
        os.remove(target)
        raise OSError("power")

    net_switch.save_state(dict(EMPTY), path)
    broken = types.SimpleNamespace(rename=cut_in_the_middle, remove=os.remove, stat=os.stat)
    with pytest.raises(OSError):
        net_switch.save_state(state, path, broken)
    assert net_switch.load_state(path) == state
    assert os.listdir(os.path.dirname(path)) == ["network_settings.json"]
    with open(path) as handle:
        newer = handle.read().replace('"version": 3', '"version": 9')
    write(path + ".tmp", newer)
    assert net_switch.load_state(path) == state
    assert os.listdir(os.path.dirname(path)) == ["network_settings.json"]


def test_whole_temporary_file_is_used_when_settings_file_is_broken(path):
    state = dict(EMPTY, current=CURRENT)
    net_switch.save_state(state, path + ".tmp")
    write(path, '{"schema": "HH-NET')
    assert net_switch.load_state(path) == state
    assert os.listdir(os.path.dirname(path)) == ["network_settings.json"]
    assert net_switch.load_state(path) == state
    write(path, "{")
    write(path + ".tmp", "{")
    assert net_switch.load_state(path) == EMPTY and not os.path.exists(path + ".tmp")


def test_read_error_is_told_apart_from_missing_file(path):
    assert net_switch.load_checked(path) == (EMPTY, False)

    def failing(_path):
        raise OSError(5)

    # 文件在不在都看不出来时，不能当成没有
    disk = types.SimpleNamespace(stat=failing, remove=os.remove, rename=os.rename)
    assert net_switch.load_checked(path, disk) == (EMPTY, True)
    write(path, "{")
    assert net_switch.load_checked(path) == (EMPTY, True)
    net_switch.save_state(dict(EMPTY, current=CURRENT), path)
    assert net_switch.load_checked(path) == (dict(EMPTY, current=CURRENT), False)


@pytest.mark.parametrize("args, broken", [
    ((2,), False), (("ENOENT",), False),
    (("No such file or directory",), False), ((), True), (("EIO",), True),
])
def test_missing_file_is_known_by_code_or_text(path, args, broken):
    """盒子的固件有时只给文字，有时什么都不给；和程序槽认的一样。"""
    def failing(_path):
        error = OSError()
        error.args = args
        raise error

    disk = types.SimpleNamespace(stat=failing, remove=os.remove, rename=os.rename)
    assert net_switch.load_checked(path, disk) == (EMPTY, broken)


def test_compacted_size_stays_within_21_kb(monkeypatch):
    monkeypatch.syspath_prepend(str(FIRMWARE.parents[1] / "scripts"))
    builder = importlib.import_module("build_ed1_v2_bundle")
    raw = (FIRMWARE / "net_switch.py").read_bytes()
    assert len(builder.compact_application_source(raw)[0]) <= 21504


def test_trying_left_over_becomes_power_lost(path):
    lost = {"version": 4, "reason": "POWER_LOST"}
    net_switch.save_state(dict(EMPTY, current=CURRENT, trying=dict(CURRENT, version=4), rejected=lost), path)
    assert net_switch.load_state(path) == dict(EMPTY, current=CURRENT, rejected=lost)
    # 还没开始试（没有这一版的记号）的留着
    waiting = dict(EMPTY, current=CURRENT, trying=dict(CURRENT, version=5), rejected=lost)
    net_switch.save_state(waiting, path)
    assert net_switch.load_state(path) == waiting


def test_save_is_atomic(path):
    old = dict(EMPTY, current=CURRENT, switch_count=1)
    net_switch.save_state(old, path)
    write(path + ".tmp", "x" * 5000)  # 上次断电留下的

    def power_cut(_source, _target):
        raise OSError("power")

    broken = types.SimpleNamespace(rename=power_cut, remove=os.remove, stat=os.stat, sync=lambda: None)
    with pytest.raises(OSError):
        net_switch.save_state(dict(old, switch_count=2), path, broken)
    assert net_switch.load_state(path) == old
    write(path + ".tmp", "x" * 5000)
    net_switch.save_state(dict(old, switch_count=2), path)
    assert net_switch.load_state(path)["switch_count"] == 2


def test_check_settings_keeps_saved_password_only_for_same_ssid():
    result = net_switch.check_settings(settings(), SAVED)
    assert result == {"version": 4, "primary": "LTE", "backup": True, "lte": {"apn": ""}, "wifi": SAVED}
    for saved in (None, {"ssid": SSID + "2", "password": "example-pass"}, {"ssid": SSID, "password": ""}):
        assert refused(settings(), saved) == "WIFI_PASSWORD_MISSING"
    new = net_switch.check_settings(settings(password="another-pass"), SAVED)
    assert new["wifi"] == {"ssid": SSID, "password": "another-pass"}


def test_check_settings_accepts_chinese_and_32_byte_ssid():
    for ssid in ("示例 果园", " a ", "果" * 10 + "ab"):
        result = net_switch.check_settings(settings(ssid, "example-pass"), None)
        assert result["wifi"]["ssid"] == ssid
    for ssid in ("", "果" * 11):
        assert refused(settings(ssid, "example-pass")) == "SETTINGS_INVALID"


def test_check_settings_rejects_backup_without_second_link():
    assert refused(settings(wifi=None)) == "SETTINGS_INVALID"
    assert refused(settings(primary="WIFI", lte=None), SAVED) == "SETTINGS_INVALID"
    assert net_switch.check_settings(settings(wifi=None, backup=False), None)["wifi"] is None


def test_check_settings_rejects_bad_values_without_echoing_password():
    bad = (
        None, settings(schema="x"), settings(version=0), settings(version=True), settings(primary="LAN"),
        settings(backup=1), settings(lte={"apn": "a b"}), settings(lte={"apn": "a" * 101}),
        settings(password="short"), settings(password="密码密码密码密码"),
        settings(wifi={"ssid_hex": "ff", "password": "example-pass"}),
        settings(wifi={"ssid_hex": "zz", "password": "example-pass"}),
    )
    for value in bad:
        assert refused(value, SAVED) == "SETTINGS_INVALID"
    with pytest.raises(net_switch.SwitchError) as caught:
        net_switch.check_settings(settings(password="secret-密码"), None)
    assert "secret" not in str(caught.value) + repr(caught.value)


def test_legacy_settings_from_device_config(path):
    config = types.SimpleNamespace(WIFI_SSID=SSID, WIFI_PASSWORD="example-pass")
    legacy = net_switch.legacy_settings(config)
    assert legacy == {"version": 0, "primary": "WIFI", "backup": False, "lte": None, "wifi": SAVED}
    mark = net_switch.config_wifi_mark(config)
    assert len(mark) == 64
    config.WIFI_PASSWORD = "another-pass"
    assert net_switch.config_wifi_mark(config) != mark
    for name, password in ((None, None), ("", ""), ("填写现场Wi-Fi", "填写现场Wi-Fi密码")):
        blank = types.SimpleNamespace(WIFI_SSID=name, WIFI_PASSWORD=password)
        assert net_switch.legacy_settings(blank)["wifi"] is None
        assert len(net_switch.config_wifi_mark(blank)) == 64
    assert net_switch.legacy_settings(types.SimpleNamespace())["wifi"] is None
    # 没填 WiFi 的装机设置也能存进文件再读出来
    state = dict(EMPTY, current=net_switch.legacy_settings(blank))
    net_switch.save_state(state, path)
    assert net_switch.load_state(path) == state
