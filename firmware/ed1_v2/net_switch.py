"""ED2 联网设置的存取和校验、自动换网、报状态和取设置。只打进 ED2 的程序包。

设置放在 /network_settings.json，和 /device_config.py 分开；文件没有或坏了，照装机时的 WiFi 连。
WiFi 密码只在这个文件里，出错信息只带原因码。
"""

import binascii
import hashlib
import json
import os

from app_slots import _missing
from control_runtime import _constant_time_equal, hmac_sha256

STATE_PATH = "/network_settings.json"
STATE_SCHEMA = "HH-NETWORK-STATE-v1"
SETTINGS_SCHEMA = "HH-NETWORK-SETTINGS-v1"
WIFI, LTE = "WIFI", "LTE"
UP, WAIT = "UP", "WAIT"
PRIMARY, BACKUP, FALLBACK, LEGACY = "PRIMARY", "BACKUP", "FALLBACK", "LEGACY"

DOWN_SWITCH_MS = 5 * 60000  # 连不上平台多久换备用
TRY_LIMIT_MS = 5 * 60000  # 每种网最多试多久
PRIMARY_RETRY_MS = 60 * 60000  # 在用备用时多久试一次主用
FLAP_WINDOW_MS = 30 * 60000  # 换回主用后这么快又断，算来回跳
PRIMARY_RETRY_FLAP_MS = 360 * 60000
BOTH_DOWN_ROTATE_MS = 5 * 60000
LAST_RESORT_MS = 30 * 60000  # 连不上平台多久走退路
BUSY_LIMIT_MS = 15 * 60000  # 最多等相机这么久
CONTACT_MS = 5 * 60000  # 收到回执后多久内算连得上平台
# 平时多久报一次状态、取一次设置。LEGACY 盒子固定按这个报，消息通道断着也不加快：
# 它的联网不归这里管，报勤了换不来什么
POLL_MS = 10 * 60000
# 后台刚存了设置时，平台在盒子报到后发来这一句，盒子就提前来取。里面什么都不带，假的也只会早问一次
REFRESH = b'{"schema":"HH-NETWORK-REFRESH-v1"}'
REFRESH_GAP_MS = 20000  # 两次请求至少隔这么久：每次请求都会让探头等一下
REFRESH_WAIT_MS = 180000  # 上次没问成的话隔久一点
PROBE_MS = 60000  # 消息通道断着时多久探一次平台
TRIAL_REPORT_RETRY_MS = 15000  # 试新设置时多久重报一次
REQUEST_LIMIT_MS = 5000  # 报状态：建连接最多等这么久，握手后收发也最多这么久
APP_PROBATION_MS = 20 * 60000  # 新程序多久没连上平台就退回
# 还有网没试过时最多等到这么久。网多时可能没试全就退回，这是说好的：不能一直停在连不上的新程序里
APP_PROBATION_MAX_MS = 40 * 60000
ROLL_BACK_RETRY_MS = 10 * 60000  # 没退成隔多久再试
ROLL_BACK_TRIES = 3
SAVE_RETRY_MS = 5000  # 试成了却存不进去，隔多久再存一次
RESTART_MS = 30000  # 没连上，隔多久重连同一种网
HOLD_MS = 60000  # 网没好之前让 app 先别连平台

MAX_VERSION = 1000000000  # 平台收的上限
# 平台核对得很严：约定外的原因码整条不收，所以报之前都过一遍
REASONS = ("WIFI_NOT_FOUND", "WIFI_AUTH_FAILED", "WIFI_FAILED", "WIFI_PASSWORD_MISSING", "LTE_NO_SIM",
           "LTE_NO_SIGNAL", "LTE_CONNECT_FAILED", "PLATFORM_UNREACHABLE", "SETTINGS_INVALID", "POWER_LOST",
           "LAN_SUBNET_CLASH")
SWITCH_REASONS = ("PRIMARY_DOWN", "PRIMARY_BACK", "BOTH_DOWN", "LAST_RESORT", "SETTINGS_APPLIED",
                  "DEVICE_CONFIG_CHANGED")

_CLOSE, _STOP, _START, _RUN = range(4)


class SwitchError(Exception):
    """只带原因码。不调用 Exception 的 __init__：盒子上的 MicroPython 没有它。"""

    def __init__(self, reason_code):
        self.reason_code = reason_code


