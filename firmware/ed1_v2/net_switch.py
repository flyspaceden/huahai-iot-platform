"""ED2 联网设置：存取和校验。只打进 ED2 的程序包。

设置放在 /network_settings.json，和 /device_config.py 分开；文件没有或坏了，照装机时的 WiFi 连。
WiFi 密码只在这个文件里，出错信息只带原因码。
"""

import binascii
import hashlib
import json

STATE_PATH = "/network_settings.json"
STATE_SCHEMA = "HH-NETWORK-STATE-v1"
SETTINGS_SCHEMA = "HH-NETWORK-SETTINGS-v1"
WIFI, LTE = "WIFI", "LTE"


class SwitchError(Exception):
    """只带原因码。不调用 Exception 的 __init__：盒子上的 MicroPython 没有它。"""

    def __init__(self, reason_code):
        self.reason_code = reason_code


def _keys(value, *names):
    return type(value) is dict and set(value) == set(names)


def _ascii(value, first, least, most):
    return (type(value) is str and least <= len(value) <= most
            and all(first <= char <= "~" for char in value))


def _usable(value):
    """盒子内部格式对不对。版本 0 是装机设置，那里的 WiFi 可能没填。"""
    if not _keys(value, "version", "primary", "backup", "lte", "wifi"):
        return False
    version, primary, backup = value["version"], value["primary"], value["backup"]
    lte, wifi = value["lte"], value["wifi"]
    if type(version) is not int or version < 0 or primary not in (WIFI, LTE) or type(backup) is not bool:
        return False
    if lte is not None and not (_keys(lte, "apn") and _ascii(lte["apn"], "!", 0, 100)):
        return False
    if wifi is not None and not (
        _keys(wifi, "ssid", "password")
        and type(wifi["ssid"]) is str and 0 < len(wifi["ssid"].encode()) < 33
        and type(wifi["password"]) is str and wifi["password"]
    ):
        return False
    return version == 0 or (
        (wifi is not None or not (backup or primary == WIFI))
        and (lte is not None or not (backup or primary == LTE))
    )


def check_settings(value, saved_wifi):
    """平台给的 settings 转成盒子内部格式；不合格抛 SwitchError。"""
    reason = "SETTINGS_INVALID"
    result = None
    try:
        if (_keys(value, "schema", "version", "primary", "backup", "lte", "wifi")
                and value["schema"] == SETTINGS_SCHEMA and value["version"] != 0):
            result = {name: value[name] for name in ("version", "primary", "backup", "lte", "wifi")}
            wifi = value["wifi"]
            if wifi is not None:
                ssid = binascii.unhexlify(wifi["ssid_hex"]).decode()
                password = wifi["password"]
                if password is None:
                    if saved_wifi and saved_wifi["ssid"] == ssid:
                        password = saved_wifi["password"]
                    if not password:
                        reason = "WIFI_PASSWORD_MISSING"
                elif not _ascii(password, " ", 8, 63):  # 和后台填写时的规则一样
                    password = None
                result["wifi"] = {"ssid": ssid, "password": password}
    except Exception:
        result = None
    if not _usable(result):
        raise SwitchError(reason)
    return result


def _config_wifi(config):
    values = (getattr(config, "WIFI_SSID", None), getattr(config, "WIFI_PASSWORD", None))
    return [value if type(value) is str else "" for value in values]


def legacy_settings(config):
    """/device_config.py 里的 WiFi；没填或还是模板里的“填写…”时 wifi 是 None。"""
    ssid, password = _config_wifi(config)
    wifi = None
    if ssid and password and not ssid.startswith("填写") and not password.startswith("填写"):
        wifi = {"ssid": ssid, "password": password}
    return {"version": 0, "primary": WIFI, "backup": False, "lte": None, "wifi": wifi}


def config_wifi_mark(config):
    """sha256(名称 + 一个零字节 + 密码)；插 USB 改设置时要按同样的算法写。"""
    return binascii.hexlify(hashlib.sha256("\0".join(_config_wifi(config)).encode()).digest()).decode()


def _empty_state():
    return {"schema": STATE_SCHEMA, "current": None, "previous": None, "trying": None, "rejected": None,
            "config_mark": None, "switch_count": 0, "last_switch": None, "app_ok": None}


def _good_state(state):
    if not _keys(state, *_empty_state()) or state["schema"] != STATE_SCHEMA:
        return False
    if type(state["switch_count"]) is not int:
        return False
    for names, right in (
        (("current", "previous", "trying"), _usable),
        (("rejected", "last_switch"), lambda item: type(item) is dict),
        (("config_mark", "app_ok"), lambda item: type(item) is str),
    ):
        for name in names:
            if state[name] is not None and not right(state[name]):
                return False
    return True


def _remove(os_module, path):
    try:  # noqa: SIM105 - MicroPython 没有 contextlib
        os_module.remove(path)
    except OSError:
        pass


def _os(os_module):
    if os_module is None:
        import os as os_module  # noqa: PLC0415 - 测试可换
    return os_module


def _exists(os_module, path):
    try:
        os_module.stat(path)
        return True
    except OSError:
        return False


def _read_state(path):
    try:
        with open(path, "rb") as handle:
            state = json.loads(handle.read().decode())
        return state if _good_state(state) else None
    except Exception:
        return None


def load_state(path=STATE_PATH, os_module=None):
    """不抛错；读不出来就回空状态。"""
    os_module = _os(os_module)
    temporary = path + ".tmp"
    if _exists(os_module, path):
        _remove(os_module, temporary)  # 没换上的不能用，里面还有密码
        state = _read_state(path)
    else:
        # 改名时断电，旧文件可能已经没了，内容都在临时文件里
        state = _read_state(temporary)
        if state is None:
            _remove(os_module, temporary)
        else:
            try:  # noqa: SIM105 - MicroPython 没有 contextlib
                os_module.rename(temporary, path)
            except OSError:
                pass  # 下次开机再改名
    if state is None:
        return _empty_state()
    if state["trying"] is not None:
        # 不在这里存盘：下次存盘前再断电，读出来还是同样的结果
        state["rejected"] = {"version": state["trying"]["version"], "reason": "POWER_LOST"}
        state["trying"] = None
    return state


def save_state(state, path=STATE_PATH, os_module=None):
    """写临时文件、同步、改名；失败抛 OSError。"""
    os_module = _os(os_module)
    sync = getattr(os_module, "sync", None)
    raw = json.dumps(state).encode()
    temporary = path + ".tmp"
    try:
        with open(temporary, "wb") as handle:
            if handle.write(raw) != len(raw):
                raise OSError("PARTIAL_WRITE")
        if sync:
            sync()
        os_module.rename(temporary, path)
        if sync:
            sync()
    except OSError:
        if _exists(os_module, path):  # 旧文件已经没了时，临时文件是唯一一份
            _remove(os_module, temporary)
        raise
