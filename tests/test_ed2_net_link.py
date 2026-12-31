"""ED2 两种联网方式：4G 开机顺序、等信号、重来和原因码，WiFi 的状态码。"""

import types

import pytest
from box_fakes import PERIOD, BoxClock, Lte, Server, Wlan, pin_class
from test_ed2_application import load

net_link = load("net_link")
MODEM_CALLS = ("LTE", "active", "apn", "iccid", "csq", "connect_unb")


class Modem:
    """一台带 4G 的盒子；trace 里是 (毫秒, 调用)。"""

    def __init__(self, start=0):
        self.clock = BoxClock(start)
        self.calls, self.trace, self.per_poll = [], [], []
        self.lte = Lte(Server(self.clock), self.calls)

        def build():
            self.calls.append(("LTE",))
            return self.lte

        self.key = []  # 48 号脚每次改电平的 (毫秒, 电平)

        self.key_errors = 0  # 按开机脚时还要抛几次错

        def note(call):
            if call == ("pin", 48, 1) and self.key_errors:
                self.key_errors -= 1
                raise OSError(5)
            self.calls.append(call)
            if call[1] == 48:
                self.key.append((self.clock.total, call[2]))

        pins = pin_class(types.SimpleNamespace(append=note))
        self.link = net_link.LteLink(
            types.SimpleNamespace(LTE=build), types.SimpleNamespace(Pin=pins), self.clock)

    def run(self, limit=300000, pause=100):
        begin = self.clock.total
        while self.clock.total - begin < limit:
            before, at = len(self.calls), self.clock.total
            result = self.link.poll()
            made = self.calls[before:]
            self.trace += [(at, call) for call in made]
            self.per_poll.append(sum(call[0] in MODEM_CALLS for call in made))
            if result != "WAIT":
                return result
            self.clock.sleep_ms(pause)
        return "WAIT"

    def count(self, name):
        return sum(call[0] == name for call in self.calls)


@pytest.mark.parametrize("start", [0, PERIOD - 1500])
def test_lte_powers_modem_in_vendor_order(start):
    box = Modem(start)
    box.link.start({"apn": "example.apn"})
    assert box.run() == "UP"
    assert [call for _at, call in box.trace] == [
        ("pin", 3, 1), ("pin", 48, 0), ("pin", 48, 1), ("pin", 48, 0), ("LTE",), ("active", True),
        ("apn", "example.apn"), ("iccid",), ("csq",), ("connect_unb",),
    ]
    at = [moment for moment, _call in box.trace]
    assert box.key == [(0, 0), (0, 1), (1000, 0)]
    assert at[4] - box.key[-1][0] == 2000
    assert at[6] - at[5] == 1000
    assert box.link.iface is box.lte
    assert box.link.signal() == 23
    # 关掉再开：不再按开机脚，也不再建第二个对象；没填接入点就不设
    box.link.stop()
    assert box.calls[-1] == ("active", False)
    box.trace.clear()
    box.link.start({"apn": ""})
    assert box.run() == "UP"
    assert [call[0] for _at, call in box.trace] == ["active", "iccid", "csq", "connect_unb"]


def test_lte_power_pulse_is_exact_and_only_once():
    box = Modem()
    box.link.start({"apn": ""})
    assert box.run(limit=1, pause=25000) == "WAIT"  # 主循环很慢，下一轮 25 秒后才来
    assert box.key == [(0, 0), (0, 1), (1000, 0)]
    assert [call[0] for call in box.calls] == ["pin"] * 4  # 这一步不做别的厂家调用
    box.link.stop()
    box.link.start({"apn": ""})
    assert box.run(pause=25000) == "UP"
    assert len(box.key) == 3


def test_lte_waits_for_signal_before_connect():
    box = Modem()
    box.lte.level = 99
    box.link.start({"apn": ""})
    assert box.run(limit=20000) == "WAIT"
    assert box.count("csq") > 5 and box.count("connect_unb") == 0
    assert box.link.signal() is None
    box.lte.level = 20
    assert box.run() == "UP"


def test_lte_retries_three_rounds_then_fails():
    box = Modem()
    box.lte.works = False
    box.lte.dial_ms = 50000  # 卡得比 20 秒久：20 秒从它返回后算
    box.link.start({"apn": ""})
    assert box.run(limit=600000) == "LTE_CONNECT_FAILED"
    assert box.count("connect_unb") == 3 and box.count("LTE") == 1
    power = [(at, call[1]) for at, call in box.trace if call[0] == "active"]
    assert [on for _at, on in power] == [True, False, True, False, True, False]
    assert power[2][0] - power[1][0] == 3000
    dialed = next(at for at, call in box.trace if call[0] == "connect_unb")
    assert power[1][0] - dialed >= 70000
    made = len(box.calls)
    assert box.link.poll() == "LTE_CONNECT_FAILED" and len(box.calls) == made


def test_lte_no_sim():
    box = Modem()
    box.lte.card = None
    box.link.start({"apn": ""})
    assert box.run() == "LTE_NO_SIM"
    assert 14000 <= box.clock.total <= 16000 and box.count("csq") == 0


def test_lte_no_signal():
    box = Modem()
    box.lte.level = 0
    box.link.start({"apn": ""})
    assert box.run() == "LTE_NO_SIGNAL"
    assert 44000 <= box.clock.total <= 46000 and box.count("connect_unb") == 0


def test_each_poll_makes_at_most_one_blocking_call():
    box = Modem()
    box.lte.works = False
    box.link.start({"apn": "example.apn"})
    # 主循环偶尔很慢（隔 25 秒才轮到一次）也一样
    assert box.run(limit=600000, pause=25000) == "LTE_CONNECT_FAILED"
    assert max(box.per_poll) == 1


