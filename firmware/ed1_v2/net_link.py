"""ED2 两种联网方式（WiFi、4G）各自怎么连。只打进 ED2 的程序包。

start 只发起；之后每轮调一次 poll，回 UP / WAIT / 失败原因码。失败后原因码不变，
要再试就再 start；只有 WiFi 连上过再断的，报过失败后网卡自己连回来，会从原因码变回 UP。
换网前由调用方 stop 旧的。各方法都不抛错。
4G 的顺序和数值照 2026-12-31 在 ED2 实物上测通的做法，不能随意改。
"""

WIFI, LTE = "WIFI", "LTE"
UP, WAIT = "UP", "WAIT"
PUBLIC_DNS = "223.5.5.5"  # 4G 模块的 DNS 是它自己的地址，网口用不了，给公共的

CONNECT_MS = 20000  # 两种网发起后最多等这么久
WIFI_REASONS = {201: "WIFI_NOT_FOUND", 202: "WIFI_AUTH_FAILED"}

POWER_PIN, KEY_PIN = 3, 48
KEY_MS = 1000
BOOT_MS = 2000
OPEN_MS = 1000
SIM_MS = 10000
SIGNAL_MS = 40000
READ_MS = 1000  # 读卡号、读信号的间隔
REOPEN_MS = 3000
ROUNDS = 3

# 4G 走到哪一步；字符串（UP、WAIT、原因码）表示不用再往下走
_POWER, _OPEN, _APN, _SIM, _SIGNAL, _DIAL, _JOIN, _CLOSE = range(8)


class _Link:
    iface = None

    def __init__(self, clock):
        self._clock = clock
        self._step = WAIT
        self._since = 0

    def _passed(self, begin, limit):
        # 差值为负 = 毫秒计数转过半圈，早就过点了
        return not 0 <= self._clock.ticks_diff(self._clock.ticks_ms(), begin) < limit

    def _quiet(self, name, *args):
        """调一次厂家方法；出错回 None。"""
        try:
            return getattr(self.iface, name)(*args)
        except Exception:
            return None

    def info(self):
        if not self._connected():
            return None
        values = self._quiet("ifconfig")
        if not values or values[0] == "0.0.0.0" or values[3] == "0.0.0.0":
            return None
        return values


class WifiLink(_Link):
    kind = WIFI

    def __init__(self, network, clock, wlan):
        _Link.__init__(self, clock)
        self.iface = wlan
        self._old = None
        self._joined = False  # 这次 start 之后连上过没有

    def _connected(self):
        return self._quiet("isconnected") is True

    def start(self, settings):
        self._quiet("active", True)
        self._quiet("disconnect")
        # 上一次的 201/202 可能还留着，别当成这一次的结果
        self._old = self._quiet("status")
        self._since = self._clock.ticks_ms()
        self._step = None
        self._joined = False
        try:
            self.iface.connect(settings["ssid"], settings["password"])
        except Exception:
            self._step = "WIFI_FAILED"

    def poll(self):
        step = self._step
        if step == WAIT or step not in (None, UP) and not self._joined:
            return step
        if self._connected():
            self._joined = True
            self._step = UP
            return UP
        if step == UP:  # 断了：网卡自己会重连，从现在起再等 20 秒
            self._step = None
            self._since = self._clock.ticks_ms()
            return WAIT
        if step is not None:  # 路由器重启可能超过 20 秒，报过失败也接着看它连回来没有
            return step
        code = self._quiet("status")
        late = self._passed(self._since, CONNECT_MS)
        if code != self._old:
            self._old = None
        if late or (code in WIFI_REASONS and self._old is None and not self._joined):
            self._step = WIFI_REASONS.get(code, "WIFI_FAILED")
            return self._step
        return WAIT

    def stop(self):
        self._step = WAIT
        self._quiet("disconnect")
        self._quiet("active", False)

    def lan_dns(self):
        values = self.info()
        return values and values[3]

    def signal(self):
        return self._quiet("status", "rssi")


