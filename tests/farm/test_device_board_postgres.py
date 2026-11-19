"""设备系统重做：设备清单状态与报修工单（审计库）。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from test_collection_postgres import collection_scene  # noqa: F401
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene  # noqa: F401

from huahai_iot_farm import device_board
from huahai_iot_farm import models as m
from huahai_iot_farm.repository import FarmError


def board(c, **kw):
    return c.run(lambda tx: device_board.devices(tx, **kw))


def row(result, device_id):
    return next(i for i in result["items"] if i["device_id"] == str(device_id))


def test_status_not_installed_then_no_data_then_normal_and_offline(collection_scene):
    c = collection_scene
    gateway = c.gateways[0]
    assert row(board(c), gateway)["data_status"] == "NOT_INSTALLED"
    c.deploy(gateway)
    installed = row(board(c), gateway)
    assert installed["installed"] and installed["unit_id"] and installed["data_status"] == "NO_DATA"
    assert installed["data_status_label"] == "从未收到数据"
    c.sql("UPDATE iot.gateways SET last_seen_at=%s WHERE gateway_id=%s", (datetime.now(UTC) - timedelta(minutes=5), gateway))
    assert row(board(c), gateway)["data_status"] == "NORMAL"
    later = datetime.now(UTC) + timedelta(hours=7)
    assert row(board(c, now=later), gateway)["data_status"] == "OFFLINE"
    # 有问题的排在前面
    summary = board(c, now=later)
    assert summary["items"][0]["data_status"] in {"OFFLINE", "NO_DATA"}
    assert summary["summary"]["OFFLINE"] >= 1


def test_work_order_report_start_complete_and_conflict(collection_scene):
    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway)
    created = c.run(lambda tx: device_board.create_order(tx, m.WorkOrderCreate(
        client_command_id=uuid4(), device_kind="GATEWAY", device_id=gateway, title="盒子不亮灯")))
    assert created["status"] == "OPEN" and created["status_label"] == "待处理" and created["unit_id"]
    assert row(board(c), gateway)["open_orders"] == 1
    started = c.run(lambda tx: device_board.update_order(tx, created["order_id"], m.WorkOrderUpdate(
        client_command_id=uuid4(), expected_version=1, action="START")))
    assert started["status"] == "IN_PROGRESS" and started["version"] == 2
    with pytest.raises(FarmError) as stale:
        c.run(lambda tx: device_board.update_order(tx, created["order_id"], m.WorkOrderUpdate(
            client_command_id=uuid4(), expected_version=1, action="COMPLETE", resolution="FIXED")))
    assert stale.value.status == 409
    done = c.run(lambda tx: device_board.update_order(tx, created["order_id"], m.WorkOrderUpdate(
        client_command_id=uuid4(), expected_version=2, action="COMPLETE", resolution="REPLACED", note="换了电源")))
    assert done["status"] == "DONE" and done["resolution_label"] == "换了新设备" and done["closed_at"]
    assert row(board(c), gateway)["open_orders"] == 0
    listed = c.run(lambda tx: device_board.list_orders(tx, status="DONE"))["items"]
    assert any(o["order_id"] == created["order_id"] for o in listed)


def test_complete_requires_resolution():
    with pytest.raises(ValueError):
        m.WorkOrderUpdate(client_command_id=uuid4(), expected_version=1, action="COMPLETE")


def test_cannot_report_device_of_other_company(collection_scene):
    c = collection_scene
    with pytest.raises(FarmError):
        c.run(lambda tx: device_board.create_order(tx, m.WorkOrderCreate(
            client_command_id=uuid4(), device_kind="GATEWAY", device_id=uuid4(), title="不存在的盒子")))


def test_sensor_display_name_prefers_name_then_model_address_then_short_id():
    uid = "6f1c2b7e-3a4d-4c8e-9b10-2d5e7f8a9b0c"
    f = device_board.sensor_display_name
    assert f("东塘溶氧探头", technical_id="probe-1", physical_id=uid) == "东塘溶氧探头"
    assert f(uid, technical_id="probe-1", model="DO-100", address=3, physical_id=uid) == "DO-100 · 地址3"
    assert f("probe-1", technical_id="probe-1", address=3, physical_id=uid) == "探头 · 地址3"
    assert f("probe-" + uid, physical_id=uid) == "探头 #6f1c2b"
    assert uid not in f(uid, physical_id=uid)


def test_board_sensor_without_name_shows_readable_label(collection_scene):
    c = collection_scene
    c.deploy(c.gateways[0])
    sensor = str(c.register()["physical_asset_id"])
    assert row(board(c), sensor)["name"] == "多参数实物探头"


def test_board_sensor_registered_without_name_shows_readable_label(collection_scene):
    c = collection_scene
    c.deploy(c.gateways[0])
    # 登记时没起名会存成技术编号，清单里不能把它原样给人看
    sensor = str(c.register(name=None)["physical_asset_id"])
    shown = row(board(c), sensor)["name"]
    assert shown == "探头 · 地址1" and "probe-" not in shown
