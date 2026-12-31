"""ED2 换了新程序后连不上平台：能试的网都试过就退回上一版程序。"""

import pytest
from box_fakes import HOUR, MINUTE
from test_ed2_net_switch_failover import (  # noqa: F401 - no_platform 是自动用的
    HOME,
    OLD,
    ORCHARD,
    SECOND,
    SIM,
    Rig,
    net_switch,
    no_platform,
    plan,
)

OLD_APP, NEW_APP = "a" * 64, "b" * 64


class Slots:
    """程序槽：开机头 30 秒是 TRIAL_BOOT，之后转成 HEALTHY、旧程序成了 previous。"""

    def __init__(self, box, old=True, healthy=True):
        self.box, self.healthy = box, healthy
        self.old = OLD_APP if old else None
        self.booted = box.clock.total
        self.calls, self.works = [], True

    def state(self):
        if self.healthy and self.box.clock.total - self.booted >= 30 * SECOND:
            return {"status": "HEALTHY", "active_package_sha256": NEW_APP, "pending_package_sha256": None,
                    "active_slot": "B", "previous_slot": self.old and "A"}
        return {"status": "TRIAL_BOOT", "active_package_sha256": self.old, "active_slot": self.old and "A",
                "pending_package_sha256": NEW_APP, "previous_slot": None}

    def roll_back(self):
        """换成调度器的 roll_back：True = 已经退好并叫了重启。"""
        self.calls.append(("roll_back", self.box.clock.total))
        return self.works


@pytest.fixture
def upgraded(tmp_path, monkeypatch):
    def build(current, good, app_ok=OLD_APP, previous=None, broken=False, **slots):
        box = Rig(tmp_path, monkeypatch, current, good, previous, app_ok=app_ok, broken=broken,
                  slots=lambda box: Slots(box, **slots))
        box.app.scheduler.roll_back = box.app.app_slots.roll_back
        return box
    return build


def names(box):
    return [name for name, _at in box.app.app_slots.calls]


def test_new_app_without_contact_rolls_back_after_20_minutes(upgraded):
    box = upgraded(None, [])
    box.run(20 * MINUTE - 5 * SECOND)
    assert names(box) == []
    box.run(30 * SECOND)
    assert names(box) == ["roll_back"]
    box.run(HOUR)
    assert names(box) == ["roll_back"]  # 只退一次


def test_every_network_is_tried_before_rolling_back(upgraded):
    box = upgraded(plan(), [ORCHARD, SIM, OLD, HOME], previous=plan("WIFI", False, None, OLD, 2))
    box.reach = False  # 每种都要等满 5 分钟
    box.run(24 * MINUTE)
    assert names(box) == []
    box.run(16 * MINUTE)
    assert names(box) == ["roll_back"]
    assert {name for _kind, name in box.starts()} >= {"", "示例果园", "旧果园", "test"}
    assert 29 * MINUTE < box.app.app_slots.calls[0][1] < 35 * MINUTE


def test_never_waits_beyond_40_minutes(upgraded):
    previous = plan("WIFI", True, {"apn": "old.apn"}, OLD, 2)
    box = upgraded(plan(), [ORCHARD, SIM, OLD, HOME, previous["lte"]], previous=previous)
    box.reach = False
    real = box.switch._last_resort
    extra = [("FALLBACK", "WIFI", {"ssid": str(number), "password": "y"}) for number in range(3)]
    box.good += [entry[2] for entry in extra]
    box.switch._last_resort = lambda own: real(own) + extra
    box.run(39 * MINUTE)
    assert names(box) == []
    box.run(2 * MINUTE)
    assert names(box) == ["roll_back"]


def test_contact_ends_probation_and_persists(upgraded):
    box = upgraded(plan(), [ORCHARD, SIM]).run(5 * MINUTE)
    assert net_switch.load_state(net_switch.STATE_PATH)["app_ok"] == NEW_APP
    box.good.clear()
    box.run(HOUR)
    assert names(box) == []
    box = upgraded(plan(), [], app_ok=NEW_APP).run(HOUR)  # 重启后也不再观察
    assert names(box) == []


def test_no_previous_slot_never_rolls_back(upgraded):
    box = upgraded(plan(), [], app_ok=None, old=False).run(HOUR)
    assert names(box) == []
    box.good.append(SIM)
    box.run(10 * MINUTE)  # 连上过就记下来：以后升级失败退回这一版时不会又被观察
    assert box.switch.state["app_ok"] == NEW_APP


def test_waits_until_new_app_is_healthy(upgraded):
    box = upgraded(None, [], healthy=False).run(HOUR)
    assert names(box) == []
    box.app.app_slots.healthy = True
    box.run(MINUTE)
    assert names(box) == ["roll_back"]


def test_failed_rollback_is_retried_three_times(upgraded):
    box = upgraded(None, [])
    box.app.app_slots.works = False
    box.run(3 * HOUR)
    times = [at for _name, at in box.app.app_slots.calls]
    assert len(times) == 3 and times[0] < 21 * MINUTE
    assert all(b - a >= 10 * MINUTE for a, b in zip(times, times[1:], strict=False))


def test_contact_between_rollback_tries_keeps_new_app(upgraded):
    box = upgraded(plan("LTE", False, wifi=None), [], previous=None)
    box.app.app_slots.works = False
    while not names(box):
        box.run(SECOND)
    box.good.append(SIM)
    box.run(2 * HOUR)
    assert names(box) == ["roll_back"] and box.switch.state["app_ok"] == NEW_APP


def test_unreadable_settings_file_never_rolls_back(upgraded):
    """读不到 app_ok，分不清是不是新程序；退回只认 WiFi 的旧程序，只有 4G 的现场就再也连不上。"""
    box = upgraded(None, [], app_ok=None, broken=True).run(3 * HOUR)
    assert names(box) == [] and ("LTE", "") in box.starts()
    box.good.append(SIM)
    box.run(35 * MINUTE)
    # 连上过就记着，等新设置存盘时一起写进去
    assert box.app.client is not None and box.switch.state["app_ok"] == NEW_APP


def test_power_cycle_during_probation_restarts_timer(upgraded):
    upgraded(None, []).run(15 * MINUTE)
    box = upgraded(None, []).run(15 * MINUTE)
    assert names(box) == []
    box.run(6 * MINUTE)
    assert names(box) == ["roll_back"]


def test_lte_only_site_goes_straight_to_lte_after_usb_install(upgraded):
    box = upgraded(plan(backup=False, wifi=None), [SIM], app_ok=None).run(30 * SECOND)
    assert box.starts() == [("LTE", "")] and box.app.client is not None
