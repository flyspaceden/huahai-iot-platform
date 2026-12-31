"""ED2 相机用到的板上硬件：网口、DO 继电器、TF 卡。只打进 ED2 的程序包。

网口步骤照 ED2 实物验过的做法；40 号脚同时给 485 接口供电，只会置高，绝不拉低。
"""

# 网口：40、14 置高；16 复位；mdc 11、mdio 10；PHY_CH182、phy_addr=1（实物验过）
LAN_PINS = {"power": 40, "enable": 14, "reset": 16, "mdc": 11, "mdio": 10, "phy_addr": 1}
# TF 卡：slot 0 挂到 /sd（2026-12-20 ED2 实物确认）
SD_SLOT = 0
SD_MOUNT = "/sd"
# DO 继电器通道 → 引脚；待厂家资料和实物确认，None = 不知道，继电器什么都不做
DO_PINS = {1: None, 2: None}

LAN_MASK = "255.255.255.0"
LAN_RETRY_MS = 600000  # 网口打不开，10 分钟后才再试
LINK_WAIT_MS = 10000  # 打开后等网线接通最多这么久，由调用方到点用 linked() 再查

_ENODEV = 19  # 卡上没有认得的文件系统（出厂 exFAT）
_EPERM = 1  # 挂载点已被占用


def _octets(text):
    try:
        parts = [int(part) for part in text.split(".")]
    except Exception:
        return None
    if len(parts) != 4 or any(part < 0 or part > 255 for part in parts):
        return None
    return parts


def _same_subnet(info, address):
    """在用的网（ifconfig 四项）和网口撞网段没有：用它的掩码和网口 /24 里较宽的那个比；拿不到掩码按 /24。"""
    lan_mask = _octets(LAN_MASK)
    mask = _octets(info[1])
    if mask is None or mask == [0, 0, 0, 0]:
        mask = lan_mask
    mine, theirs = _octets(address), _octets(info[0])
    if mine is None or theirs is None:
        return address.rsplit(".", 1)[0] == info[0].rsplit(".", 1)[0]
    for index in range(4):
        wide = mask[index] & lan_mask[index]
        if mine[index] & wide != theirs[index] & wide:
            return False
    return True


def _uplink(link):
    """在用的网连着且拿到地址时回 (ifconfig 四项, 网口用的 DNS)，否则回 None。"""
    info = link.info()
    dns = info and link.lan_dns()
    return (info, dns) if dns else None