def test_lte_lost_link_reconnects():
    box = Modem()
    box.link.start({"apn": ""})
    assert box.run() == "UP"
    box.lte.up = False
    assert box.link.poll() == "WAIT"
    assert box.run() == "UP"
    assert box.count("connect_unb") == 2


def test_lte_reopen_waits_three_seconds_after_stop():
    box = Modem()
    box.link.start({"apn": ""})
    assert box.run() == "UP"
    box.link.stop()
    closed = box.clock.total
    box.trace.clear()
    box.link.start({"apn": ""})
    assert box.clock.total == closed  # start 自己不等
    assert box.run() == "UP"
    assert box.trace[0] == (closed + 3000, ("active", True))


def test_lte_lost_link_still_gets_three_full_rounds():
    box = Modem()
    box.link.start({"apn": ""})
    assert box.run() == "UP"
    box.lte.up = box.lte.works = False
    box.calls.clear()
    assert box.run(limit=600000) == "LTE_CONNECT_FAILED"
    assert box.count("connect_unb") == 3


def broken(*_args):
    raise OSError(5)


@pytest.mark.parametrize("fault,bad,reason,levels", [
    ("card", None, "LTE_NO_SIM", [0, 1, 0]),
    ("active", broken, "LTE_CONNECT_FAILED", [0, 1, 0]),
    ("works", False, "LTE_CONNECT_FAILED", []),  # 读到过卡号，模块开着，再按会把它关掉
])
def test_lte_presses_key_again_only_if_card_never_read(fault, bad, reason, levels):
    box = Modem()
    good = getattr(box.lte, fault)
    setattr(box.lte, fault, bad)
    box.link.start({"apn": ""})
    assert box.run(limit=600000) == reason
    box.link.stop()
    setattr(box.lte, fault, good)
    box.key.clear()
    box.link.start({"apn": ""})
    assert box.run() == "UP"
    assert [level for _at, level in box.key] == levels
    assert box.count("LTE") == 1


def test_lte_key_error_presses_again():
    box = Modem()
    box.key_errors = 1
    box.link.start({"apn": ""})
    assert box.run() == "UP"
    assert [level for _at, level in box.key] == [0, 0, 1, 0]


def wifi(code=0):
    clock = BoxClock()
    wlan = Wlan(Server(clock), unused=True)
    wlan.code = code
    return clock, wlan, net_link.WifiLink(None, clock, wlan)


SETTINGS = {"ssid": "示例果园", "password": "test-password"}


@pytest.mark.parametrize("code,reason", [(201, "WIFI_NOT_FOUND"), (202, "WIFI_AUTH_FAILED")])
def test_wifi_maps_status_codes(code, reason):
    _clock, wlan, link = wifi()
    link.start(SETTINGS)
    assert wlan.calls == [("active", True), ("disconnect",), ("connect", "示例果园", "test-password")]
    assert link.poll() == "WAIT"
    wlan.code = code
    assert link.poll() == reason


def test_wifi_times_out_then_connects_on_next_start():
    clock, wlan, link = wifi()
    link.start(SETTINGS)
    clock.sleep_ms(19999)
    assert link.poll() == "WAIT"
    clock.sleep_ms(1)
    assert link.poll() == "WIFI_FAILED"
    link.start(SETTINGS)
    wlan.unused = False
    assert link.poll() == "UP"
    assert link.signal() == -60
    link.stop()
    assert wlan.calls[-2:] == [("disconnect",), ("active", False)]


@pytest.mark.parametrize("code,reason", [
    (201, "WIFI_NOT_FOUND"), (202, "WIFI_AUTH_FAILED"), (0, "WIFI_FAILED"),
])
def test_wifi_lost_link_waits_then_recovers_by_itself(code, reason):
    clock, wlan, link = wifi()
    link.start(SETTINGS)
    wlan.unused = False
    assert link.poll() == "UP"
    wlan.unused = True
    assert link.poll() == "WAIT"
    wlan.code = code
    clock.sleep_ms(19999)
    assert link.poll() == "WAIT"
    clock.sleep_ms(1)
    assert link.poll() == link.poll() == reason
    wlan.unused = False  # 路由器重启好了，网卡自己连回来
    assert link.poll() == "UP"
    link.stop()
    assert link.poll() == "WAIT"


def test_wifi_ignores_code_left_by_previous_attempt():
    clock, wlan, link = wifi(code=202)
    link.start(SETTINGS)
    assert link.poll() == "WAIT"  # 上一次密码错留下的 202，不能算到这一次头上
    clock.sleep_ms(20000)
    assert link.poll() == "WIFI_AUTH_FAILED"


def test_wifi_info_none_until_address_ready():
    _clock, wlan, link = wifi()
    ready = wlan.address
    assert link.info() is None and link.lan_dns() is None and link.signal() is None
    wlan.unused = False
    for blank in (("0.0.0.0", *ready[1:]), (*ready[:3], "0.0.0.0")):
        wlan.address = blank
        assert link.info() is None
    wlan.address = ready
    assert link.info() == ready and link.lan_dns() == ready[3]


def test_lte_info_none_until_address_ready():
    box = Modem()
    assert box.link.info() is None and box.link.signal() is None
    box.link.start({"apn": ""})
    assert box.run(limit=4500) == "WAIT"
    assert box.link.info() is None  # 没联上时读到的是乱的地址
    assert box.run() == "UP"
    assert box.link.info() == box.lte.address
    assert box.link.lan_dns() == "223.5.5.5"
    box.link.stop()
    assert box.link.info() is None