def _quiet(call, *args):
    """出错回 None。"""
    try:
        return call(*args)
    except Exception:
        return None


def _keys(value, *names):
    return type(value) is dict and set(value) == set(names)


def _whole(value, least, most):
    return type(value) is int and least <= value <= most


def _ascii(value, first, least, most):
    return (type(value) is str and least <= len(value) <= most
            and all(first <= char <= "~" for char in value))


def _usable(value):
    """盒子内部格式对不对。版本 0 是装机设置，那里的 WiFi 可能没填。"""
    if not _keys(value, "version", "primary", "backup", "lte", "wifi"):
        return False
    version, primary, backup = value["version"], value["primary"], value["backup"]
    lte, wifi = value["lte"], value["wifi"]
    if not _whole(version, 0, MAX_VERSION) or primary not in (WIFI, LTE) or type(backup) is not bool:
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
    """平台给的 settings（密码已解开）转成盒子内部格式；不合格抛 SwitchError。"""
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


def _hex(raw):
    return binascii.hexlify(raw).decode()


def _mac(key, *fields):
    return hmac_sha256(key, "\n".join(fields).encode())


def ack_of(key, node, nonce, version, text):
    """平台回执应有的签名，连设置那段文本一起签；key 是收图钥匙，不是设备钥匙。"""
    digest = _hex(hashlib.sha256((text or "").encode()).digest())
    return _hex(_mac(key, "HH-NETWORK-ACK-v2", node, nonce, str(version), digest))


def open_settings(text, key, node, nonce, version):
    """设置文本 -> settings，密码解成明文。只在核对过回执以后用；写法不对就抛错。"""
    settings = json.loads(text)
    wifi = settings["wifi"]
    if wifi is not None:
        password = wifi.pop("password_enc")
        if password is not None:
            raw = binascii.unhexlify(password)
            mask = b"".join([_mac(key, "HH-NETWORK-PASSWORD-v1", node, nonce, str(version), block)
                             for block in ("0", "1")])
            password = bytes([raw[at] ^ mask[at] for at in range(64)]).rstrip(b"\0").decode()
        wifi["password"] = password
    return settings


def _ssid_hex(wifi):
    raw = wifi["ssid"].encode() if wifi else b""
    return binascii.hexlify(raw).decode() if 0 < len(raw) < 33 else None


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
    if not _whole(state["switch_count"], 0, 0x7FFFFFFF):
        return False
    return all(state[name] is None or _usable(state[name]) for name in ("current", "previous", "trying"))


def _read_state(path):
    with open(path, "rb") as handle:
        state = json.loads(handle.read().decode())
    return state if _good_state(state) else None


def _read_twice(path):
    """偶尔一次读错不算数。"""
    return _quiet(_read_state, path) or _quiet(_read_state, path)


def _absent(path, os_module):
    try:
        os_module.stat(path)
    except OSError as error:
        return _missing(error)  # 别的错说明不了文件不在
    return False


def load_state(path=STATE_PATH, os_module=None):
    """不抛错；读不出来就回空状态。"""
    return load_checked(path, os_module)[0]


def load_checked(path, os_module=None):
    """回 (状态, 坏没坏)；坏 = 文件在却读不出，这时状态是空的，不能拿它盖掉文件。"""
    os_module = os_module or os
    temporary = path + ".tmp"
    state = _read_twice(path)
    if state is None:
        # 改名时断电，正式文件可能没了或坏了，内容都在临时文件里
        state = _read_twice(temporary)
        if state is not None:
            _quiet(os_module.remove, path)
            _quiet(os_module.rename, temporary, path)  # 没改成就下次开机再改
    else:
        _quiet(os_module.remove, temporary)  # 没换上的不能用，里面还有密码
    if state is None:
        _quiet(os_module.remove, temporary)
        return _empty_state(), not _absent(path, os_module)
    # 这两样只用来报，写法不对就不要了，不能连累整份设置
    item = state["rejected"]
    if not (_keys(item, "version", "reason") and _whole(item["version"], 1, MAX_VERSION)
            and item["reason"] in REASONS):
        state["rejected"] = item = None
    if item and state["trying"] and item["version"] == state["trying"]["version"]:
        # 真开始试以后才会这样存（见 Switch._save）：试到一半断电，放弃这一版。
        # 没有这个记号就是还在等相机，留着接着等
        state["trying"] = None
    item = state["last_switch"]
    if not (_keys(item, "at", "reason", "from", "to") and item["reason"] in SWITCH_REASONS):
        state["last_switch"] = None
    return state, False


