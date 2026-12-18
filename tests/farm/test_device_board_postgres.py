"""设备系统重做：设备清单状态与报修工单（审计库）。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from test_collection_postgres import collection_scene  # noqa: F401
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene  # noqa: F401

from huahai_iot_farm import device_board
from huahai_iot_farm import models as m
from huahai_iot_farm.repository import FarmError


@pytest.fixture(autouse=True)
def _device_permissions(request):
    """夹具账号不默认带设备权限：本组用例显式给“设备负责人”同等权限。"""
    if "collection_scene" in request.fixturenames:
        s = request.getfixturevalue("collection_scene").s
        for code in ("read", "register", "deploy", "transfer", "correct", "void"):
            s.grant(s.ids["user"], "collection." + code, True)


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
    # 首次配置任务登记的名字没有横线；换盒后技术编号变了也不能把它当名字
    assert f("probe-" + uid.replace("-", ""), technical_id="new", model="DO-100", address=5) == "DO-100 · 地址5"
    assert uid not in f(uid, physical_id=uid)


def test_board_sensor_without_name_shows_readable_label(collection_scene):
    c = collection_scene
    c.deploy(c.gateways[0])
    sensor = str(c.register()["physical_asset_id"])
    assert row(board(c), sensor)["name"] == "多参数实物探头"


def test_board_probe_carries_current_bus_address_for_both_scopes(collection_scene):
    """探头带当前总线与 485 地址（与显示名“地址N”同源），设备负责人与按塘成员都给；盒子为空。"""
    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway, c.s.ids["ua"])
    sensor = str(c.register(name=None)["physical_asset_id"])
    device = c.payloads[gateway]["config"]["devices"][0]
    peer = _scope_peer_to(c, c.s.ids["ua"])
    for result in (board(c), c.run(lambda tx: device_board.devices(tx), peer)):
        probe = row(result, sensor)
        assert probe["address"] == device["modbus_address"] and isinstance(probe["address"], int)
        assert probe["bus_id"] == device["bus_id"]
        assert probe["name"] == f"探头 · 地址{probe['address']}"  # 同源
        box = row(result, gateway)
        assert box["address"] is None and box["bus_id"] is None


def test_board_sensor_registered_without_name_shows_readable_label(collection_scene):
    c = collection_scene
    c.deploy(c.gateways[0])
    # 登记时没起名会存成技术编号，清单里不能把它原样给人看
    sensor = str(c.register(name=None)["physical_asset_id"])
    shown = row(board(c), sensor)["name"]
    assert shown == "探头 · 地址1" and "probe-" not in shown


def _scope_peer_to(c, unit_id):
    """把 peer（FARMER，按塘范围，没有 collection.read）授权到一口塘。"""
    c.sql(
        """INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by)
        SELECT %s,membership_id,%s,%s FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s""",
        (c.s.ids["org"], unit_id, c.s.ids["user"], c.s.ids["org"], c.s.ids["peer"]),
    )
    return c.s.ids["peer"]


def report(c, gateway, user=None, **kw):
    return c.run(lambda tx: device_board.create_order(tx, m.WorkOrderCreate(
        client_command_id=uuid4(), device_kind="GATEWAY", device_id=gateway, title="盒子不亮灯", **kw)), user)


def test_pond_member_sees_and_reports_only_devices_in_own_ponds(collection_scene):
    """小程序按塘报修：普通成员（无 collection.read）只看 / 只报修装在自己可见塘里的设备，只看这些塘的报修单。"""
    c = collection_scene
    ua, ub = c.s.ids["ua"], c.s.ids["ua2"]
    mine, other = c.gateways[0], c.gateways[1]
    c.deploy(mine, ua)
    c.deploy(other, ub)
    peer = _scope_peer_to(c, ua)
    assert "collection.read" not in c.run(lambda tx: tx.permissions(), peer)
    shown = c.run(lambda tx: device_board.devices(tx), peer)
    assert shown["scope"] == "PONDS"
    assert {i["device_id"] for i in shown["items"] if i["kind"] == "GATEWAY"} == {str(mine)}
    gateway = row(shown, mine)
    assert gateway["can_move"] is False and gateway["expected"] is None and gateway["can_report"] is True
    assert str(gateway["unit_id"]) == ua
    assert row(c.run(lambda tx: device_board.devices(tx, unit_id=ua), peer), mine)
    with pytest.raises(FarmError) as hidden_pond:
        c.run(lambda tx: device_board.devices(tx, unit_id=ub), peer)
    assert hidden_pond.value.status == 404
    # 设备负责人照常看全公司，筛一口塘只看这口塘
    assert board(c)["scope"] == "COMPANY"
    assert {i["device_id"] for i in board(c, unit_id=ub)["items"] if i["kind"] == "GATEWAY"} == {str(other)}
    created = report(c, mine, peer, detail="一直红灯")
    assert created["status"] == "OPEN" and str(created["unit_id"]) == ua and created["photo_ids"] == []
    # M8：成员看到的报修单只有白名单字段，不含维修方内部记录
    member_fields = set(device_board.POND_ORDER_FIELDS) | {"created_by_me"}
    assert set(created) - {"receipt_id", "replayed"} == member_fields and created["created_by_me"] is True
    with pytest.raises(FarmError) as not_mine:
        report(c, other, peer)
    assert (not_mine.value.status, not_mine.value.code) == (404, "DEVICE_NOT_FOUND")  # 看不到的和不存在的一样
    with pytest.raises(FarmError) as ghost:
        report(c, uuid4(), peer)
    assert (ghost.value.status, ghost.value.code) == (404, "DEVICE_NOT_FOUND")
    admin_order = report(c, other)
    seen = c.run(lambda tx: device_board.list_orders(tx, status="ACTIVE"), peer)
    assert seen["scope"] == "PONDS"
    ids = {str(o["order_id"]) for o in seen["items"]}
    assert str(created["order_id"]) in ids and str(admin_order["order_id"]) not in ids
    assert all(set(o) == member_fields for o in seen["items"])
    for hidden in ("resolution_note", "assignee_id", "updated_by", "created_by", "updated_at", "version"):
        assert all(hidden not in o for o in seen["items"])
    full = c.run(lambda tx: device_board.list_orders(tx, status="ACTIVE"))["items"]  # 设备负责人视图不变
    assert {"resolution_note", "assignee_id", "updated_by", "version"} <= set(full[0])
    assert {str(o["order_id"]) for o in c.run(lambda tx: device_board.list_orders(tx, unit_id=ua), peer)["items"]} == {
        str(created["order_id"])
    }
    # 开始维修 / 完成仍只给设备负责人
    with pytest.raises(FarmError) as no_deploy:
        c.run(lambda tx: device_board.update_order(tx, created["order_id"], m.WorkOrderUpdate(
            client_command_id=uuid4(), expected_version=1, action="START")), peer)
    assert no_deploy.value.status == 403


def test_pond_member_without_telemetry_permission_cannot_see_devices(collection_scene):
    c = collection_scene
    c.deploy(c.gateways[0], c.s.ids["ua"])
    peer = _scope_peer_to(c, c.s.ids["ua"])
    c.sql(
        """INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,updated_by)
        SELECT %s,membership_id,'iot.telemetry.read',false,%s FROM farm.company_memberships
        WHERE organization_id=%s AND user_id=%s""",
        (c.s.ids["org"], c.s.ids["user"], c.s.ids["org"], peer),
    )
    for call in (lambda tx: device_board.devices(tx), lambda tx: device_board.list_orders(tx)):
        with pytest.raises(FarmError) as denied:
            c.run(call, peer)
        assert denied.value.status == 403


def test_device_not_installed_is_reported_as_such(collection_scene):
    """盒子存在但没装到塘：给设备负责人照常报修；按塘范围的成员看不到它，和不存在的一样回 404。"""
    c = collection_scene
    loose = c.gateways[0]
    created = report(c, loose)
    assert created["unit_id"] is None
    peer = _scope_peer_to(c, c.s.ids["ua"])
    with pytest.raises(FarmError) as hidden:
        report(c, loose, peer)
    assert (hidden.value.status, hidden.value.code) == (404, "DEVICE_NOT_FOUND")


def test_work_order_photos_must_belong_to_the_device_pond(collection_scene, monkeypatch):
    from huahai_iot_farm.repository import Tx

    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway, c.s.ids["ua"])
    photo = uuid4()
    for unit, ok in ((c.s.ids["ub"], False), (None, False), (c.s.ids["ua"], True)):
        monkeypatch.setattr(Tx, "photo", lambda self, photo_id=None, record_id=None, unit=unit: {"unit_id": unit})
        if ok:
            created = report(c, gateway, photo_ids=[photo, photo])
            assert created["photo_ids"] == [str(photo)]
        else:
            with pytest.raises(FarmError) as bad:
                report(c, gateway, photo_ids=[photo])
            assert bad.value.code == "PHOTO_INVALID"
    with pytest.raises(ValueError):
        m.WorkOrderCreate(client_command_id=uuid4(), device_kind="GATEWAY", device_id=gateway, title="x",
                          photo_ids=[uuid4() for _ in range(7)])


def test_pond_member_with_deploy_permission_gets_version_and_only_updates_own_ponds(collection_scene):
    """M8 后续：只有 collection.deploy（没有 collection.read）的按塘用户拿得到 version 才能开始 / 完成维修，
    而且只能处理自己可见塘里的报修单；响应仍是成员白名单。"""
    c = collection_scene
    ua, ub = c.s.ids["ua"], c.s.ids["ua2"]
    c.deploy(c.gateways[0], ua)
    c.deploy(c.gateways[1], ub)
    peer = _scope_peer_to(c, ua)
    c.sql(
        """INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,updated_by)
        SELECT %s,membership_id,'collection.deploy',true,%s FROM farm.company_memberships
        WHERE organization_id=%s AND user_id=%s""",
        (c.s.ids["org"], c.s.ids["user"], c.s.ids["org"], peer),
    )
    mine = report(c, c.gateways[0], peer)
    other = report(c, c.gateways[1])
    assert mine["version"] == 1
    listed = c.run(lambda tx: device_board.list_orders(tx, status="ACTIVE"), peer)["items"]
    assert [o["version"] for o in listed if o["order_id"] == mine["order_id"]] == [1]
    assert other["order_id"] not in {o["order_id"] for o in listed}  # 连带得到 collection.read 也只看自己的塘
    started = c.run(lambda tx: device_board.update_order(tx, mine["order_id"], m.WorkOrderUpdate(
        client_command_id=uuid4(), expected_version=1, action="START")), peer)
    assert started["status"] == "IN_PROGRESS" and started["version"] == 2
    assert "assignee_id" not in started and "resolution_note" not in started
    with pytest.raises(FarmError) as elsewhere:
        c.run(lambda tx: device_board.update_order(tx, other["order_id"], m.WorkOrderUpdate(
            client_command_id=uuid4(), expected_version=1, action="START")), peer)
    assert elsewhere.value.status == 404


def test_config_pending_follows_probe_transfer_plan_imports(collection_scene):
    """U3：探头换盒登记后，两侧采集配置计划没导入前，设备清单标“配置待同步”并列出待导入的一侧；
    一侧导入后只剩另一侧，两侧都导入后清空；按塘成员视图同样给。没有换盒的设备为空列表。"""
    from datetime import timedelta

    from test_collection_postgres import AT

    c = collection_scene
    source, target = (str(g) for g in c.gateways[:2])
    c.deploy(source, c.s.ids["ua"])
    c.deploy(target, c.s.ids["ua"])
    sensor = str(c.register()["physical_asset_id"])
    before = board(c)
    assert all(i["pending_changes"] == [] and i["config_pending"] is False for i in before["items"])
    from huahai_iot_farm import collection_models as cm

    body = c.command(
        cm.SensorTransfer,
        [("SENSOR", sensor), ("GATEWAY", source), ("GATEWAY", target)],
        target_gateway_id=target, target_bus_id="rs485-1", target_modbus_address=7,
        source_config_revision=1, target_config_revision=1, occurred_at=AT + timedelta(days=1),
    )
    from huahai_iot_farm import collection_service as service

    change = str(c.run(lambda tx: service.transfer(tx, sensor, body))["change_id"])

    def plans(item):
        return sorted((p["plan"], p["gateway_id"], p["change_id"]) for p in item["pending_changes"])

    items = {str(i["device_id"]): i for i in board(c)["items"]}
    assert items[sensor]["config_pending"] is True
    assert plans(items[sensor]) == [("SOURCE", source, change), ("TARGET", target, change)]
    assert plans(items[source]) == [("SOURCE", source, change)]
    assert plans(items[target]) == [("TARGET", target, change)]
    peer = _scope_peer_to(c, c.s.ids["ua"])  # 按塘成员视图同样给（只给编号与方向）
    shown = {str(i["device_id"]): i for i in c.run(lambda tx: device_board.devices(tx), peer)["items"]}
    assert plans(shown[sensor]) == plans(items[sensor])
    # 源盒子存了去掉这只探头的新一版 → 只剩 TARGET；目标盒子存了加上计划里的探头的 → 清空
    planned = c.run(lambda tx: service.change_detail(tx, change))["payload"]["configuration_plan"]["target_device"]
    _save_devices(c, source, [])
    items = {str(i["device_id"]): i for i in board(c)["items"]}
    assert plans(items[sensor]) == [("TARGET", target, change)] and items[source]["config_pending"] is False
    _save_devices(c, target, [planned])
    items = {str(i["device_id"]): i for i in board(c)["items"]}
    assert all(i["pending_changes"] == [] and i["config_pending"] is False for i in items.values())


def _save_devices(c, gateway, devices):
    """直接放一版新设置（不经后台保存）。"""
    import hashlib
    import json

    config = {**c.payloads[gateway]["config"], "revision": 2, "devices": devices}
    raw = json.dumps(config, separators=(",", ":"))
    with c.s.owner() as connection:
        connection.execute("SET LOCAL session_replication_role=replica")
        connection.execute(
            "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,canonical_payload,"
            "payload_hash,created_by) SELECT gateway_id,2,node_id,station_id,%s,%s,created_by "
            "FROM iot.sensor_configuration_versions WHERE gateway_id=%s AND revision=1",
            (raw, hashlib.sha256(raw.encode()).hexdigest(), gateway),
        )
        connection.execute(
            "UPDATE iot.sensor_configuration_state SET desired_revision=2 WHERE gateway_id=%s", (gateway,)
        )


def test_pending_changes_use_constant_queries_and_hide_invisible_ponds_for_members(collection_scene):
    """F5-M1：待同步判定只查一次，与盒子、探头数无关。
    F5-M3：按塘成员视图里，看不见的塘里的盒子不出现在 pending_changes，但标记照常为 true；设备负责人视图完整。"""
    from datetime import timedelta
    from uuid import uuid4 as fresh

    from test_collection_postgres import AT

    from huahai_iot_farm import collection_models as cm
    from huahai_iot_farm import collection_service as service

    c = collection_scene
    ua, ub = c.s.ids["ua"], c.s.ids["ua2"]
    source, target = (str(g) for g in c.gateways[:2])
    c.deploy(source, ub)  # 源盒子在成员看不见的塘
    c.deploy(target, ua)
    sensor = str(c.register()["physical_asset_id"])
    body = c.command(
        cm.SensorTransfer,
        [("SENSOR", sensor), ("GATEWAY", source), ("GATEWAY", target)],
        target_gateway_id=target, target_bus_id="rs485-1", target_modbus_address=7,
        source_config_revision=1, target_config_revision=1, occurred_at=AT + timedelta(days=1),
    )
    c.run(lambda tx: service.transfer(tx, sensor, body))

    def counted(gateways, probes):
        def fn(tx):
            calls = {"n": 0}
            for name in ("one", "all"):
                original = getattr(tx, name)

                def wrapper(*args, _original=original, **kw):
                    calls["n"] += 1
                    return _original(*args, **kw)

                setattr(tx, name, wrapper)
            result = device_board._pending_changes(tx, gateways, probes)
            return calls["n"], result

        return c.run(fn)

    one, _ = counted([target], [])
    many, _ = counted([source, target], [sensor, *[str(fresh()) for _ in range(12)]])
    assert one == many == 1
    # 只给探头也能找到它换走的那台盒子
    assert sorted(i["plan"] for i in counted([], [sensor])[1]) == ["SOURCE", "TARGET"]

    full = {str(i["device_id"]): i for i in board(c)["items"]}
    assert sorted(p["plan"] for p in full[sensor]["pending_changes"]) == ["SOURCE", "TARGET"]
    peer = _scope_peer_to(c, ua)
    shown = {str(i["device_id"]): i for i in c.run(lambda tx: device_board.devices(tx), peer)["items"]}
    assert source not in shown  # 成员看不见源盒子
    probe = shown[sensor]
    assert probe["config_pending"] is True
    assert [(p["plan"], p["gateway_id"]) for p in probe["pending_changes"]] == [("TARGET", target)]
    assert all(p["gateway_id"] != source for i in shown.values() for p in i["pending_changes"])
    only_here = {str(i["device_id"]): i for i in c.run(lambda tx: device_board.devices(tx, unit_id=ua), peer)["items"]}
    assert only_here[sensor]["config_pending"] is True


def _stored(c, gateway, channel, asset, observed, provenance=None):
    """直接写一条已入库读数（触发器同步到 iot.channel_public_latest）。"""
    import hashlib

    from psycopg.types.json import Jsonb

    event = str(uuid4())
    frozen = {
        "gateway_id": gateway, "station_id": c.s.ids["a"], "node_id": "col-" + gateway,
        "config_epoch": 1, "config_revision": 1, "binding_revision": 1, "asset_id": asset,
        "point_id": str(uuid4()), "channel_id": channel, "metric_code": 41206, "unit": "mg/L", "value": 5.2,
        "quality": "SUSPECT", "calibration_state": "UNVERIFIED", "control_eligible": False,
        "source_type": "TEST_GENERATOR", "data_truth": "TEST_ONLY", "interval_seconds": 30,
    }
    if provenance is not None:
        frozen["collection_provenance"] = provenance
    at = int(observed.timestamp() * 1000)
    c.sql(
        "INSERT INTO iot.channel_ingest(event_id,gateway_id,station_id,message_id,payload_hash,"
        "canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) "
        "VALUES(%s,%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',now())",
        (event, gateway, c.s.ids["a"], event, "a" * 64, Jsonb(frozen),
         hashlib.sha256((gateway + channel).encode()).hexdigest(), at, at),
    )


def test_probe_status_uses_its_own_channels_not_the_box(collection_scene):
    """线上点测：同盒其他探头有新数据、盒子心跳很新，这只探头自己从没数据 → “从未收到数据”；
    只认它当前所在盒子 + 当前技术编号上的数据，读数里冻结了别的实物探头编号的不算。盒子行不变。"""
    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway)
    sensor = str(c.register()["physical_asset_id"])
    technical = c.payloads[gateway]["config"]["devices"][0]["asset_id"]
    now = datetime.now(UTC)
    c.sql("UPDATE iot.gateways SET last_seen_at=%s WHERE gateway_id=%s", (now, gateway))
    _stored(c, gateway, "sibling-do", "weather-or-other-" + gateway, now - timedelta(minutes=1))
    _stored(c, gateway, "stale-owner-do", technical, now - timedelta(minutes=1),
            {"physical_asset_id": str(uuid4()), "resolution_state": "RESOLVED"})
    _stored(c, c.gateways[1], "other-box-do", technical, now - timedelta(minutes=1))
    # 安装（AT）之前、冻结的就是这只探头的读数：不算到这次安装上
    from test_collection_postgres import AT

    _stored(c, gateway, "before-install-do", technical, AT - timedelta(hours=1),
            {"physical_asset_id": sensor, "resolution_state": "RESOLVED"})
    result = board(c, now=now)
    probe, box = row(result, sensor), row(result, gateway)
    assert box["data_status"] == "NORMAL"
    assert probe["data_status"] == "NO_DATA" and probe["last_data_at"] is None
    assert {str(i["device_id"]): i["data_status"] for i in result["items"]} == {
        gateway: "NORMAL", c.gateways[1]: "NOT_INSTALLED", sensor: "NO_DATA",
    }
    assert {k: result["summary"][k] for k in device_board.STATUS_LABELS} == {
        "NORMAL": 1, "DELAYED": 0, "OFFLINE": 0, "NO_DATA": 1, "NOT_INSTALLED": 1,
    }

    # 只有计划目标（config_target）、没有已解析实物编号的读数按盒子 + 技术编号认；数据 2 小时前 → 数据延迟
    _stored(c, gateway, "own-do", technical, now - timedelta(hours=2),
            {"config_target": {"physical_asset_id": sensor, "technical_asset_id": technical}})
    assert row(board(c, now=now), sensor)["data_status"] == "DELAYED"
    # 没带实物编号的读数按盒子 + 技术编号认，取最新
    _stored(c, gateway, "own-temp", technical, now - timedelta(minutes=3))
    probe = row(board(c, now=now), sensor)
    assert probe["data_status"] == "NORMAL"
    last = probe["last_data_at"]
    last = datetime.fromisoformat(last) if isinstance(last, str) else last
    assert abs(last - (now - timedelta(minutes=3))) < timedelta(seconds=1)
    assert row(board(c, now=now + timedelta(hours=7)), sensor)["data_status"] == "OFFLINE"
    # 按塘成员视图同样按探头自己的数据算
    peer = _scope_peer_to(c, c.s.ids["ua"])
    shown = c.run(lambda tx: device_board.devices(tx, now=now), peer)
    assert row(shown, sensor)["data_status"] == "NORMAL"


def test_pond_member_gets_states_without_serial_installer_or_loose_boxes(collection_scene):
    c = collection_scene
    ours, loose = c.gateways
    c.deploy(ours, c.s.ids["ua"])
    actor = c.sql("SELECT created_by FROM iot.gateway_credentials WHERE gateway_id=%s", (ours,))[0]["created_by"]
    c.sql(
        "INSERT INTO iot.gateway_onboardings(gateway_id,station_id,actor_id,key_hash,phase) "
        "VALUES(%s,%s,%s,%s,'INSTALLING')",
        (ours, c.s.ids["a"], actor, uuid4().hex * 2),
    )
    full, mine = board(c), c.run(lambda tx: device_board.devices(tx), _scope_peer_to(c, c.s.ids["ua"]))
    box = row(full, ours)
    assert (box["state"], box["state_text"]) == ("INSTALLING", "隔离设备配置作者正在装")
    assert box["serial_no"] and box["onboarding"]["step"] == "INSTALLING" and box["place"] == "UNIT"
    assert box["station_name"] and (row(full, loose)["state"], row(full, loose)["place"]) == ("NOT_INSTALLED", None)
    assert [i["device_id"] for i in mine["items"]] == [ours]
    box = row(mine, ours)
    assert (box["state"], box["state_text"], box["serial_no"]) == ("INSTALLING", "有人正在装", None)
    assert box["onboarding"]["actor_name"] is None


def test_readings_and_settings_notice_reach_the_board(collection_scene):
    c = collection_scene
    gateway, now = c.gateways[0], datetime.now(UTC)
    c.deploy(gateway)
    sensor = str(c.register()["physical_asset_id"])
    device = c.payloads[gateway]["config"]["devices"][0]
    _stored(c, gateway, device["channels"][0]["channel_id"], device["asset_id"], now - timedelta(minutes=1))
    result = board(c, now=now)
    probe, box = row(result, sensor), row(result, gateway)
    assert (probe["state"], probe["interval_seconds"], box["state"]) == ("NORMAL", 30, "NORMAL")
    # 测试数据质量是 SUSPECT：状态只看时间，数值显示“—”
    assert [(r["metric_code"], r["value"], bool(r["observed_at"])) for r in probe["readings"]] == [
        (41206, None, True), (41201, None, False)]
    assert box["readings"] == [] and box["attention"] is False
    c.sql("UPDATE iot.sensor_configuration_state SET sync_status='FAILED',reported_revision=NULL"
          " WHERE gateway_id=%s", (gateway,))
    box = row(board(c, now=now), gateway)
    assert [n["code"] for n in box["notices"]] == ["SETTINGS_REJECTED"] and box["attention"] is True


def test_moved_or_detached_probe_no_longer_affects_the_old_box(collection_scene):
    from test_collection_postgres import AT

    from huahai_iot_farm import collection_models as cm
    from huahai_iot_farm import collection_service as service

    c = collection_scene
    source, target = (str(g) for g in c.gateways[:2])
    for gateway in (source, target):
        c.deploy(gateway, c.s.ids["ua"])
        c.sql("UPDATE iot.gateways SET last_seen_at=now() WHERE gateway_id=%s", (gateway,))
    registered = c.register()
    sensor = str(registered["physical_asset_id"])

    def shown():
        result = board(c)
        probe = row(result, sensor)
        return probe["attached"], probe["gateway_id"], row(result, source)["state"], row(result, target)["state"]

    def void(change, *gateways):
        resources = [("SENSOR", sensor), *(("GATEWAY", gateway) for gateway in gateways)]
        c.run(lambda tx: service.void(tx, change, c.command(cm.ChangeVoid, resources)))

    assert shown() == (True, source, "PROBE_NO_DATA", "NO_PROBE")
    body = c.command(
        cm.SensorTransfer,
        [("SENSOR", sensor), ("GATEWAY", source), ("GATEWAY", target)],
        target_gateway_id=target, target_bus_id="rs485-1", target_modbus_address=7,
        source_config_revision=1, target_config_revision=1, occurred_at=AT + timedelta(days=1),
    )
    moved = c.run(lambda tx: service.transfer(tx, sensor, body))
    assert shown() == (True, target, "NO_PROBE", "PROBE_NO_DATA")
    # 换盒和登记都撤销：探头只剩历史，不再接在任何盒子上
    void(moved["change_id"], source, target)
    void(registered["change_id"], source)
    assert shown() == (False, source, "NO_PROBE", "NO_PROBE")
    probe = row(board(c), sensor)
    assert (probe["state"], probe["attention"], probe["next_action"]) == ("NO_DATA", False, None)


def test_probe_use_kind_follows_the_platform_model_list(collection_scene):
    c = collection_scene
    c.deploy(c.gateways[0])
    sensor = str(c.register()["physical_asset_id"])
    assert row(board(c), sensor)["use_kind"] is None  # 不在名单里

    def listed(version, kind):
        with c.s.owner() as owner:
            owner.execute("SET LOCAL session_replication_role=replica")  # 只为造数：跳过草稿和发布人外键
            owner.execute("DELETE FROM iot.sensor_template_platform WHERE template_id='synthetic-collection'")
            if version is None:
                return
            owner.execute(
                "INSERT INTO iot.sensor_template_platform(template_id,version,source_organization_id,manufacturer,"
                "model_name,protocol_type,canonical_template,template_hash,evidence_snapshot,sample_frames_snapshot,"
                "source_draft_id,published_by,published_at,display_name,use_kind,status,updated_by)"
                " VALUES('synthetic-collection',%s,%s,'合成厂家','合成型号','MODBUS_RTU',"
                "(SELECT d.value->'template' FROM iot.sensor_configuration_versions v,"
                " jsonb_array_elements(v.canonical_payload::jsonb->'devices') d WHERE v.gateway_id=%s LIMIT 1),"
                "%s,'[]','[]',"
                "gen_random_uuid(),gen_random_uuid(),now(),'合成探头',%s,'HIDDEN',gen_random_uuid())",
                (version, c.s.ids["org"], c.gateways[0], "a" * 64, kind),
            )

    listed(2, "SOIL")
    assert row(board(c), sensor)["use_kind"] is None  # 版本对不上
    listed(1, "WATER")  # 已不列出的型号，在用的探头仍认
    assert row(board(c), sensor)["use_kind"] == "WATER"
    listed(None, None)


def test_unfinished_box_taken_back_can_be_installed_again(collection_scene):
    """没装完就拆回 → 没装，能装到塘；装回原塘 → 安装中，能重新开始。"""
    from test_collection_postgres import AT

    from huahai_iot_farm import collection_models as cm
    from huahai_iot_farm import collection_service as service

    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway)
    actor = c.sql("SELECT created_by FROM iot.gateway_credentials WHERE gateway_id=%s", (gateway,))[0]["created_by"]
    c.sql(
        "INSERT INTO iot.gateway_onboardings(gateway_id,station_id,actor_id,key_hash,phase) "
        "VALUES(%s,%s,%s,%s,'EXPIRED')",
        (gateway, c.s.ids["a"], actor, uuid4().hex * 2),
    )

    def shown():
        box = row(board(c), gateway)
        return box["state"], box["next_action"], (box["onboarding"] or {}).get("restartable")

    assert shown() == ("INSTALLING", "RESUME_INSTALL", True)
    body = c.command(cm.GatewayRetirement, [("GATEWAY", gateway)], occurred_at=AT + timedelta(days=1))
    c.run(lambda tx: service.detach(tx, gateway, body))
    assert shown() == ("NOT_INSTALLED", "INSTALL", None)
    c.deploy(gateway, when=AT + timedelta(days=2))
    assert shown() == ("INSTALLING", "RESUME_INSTALL", True)


def test_saving_settings_again_does_not_reset_planned_probes(collection_scene):
    """按塘登记的探头，每存一版设置就多一条登记：坏着的仍是没数据，好着的仍是正常。"""
    import json

    c = collection_scene
    gateway, now = c.gateways[0], datetime.now(UTC)
    c.deploy(gateway, when=now - timedelta(days=3))
    c.sql("UPDATE iot.gateways SET last_seen_at=%s WHERE gateway_id=%s", (now, gateway))
    config = json.loads(c.payloads[gateway]["raw"])
    broken, good = str(uuid4()), str(uuid4())
    config["devices"].append({
        **config["devices"][0], "asset_id": "second-" + gateway, "modbus_address": 2,
        "channels": [{**ch, "channel_id": "second-" + ch["channel_id"]} for ch in config["devices"][0]["channels"]],
    })

    def save(revision, at):
        raw = json.dumps({**config, "revision": revision})
        with c.s.owner() as owner:
            owner.execute("SET LOCAL session_replication_role=replica")  # 只为造数：跳过登记流程的核对
            owner.execute(
                "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,"
                "canonical_payload,payload_hash,created_by) SELECT gateway_id,%s,node_id,station_id,%s,%s,created_by"
                " FROM iot.sensor_configuration_versions WHERE gateway_id=%s AND revision=1",
                (revision, raw, str(revision) * 64, gateway),
            )
            owner.execute(
                "UPDATE iot.sensor_configuration_state SET desired_revision=%s,reported_revision=%s,reported_hash=%s"
                " WHERE gateway_id=%s", (revision, revision, str(revision) * 64, gateway))
            for sensor, device in zip((broken, good), config["devices"], strict=True):
                owner.execute(
                    "INSERT INTO farm.physical_sensor_assets(physical_asset_id,organization_id,name,origin_gateway_id,"
                    "origin_config_revision,origin_technical_asset_id,registered_at,registration_basis,"
                    "technical_registered_by) SELECT %s,%s,'探头',%s,2,%s,%s,'TARGET_PLAN',created_by"
                    " FROM iot.sensor_configuration_versions WHERE gateway_id=%s AND revision=1"
                    " ON CONFLICT DO NOTHING",
                    (sensor, c.s.ids["org"], gateway, device["asset_id"], at, gateway))
                owner.execute(
                    "INSERT INTO farm.sensor_config_pond_targets(target_id,organization_id,gateway_id,"
                    "technical_asset_id,physical_asset_id,config_revision,config_hash,point_id,channel_instance_ids,"
                    "recorded_at) VALUES(gen_random_uuid(),%s,%s,%s,%s,%s,%s,%s,'[]',%s)",
                    (c.s.ids["org"], gateway, device["asset_id"], sensor, revision, str(revision) * 64,
                     device["point_id"], at))

    def shown():
        result = board(c, now=now)
        return [(i["state"], i["attention"]) for i in (row(result, broken), row(result, good), row(result, gateway))]

    expected = [("NO_DATA", True), ("NORMAL", False), ("PROBE_NO_DATA", True)]
    save(2, now - timedelta(days=2))
    device = config["devices"][1]
    _stored(c, gateway, device["channels"][0]["channel_id"], device["asset_id"], now - timedelta(minutes=5))
    assert shown() == expected
    save(3, now - timedelta(minutes=1))
    assert shown() == expected
    # 小程序的旧字段照旧按最近一版登记的时间算
    assert row(board(c, now=now), good)["data_status"] == "NO_DATA"


def test_moved_box_or_probe_waits_for_the_first_reading_again(collection_scene):
    from huahai_iot_farm import collection_models as cm
    from huahai_iot_farm import collection_service as service

    c = collection_scene
    now = datetime.now(UTC)
    source, target = (str(g) for g in c.gateways[:2])
    for gateway in (source, target):
        c.deploy(gateway, when=now - timedelta(days=3))
    sensor = str(c.register(when=now - timedelta(days=2))["physical_asset_id"])
    assert row(board(c, now=now), sensor)["state"] == "NO_DATA"
    body = c.command(
        cm.SensorTransfer, [("SENSOR", sensor), ("GATEWAY", source), ("GATEWAY", target)],
        target_gateway_id=target, target_bus_id="rs485-1", target_modbus_address=7,
        source_config_revision=1, target_config_revision=1, occurred_at=now - timedelta(hours=1),
    )
    c.run(lambda tx: service.transfer(tx, sensor, body))
    soon = now - timedelta(minutes=40)  # 换盒后 20 分钟
    probe = row(board(c, now=soon), sensor)
    assert (probe["state"], probe["state_text"]) == ("NORMAL", "还没有读数")
    assert row(board(c, now=now), sensor)["state"] == "NO_DATA"
    c.deploy(target, c.s.ids["ua2"], when=now - timedelta(minutes=10))  # 整台换塘
    assert row(board(c, now=now), sensor)["state"] == "NORMAL"
