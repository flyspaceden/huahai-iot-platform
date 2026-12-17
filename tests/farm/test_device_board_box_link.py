"""设备中心：没有探头、也没有过读数的盒子，分清“还没装好”和“已上线，待加探头”（不连数据库）。"""

from datetime import timedelta

import pytest
from test_device_board_probe_status import (
    GATEWAY,
    NOW,
    WATER_PHYSICAL,
    WATER_TECHNICAL,
    FakeTx,
    gateway_row,
    scene,  # noqa: F401
    sensor_row,
)

from huahai_iot_farm import device_board


def board(phase, contact_age, gateway_last=()):
    contact = None if contact_age is None else NOW - contact_age
    link = [{"gateway_id": GATEWAY, "onboarding_phase": phase, "last_contact_at": contact}]
    result = device_board.devices(FakeTx(list(gateway_last), [], link), now=NOW)
    return next(i for i in result["items"] if i["device_id"] == GATEWAY), result["summary"], contact


@pytest.mark.parametrize(
    ("phase", "age", "state", "label", "counted"),
    [
        ("DRAFT", None, "NOT_SET_UP", "还没装好", "NOT_INSTALLED"),
        ("READY", timedelta(seconds=30), "ONLINE", "已上线，待加探头", "NORMAL"),
        ("READY", timedelta(minutes=30), "ONLINE", "已上线，待加探头", "NORMAL"),
        # 联系过平台，但安装没做完：仍是没装好
        ("WAITING_DEVICE", timedelta(seconds=30), "NOT_SET_UP", "还没装好", "NOT_INSTALLED"),
        ("CANCELLED", timedelta(hours=8), "NOT_SET_UP", "还没装好", "NOT_INSTALLED"),
        ("READY", timedelta(minutes=31), "CONTACT_LOST", "联系中断", "DELAYED"),
        ("READY", timedelta(hours=7), "OFFLINE", "离线", "OFFLINE"),
        ("READY", None, None, None, "NO_DATA"),
        (None, None, None, None, "NO_DATA"),
    ],
)
def test_box_without_probe_or_readings(scene, phase, age, state, label, counted):  # noqa: F811
    scene["SENSOR"].clear()
    box, summary, contact = board(phase, age)
    assert (box["link_state"], box["link_state_label"], box["last_contact_at"]) == (state, label, contact)
    assert box["board_status"] == counted  # 状态卡、筛选、概况都按它归类
    assert {k for k in device_board.STATUS_LABELS if summary[k]} == {counted}
    # 小程序读的旧字段不变
    assert (box["data_status"], box["data_status_label"]) == ("NO_DATA", "从未收到数据")
    assert box["last_data_at"] is None


def test_cancelled_box_that_never_arrived_is_not_listed(scene):  # noqa: F811
    scene["SENSOR"].clear()
    link = [{"gateway_id": GATEWAY, "onboarding_phase": "CANCELLED", "last_contact_at": None}]
    assert device_board.devices(FakeTx([], [], link), now=NOW)["items"] == []


def test_other_boxes_are_unchanged(scene):  # noqa: F811
    unchanged = {"link_state": None, "link_state_label": None}
    # 有探头
    box, _, _ = board("DRAFT", timedelta(minutes=1))
    assert unchanged.items() <= box.items() and box["board_status"] == "NO_DATA"
    assert box["last_contact_at"] == NOW - timedelta(minutes=1)  # 最近联系时间每台盒子都给
    # 有探头，但安装待核实（部署为空）
    scene["SENSOR"][:] = [{**row, "current_deployment": None} for row in scene["SENSOR"]]
    box, _, _ = board("READY", timedelta(minutes=1))
    assert unchanged.items() <= box.items() and box["board_status"] == "NO_DATA"
    # 有过读数
    scene["SENSOR"].clear()
    seen = [{"gateway_id": GATEWAY, "last_seen_at": NOW, "last_observed_at": NOW - timedelta(hours=7)}]
    box, _, _ = board("DRAFT", timedelta(minutes=1), seen)
    assert unchanged.items() <= box.items() and box["board_status"] == "OFFLINE"
    # 不在塘里
    scene["GATEWAY"][:] = [{**gateway_row(), "current_deployment": None}]
    box, _, _ = board("DRAFT", None)
    assert unchanged.items() <= box.items() and box["board_status"] == "NOT_INSTALLED"


def test_online_box_sorts_after_problems(scene):  # noqa: F811
    other = "22222222-2222-4333-8444-555555555555"
    scene["GATEWAY"].append(gateway_row(other))
    scene["SENSOR"][:] = [sensor_row(WATER_PHYSICAL, WATER_TECHNICAL, 1, gateway=other)]
    link = [{"gateway_id": GATEWAY, "onboarding_phase": "READY", "last_contact_at": NOW}]
    items = device_board.devices(FakeTx([], [], link), now=NOW)["items"]
    assert items[-1]["device_id"] == GATEWAY