def save_state(state, path=STATE_PATH, os_module=None):
    """写临时文件、同步、改名；失败抛 OSError。"""
    os_module = os_module or os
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
        if _quiet(os_module.stat, path):  # 旧文件已经没了时，临时文件是唯一一份
            _quiet(os_module.remove, temporary)
        raise


def _entries(settings, roles=(PRIMARY, BACKUP)):
    """一份设置 -> [(角色, 哪种网, 连接参数)]，主用在前；没填的跳过。"""
    if settings is None:
        return []
    first = settings["primary"]
    result = [(roles[0], first, settings[first.lower()])]
    if settings["backup"]:
        second = LTE if first == WIFI else WIFI
        result.append((roles[1], second, settings[second.lower()]))
    return [entry for entry in result if entry[2] is not None]


def _held():
    raise OSError("NETWORK_TRIAL")


class Switch:
    """决定用哪种网。每轮 step 只走一小步：断消息通道、关旧网、开新网、看结果各占一轮。

    没有设置文件（LEGACY）时联网照旧由 runtime 管，这里只报状态、取设置。
    文件在却读不出（broken）也先按 LEGACY 连，但原来可能是用 4G 的：30 分钟连不上就用空接入点
    试一次 4G，还不行再回装机 WiFi，这样轮着来。
    “通”只看连上平台没有：note_contact 和消息通道。
    """

    def __init__(self, runtime, links, clock, state, config, app, broken=False):
        self.runtime, self.links, self.clock = runtime, links, clock
        self.state, self.config, self.app = state, config, app
        # reason：最近一次没连上的原因码；_contact：上次连上平台；_failed：从什么时候起没连上；
        # _probe：正在试主用时，试不通要回到哪个；_queue：正在走退路时，后面还要试的；
        # _trial：正在试新设置时，后面还要试的；_sent：上次报状态，None = 尽快报
        self.override = self.error = self.reason = None
        self._backup = None, None  # 备用网通没通、没通的原因
        self._contact = self._failed = self._probe = self._queue = self._trial = None
        self._sent = self._uplink = self._key = self._nonce = None
        self._up = self._kept = self._again = self._back = self._both = self._unsaved = False
        # 毫秒计数 12 天就转一圈：只取每轮的差，累加成不回头的时间，定时器都用它。
        # _lost：从什么时候起连不上平台；_since：什么时候收下 trying
        self._time = self._lost = self._left = self._since = 0
        self._tick = clock.ticks_ms()
        self._retry_ms = PRIMARY_RETRY_MS
        # 刚升级时还在试运行，正在跑的是 pending 那个。_app：还没连上过平台的程序指纹
        slots = _quiet(lambda: app.app_slots.state()) or {}
        pending = slots.get("pending_package_sha256")
        self._app = pending or slots.get("active_package_sha256")
        # 设置文件坏了就读不到 app_ok，分不清是不是新程序：不退回，只轮流试网
        self._old_app = not broken and slots.get("active_slot" if pending else "previous_slot") is not None
        self._roll_due, self._rolls = APP_PROBATION_MS, 0  # 下次什么时候退、退过几次
        if self._app == state["app_ok"]:
            self._app, self._old_app = None, False
        self._tried = []
        # _clock_out：消息通道还在、只是时钟过期了；_slow：这种情形下各种网都试过，放慢再试
        self._clock_out = self._slow = False
        self._signal = ()  # 这次要报的信号；空的 = 还没读
        self._gap = REFRESH_GAP_MS  # 平台通知来取时，离上次请求至少隔多久
        self._save_due = None  # 试成了没存进去，什么时候再存
        self._mark()
        self.link = runtime.link = links[WIFI]  # 开机时旧流程连的是装机 WiFi
        home = (LEGACY, WIFI, legacy_settings(config)["wifi"])
        own = _entries(state["current"])
        self._broken = None if own or not broken else home  # 文件坏了时原来的装机 WiFi
        self._entry = own[0] if own else home
        self.role = self._entry[0]
        self._up = self._kept = bool(own and own[0][1:] == home[1:] and self.link.info())
        self._phase = _RUN if self._kept or not own else _CLOSE

    def passive(self):
        """联网归 runtime 原来的办法管。"""
        return self.role == LEGACY and self._phase == _RUN

    def _own(self):
        own = _entries(self.state["current"])
        return own or ([self._broken] if self._broken else [])

    def _ticks(self):
        return self.clock.ticks_ms()

    def _advance(self, now_ms=None):
        now = self._ticks() if now_ms is None else now_ms
        passed = self.clock.ticks_diff(now, self._tick)
        if passed > 0:
            self._tick = now
            self._time += passed
        return self._time

    def _mark(self):
        """从现在起重新算这种网通了多久、断了多久。"""
        self._begin = self._ok = self._time
        self._was_up = False
        self._got = None  # 换上之后第一次连上平台

    def note_contact(self, now_ms=None):
        now = self._advance(now_ms)
        if self._phase != _RUN:
            return  # 正在换网，这是旧网的，不能算到新网头上
        self._contact = self._lost = self._ok = now
        self._clock_out = self._slow = False
        if self._got is None:
            self._got = now

    def _online(self):
        """消息通道在用。时钟过期后 app 不收也不发，连接对象还在也不算。"""
        return self.app.client is not None and self.app.clock_trusted

    def reachable(self, now_ms=None):
        now = self._advance(now_ms)
        return self._online() or (
            self._contact is not None and now - self._contact < CONTACT_MS)

    def _filming(self):
        return bool(_quiet(lambda: self.app.scheduler.camera.busy()))  # 没装相机算不忙

    def _camera_done(self, now, since):
        """相机做完了，或已经等了够久。"""
        return now - since >= BUSY_LIMIT_MS or not self._filming()

    def _app_trial(self):
        return _quiet(lambda: self.app.app_slots.state()["status"]) in ("TRIAL_READY", "TRIAL_BOOT")

    def _in_trial(self):
        return self.state["trying"] is not None or self._app_trial()

    def busy(self):
        return self._filming() or self._in_trial()

    def blocked(self):
        store = getattr(self.runtime, "credential_store", None)
        if store is not None and (store.selected_pending or store.use_previous):
            return "CREDENTIAL_PENDING"
        return "APP_TRIAL" if self._app_trial() else None

    def _save(self):
        state = self.state
        if self._broken:
            return  # 坏文件先留着：换成一份空的，下次开机就不知道还要试 4G 了
        if self._trial is not None:
            # 试的时候先把“断电了”写进文件，断电后读到的就是它；内存里不写，免得报给平台
            state = dict(state, rejected={"version": state["trying"]["version"], "reason": "POWER_LOST"})
        self._write(state)  # 存不进去也照常换网，内存里的为准，下次报状态时再存

    def _write(self, state):
        try:
            save_state(state, STATE_PATH)
            self._unsaved = False
        except Exception as error:
            self.error = type(error).__name__
            self._unsaved = True
        return not self._unsaved

    def _utc_ms(self):
        from application import utc_ms

        return utc_ms(self.clock)

    def _count(self, state, old, new, reason):
        at = _quiet(self._utc_ms) if self.app.clock_trusted else None
        at = at and at // 1000
        state["switch_count"] += 1
        state["last_switch"] = {"at": at, "reason": reason, "from": old, "to": new}

    def _record(self, old, new, reason):
        self._count(self.state, old, new, reason)
        self._save()

    def _go(self, entry, reason=None):
        """改用 entry；先断消息通道，下几轮再关旧的、开新的。"""
        old, self._entry = self._entry, entry
        if self._old_app and old[1:] not in self._tried:
            self._tried.append(old[1:])
        self.role = entry[0]
        if self.role == PRIMARY:
            self._back = True
        else:
            self._left = self._time
        self._up = self._kept = self._again = False
        self._failed = self._probe = None
        self._phase = _CLOSE
        self._mark()
        if reason and old[1:] != entry[1:]:
            self._record(old[1], entry[1], reason)

    def _hold_app(self):
        self.app.retry_due_ms = self.clock.ticks_add(self._ticks(), HOLD_MS)

    def step(self, now_ms=None):
        """任何错都不往外抛：不能耽误读探头。"""
        try:
            self._step(self._advance(now_ms))
        except Exception as error:
            self.error = type(error).__name__

    # ---- 新程序的观察期 ----

    def _untried(self, now):
        """开机到现在一直没连上时，还有哪些网没试过。"""
        return [entry for entry in self._last_resort(self._own()) if entry[1:] not in self._tried
                and not (entry[1:] == self._entry[1:] and self._gave_up(now))]

    def _check_app(self, now):
        if self._contact is not None:
            self.state["app_ok"], self._app = self._app, None
            self._old_app = False
            self._save()
        elif self._old_app and now >= self._roll_due and (
                now >= APP_PROBATION_MAX_MS or not self._untried(now)):
            if self._app_trial():
                return  # 刚装上的还没转正，等一下
            # 退之前要核对旧程序的全部文件，很慢，所以隔久一点、只试几次
            self._roll_due = now + ROLL_BACK_RETRY_MS
            self._rolls += 1
            if self.app.scheduler.roll_back() or self._rolls >= ROLL_BACK_TRIES:
                self._old_app = False

    def _step(self, now):
        if self._app is not None:
            self._check_app(now)
        if self._phase == _RUN:
            if self.role == LEGACY:
                if self._broken and self._online():
                    self.note_contact()
            else:
                try:
                    self._watch(now)
                except Exception as error:
                    self.error = type(error).__name__  # 看不出通不通就当不通，到时照样换网
                    self._up = False
            if self._phase == _RUN:
                if self._trial is not None:
                    self._hold_app()
                    self._try_next(now)
                elif self.role != LEGACY or self._broken:
                    self._decide(now)
            if self._phase == _RUN:
                if self._trial is None and self.state["trying"] is not None and self._may_try(now):
                    self._begin_trial()
                else:
                    self._exchange(now)
            return
        self._hold_app()
        # 先改 _phase 再做：这一步出错，下一轮也接着往下走
        if self._phase == _CLOSE:
            self._phase = _STOP
            self.runtime.lte_phase = "OFF"
            self.app._disconnect()
        elif self._phase == _STOP:
            self._phase = _START
            self.link.stop()
        else:
            self._phase = _RUN
            self._start()

    def _start(self):
        kind, conf = self._entry[1:]
        self._failed = None
        self.link = self.runtime.link = self.links[kind]
        self.runtime.network_mode = kind
        self.app.capabilities.pop("wifi_ssid_hex", None)
        name = _ssid_hex(conf) if kind == WIFI else None
        if name:
            self.app.capabilities["wifi_ssid_hex"] = name
        if self.role == LEGACY:
            self._free_app()  # 下一轮由 runtime 自己连
        else:
            self.link.start(conf)

    def _watch(self, now):
        """看这种网现在通不通；通了马上让 app 连平台，没通隔一会儿重连。"""
        if self._kept and not self.link.info():
            self._kept = False  # 接手的 WiFi 断了，从头连
            self._phase = _START
        result = UP if self._kept else self.link.poll()
        runtime = self.runtime
        lte = self.link.kind == LTE
        up = result == UP
        if lte:
            runtime.lte = self.link.iface
        runtime.lte_phase = "READY" if lte and up else "OFF"
        if up:
            if not self._up:
                self._route()
                self._free_app()
            self._up = self._was_up = True
            self._failed = None
            if self._online():
                self.note_contact()
            elif self.app.client is not None:
                self._clock_out = True
            return
        self._up = False
        self._hold_app()
        if result == WAIT:
            return
        if self._failed is None:
            self.reason = result
            if not self._again and (result == "LTE_NO_SIM" or (self._trial is not None and not lte)):
                self._again = True  # 模块没开起来、WiFi 一次没搜到都可能是偶然，再来一次才算数
                self._phase = _STOP
            else:
                self._failed = now
        elif now - self._failed >= RESTART_MS:
            self._phase = _STOP

    def _route(self):
        # 相机网口也开着时出口要重新指；没有这个接口就不管
        _quiet(lambda: self.runtime.network.route.set_default(self.link.iface))

    def _free_app(self):
        app = self.app
        self._sent = None
        app.retry_due_ms = app.prepare_due_ms = self._ticks()
        app.retry_delay_ms = 1000

    def _gave_up(self, now):
        return self._got is None and (self._failed is not None or now - self._begin >= TRY_LIMIT_MS)

    def _decide(self, now):
        got = self._got
        if got is not None:
            self._both = False
            self._queue = None
            if self._probe:
                old, self._probe = self._probe, None
                self._record(old[1], self._entry[1], "PRIMARY_BACK")
            if self.role == BACKUP:
                self._backup = True, None
        gave_up = self._gave_up(now)
        own = self._own()
        if self._probe:
            if gave_up:
                self._go(self._probe)
                self._retry_ms = PRIMARY_RETRY_MS
            return
        if self._queue is not None:
            if gave_up:
                if self._queue:
                    self._go(self._queue.pop(0), "LAST_RESORT")
                else:  # 都试过了：回到平常的轮换，过 30 分钟再来一遍
                    self._queue = None
                    self._lost = now
                    self._slow = self._clock_out  # 哪种网都对不了时，多换也没用
                    self._go(own[0], "BOTH_DOWN")
            return
        # 下面几种都是连不上平台，不等相机：断网时它可能一直忙
        patience = PRIMARY_RETRY_MS if self._slow else LAST_RESORT_MS
        queue = self._last_resort(own) if now - self._lost >= patience else None
        if self._old_app and now >= APP_PROBATION_MS:
            queue = self._untried(now) or queue  # 退回旧程序之前先把没试过的试一遍
        if queue and self.role == LEGACY:
            queue = [entry for entry in queue if entry[1:] != self._entry[1:]]  # 正用着，不用再试
        if queue:
            self._retry_ms = PRIMARY_RETRY_MS
            self._queue = queue
            self._go(self._queue.pop(0), "LAST_RESORT")
            return
        if self._slow or self.role == LEGACY:
            return  # 只等下一次把各种网走一遍；对时好了、连上平台就恢复平常
        down = now - self._ok
        due = self._left + self._retry_ms
        if self.role == PRIMARY:
            if down >= DOWN_SWITCH_MS and len(own) > 1:
                flap = self._back and got is not None and self._ok - got < FLAP_WINDOW_MS
                self._retry_ms = PRIMARY_RETRY_FLAP_MS if flap else PRIMARY_RETRY_MS
                self._go(own[1], "BOTH_DOWN" if self._both else "PRIMARY_DOWN")
        elif down >= BOTH_DOWN_ROTATE_MS:
            self._both = True
            self._go(own[0], "BOTH_DOWN")
        elif (down <= 0 and now >= due and not self._in_trial()
                and self._camera_done(now, due)):
            home = self._entry
            self._go(own[0])
            self._probe = home

    # ---- 报状态、取设置 ----

    def _saved_wifi(self):
        """盒子里存着密码的那个 WiFi；平台说“密码不变”就用它的。"""
        current = self.state["current"]
        return current and current["wifi"] or legacy_settings(self.config)["wifi"]

    def report(self, now_ms=None):
        """键和取值要和约定完全一样，多一个键平台就整条不收。"""
        state = self.state
        current, trying = state["current"], state["trying"]
        signal = (self._signal or (None,))[0]
        return {
            "schema": "HH-NETWORK-REPORT-v1",
            "active_version": current["version"] if current else 0,
            "trying_version": trying["version"] if trying else None,
            "rejected": state["rejected"],
            "link": self.link.kind,
            "role": self.role,
            "signal": signal if _whole(signal, -200, 100) else None,
            "wifi_ssid_hex": _ssid_hex(self._saved_wifi()),
            "backup_ok": self._backup[0],
            "backup_reason": self._backup[1],
            "switch_count": state["switch_count"],
            "last_switch": state["last_switch"],
            "blocked": self.blocked(),
            "override": self.override,
        }

    def _new_nonce(self):
        self._nonce = binascii.hexlify(os.urandom(16)).decode()
        return self._nonce

    def _connect(self):
        from camera_uplink import Uplink, connector, upload_key

        runtime = self.runtime
        self._key = upload_key(binascii.unhexlify(self.config.CONTROL_KEY_HEX))
        self._uplink = Uplink(runtime.node_id, self._key, self._utc_ms, self._new_nonce,
                              connector(runtime, limit_ms=REQUEST_LIMIT_MS))

    def refresh(self):
        """平台说有新设置：下一轮就去取。"""
        # 正在试新程序、换凭据时平台不给设置，去了也白去；这一项要读文件，放最后
        if self._advance() - (self._sent or 0) >= self._gap and self.blocked() is None:
            self._sent = None

    def _exchange(self, now):
        """到点就报一次；没成就等下次，别的都不受影响。"""
        app = self.app
        up = self.runtime.network_connected if self.role == LEGACY else self._up
        if not up or not app.clock_trusted:
            return
        wait = POLL_MS
        if self._trial is not None:
            wait = TRIAL_REPORT_RETRY_MS
        elif self.role != LEGACY and app.client is None:
            wait = PROBE_MS
        if self._sent is not None and now - self._sent < wait:
            return
        if not self._signal:
            self._signal = (self.link.signal(),)  # 读信号也可能卡一下，请求放下一轮
            return
        self._sent = now
        if self._unsaved:
            self._save()
        try:
            if self._uplink is None:
                self._connect()
            self._route()
            answer = self._uplink.network(self.report())
            version, text = answer.get("desired_version"), answer.get("settings")
            signed = _whole(version, 0, MAX_VERSION) and _constant_time_equal(
                answer.get("ack"), ack_of(self._key, self.runtime.node_id, self._nonce, version, text))
        except Exception as error:
            self.error = getattr(error, "code", None) or type(error).__name__
            signed = False
        self._gap = REFRESH_GAP_MS if signed else REFRESH_WAIT_MS
        self._signal = ()
        self._sent = self._advance()  # 从请求结束算起：请求本身可能就卡了很久
        if self.role != LEGACY and app.client is None:
            # 这一轮已经卡过一次，连消息通道等下一轮
            soon = self.clock.ticks_add(self._ticks(), 1)
            if self.clock.ticks_diff(app.retry_due_ms, soon) < 0:
                app.retry_due_ms = soon
        if signed:
            self.note_contact()
            if text and self._trial is None and self.blocked() is None:
                self._accept(text, version, now)

    def _accept(self, text, version, now):
        state = self.state
        known = [item["version"] for item in (state["current"], state["trying"]) if item]
        rejected = state["rejected"]
        if version <= max(known + [0]) or (rejected and rejected["version"] == version):
            return
        try:
            settings = _quiet(open_settings, text, self._key, self.runtime.node_id, self._nonce, version)
            trying = check_settings(settings, self._saved_wifi())
            if trying["version"] != version:
                raise SwitchError("SETTINGS_INVALID")
        except SwitchError as error:
            state["rejected"] = {"version": version, "reason": error.reason_code}
            self._sent = None
        else:
            state["trying"] = trying
            self._since = now
        self._save()

    # ---- 试新设置：另一种网先试，最后试新主用；主用收到平台回执才算数 ----

    def _may_try(self, now):
        if self._probe is not None or self._queue is not None or not self._camera_done(now, self._since):
            return False
        # 重启后接着等的，先等原来的网连上平台；等太久也开始试
        if self._contact is None and now - self._since < BUSY_LIMIT_MS:
            return False
        return self.blocked() is None  # 要读程序槽文件，放最后：等相机时不用每轮都读

    def _begin_trial(self):
        self._home = self._entry
        self._old_backup, self._backup = self._backup, (None, None)
        entries = _entries(self.state["trying"])
        self._trial = entries[:1]
        if len(entries) > 1:
            if entries[1][1:] == self._home[1:] and self.reachable():
                self._backup = True, None  # 正用着，不重复试
            else:
                self._trial.insert(0, entries[1])
        # 试的时候不收平台指令：免得同时换凭据、换程序。读数照常存着，试完补传
        self._factory = self.runtime.mqtt_factory
        self.runtime.mqtt_factory = _held
        self._hold_app()
        self.app._disconnect()
        first = self._trial.pop(0)
        self._save()
        self._take(first)

    def _take(self, entry):
        """改用 entry；和现在用的一样又连着，就不断开重连。"""
        old = self._entry
        if (self._phase != _RUN or entry[1:] != old[1:]
                or not (self.link.info() if old[0] == LEGACY else self._up)):
            self._go(entry)
            return
        if old[0] == LEGACY:
            self._kept = True
        self._up = True
        self._again = False
        self._failed = self._sent = None
        self._entry, self.role = entry, entry[0]
        self._mark()
        self._was_up = True

    def _try_next(self, now):
        if self._got is None and not self._gave_up(now):
            return
        reason = None
        if self._got is None:
            if self._was_up:
                reason = "PLATFORM_UNREACHABLE"
            elif self._failed is not None and self.reason in REASONS:
                reason = self.reason
            else:
                reason = "WIFI_FAILED" if self.link.kind == WIFI else "LTE_CONNECT_FAILED"
        if self._trial:
            self._backup = reason is None, reason
            self._take(self._trial.pop(0))
        elif reason is not None:
            self._end_trial(reason)
        elif self._save_due is None or now >= self._save_due:
            if self._commit():
                self._end_trial(None)
            elif self._save_due is None:
                self._save_due = self._advance() + SAVE_RETRY_MS
            else:
                self._end_trial("SETTINGS_INVALID")  # 页面上是“请重新保存”，和要做的事最接近

    def _commit(self):
        """先存盘再算数：没存好就说新版生效了，重启后会变回旧的。"""
        old = self.state
        state = dict(old, previous=old["current"] or old["previous"], current=old["trying"], trying=None,
                     rejected=None, config_mark=config_wifi_mark(self.config))
        if self._home[1:] != self._entry[1:]:
            self._count(state, self._home[1], self._entry[1], "SETTINGS_APPLIED")
        if not self._write(state):
            return False
        self.state.update(state)
        self._broken = self.override = None
        return True

    def _end_trial(self, reason):
        """试完了；reason 是没成的原因，None = 成了，已经存好。"""
        state = self.state
        trying, state["trying"] = state["trying"], None
        self._save_due = None
        self._trial = None
        self.runtime.mqtt_factory = self._factory
        self._back = self._both = False
        self._lost = self._time
        self._free_app()
        if reason is not None:
            state["rejected"] = {"version": trying["version"], "reason": reason}
            self._backup = self._old_backup
            self._save()
            self._take(self._home)

    def _last_resort(self, own):
        """主用、备用、上一版、装机 WiFi；一样的只试一次。设置文件坏了时加一个空接入点的 4G。"""
        result = list(own)
        roles = FALLBACK, FALLBACK
        others = _entries(self.state["previous"], roles) + _entries(legacy_settings(self.config), roles)
        if self._broken:
            others.append((FALLBACK, LTE, {"apn": ""}))
        for entry in others:
            if not any(entry[1:] == other[1:] for other in result):
                result.append(entry)
        return result


