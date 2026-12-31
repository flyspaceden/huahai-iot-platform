"""ED2 相机硬件：打开网口、默认出口跟着在用的网、继电器、TF 卡挂载。"""

import importlib.util
import types
from pathlib import Path

import pytest
from box_fakes import Lte

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware/ed1_v2"


def load(name):
    spec = importlib.util.spec_from_file_location("ed2_camera_hw_test_" + name, FIRMWARE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hw = load("camera_hw")
net_link = load("net_link")


class Board:
    """假 machine、network、时钟；每次调用按先后记进 events。"""

    def __init__(self):
        self.events = []
        self.ms = 0
        self.lan_error = None
        self.linked = True
        board = self

        class Pin:
            OUT = "out"

            def __init__(self, number, mode=None, value=None):
                self.number = number
                board.events.append(("pin", number, value))

            def value(self, level):
                board.events.append(("pin", self.number, level))

        class LAN:
            def __init__(self, **options):
                if board.lan_error is not None:
                    raise board.lan_error
                board.events.append(("LAN", {k: getattr(v, "number", v) for k, v in options.items()}))

            def ifconfig(self, values):
                board.events.append(("ifconfig", values))

            def active(self, on):
                board.events.append(("active", on))

            def isconnected(self):
                return board.linked

        class Route:
            @staticmethod
            def set_default(nic):
                board.events.append(("set_default", nic))

        class Machine:
            pass

        class Network:
            PHY_CH182 = "CH182"

        Machine.Pin = Pin
        Network.LAN = LAN
        Network.route = Route
        self.machine = Machine
        self.network = Network

    def ticks_ms(self):
        return self.ms % (1 << 30)  # 照盒子：2^30 转一圈

    def ticks_diff(self, a, b):
        return (a - b + (1 << 29)) % (1 << 30) - (1 << 29)

    def sleep_ms(self, ms):
        self.events.append(("sleep", ms))
        self.ms += ms


class Wlan:
    def __init__(self, address="192.168.1.23", dns="192.168.1.1", mask="255.255.255.0"):
        self.address = address
        self.dns = dns
        self.mask = mask
        self.up = True

    def drop(self):
        self.up = False
        self.address = self.dns = "0.0.0.0"

    def isconnected(self):
        return self.up

    def ifconfig(self):
        return (self.address, self.mask, "192.168.1.1", self.dns)


@pytest.fixture
def fake_board():
    return Board()


def _lan(board):
    return hw.Lan(board.network, board.machine, board, "192.168.50.100")


def _wifi(wlan):
    return net_link.WifiLink(None, None, wlan)


class LteNic:
    def __init__(self, address="192.168.70.100"):
        self.address = address

    def isconnected(self):
        return True

    def ifconfig(self):
        return (self.address, "255.255.255.0", "192.168.70.1", "192.168.70.1")


def _lte(board, nic=None):
    link = net_link.LteLink(board.network, board.machine, board)
    if nic is not None:
        link.iface = nic
        link._step = net_link.UP  # 当作 poll 已经回过 UP
    return link


def test_lan_opens_on_lte_with_public_dns(fake_board):
    lan = _lan(fake_board)
    assert lan.open(_lte(fake_board)) == "LTE_DOWN"  # 4G 还没打开：iface 是 None
    assert fake_board.events == []

    nic = LteNic()
    assert lan.open(_lte(fake_board, nic)) == "UP"
    assert fake_board.events[-3:] == [
        ("ifconfig", ("192.168.50.100", "255.255.255.0", "0.0.0.0", "223.5.5.5")),
        ("active", True),
        ("set_default", nic),
    ]


def test_real_lte_link_from_power_on_to_lan(fake_board):
    """真 LteLink 一步步走到 UP，真 Lan 才开网口；断线后不动网口。"""
    board = fake_board
    nic = Lte(types.SimpleNamespace(clock=types.SimpleNamespace(sleep_ms=board.sleep_ms)))
    board.network.LTE = lambda: nic
    link = net_link.LteLink(board.network, board.machine, board)
    lan = _lan(board)
    link.start({"apn": ""})
    for _ in range(600):
        if link.poll() == net_link.UP:
            break
        assert lan.open(link) == "LTE_DOWN"
        board.ms += 100
    assert link.poll() == net_link.UP
    assert not any(e[0] == "LAN" for e in board.events)

    assert lan.open(link) == "UP"
    assert ("ifconfig", ("192.168.50.100", "255.255.255.0", "0.0.0.0", "223.5.5.5")) in board.events
    assert board.events[-1] == ("set_default", nic)

    board.events.clear()
    nic.up = False
    assert lan.keep_default(link) is None and board.events == []
    nic.up, nic.address = True, ("192.168.50.7", *nic.address[1:])
    assert lan.keep_default(link) == "LAN_SUBNET_CLASH"
    assert board.events == [("active", False), ("set_default", nic)]


def test_lan_clash_with_lte_subnet(fake_board):
    lan = _lan(fake_board)
    nic = LteNic("192.168.50.7")
    assert lan.open(_lte(fake_board, nic)) == "LAN_SUBNET_CLASH"
    assert fake_board.events == []

    nic.address = "192.168.70.100"
    assert lan.open(_lte(fake_board, nic)) == "UP"
    nic.address = "192.168.50.7"
    assert lan.check_subnet(_lte(fake_board, nic)) == "LAN_SUBNET_CLASH"


def test_keep_default_follows_link_change(fake_board):
    wlan, nic = Wlan(), LteNic()
    lan = _lan(fake_board)
    lan.open(_wifi(wlan))
    fake_board.events.clear()

    assert lan.keep_default(_lte(fake_board)) is None  # 4G 还没连上：什么都不改
    assert fake_board.events == []
    lan.keep_default(_lte(fake_board, nic))
    lan.keep_default(_wifi(wlan))
    address = "192.168.50.100", "255.255.255.0", "0.0.0.0"
    assert fake_board.events == [
        ("ifconfig", address + ("223.5.5.5",)), ("set_default", nic),
        ("ifconfig", address + ("192.168.1.1",)), ("set_default", wlan),
    ]


def test_clash_reopens_only_after_switching_to_other_link(fake_board):
    wlan, nic = Wlan(), LteNic()
    lan = _lan(fake_board)
    assert lan.open(_wifi(wlan)) == "UP"
    wlan.address = "192.168.50.23"
    assert lan.check_subnet(_wifi(wlan)) == "LAN_SUBNET_CLASH"
    wlan.address = "192.168.1.23"
    fake_board.events.clear()
    assert lan.open(_wifi(wlan)) == "LAN_SUBNET_CLASH"  # 还是这种网：不反复试
    assert lan.open(_lte(fake_board)) == "LTE_DOWN"
    assert fake_board.events == []

    fake_board.lan_error = OSError(5)  # 重开失败：停用，10 分钟后才再试
    assert lan.open(_lte(fake_board, nic)) == "LAN_UNAVAILABLE"
    fake_board.lan_error = None
    assert lan.open(_lte(fake_board, nic)) == "LAN_UNAVAILABLE"
    fake_board.ms += hw.LAN_RETRY_MS
    assert lan.open(_lte(fake_board, nic)) == "UP"
    assert lan.linked() and fake_board.events[-1] == ("set_default", nic)


def test_lan_open_sequence(fake_board):
    wlan = Wlan()
    assert _lan(fake_board).open(_wifi(wlan)) == "UP"

    events = fake_board.events
    assert ("pin", 40, 0) not in events
    assert events[:3] == [("pin", 40, 1), ("pin", 14, 1), ("pin", 16, 0)]
    assert events[3][0] == "sleep" and events[3][1] >= 10
    assert events[4] == ("pin", 16, 1)
    assert events[5][0] == "sleep"
    lan = events.index(next(e for e in events if e[0] == "LAN"))
    assert events[lan][1] == {"mdc": 11, "mdio": 10, "power": None, "phy_type": "CH182", "phy_addr": 1}
    assert events[lan + 1:] == [
        ("ifconfig", ("192.168.50.100", "255.255.255.0", "0.0.0.0", "192.168.1.1")),
        ("active", True),
        ("set_default", wlan),
    ]


def test_lan_reports_no_link_without_waiting(fake_board):
    fake_board.linked = False
    lan = _lan(fake_board)
    assert lan.open(_wifi(Wlan())) == "NO_LINK"
    assert not lan.linked()
    fake_board.linked = True
    assert lan.linked()


def test_lan_refuses_wifi_subnet(fake_board):
    lan = _lan(fake_board)
    assert lan.open(_wifi(Wlan(address="192.168.50.23"))) == "LAN_SUBNET_CLASH"
    assert not any(e[0] == "LAN" for e in fake_board.events)
    assert not any(e[0] == "pin" for e in fake_board.events)


def test_keep_default_after_reconnect(fake_board):
    wlan = Wlan(dns="192.168.1.1")
    lan = _lan(fake_board)
    lan.open(_wifi(wlan))
    fake_board.events.clear()

    lan.keep_default(_wifi(wlan))
    assert fake_board.events == [("set_default", wlan)]

    fake_board.events.clear()
    wlan.dns = "192.168.1.254"
    lan.keep_default(_wifi(wlan))
    assert fake_board.events == [
        ("ifconfig", ("192.168.50.100", "255.255.255.0", "0.0.0.0", "192.168.1.254")),
        ("set_default", wlan),
    ]


def test_keep_default_ignores_dropped_wifi(fake_board):
    wlan = Wlan(dns="192.168.1.1")
    lan = _lan(fake_board)
    lan.open(_wifi(wlan))
    fake_board.events.clear()

    wlan.drop()
    lan.keep_default(_wifi(wlan))
    assert fake_board.events == []

    wlan.up, wlan.address, wlan.dns = True, "192.168.1.30", "192.168.1.1"
    lan.keep_default(_wifi(wlan))
    assert fake_board.events == [("set_default", wlan)]

    fake_board.events.clear()
    wlan.drop()
    lan.keep_default(_wifi(wlan))
    wlan.up, wlan.address, wlan.dns = True, "192.168.1.30", "192.168.1.254"
    lan.keep_default(_wifi(wlan))
    assert fake_board.events == [
        ("ifconfig", ("192.168.50.100", "255.255.255.0", "0.0.0.0", "192.168.1.254")),
        ("set_default", wlan),
    ]


def test_lan_waits_for_wifi_before_opening(fake_board):
    wlan = Wlan()
    wlan.drop()
    lan = _lan(fake_board)
    assert lan.open(_wifi(wlan)) == "WIFI_DOWN"
    assert fake_board.events == []

    wlan.up, wlan.address, wlan.dns = True, "192.168.50.23", "192.168.50.1"
    assert lan.open(_wifi(wlan)) == "LAN_SUBNET_CLASH"
    wlan.address, wlan.dns = "192.168.1.23", "192.168.1.1"
    assert lan.open(_wifi(wlan)) == "UP"


def test_lan_failure_waits_ten_minutes_before_retry(fake_board):
    fake_board.lan_error = OSError(5)
    lan = _lan(fake_board)
    assert lan.open(_wifi(Wlan())) == "LAN_UNAVAILABLE"
    fake_board.lan_error = None
    fake_board.events.clear()

    fake_board.ms += hw.LAN_RETRY_MS - 1
    assert lan.open(_wifi(Wlan())) == "LAN_UNAVAILABLE"
    assert fake_board.events == []

    fake_board.ms += 1
    assert lan.open(_wifi(Wlan())) == "UP"


def test_relay_unknown_pin_is_inert(fake_board):
    relay = hw.Relay(fake_board.machine, 1)
    assert hw.DO_PINS[1] is None
    assert not relay.known
    relay.on()
    relay.off()
    assert fake_board.events == []

    relay = hw.Relay(fake_board.machine, 1, pins={1: 21, 2: None})
    assert relay.known
    assert fake_board.events[-1] == ("pin", 21, 0)
    fake_board.events.clear()
    relay.on()
    relay.off()
    assert fake_board.events == [("pin", 21, 1), ("pin", 21, 0)]


class Card:
    def __init__(self, slot):
        self.slot = slot


class FakeOs:
    def __init__(self, mount_error=None, mounted=False, stale_until_umount=False):
        self.mount_error = mount_error
        self.mounted = mounted
        self.stale = stale_until_umount  # 挂载点还占着（卡被拔过），卸掉前 mount 回 EPERM
        self.mounts = []
        self.umounts = []

    def umount(self, path):
        self.umounts.append(path)
        self.stale = False

    def statvfs(self, path):
        if path == "/sd" and self.mounted:
            return (32768, 32768, 1900000, 1800000, 1800000, 0, 0, 0, 0, 255)
        return (4096, 4096, 2000, 1500, 1500, 0, 0, 0, 0, 255)

    def mount(self, device, path):
        if self.stale:
            raise OSError(1)
        if self.mount_error is not None:
            raise self.mount_error
        self.mounts.append((device.slot, path))


@pytest.fixture(autouse=True)
def fresh_boot():
    """每个测试当一次新开机：清掉 camera_hw 缓存的卡对象。"""
    hw._CARD.clear()
    yield
    hw._CARD.clear()


class OneCardMachine:
    """照 ED2 实物：已经有一个 SDCard(slot=0) 时再建第二个报 OSError -259；没插卡时建也报 -259。"""

    def __init__(self, inserted=True):
        self.inserted = inserted
        self.cards = []  # 建成功的卡对象
        self.alive = 0  # 还没 deinit 的卡对象数

    def SDCard(self, slot):  # noqa: N802 - 和 machine.SDCard 同名
        if not self.inserted or self.alive:
            raise OSError(-259)
        machine = self
        card = Card(slot)
        card.deinits = 0

        def deinit():
            card.deinits += 1
            machine.alive -= 1

        card.deinit = deinit
        self.cards.append(card)
        self.alive += 1
        return card


def test_card_inserted_after_boot_mounts_on_retry():
    machine, os_module = OneCardMachine(inserted=False), FakeOs()
    assert hw.mount_card(machine, os_module) == "CARD_MISSING"
    assert machine.cards == []  # 建不起来不缓存
    machine.inserted = True
    assert hw.mount_card(machine, os_module) == "OK"
    assert len(machine.cards) == 1 and os_module.mounts == [(hw.SD_SLOT, "/sd")]


def test_exfat_card_mounts_with_same_object_after_format():
    machine, os_module = OneCardMachine(), FakeOs(mount_error=OSError(19))
    assert hw.mount_card(machine, os_module) == "CARD_UNFORMATTED"
    assert hw.mount_card(machine, os_module) == "CARD_UNFORMATTED"  # 重试不再建第二个（会 -259）
    os_module.mount_error = None  # 格式化好了
    assert hw.mount_card(machine, os_module) == "OK"
    assert len(machine.cards) == 1 and machine.cards[0].deinits == 0


def test_mount_io_error_deinits_and_rebuilds():
    machine, os_module = OneCardMachine(), FakeOs(mount_error=OSError(5))
    assert hw.mount_card(machine, os_module) == "CARD_MISSING"  # 新建的卡对象挂不上：留着再试一次
    assert len(machine.cards) == 1 and machine.cards[0].deinits == 0
    assert hw.mount_card(machine, os_module) == "CARD_MISSING"  # 同一个对象还挂不上：deinit、丢掉
    assert len(machine.cards) == 1 and machine.cards[0].deinits == 1
    os_module.mount_error = None
    assert hw.mount_card(machine, os_module) == "OK"
    assert len(machine.cards) == 2  # 下次建了个新的


class SdMachine:
    made = 0

    @classmethod
    def SDCard(cls, slot):
        cls.made += 1
        return Card(slot)


@pytest.mark.parametrize(
    "os_module, expected",
    [
        (FakeOs(), "OK"),
        (FakeOs(mount_error=OSError(19)), "CARD_UNFORMATTED"),
        (FakeOs(mount_error=OSError(116)), "CARD_MISSING"),
        (FakeOs(mount_error=OSError(1)), "CARD_MISSING"),
    ],
)
def test_mount_card_results(os_module, expected):
    assert hw.mount_card(SdMachine, os_module) == expected


def test_mount_card_ok_mounts_slot_at_sd():
    os_module = FakeOs()
    assert hw.mount_card(SdMachine, os_module) == "OK"
    assert os_module.mounts == [(hw.SD_SLOT, "/sd")]


def test_mount_card_remounts_after_card_was_pulled():
    os_module = FakeOs(stale_until_umount=True)
    assert hw.mount_card(SdMachine, os_module) == "OK"
    assert os_module.umounts == ["/sd"]
    assert os_module.mounts == [(hw.SD_SLOT, "/sd")]


def test_mount_card_already_mounted_skips_hardware():
    class NoCard:
        @staticmethod
        def SDCard(slot):
            raise AssertionError("不该再建 SDCard")

    assert hw.mount_card(NoCard, FakeOs(mounted=True)) == "OK"


def test_mount_card_missing_when_sdcard_cannot_be_made():
    class NoSlot:
        @staticmethod
        def SDCard(slot):
            raise OSError(19)

    assert hw.mount_card(NoSlot, FakeOs()) == "CARD_MISSING"


def test_lan_failure_wait_survives_tick_wrap(fake_board):
    lan = _lan(fake_board)
    fake_board.lan_error = OSError(5)
    assert lan.open(_wifi(Wlan())) == "LAN_UNAVAILABLE"
    assert lan.open(_wifi(Wlan())) == "LAN_UNAVAILABLE"  # 10 分钟内不再试
    fake_board.lan_error = None
    fake_board.ms += (1 << 29) + 1000  # 毫秒计数转过半圈：差值变成负的
    assert lan.open(_wifi(Wlan())) == "UP"


def test_wifi_moving_onto_lan_subnet_closes_lan_until_reboot(fake_board):
    wlan = Wlan()
    lan = _lan(fake_board)
    assert lan.open(_wifi(wlan)) == "UP"
    fake_board.events.clear()

    wlan.address, wlan.dns = "192.168.50.23", "192.168.50.1"  # 换了个默认 192.168.50.1 的路由器
    lan.keep_default(_wifi(wlan))
    assert fake_board.events == [("active", False), ("set_default", wlan)]
    assert not lan.linked()

    fake_board.events.clear()
    wlan.address, wlan.dns = "192.168.1.23", "192.168.1.1"
    assert lan.open(_wifi(wlan)) == "LAN_SUBNET_CLASH"  # 换回来也不再开，等重启
    lan.keep_default(_wifi(wlan))
    assert fake_board.events == []


def test_subnet_clash_survives_set_default_error(fake_board, monkeypatch):
    wlan = Wlan()
    lan = _lan(fake_board)
    assert lan.open(_wifi(wlan)) == "UP"

    def broken(nic):
        raise OSError(-1)

    monkeypatch.setattr(fake_board.network.route, "set_default", staticmethod(broken))
    wlan.address, wlan.dns = "192.168.50.23", "192.168.50.1"
    assert lan.keep_default(_wifi(wlan)) == "LAN_SUBNET_CLASH"  # 改出口出错也照报撞网段
    assert not lan.linked()


def test_idle_subnet_check_never_touches_default_route(fake_board):
    wlan = Wlan()
    lan = _lan(fake_board)
    assert lan.open(_wifi(wlan)) == "UP"
    fake_board.events.clear()
    assert lan.check_subnet(_wifi(wlan)) is None
    assert fake_board.events == []

    wlan.address, wlan.dns = "192.168.50.23", "192.168.50.1"
    assert lan.check_subnet(_wifi(wlan)) == "LAN_SUBNET_CLASH"
    assert fake_board.events == [("active", False)]  # 关了网口，不改默认出口
    assert not lan.linked()
    wlan.address, wlan.dns = "192.168.1.23", "192.168.1.1"
    assert lan.open(_wifi(wlan)) == "LAN_SUBNET_CLASH"  # 等重启


def test_subnet_check_uses_wifi_mask(fake_board):
    wifi = _wifi(Wlan(address="192.168.10.5", mask="255.255.0.0"))
    assert _lan(fake_board).open(wifi) == "LAN_SUBNET_CLASH"
    assert not any(e[0] == "LAN" for e in fake_board.events)
    wifi = _wifi(Wlan(address="192.168.50.200", mask="255.255.255.128"))
    assert _lan(fake_board).open(wifi) == "LAN_SUBNET_CLASH"
    wifi = _wifi(Wlan(address="192.168.10.5", mask="0.0.0.0"))  # 拿不到掩码按 /24
    assert _lan(fake_board).open(wifi) == "UP"