class LteLink(_Link):
    kind = LTE

    def __init__(self, network, machine, clock):
        _Link.__init__(self, clock)
        self._network = network
        self._machine = machine
        self._pressed = False  # 开机脚按过、不用再按
        self._read = False  # 这次 start 后读到过卡号，说明模块开着
        self._closed = None  # 上次关 4G 的时刻
        self._apn = ""
        self._round = 0
        self._at = 0
        self._wait = 0

    def _connected(self):
        # 联上前 status 和 ifconfig 都信不过，只有走到 UP 才往外给地址
        return self._step == UP and self._online()

    def _online(self):
        return self._quiet("isconnected") is True or self._quiet("status") == 6

    def _go(self, step, wait=0):
        """下一步是 step，最早 wait 毫秒后做。"""
        self._step = step
        self._at = self._clock.ticks_ms()
        self._wait = wait

    def _enter(self, step):
        """进入有时限的一步，从现在开始计时。"""
        self._go(step)
        self._since = self._at

    def start(self, settings):
        self._apn = settings["apn"]
        self._round = 0
        self._read = False
        if not self._pressed:
            self._go(_POWER)
        else:
            self._go(_OPEN, BOOT_MS if self.iface is None else 0)

    def poll(self):
        step = self._step
        if step == UP:
            if not self._online():  # 断了：先等它自己恢复，20 秒不行再关掉重来
                self._round = -1  # 断线后头一次关掉不算一轮
                self._enter(_JOIN)
        elif (step in (_POWER, _OPEN) and self._closed is not None
                and not self._passed(self._closed, REOPEN_MS)):
            pass  # 关了不到 3 秒，先不开
        elif type(step) is int and self._passed(self._at, self._wait):
            try:
                self._advance(step)
            except Exception:
                self._go(_CLOSE)
        return WAIT if type(self._step) is int else self._step

    def _advance(self, step):
        """走一步；每步最多一次会卡住的厂家调用。"""
        if step == _POWER:
            Pin = self._machine.Pin
            Pin(POWER_PIN, Pin.OUT, value=1)
            key = Pin(KEY_PIN, Pin.OUT, value=0)
            key.value(1)
            self._clock.sleep_ms(KEY_MS)  # 不拆到下一轮：主循环慢时会按太久，可能反而关机
            key.value(0)
            self._pressed = True
            self._go(_OPEN, BOOT_MS)
        elif step == _OPEN:
            if self.iface is None:
                self.iface = self._network.LTE()
                self._go(_OPEN)
            else:
                self.iface.active(True)
                self._go(_APN, OPEN_MS)
        elif step == _APN:
            if self._apn:
                self._quiet("apn", self._apn)
            self._enter(_SIM)
        elif step == _SIM:
            card = self._quiet("iccid")
            if card and len(str(card)) > 8:
                self._read = True
                self._enter(_SIGNAL)
            else:
                self._read_again(_SIM, SIM_MS, "LTE_NO_SIM")
        elif step == _SIGNAL:
            if self.signal() is None:
                self._read_again(_SIGNAL, SIGNAL_MS, "LTE_NO_SIGNAL")
            else:
                self._go(_DIAL)
        elif step == _DIAL:
            self._quiet("connect_unb")  # 会卡几秒到几十秒，20 秒从它返回后算
            self._enter(_JOIN)
        elif step == _JOIN:
            if self._online():
                self._step = UP
            elif self._passed(self._since, CONNECT_MS):
                self._go(_CLOSE)
        else:
            self._close()
            self._round += 1
            if self._round < ROUNDS:
                self._go(_OPEN if self._pressed else _POWER)
            else:
                self._fail("LTE_CONNECT_FAILED")

    def _close(self):
        self._quiet("active", False)
        self._closed = self._clock.ticks_ms()

    def _fail(self, reason):
        self._step = reason
        # 程序重启但没断电时，开机那一按可能反而把模块关了：一直没读到卡号，下次再按一次救回来
        self._pressed = self._read

    def _read_again(self, step, limit, reason):
        if self._passed(self._since, limit):
            self._fail(reason)
        else:
            self._go(step, READ_MS)

    def stop(self):
        """只关 4G，不断 3 号脚的电。"""
        self._step = WAIT
        if self.iface is not None:
            self._close()

    def lan_dns(self):
        return PUBLIC_DNS

    def signal(self):
        value = self._quiet("csq")
        return value if type(value) is int and 0 < value < 99 else None