def attach(runtime, app, machine=None):
    """接管联网。先全部建好再换 runtime 的方法：中途出错就还是原来的样子。"""
    from net_link import LteLink, WifiLink

    if machine is None:
        import machine  # noqa: PLC0415 - 只在盒子上
    clock, config = runtime.clock, runtime.config
    state, broken = load_checked(STATE_PATH)
    override = None
    mark = config_wifi_mark(config)
    if state["current"] is not None and state["config_mark"] not in (None, mark):
        legacy = legacy_settings(config)
        if legacy["wifi"] is not None:  # 改成了空的就没东西可用，照旧
            state["previous"], state["current"] = state["current"], legacy
            state["config_mark"] = mark
            override = "DEVICE_CONFIG"
    links = {WIFI: WifiLink(runtime.network, clock, runtime.wlan),
             LTE: LteLink(runtime.network, machine, clock)}
    switch = Switch(runtime, links, clock, state, config, app, broken)
    switch.override = override
    if override:
        switch._save()
    old_prepare = runtime.prepare
    syncing = []

    def prepare():
        syncing.append(1)
        try:
            if switch.passive():
                return old_prepare()
            runtime._require_upload_enabled()
            return runtime._prepare_clock()
        finally:
            syncing.pop()

    def success():
        if not syncing:  # 对时成功也会走到这里，那不算连上平台
            switch.note_contact()

    old_desired = app._handle_desired
    app._handle_desired = lambda raw: switch.refresh() if raw == REFRESH else old_desired(raw)
    app.capabilities["network_refresh_v1"] = True
    runtime.prepare, runtime.transport_success = prepare, success
    runtime.transport_failure = lambda _error: None  # 原来那个只管重启 4G，ED2 的 4G 归这里管
    return switch
