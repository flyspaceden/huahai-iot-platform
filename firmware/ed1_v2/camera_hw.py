"""ED2 相机用到的板上硬件：网口、DO 继电器、TF 卡。只打进 ED2 的程序包。

网口步骤照 ED2 实物验过的做法；40 号脚同时给 485 接口供电，只会置高，绝不拉低。
"""

# 网口：40、14 置高；16 复位；mdc 11、mdio 10；PHY_CH182、phy_addr=1（实物验过）
LAN_PINS = {"power": 40, "enable": 14, "reset": 16, "mdc": 11, "mdio": 10, "phy_addr": 1}
# TF 卡：ED1 厂家示例的写法，ED2 待实物确认
SD_SLOT = 0
SD_MOUNT = "/sd"
# DO 继电器通道 → 引脚；待厂家资料和实物确认，None = 不知道，继电器什么都不做
DO_PINS = {1: None, 2: None}

LAN_MASK = "255.255.255.0"
LAN_RETRY_MS = 600000  # 网口打不开，10 分钟后才再试
LINK_WAIT_MS = 10000  # 打开后等网线接通最多这么久，由调用方到点用 linked() 再查

_ENODEV = 19  # 卡上没有认得的文件系统（出厂 exFAT）
_EPERM = 1  # 挂载点已被占用


def _subnet(address):
    return address.rsplit(".", 1)[0]


def _wifi_config(wlan):
    """WiFi 连着且拿到地址和 DNS 时回 ifconfig()，否则回 None。"""
    try:
        if not wlan.isconnected():
            return None
        wifi = wlan.ifconfig()
    except Exception:
        return None
    if wifi[0] == "0.0.0.0" or wifi[3] == "0.0.0.0":
        return None
    return wifi


class Lan:
    """网口：固定地址、不设网关，只用来连相机；默认出口和找地址始终是 WiFi。"""

    def __init__(self, network, machine, clock, address):
        self._network = network
        self._machine = machine
        self._clock = clock
        self._address = address
        self._lan = None
        self._dns = None
        self._failed_at = None
        self.opened_ms = None

    def open(self, wlan):
        """上电并配置网口，不等网线接通。

        回 UP / NO_LINK / LAN_UNAVAILABLE / LAN_SUBNET_CLASH /
        WIFI_DOWN（WiFi 没连上：不碰硬件、不计 10 分钟，下次再开）。
        """
        if self._lan is not None:
            return "UP" if self.linked() else "NO_LINK"
        clock = self._clock
        failed = None if self._failed_at is None else clock.ticks_diff(clock.ticks_ms(), self._failed_at)
        if failed is not None and 0 <= failed < LAN_RETRY_MS:
            return "LAN_UNAVAILABLE"  # 差值为负 = 毫秒计数转过半圈（约 6.2 天），早过了 10 分钟
        wifi = _wifi_config(wlan)
        if wifi is None:
            return "WIFI_DOWN"  # 没拿到 WiFi 地址就查不了撞网段、也没有 DNS，等下次再开
        if _subnet(wifi[0]) == _subnet(self._address):
            return "LAN_SUBNET_CLASH"
        network = self._network
        Pin = self._machine.Pin
        try:
            Pin(LAN_PINS["power"], Pin.OUT, value=1)
            Pin(LAN_PINS["enable"], Pin.OUT, value=1)
            reset = Pin(LAN_PINS["reset"], Pin.OUT, value=0)
            clock.sleep_ms(10)
            reset.value(1)
            clock.sleep_ms(50)
            lan = network.LAN(mdc=Pin(LAN_PINS["mdc"]), mdio=Pin(LAN_PINS["mdio"]), power=None,
                              phy_type=network.PHY_CH182, phy_addr=LAN_PINS["phy_addr"])
            lan.ifconfig((self._address, LAN_MASK, "0.0.0.0", wifi[3]))
            lan.active(True)
        except Exception:
            self._failed_at = clock.ticks_ms()
            return "LAN_UNAVAILABLE"
        self._failed_at = None
        self._lan = lan
        self._dns = wifi[3]
        self.opened_ms = clock.ticks_ms()
        try:  # noqa: SIM105 - MicroPython 没有 contextlib
            network.route.set_default(wlan)
        except Exception:
            pass  # 每次连平台前 keep_wifi_default 会再定一次
        return "UP" if self.linked() else "NO_LINK"

    def linked(self):
        return self._lan is not None and bool(self._lan.isconnected())

    def keep_wifi_default(self, wlan):
        """每次连平台前调：WiFi 的 DNS 变了就重设网口，再把默认出口定到 WiFi。"""
        if self._lan is None:
            return
        wifi = _wifi_config(wlan)
        if wifi is None:
            return  # WiFi 没连上：不把 0.0.0.0 写成 DNS，重连后再设
        dns = wifi[3]
        if dns != self._dns:
            self._lan.ifconfig((self._address, LAN_MASK, "0.0.0.0", dns))
            self._dns = dns
        self._network.route.set_default(wlan)


class Relay:
    """DO 继电器（高电平合上）。引脚不知道时 known 为假，on/off 什么都不做。"""

    def __init__(self, machine, do_channel, pins=None):
        number = (DO_PINS if pins is None else pins).get(do_channel)
        self.known = number is not None
        self._pin = None
        if self.known:
            Pin = machine.Pin
            self._pin = Pin(number, Pin.OUT, value=0)
        self.off()

    def on(self):
        if self._pin is not None:
            self._pin.value(1)

    def off(self):
        if self._pin is not None:
            self._pin.value(0)


def _errno(error):
    return error.args[0] if error.args else None


def _already_mounted(os_module):
    # 挂着卡时 /sd 和根目录是两个文件系统，容量信息不同。
    try:
        return os_module.statvfs(SD_MOUNT) != os_module.statvfs("/")
    except Exception:
        return False


def mount_card(machine, os_module):
    """把 TF 卡挂到 /sd。回 OK / CARD_MISSING / CARD_UNFORMATTED；不在这里格式化。"""
    if _already_mounted(os_module):
        return "OK"
    try:
        card = machine.SDCard(slot=SD_SLOT)
    except Exception:
        return "CARD_MISSING"
    code = _mount(os_module, card)
    if code == _EPERM:
        # 挂载点还占着但 statvfs 读不了：卡被拔过或坏了。卸掉再挂一次。
        try:  # noqa: SIM105 - MicroPython 没有 contextlib
            os_module.umount(SD_MOUNT)
        except Exception:
            pass
        code = _mount(os_module, card)
    if code is None:
        return "OK"
    if code == _ENODEV:
        return "CARD_UNFORMATTED"
    return "CARD_MISSING"


def _mount(os_module, card):
    """挂上回 None，否则回 errno（拿不到时回 -1）。"""
    try:
        os_module.mount(card, SD_MOUNT)
    except OSError as error:
        code = _errno(error)
        return -1 if code is None else code
    except Exception:
        return -1
    return None
