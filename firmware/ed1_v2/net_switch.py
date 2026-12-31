"""ED2 联网设置的存取和校验、自动换网。只打进 ED2 的程序包。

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
RESTART_MS = 30000  # 没连上，隔多久重连同一种网
HOLD_MS = 60000  # 网没好之前让 app 先别连平台

_CLOSE, _STOP, _START, _RUN = range(4)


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


def _entries(settings, roles):
    """一份设置 -> [(角色, 哪种网, 连接参数)]，主用在前；没填的跳过。"""
    if settings is None:
        return []
    first = settings["primary"]
    result = [(roles[0], first, settings[first.lower()])]
    if settings["backup"]:
        second = LTE if first == WIFI else WIFI
        result.append((roles[1], second, settings[second.lower()]))
    return [entry for entry in result if entry[2] is not None]


class Switch:
    """决定用哪种网。每轮 step 只走一小步：断消息通道、关旧网、开新网、看结果各占一轮。

    没有设置文件（LEGACY）时什么都不动，联网照旧由 runtime 管。
    “通”只看连上平台没有：note_contact 和消息通道。
    """

    def __init__(self, runtime, links, clock, state, config, app=None):
        self.runtime, self.links, self.clock = runtime, links, clock
        self.state, self.config, self.app = state, config, app
        self.override = self.error = None
        self.reason = None  # 最近一次没连上的原因码
        # 毫秒计数 12 天就转一圈：只取每轮的差，累加成不回头的时间，定时器都用它
        self._tick = clock.ticks_ms()
        self._time = 0
        self._contact = None  # 上次连上平台
        self._lost = 0  # 从什么时候起连不上平台
        self._up = self._adopted = self._again = False
        self._failed = None  # 从什么时候起没连上
        self._probe = None  # 正在试主用时：试不通要回到哪个
        self._queue = None  # 正在走退路时：后面还要试的
        self._returned = self._rotated = False
        self._retry_from, self._retry_ms = 0, PRIMARY_RETRY_MS
        self._phase = _CLOSE
        self._mark()
        self._set_link(links[WIFI])  # 开机时旧流程连的是装机 WiFi
        own = self._own()
        self.role = own[0][0] if own else LEGACY
        if own:
            self._entry = own[0]
            if own[0][1:] == (WIFI, legacy_settings(config)["wifi"]) and self.link.info():
                self._up = self._adopted = True
                self._phase = _RUN

    def _own(self):
        return _entries(self.state["current"], (PRIMARY, BACKUP))

    def _set_link(self, link):
        self.link = self.runtime.link = link

    def _advance(self, now_ms=None):
        now = self.clock.ticks_ms() if now_ms is None else now_ms
        passed = self.clock.ticks_diff(now, self._tick)
        if passed > 0:
            self._tick = now
            self._time += passed
        return self._time

    def _mark(self):
        """从现在起重新算这种网通了多久、断了多久。"""
        self._begin = self._ok = self._time
        self._got = None  # 换上之后第一次连上平台

    def note_contact(self, now_ms=None):
        now = self._advance(now_ms)
        self._contact = self._lost = self._ok = now
        if self._got is None:
            self._got = now

    def reachable(self, now_ms=None):
        now = self._advance(now_ms)
        return getattr(self.app, "client", None) is not None or (
            self._contact is not None and now - self._contact < CONTACT_MS)

    def _camera_busy(self):
        try:
            return bool(self.app.scheduler.camera.busy())
        except Exception:
            return False  # 没装相机

    def _in_trial(self):
        if self.state["trying"] is not None:
            return True
        try:
            return self.app.app_slots.state()["status"] in ("TRIAL_READY", "TRIAL_BOOT")
        except Exception:
            return False

    def busy(self):
        return self._camera_busy() or self._in_trial()

    def _save(self):
        try:  # noqa: SIM105 - 存不进去也照常换网，内存里的为准
            save_state(self.state, STATE_PATH)
        except Exception:
            pass

    def _record(self, old, new, reason):
        at = None
        try:
            if self.app.clock_trusted:
                from application import utc_ms

                at = utc_ms(self.clock) // 1000
        except Exception:
            pass
        self.state["switch_count"] += 1
        self.state["last_switch"] = {"at": at, "reason": reason, "from": old, "to": new}
        self._save()

    def _go(self, entry, reason=None):
        """改用 entry；先断消息通道，下几轮再关旧的、开新的。"""
        old, self._entry = self._entry, entry
        self.role = entry[0]
        if self.role == PRIMARY:
            self._returned = True
        else:
            self._retry_from = self._time
        self._up = self._adopted = self._again = False
        self._failed = self._probe = None
        self._phase = _CLOSE
        self._mark()
        if reason and old[1:] != entry[1:]:
            self._record(old[1], entry[1], reason)

    def _hold_app(self):
        if self.app is not None:
            self.app.retry_due_ms = self.clock.ticks_add(self.clock.ticks_ms(), HOLD_MS)

    def step(self, now_ms=None):
        """任何错都不往外抛：不能耽误读探头。"""
        try:
            self._step(self._advance(now_ms))
        except Exception as error:
            self.error = type(error).__name__

    def _step(self, now):
        if self.role == LEGACY:
            return
        if self._phase == _RUN:
            self._watch(now)
            if self._phase == _RUN:
                self._decide(now)
            return
        self._hold_app()
        # 先改 _phase 再做：这一步出错，下一轮也接着往下走
        if self._phase == _CLOSE:
            self._phase = _STOP
            self.runtime.lte_phase = "OFF"
            if self.app is not None:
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
        self._set_link(self.links[kind])
        self.runtime.network_mode = kind
        if self.app is not None:
            if kind == WIFI:
                name = binascii.hexlify(conf["ssid"].encode()).decode()
                self.app.capabilities["wifi_ssid_hex"] = name
            else:
                self.app.capabilities.pop("wifi_ssid_hex", None)
        self.link.start(conf)

    def _watch(self, now):
        """看这种网现在通不通；通了马上让 app 连平台，没通隔一会儿重连。"""
        if self._adopted and not self.link.info():
            self._adopted = False  # 接手的 WiFi 断了，从头连
            self._phase = _START
        result = UP if self._adopted else self.link.poll()
        runtime, app = self.runtime, self.app
        lte = self.link.kind == LTE
        up = result == UP
        if lte:
            runtime.lte = self.link.iface
        runtime.lte_phase = "READY" if lte and up else "OFF"
        if up:
            if not self._up:
                self._came_up(runtime, app)
            self._up = True
            self._failed = None
            if getattr(app, "client", None) is not None:
                self.note_contact()
            return
        self._up = False
        self._hold_app()
        if result == WAIT:
            return
        if self._failed is None:
            self.reason = result
            if result == "LTE_NO_SIM" and not self._again:
                self._again = True  # 头一次可能是模块没开起来，再开一次才算数
                self._phase = _STOP
            else:
                self._failed = now
        elif now - self._failed >= RESTART_MS:
            self._phase = _STOP

    def _came_up(self, runtime, app):
        try:  # noqa: SIM105 - 相机网口也开着时出口要重新指；没有这个接口就不管
            runtime.network.route.set_default(self.link.iface)
        except Exception:
            pass
        if app is not None:
            app.retry_due_ms = app.prepare_due_ms = self.clock.ticks_ms()
            app.retry_delay_ms = 1000

    def _decide(self, now):
        got = self._got
        if got is not None:
            self._rotated = False
            self._queue = None
            if self._probe:
                old, self._probe = self._probe, None
                self._record(old[1], self._entry[1], "PRIMARY_BACK")
        gave_up = got is None and (self._failed is not None or now - self._begin >= TRY_LIMIT_MS)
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
                    self._go(own[0], "BOTH_DOWN")
            return
        # 下面几种都是连不上平台，不等相机：断网时它可能一直忙
        if now - self._lost >= LAST_RESORT_MS:
            self._retry_ms = PRIMARY_RETRY_MS
            self._queue = self._last_resort(own)
            self._go(self._queue.pop(0), "LAST_RESORT")
            return
        down = now - self._ok
        due = self._retry_from + self._retry_ms
        if self.role == PRIMARY:
            if down >= DOWN_SWITCH_MS and len(own) > 1:
                flap = self._returned and got is not None and self._ok - got < FLAP_WINDOW_MS
                self._retry_ms = PRIMARY_RETRY_FLAP_MS if flap else PRIMARY_RETRY_MS
                self._go(own[1], "BOTH_DOWN" if self._rotated else "PRIMARY_DOWN")
        elif down >= BOTH_DOWN_ROTATE_MS:
            self._rotated = True
            self._go(own[0], "BOTH_DOWN")
        elif (down <= 0 and now >= due and not self._in_trial()
                and (now >= due + BUSY_LIMIT_MS or not self._camera_busy())):
            home = self._entry
            self._go(own[0])
            self._probe = home

    def _last_resort(self, own):
        """主用、备用、上一版、装机 WiFi；一样的只试一次。"""
        result = list(own)
        for entry in (_entries(self.state["previous"], (FALLBACK, FALLBACK))
                      + _entries(legacy_settings(self.config), (FALLBACK,))):
            if not any(entry[1:] == other[1:] for other in result):
                result.append(entry)
        return result


def attach(runtime, app, machine=None):
    """接管联网。先全部建好再换 runtime 的方法：中途出错就还是原来的样子。"""
    from net_link import LteLink, WifiLink

    if machine is None:
        import machine  # noqa: PLC0415 - 只在盒子上
    clock, config = runtime.clock, runtime.config
    state = load_state(STATE_PATH)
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
    switch = Switch(runtime, links, clock, state, config, app)
    switch.override = override
    if override:
        switch._save()
    old_prepare, old_success, old_failure = (
        runtime.prepare, runtime.transport_success, runtime.transport_failure)
    syncing = []

    def prepare():
        syncing.append(1)
        try:
            if switch.role == LEGACY:
                return old_prepare()
            runtime._require_upload_enabled()
            return runtime._prepare_clock()
        finally:
            syncing.pop()

    def success():
        if switch.role == LEGACY:
            old_success()
        if not syncing:  # 对时成功也会走到这里，那不算连上平台
            switch.note_contact()

    def failure(error):
        if switch.role == LEGACY:
            old_failure(error)

    runtime.prepare, runtime.transport_success, runtime.transport_failure = prepare, success, failure
    return switch