class Lan:
    """网口：固定地址、不设网关，只用来连相机；默认出口和找地址始终跟着在用的网。

    各方法的 link 是 net_link 里的 WifiLink 或 LteLink。
    """

    def __init__(self, network, machine, clock, address):
        self._network = network
        self._machine = machine
        self._clock = clock
        self._address = address
        self._lan = None
        self._dns = None
        self._failed_at = None
        self._clash = None  # 开着时撞了网段、关了网口：当时在用哪种网。还在用这种网就不再开
        self.opened_ms = None

    def open(self, link):
        """上电并配置网口，不等网线接通。

        回 UP / NO_LINK / LAN_UNAVAILABLE / LAN_SUBNET_CLASH /
        WIFI_DOWN、LTE_DOWN（在用的网没连上：不碰硬件、不计 10 分钟，下次再开）。
        """
        if self._lan is not None:
            return "UP" if self.linked() else "NO_LINK"
        if self._clash == link.kind:
            return "LAN_SUBNET_CLASH"
        clock = self._clock
        failed = None if self._failed_at is None else clock.ticks_diff(clock.ticks_ms(), self._failed_at)
        if failed is not None and 0 <= failed < LAN_RETRY_MS:
            return "LAN_UNAVAILABLE"  # 差值为负 = 毫秒计数转过半圈（约 6.2 天），早过了 10 分钟
        uplink = _uplink(link)
        if uplink is None:  # 没拿到地址就查不了撞网段、也没有 DNS，等下次再开
            return "LTE_DOWN" if link.kind == "LTE" else "WIFI_DOWN"
        info, dns = uplink
        if _same_subnet(info, self._address):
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
            lan.ifconfig((self._address, LAN_MASK, "0.0.0.0", dns))
            lan.active(True)
        except Exception:
            self._failed_at = clock.ticks_ms()
            return "LAN_UNAVAILABLE"
        self._failed_at = None
        self._lan = lan
        self._dns = dns
        self.opened_ms = clock.ticks_ms()
        try:  # noqa: SIM105 - MicroPython 没有 contextlib
            network.route.set_default(link.iface)
        except Exception:
            pass  # 每次连平台前 keep_default 会再定一次
        return "UP" if self.linked() else "NO_LINK"

    def linked(self):
        return self._lan is not None and bool(self._lan.isconnected())

    def keep_default(self, link):
        """每次连平台前调：DNS 变了（重连、换网）就重设网口，再把默认出口定到在用的网。

        在用的网和网口落到同一个网段（换了路由器）时关掉网口，回 LAN_SUBNET_CLASH，
        换到另一种网或重启前不再开：两个口同网段时找地址、连平台都会走错口。
        """
        if self._lan is None:
            return None
        uplink = _uplink(link)
        if uplink is None:
            return None  # 没连上：不把 0.0.0.0 写成 DNS，重连后再设
        info, dns = uplink
        if _same_subnet(info, self._address):
            self._close_clash(link)
            try:  # noqa: SIM105 - MicroPython 没有 contextlib
                self._network.route.set_default(link.iface)
            except Exception:
                pass  # 出口没改成也要报撞网段：worker 靠它叫停这一轮
            return "LAN_SUBNET_CLASH"
        if dns != self._dns:
            self._lan.ifconfig((self._address, LAN_MASK, "0.0.0.0", dns))
            self._dns = dns
        self._network.route.set_default(link.iface)
        return None

    def check_subnet(self, link):
        """定期调（任何阶段，worker 按 60 秒节流）：只读在用的网的地址比网段，不改默认出口。
        撞了就关网口，回 LAN_SUBNET_CLASH。"""
        if self._lan is None:
            return None
        info = link.info()
        if info is None or not _same_subnet(info, self._address):
            return None
        self._close_clash(link)
        return "LAN_SUBNET_CLASH"

    def _close_clash(self, link):
        lan, self._lan = self._lan, None
        self._clash = link.kind
        try:  # noqa: SIM105 - MicroPython 没有 contextlib
            lan.active(False)
        except Exception:
            pass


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


# 这次开机的 SDCard 对象（最多一个）。ED2 实物上已有一个时再建第二个报 OSError -259，
# 所以重试都用这一个；建不起来（多半没插卡）不缓存，下次再建。
_CARD = []


def card_object(machine):
    """回这次开机的卡对象；建不起来照样抛错。检查脚本的格式化也用它。"""
    if not _CARD:
        _CARD.append(machine.SDCard(slot=SD_SLOT))
    return _CARD[0]


def _drop_card():
    """同一个卡对象反复挂不上：有 deinit 就释放、丢掉缓存，下次建新的；没有 deinit 就留着（丢了会 -259）。"""
    card = _CARD[0]
    if not hasattr(card, "deinit"):
        return
    try:  # noqa: SIM105 - MicroPython 没有 contextlib
        card.deinit()
    except Exception:
        pass
    _CARD.clear()


def mount_card(machine, os_module):
    """把 TF 卡挂到 /sd。回 OK / CARD_MISSING / CARD_UNFORMATTED；不在这里格式化。"""
    if _already_mounted(os_module):
        return "OK"
    reused = bool(_CARD)
    try:
        card = card_object(machine)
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
        return "CARD_UNFORMATTED"  # 留着这个对象：格式化后用它再挂
    if reused:
        _drop_card()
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
