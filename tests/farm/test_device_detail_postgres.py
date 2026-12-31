"""盒子页 GET /device-board/{gateway_id} 一次取齐，维修单关了设备还没跟上的提示，迁移 135。

只在显式指定的本机审计库运行（与 test_collection_postgres 同夹具）。"""
# ruff: noqa: F401,F811

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from insurer_scene import ins, platform
from insurer_scene import scene as insurer_base
from psycopg.types.json import Jsonb
from test_bases_postgres import InsurerStandIn, places
from test_collection_postgres import AT, collection_scene
from test_device_board_postgres import _scope_peer_to, _stored
from test_gateway_hardware_130_postgres import NEXT, run_file
from test_gateway_hardware_130_postgres import scene as hardware_scene
from test_gateway_retire_postgres import _retire
from test_pond_maps_postgres import data, iam_client, isolated_scene, maps_scene
from test_probe_removal_142_postgres import add_box, plan

from huahai_iot_farm import collection_models as cm
from huahai_iot_farm import collection_service as collection
from huahai_iot_farm import device_board, device_detail, device_facts
from huahai_iot_farm import models as m
from huahai_iot_farm.insurer_access import CATEGORY_PERMISSIONS, InsurerView
from huahai_iot_farm.repository import FarmError, Tx

UP = NEXT / "135_device_box_records.sql"
DOWN = NEXT / "rollback/135_device_box_records_down.sql"
OWNER, RUNTIME = "huahai_farm_iot_read_owner", "huahai_farm_runtime"


@pytest.fixture
def scene(insurer_base):
    """insurer_scene 的 ins 夹具按名字取 scene。"""
    return insurer_base


def detail(c, gateway, user=None):
    return c.run(lambda tx: device_detail.detail(tx, gateway), user)


def report(c, kind, device, title="坏了", user=None):
    return c.run(lambda tx: device_board.create_order(tx, m.WorkOrderCreate(
        client_command_id=uuid4(), device_kind=kind, device_id=device, title=title)), user)


def finish(c, order, resolution, closed_at=None):
    done = c.run(lambda tx: device_board.update_order(tx, order["order_id"], m.WorkOrderUpdate(
        client_command_id=uuid4(), expected_version=order["version"], action="COMPLETE", resolution=resolution)))
    if closed_at:
        c.sql("UPDATE farm.device_work_orders SET closed_at=%s WHERE order_id=%s", (closed_at, order["order_id"]))
    return done


def move_probe(c, sensor, source, target, when, address=7):
    body = c.command(
        cm.SensorTransfer, [("SENSOR", sensor), ("GATEWAY", source), ("GATEWAY", target)],
        target_gateway_id=target, target_bus_id="rs485-1", target_modbus_address=address,
        source_config_revision=1, target_config_revision=1, occurred_at=when)
    return c.run(lambda tx: collection.transfer(tx, sensor, body))


def remove_probe(c, sensor, gateway):
    body = c.command(cm.SensorRemoval, [("SENSOR", sensor), ("GATEWAY", gateway)], reason_code="BROKEN")
    return c.run(lambda tx: collection.remove(tx, sensor, body))


def test_company_account_gets_everything_in_one_request(collection_scene):
    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway, c.s.ids["ua2"])
    sensor = str(c.register()["physical_asset_id"])
    c.deploy(gateway, c.s.ids["ua"], AT + timedelta(days=2))
    probe = c.payloads[gateway]["config"]["devices"][0]
    channel = probe["channels"][0]["channel_id"]
    release, version = str(uuid4()), f"9.8.{uuid4().int % 10**9}"
    with c.s.owner() as owner:
        owner.execute("SET LOCAL session_replication_role=replica")  # 只为造数：跳过发布、校准流程的核对
        owner.execute(
            "INSERT INTO iot.sensor_app_releases(release_id,version,manifest_raw,package_sha256,test_evidence_sha256,"
            "target_hardware,vendor_firmware_min,vendor_firmware_max,config_schema_min,config_schema_max,"
            "min_launcher_version) VALUES(%s,%s,'{}',%s,%s,'ED1-V2','1','2','HH-CONFIG-v1','HH-CONFIG-v1','1.0.0')",
            (release, version, "a" * 64, "b" * 64))
        owner.execute("INSERT INTO iot.sensor_app_gateway_capabilities(gateway_id,hardware,vendor_firmware,"
                      "config_schema,launcher_version) VALUES(%s,'ED1-V2','1','HH-CONFIG-v1','1.0.0')", (gateway,))
        owner.execute("INSERT INTO iot.sensor_app_gateway_state(gateway_id,active_release_id,status)"
                      " VALUES(%s,%s,'HEALTHY')", (gateway, release))
        owner.execute("INSERT INTO iot.sensor_app_deployments(gateway_id,release_id,status,created_at,updated_at)"
                      " VALUES(%s,%s,'HEALTHY',%s,%s)", (gateway, release, AT, AT + timedelta(days=3)))
        for number, outcome in ((1, "FAIL"), (2, "PASS")):
            owner.execute(
                "INSERT INTO iot.channel_calibrations(organization_id,unit_id,gateway_id,channel_id,metric_code,binding,"
                "version,source_type,outcome,performed_by,performed_at,notes,created_by,key_hash,request_hash)"
                " VALUES(%s,%s,%s,%s,41206,'{}',%s,'FACTORY',%s,'合成',%s,'合成',gen_random_uuid(),%s,%s)",
                (c.s.ids["org"], c.s.ids["ua"], gateway, channel, number, outcome,
                 AT - timedelta(days=number), str(number) * 64, "c" * 64))
    order = report(c, "GATEWAY", gateway, "指示灯不亮")
    finish(c, order, "FIXED")  # 从待处理直接完成
    found = data(c.s.admin.get(f"{c.s.base}/device-board/{gateway}"))

    assert set(found) == {"scope", "box", "unit", "station", "notices", "probes", "orders", "records", "settings",
                          "technical"}
    assert found["scope"] == "COMPANY"
    listed = next(i for i in data(c.s.admin.get(c.s.base + "/device-board"))["items"] if i["device_id"] == gateway)
    assert set(listed) | {"gateway_code", "gateway_version", "desired_revision", "replacement_id"} == set(found["box"])
    assert found["box"]["state"] == listed["state"] and found["box"]["expected"] == listed["expected"]
    assert found["box"]["gateway_code"] == "COL-" + gateway and found["box"]["replacement_id"] is None
    assert found["unit"]["unit_id"] == c.s.ids["ua"] and found["unit"]["organization_id"] == c.s.ids["org"]
    assert set(found["unit"]) == {"unit_id", "station_id", "organization_id", "code", "name", "status", "unit_type"}
    assert found["station"]["station_id"] == c.s.ids["a"]
    [one] = found["probes"]
    assert (one["device_id"], one["asset_id"]) == (sensor, probe["asset_id"])
    assert (one["template_id"], one["template_version"], one["address"]) == ("synthetic-collection", 1, 1)
    assert [(ch["metric_code"], ch["enabled"]) for ch in one["channels"]] == [(41206, True), (41201, True)]
    assert len(one["readings"]) == 2 and one["expected"]
    assert [(k["channel_id"], k["outcome"]) for k in one["calibrations"]] == [(channel, "PASS")]
    assert [(o["order_id"], o["status"], o["device_name"], o["gateway_id"]) for o in found["orders"]] == [
        (order["order_id"], "DONE", listed["name"], gateway)]
    assert [r["kind"] for r in found["records"]] == [
        "REPAIRED", "REPORTED", "UPGRADED", "MOVED", "PROBE_ADDED", "INSTALLED"]
    texts = {r["kind"]: r["text"] for r in found["records"]}
    assert texts["REPORTED"] == "报修：指示灯不亮" and texts["PROBE_ADDED"] == "加上多参数实物探头"
    assert texts["INSTALLED"] == "装到日期测试塘a2" and texts["MOVED"].startswith("从日期测试塘a2搬到")
    assert all(r["actor_name"] for r in found["records"] if r["kind"] != "UPGRADED")
    assert found["settings"]["hardware"] == {"code": "ED1-V2", "display_name": "ED1 V2", "network_mode": "LTE"}
    assert found["settings"]["app"] == {"active_version": version, "status": "HEALTHY", "desired_version": None}
    assert found["technical"]["serial_no"] == "COLLECTION-SYNTHETIC-" + gateway
    assert [b["bus_id"] for b in found["technical"]["buses"]] == ["rs485-1"]
    assert (found["technical"]["desired_revision"], found["technical"]["reported_revision"]) == (1, 1)


def test_pond_member_opens_only_own_boxes_and_never_sees_other_ponds(collection_scene):
    c = collection_scene
    mine, other = c.gateways
    ua, ua2 = c.s.ids["ua"], c.s.ids["ua2"]
    c.deploy(mine, ua2)
    c.deploy(mine, ua, AT + timedelta(days=1))
    c.deploy(other, ua2)
    report(c, "GATEWAY", mine)
    peer = _scope_peer_to(c, ua)
    found = detail(c, mine, peer)
    assert found["scope"] == "PONDS" and found["technical"] is None
    assert found["box"]["expected"] is None and found["box"]["serial_no"] is None
    moved = [r for r in found["records"] if r["kind"] in {"MOVED", "INSTALLED"}]
    assert len(moved) == 1 and moved[0]["text"].startswith("从别处搬到")  # 在 ua2 那次不给，另一头不写名字
    assert all(r["actor_name"] is None for r in found["records"])
    assert "assignee_id" not in found["orders"][0] and found["orders"][0]["device_name"]
    for gateway in (other, uuid4()):
        with pytest.raises(FarmError) as hidden:
            detail(c, gateway, peer)
        assert hidden.value.status == 404


def test_credential_expiry_is_only_for_those_who_see_technical_data(collection_scene):
    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway, c.s.ids["ua"])
    peer = _scope_peer_to(c, c.s.ids["ua"])
    now = datetime.now(UTC)
    with c.s.owner() as owner:
        owner.execute("SET LOCAL session_replication_role=replica")  # 只为造数：不走凭据申请
        owner.execute("INSERT INTO iot.mqtt_identities(gateway_id,node_id,username,client_id,credential_version,"
                      "status,sync_status,source_policy,expires_at)"
                      " VALUES(%s,%s,%s,%s,1,'ACTIVE','SYNCED','DEVICE',%s)",
                      (gateway, *["t29-" + gateway] * 3, now + timedelta(days=20)))

    def expire(at):
        with c.s.owner() as owner:
            owner.execute("SET LOCAL session_replication_role=replica")
            owner.execute("UPDATE iot.mqtt_identities SET expires_at=%s WHERE gateway_id=%s", (at, gateway))

    def texts(page):
        return [n["text"] for n in page["notices"] if n["code"] == "CREDENTIAL_EXPIRY"]

    page = detail(c, gateway)
    assert len(texts(page)) == 1 and page["technical"]["credential_state"] == "EXPIRING"
    assert page["technical"]["credential_expires_at"] == (now + timedelta(days=20)).isoformat()
    expire(now - timedelta(days=1))
    page = detail(c, gateway)
    assert (page["box"]["state"], page["box"]["state_text"]) == ("ACCESS_STOPPED", "接入凭据已到期，平台不收数据")
    assert texts(page) == []  # 状态那句已经说了
    for at in (now + timedelta(days=20), now - timedelta(days=1)):
        expire(at)
        page = detail(c, gateway, peer)
        assert page["technical"] is None and "凭据" not in json.dumps(page, default=str, ensure_ascii=False)
    expire(now + timedelta(days=300))
    assert texts(detail(c, gateway)) == []


def test_revoked_credential_stops_the_box_but_a_replaced_one_does_not(collection_scene):
    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway, c.s.ids["ua"])
    revoke, rotate = str(uuid4()), str(uuid4())
    with c.s.owner() as owner:
        owner.execute("SET LOCAL session_replication_role=replica")  # 只为造数：不走凭据申请
        for request, action, version in ((revoke, "REVOKE", 1), (rotate, "ROTATE", 2)):
            owner.execute(
                "INSERT INTO iot.mqtt_admin_requests(id,station_id,gateway_id,action,expected_version,status,reason,"
                "actor_id,key_hash,payload_hash,trace_id,reviewer_id,review_note,reviewed_at,approved_expires_at,"
                "apply_started_at,applied_at)"
                " SELECT %s,station_id,gateway_id,%s,%s,'APPLIED','测试',%s,repeat('0',64),repeat('0',64),%s,"
                "%s,'测试',now(),now()+interval '200 days',now(),now()"
                " FROM iot.gateways WHERE gateway_id=%s",
                (request, action, version, uuid4(), uuid4(), uuid4(), gateway))
        owner.execute("INSERT INTO iot.mqtt_identities(gateway_id,node_id,username,client_id,credential_version,"
                      "status,sync_status,source_policy,expires_at,approval_id)"
                      " VALUES(%s,%s,%s,%s,2,'REVOKED','SYNCED','DEVICE',now()+interval '200 days',%s)",
                      (gateway, *["t29-" + gateway] * 3, revoke))
    page = detail(c, gateway)
    assert (page["box"]["state"], page["box"]["state_text"], page["box"]["next_action"]) == (
        "ACCESS_STOPPED", "平台停了这台盒子的接入，数据进不来", "TROUBLESHOOT")
    assert page["technical"]["credential_state"] == "REVOKED"
    with c.s.owner() as owner:  # 又换了一张：撤销的是旧的那张
        owner.execute("SET LOCAL session_replication_role=replica")
        owner.execute("UPDATE iot.mqtt_identities SET status='ACTIVE',approval_id=%s,credential_version=3"
                      " WHERE gateway_id=%s", (rotate, gateway))
    page = detail(c, gateway)
    assert page["technical"]["credential_state"] == "OK" and page["box"]["state"] != "ACCESS_STOPPED"


def test_other_company_and_insurer_get_404(places, ins):
    foreign = str(uuid4())
    with platform() as owner:
        owner.execute(
            "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,auth_status)"
            " VALUES(%s,%s,%s,%s,'PENDING')",
            (foreign, places.foreign_station, "T135-" + foreign, "t135-" + foreign))
    for read in (lambda tx: device_detail.detail(tx, foreign), lambda tx: device_detail.detail(tx, uuid4())):
        with pytest.raises(FarmError) as hidden:
            ins.repository().run(UUID(ins.s.ids.people["超管"]), UUID(ins.org), read)
        assert hidden.value.status == 404
    InsurerStandIn(ins)  # 给这家保险公司授权
    view = InsurerView(ins.insurer["insurer_id"], (ins.pond_a,),
                       CATEGORY_PERMISSIONS["PROFILE"] | CATEGORY_PERMISSIONS["DEVICES"])
    body = m.WorkOrderCreate(client_command_id=uuid4(), device_kind="GATEWAY", device_id=foreign, title="x")
    for call in (lambda tx: device_detail.detail(tx, foreign), device_board.list_orders,
                 lambda tx: device_board.create_order_row(tx, "GATEWAY", foreign, body.title, None)):
        with pytest.raises(FarmError) as denied:
            ins.repository().run(ins.person, ins.org, call, insurer_view=view, read_only=True)
        assert denied.value.status == 404


def test_unsent_probe_move_shows_on_both_boxes_without_reading_the_whole_company(collection_scene, monkeypatch):
    c = collection_scene
    source, target = c.gateways
    now = datetime.now(UTC)
    for gateway in (source, target):
        c.deploy(gateway)
    sensor = str(c.register()["physical_asset_id"])
    move_probe(c, sensor, source, target, AT + timedelta(days=1))
    c.sql("UPDATE iot.gateways SET last_seen_at=%s WHERE gateway_id=ANY(%s::uuid[])", (now, c.gateways))
    asked, load = [], device_facts.load
    monkeypatch.setattr(device_facts, "load", lambda tx, ids=None: asked.append(ids) or load(tx, ids))
    old, new = detail(c, source), detail(c, target)
    assert None not in asked
    assert old["probes"] == [] and [p["device_id"] for p in new["probes"]] == [sensor]
    for page in (old, new):
        assert [n["code"] for n in page["notices"]] == ["SETTINGS_UNSAVED"] == [n["code"] for n in page["box"]["notices"]]
        assert page["box"]["attention"]
        assert page["records"][0]["kind"] == "PROBE_MOVED"
    remove_probe(c, sensor, target)
    last = detail(c, target)
    assert last["probes"] == [] and last["records"][0]["kind"] == "PROBE_REMOVED"


def test_box_installed_by_the_wizard_has_its_first_records(collection_scene):
    """装机向导装的盒子没有登记记录，只有计划：装到哪、加了什么探头也要写出来，取下以后还在。"""
    c = collection_scene
    start = datetime.now(UTC) - timedelta(days=3)
    box = add_box(c, {1: (start, 1), 2: (start + timedelta(days=1), 1)})
    sensor = str(plan(c, box, start, {1: start + timedelta(hours=1), 2: start + timedelta(days=1)}))
    with c.s.owner() as owner:
        owner.execute("SET LOCAL session_replication_role=replica")  # 只为造数：登记的时间回到第一次登记那天
        owner.execute("UPDATE farm.physical_sensor_assets SET registered_at=%s WHERE physical_asset_id=%s",
                      (start + timedelta(hours=1), sensor))
    place = c.sql("SELECT name FROM farm.production_units WHERE unit_id=%s", (c.s.ids["ua"],))[0]["name"]
    page = detail(c, box["gateway"])
    assert [p["device_id"] for p in page["probes"]] == [sensor]
    assert device_facts.when(page["records"][-1]["at"]) == start
    assert [r["kind"] for r in page["records"]] == ["PROBE_ADDED", "INSTALLED"]
    assert page["records"][-1]["text"] == "装到" + place
    remove_probe(c, sensor, box["gateway"])
    later = detail(c, box["gateway"])
    assert [r["kind"] for r in later["records"]] == ["PROBE_REMOVED", "PROBE_ADDED", "INSTALLED"]
    assert later["records"][1]["at"] == page["records"][0]["at"]


def test_closed_order_without_the_matching_action_is_reminded(collection_scene):
    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway)
    sensor = str(c.register()["physical_asset_id"])
    before, after = datetime(2026, 12, 16, 15, 59, tzinfo=UTC), datetime(2026, 12, 16, 16, 1, tzinfo=UTC)

    def reminded():
        page = detail(c, gateway)
        row = next(i for i in c.run(lambda tx: device_board.devices(tx))["items"] if i["device_id"] == gateway)
        assert row["notices"] == page["notices"]
        assert {n["order_id"] for n in page["notices"]} <= {str(o["order_id"]) for o in page["orders"]}
        return [(n["code"], n["action"], n.get("device_id"), n["order_id"]) for n in page["notices"]]

    order = report(c, "SENSOR", sensor)
    finish(c, order, "RETIRED", before)
    assert reminded() == []  # 上线以前关的不提示
    c.sql("UPDATE farm.device_work_orders SET closed_at=%s", (after,))
    assert reminded() == [("ORDER_FOLLOW_UP", "REMOVE_PROBE", sensor, str(order["order_id"]))]
    fixed = report(c, "SENSOR", sensor)
    finish(c, fixed, "FIXED", after + timedelta(minutes=1))
    assert reminded() == []  # 后来又修好了
    again = report(c, "SENSOR", sensor)
    finish(c, again, "REPLACED", after + timedelta(minutes=2))
    assert len(reminded()) == 1
    listed = c.run(lambda tx: device_board.list_orders(tx, status="DONE"))["items"]
    assert [o["order_id"] for o in listed] == [o["order_id"] for o in (again, fixed, order)]
    assert {(o["device_name"], o["device_state"], o["gateway_id"]) for o in listed} == {
        ("多参数实物探头", "NO_DATA", gateway)}
    assert len(c.run(lambda tx: device_board.list_orders(tx, limit=2))["items"]) == 2
    remove_probe(c, sensor, gateway)
    assert reminded() == []
    listed = c.run(lambda tx: device_board.list_orders(tx, status="DONE"))["items"]
    assert {(o["device_name"], o["device_state"], o["gateway_id"]) for o in listed} == {("多参数实物探头", None, None)}


def test_taken_off_probe_keeps_the_name_people_knew(collection_scene, monkeypatch):
    """没起过名的探头：取下以后维修单上仍是“型号 · 地址”，不变成编号。"""
    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway)
    sensor = str(c.register(name=None)["physical_asset_id"])
    monkeypatch.setattr(device_board, "template_model_names",
                        lambda tx, ids, cache: {**cache, **dict.fromkeys(filter(None, ids), "溶氧探头甲型")})
    report(c, "SENSOR", sensor)

    def listed():
        [order] = c.run(lambda tx: device_board.list_orders(tx))["items"]
        return order["device_name"], order["gateway_id"]

    assert listed() == ("溶氧探头甲型 · 地址1", gateway)
    remove_probe(c, sensor, gateway)
    assert listed() == ("溶氧探头甲型 · 地址1", None)


def test_probe_on_a_scrapped_box_is_not_normal(collection_scene):
    """盒子报废以后，探头的维修单马上不再写“正常”，不用等读数变旧。"""
    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway)
    sensor = str(c.register()["physical_asset_id"])
    probe, now = c.payloads[gateway]["config"]["devices"][0], datetime.now(UTC)
    for channel in probe["channels"]:
        _stored(c, gateway, channel["channel_id"], probe["asset_id"], now)
    report(c, "SENSOR", sensor)

    def shown():
        [order] = c.run(lambda tx: device_board.list_orders(tx))["items"]
        return order["device_state"]

    assert shown() == "NORMAL"
    _retire(c, gateway, datetime.now(UTC), collection.scrap)
    assert shown() == "SCRAPPED"


def test_moving_is_not_taking_off(collection_scene, monkeypatch):
    """写了换新或报废，之后盒子只是换塘、探头只是换盒，照样提示；真的拆回再装上才算做过。"""
    c = collection_scene
    source, target = c.gateways
    start = datetime.now(UTC) - timedelta(days=2)
    closed = start + timedelta(days=1)
    c.deploy(source)
    c.deploy(target)
    sensor = str(c.register()["physical_asset_id"])
    wizard = add_box(c, {1: (start, 1)})  # 装机向导装的：只有计划，第一次换塘、换盒才有登记
    planned = str(plan(c, wizard, start, {1: start + timedelta(hours=1)}))
    finish(c, report(c, "GATEWAY", source), "REPLACED")
    finish(c, report(c, "SENSOR", sensor), "RETIRED")
    finish(c, report(c, "GATEWAY", wizard["gateway"]), "REPLACED")
    finish(c, report(c, "SENSOR", planned), "REPLACED")
    c.sql("UPDATE farm.device_work_orders SET closed_at=%s WHERE organization_id=%s", (closed, c.s.ids["org"]))

    def reminded(gateway):
        return sorted((n["action"], n.get("device_id")) for n in detail(c, gateway)["notices"]
                      if n["code"] == "ORDER_FOLLOW_UP")

    monkeypatch.setattr(device_board, "FOLLOW_UP_SINCE", start)
    assert reminded(source) == [("REMOVE_PROBE", sensor), ("REPLACE_BOX", None)]
    assert reminded(wizard["gateway"]) == [("REMOVE_PROBE", planned), ("REPLACE_BOX", None)]
    when = closed + timedelta(hours=1)
    c.deploy(source, c.s.ids["ua2"], when)
    c.deploy(wizard["gateway"], c.s.ids["ua2"], when)
    move_probe(c, sensor, source, target, when)
    move_probe(c, planned, wizard["gateway"], target, when, address=8)
    assert reminded(source) == reminded(wizard["gateway"]) == [("REPLACE_BOX", None)]
    assert reminded(target) == sorted([("REMOVE_PROBE", sensor), ("REMOVE_PROBE", planned)])
    body = c.command(cm.GatewayRetirement, [("GATEWAY", source)], occurred_at=when + timedelta(hours=1))
    c.run(lambda tx: collection.detach(tx, source, body))
    c.deploy(source, when=when + timedelta(hours=2))
    assert reminded(source) == []


def test_company_wide_means_the_members_scope(collection_scene):
    """网页登录带着全部基地的清单，全公司的设备员仍是全公司；只管一口塘、多给了设备动作的人按塘给。"""
    c = collection_scene
    gateway, ids = c.gateways[0], c.s.ids
    c.deploy(gateway, ids["ua"])
    finish(c, report(c, "GATEWAY", gateway), "FIXED")
    stations = [str(r["station_id"]) for r in c.sql(
        "SELECT station_id FROM iot.stations WHERE organization_id=%s", (ids["org"],))]

    def pages(user, listed=None):
        def read(tx):
            return (device_board.devices(tx), device_detail.detail(tx, gateway), device_board.list_orders(tx))
        return c.run(read, user, iam_stations=listed)

    c.sql("UPDATE farm.company_memberships SET scope_mode='ALL_COMPANY' WHERE organization_id=%s AND user_id=%s",
          (ids["org"], ids["peer"]))
    for code in ("read", "deploy"):
        c.s.grant(ids["peer"], "collection." + code, True)
    assert not c.run(lambda tx: tx.is_company_permission_owner(), ids["peer"])
    for listed in (None, stations):
        board, page, orders = pages(ids["peer"], listed)
        assert [board["scope"], page["scope"], orders["scope"]] == ["COMPANY"] * 3
        assert page["technical"] and {"resolution_note", "assignee_id"} <= set(orders["items"][0])
        assert {"resolution_note", "assignee_id"} <= set(page["orders"][0])

    c.sql("UPDATE farm.company_memberships SET scope_mode='SCOPED' WHERE organization_id=%s AND user_id=%s",
          (ids["org"], ids["peer"]))
    _scope_peer_to(c, ids["ua"])
    _scope_peer_to(c, ids["ua2"])
    board, page, orders = pages(ids["peer"], [ids["a"]])
    assert [board["scope"], page["scope"], orders["scope"]] == ["PONDS"] * 3
    assert page["technical"] is None and page["box"]["serial_no"] is None
    assert all(r["actor_name"] is None for r in page["records"])
    assert "resolution_note" not in orders["items"][0] and orders["items"][0]["version"]
    assert {i["device_id"] for i in board["items"]} == {gateway}  # 没装的那台不在他的塘里
    # 按钮和接口一致：在自己的塘之间换塘、拆回都准
    assert page["box"]["can_move"] and page["box"]["can_retire"]
    move = cm.DeploymentMove(client_command_id=uuid4(), reason="换塘", expected=page["box"]["expected"],
                             target_unit_id=ids["ua2"], occurred_at=AT + timedelta(days=1))
    c.run(lambda tx: collection.deploy(tx, gateway, move), ids["peer"], iam_stations=[ids["a"]])
    _, page, _ = pages(ids["peer"], [ids["a"]])
    back = cm.GatewayRetirement(client_command_id=uuid4(), reason="拆回", expected=page["box"]["expected"],
                                occurred_at=AT + timedelta(days=2))
    c.run(lambda tx: collection.detach(tx, gateway, back), ids["peer"], iam_stations=[ids["a"]])


def test_platform_model_needs_the_same_content(collection_scene):
    """编号、版本、内容都对上才算平台型号；平台收起以后，在用的探头照样知道用哪种方式改地址。"""
    c = collection_scene
    gateway, ids = c.gateways[0], c.s.ids
    c.deploy(gateway, ids["ua"])
    c.register()

    def profiles(user=None):
        page = c.run(lambda tx: device_detail.detail(tx, gateway), *([user] if user else []))
        return page["scope"], {(p["address_profile"], p["use_kind"]) for p in page["probes"]}

    def model(sql, *params):
        with c.s.owner() as owner:
            owner.execute("SET LOCAL session_replication_role=replica")  # 只为造数：跳过草稿和发布人外键
            owner.execute(sql, params)

    [template] = [
        device["template"] for device in json.loads(c.sql(
            "SELECT canonical_payload FROM iot.sensor_configuration_versions WHERE gateway_id=%s", (gateway,)
        )[0]["canonical_payload"])["devices"]]
    other = {**template, "outputs": template["outputs"][:1]}  # 公司自己的型号，编号版本恰好相同

    assert profiles() == ("COMPANY", {(None, None)})  # 不在平台名单里
    model("INSERT INTO iot.sensor_template_platform(template_id,version,source_organization_id,manufacturer,"
          "model_name,protocol_type,canonical_template,template_hash,evidence_snapshot,sample_frames_snapshot,"
          "source_draft_id,published_by,published_at,display_name,use_kind,address_profile,status,updated_by)"
          " VALUES('synthetic-collection',1,%s,'合成厂家','合成型号','MODBUS_RTU',%s,%s,'[]','[]',"
          "gen_random_uuid(),gen_random_uuid(),now(),'合成探头','SOIL','SOIL5_ID_07D0_V1','LISTED',gen_random_uuid())",
          ids["org"], Jsonb(template), "a" * 64)
    try:
        assert profiles() == ("COMPANY", {("SOIL5_ID_07D0_V1", "SOIL")})
        model("UPDATE iot.sensor_template_platform SET status='HIDDEN' WHERE template_id='synthetic-collection'")
        assert profiles() == ("COMPANY", {("SOIL5_ID_07D0_V1", "SOIL")})
        _scope_peer_to(c, ids["ua"])
        assert profiles(ids["peer"]) == ("PONDS", {(None, "SOIL")})
        for status in ("HIDDEN", "LISTED"):
            model("UPDATE iot.sensor_template_platform SET canonical_template=%s,status=%s"
                  " WHERE template_id='synthetic-collection'", Jsonb(other), status)
            assert profiles() == ("COMPANY", {(None, None)})
    finally:
        model("DELETE FROM iot.sensor_template_platform WHERE template_id='synthetic-collection'")

def test_keeper_of_one_base_works_as_before(collection_scene):
    """只管一个基地的设备员，网页登录带着他那份基地清单：自己基地里没装的看得到、能动，别的基地的看不到。"""
    c = collection_scene
    installed, loose = c.gateways
    ids = c.s.ids
    c.deploy(installed)
    foreign = add_box(c, {1: (AT, 1)})["gateway"]
    with c.s.owner() as owner:
        owner.execute("SET LOCAL session_replication_role=replica")  # 只为造数：把这台放到另一个基地
        for table in ("iot.gateways", "iot.sensor_configuration_versions"):
            owner.execute(f"UPDATE {table} SET station_id=%s WHERE gateway_id=%s", (ids["b"], foreign))
    orders = [finish(c, report(c, "GATEWAY", gateway), "NO_FAULT") for gateway in (installed, loose, foreign)]
    c.sql(
        "INSERT INTO farm.member_scopes(organization_id,membership_id,station_id,granted_by)"
        " SELECT %s,membership_id,%s,%s FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
        (ids["org"], ids["a"], ids["user"], ids["org"], ids["peer"]))
    for code in ("read", "deploy"):
        c.s.grant(ids["peer"], "collection." + code, True)

    def read(call):
        return c.run(call, ids["peer"], iam_stations=[ids["a"]])

    board = read(lambda tx: device_board.devices(tx))
    boxes = {i["device_id"]: i for i in board["items"]}
    assert board["scope"] == "COMPANY" and set(boxes) == {installed, loose}
    assert all(i["can_move"] and i["can_retire"] and i["expected"] and i["serial_no"] for i in boxes.values())
    page = read(lambda tx: device_detail.detail(tx, loose))
    assert page["scope"] == "COMPANY" and page["technical"]
    assert all(r["actor_name"] for r in page["records"])
    listed = read(device_board.list_orders)
    assert listed["scope"] == "COMPANY"
    assert {o["order_id"] for o in listed["items"]} == {o["order_id"] for o in orders[:2]}
    assert all({"resolution_note", "assignee_id", "version"} <= set(o) for o in listed["items"])
    with pytest.raises(FarmError) as hidden:
        read(lambda tx: device_detail.detail(tx, foreign))
    assert hidden.value.status == 404
    other = c.run(lambda tx: device_board.create_order(tx, m.WorkOrderCreate(
        client_command_id=uuid4(), device_kind="GATEWAY", device_id=foreign, title="别处的")))
    with pytest.raises(FarmError) as elsewhere:
        read(lambda tx: device_board.update_order(tx, other["order_id"], m.WorkOrderUpdate(
            client_command_id=uuid4(), expected_version=1, action="START")))
    assert elsewhere.value.status == 404


@pytest.mark.parametrize("listed", [None, ("a", "b")])
def test_keeper_of_one_base_and_one_pond_elsewhere(collection_scene, listed):
    """A 整基地 + B 一口塘：B 没装的盒子，维修单也看不到、改不了。小程序不带基地清单，网页带 A+B。"""
    c = collection_scene
    ids, loose = c.s.ids, c.gateways[0]
    foreign = add_box(c, {1: (AT, 1)})["gateway"]
    with c.s.owner() as owner:
        owner.execute("SET LOCAL session_replication_role=replica")  # 只为造数：把这台放到另一个基地
        for table in ("iot.gateways", "iot.sensor_configuration_versions"):
            owner.execute(f"UPDATE {table} SET station_id=%s WHERE gateway_id=%s", (ids["b"], foreign))
    for column, value in (("station_id", ids["a"]), ("unit_id", ids["ub"])):
        c.sql(
            f"INSERT INTO farm.member_scopes(organization_id,membership_id,{column},granted_by)"
            " SELECT %s,membership_id,%s,%s FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
            (ids["org"], value, ids["user"], ids["org"], ids["peer"]))
    for code in ("read", "deploy"):
        c.s.grant(ids["peer"], "collection." + code, True)
    mine, other = report(c, "GATEWAY", loose), report(c, "GATEWAY", foreign)
    stations = [ids[key] for key in listed] if listed else None

    def read(call):
        return c.run(call, ids["peer"], iam_stations=stations)

    def complete(order):
        return read(lambda tx: device_board.update_order(tx, order["order_id"], m.WorkOrderUpdate(
            client_command_id=uuid4(), expected_version=1, action="COMPLETE", resolution="FIXED")))

    assert [o["order_id"] for o in read(device_board.list_orders)["items"]] == [mine["order_id"]]
    with pytest.raises(FarmError) as hidden:
        complete(other)
    assert hidden.value.status == 404
    assert complete(mine)["status"] == "DONE"


def test_order_of_a_box_that_left_the_company_does_not_break_the_pages(collection_scene, monkeypatch):
    c = collection_scene
    kept, gone = c.gateways
    c.deploy(kept)
    finish(c, report(c, "GATEWAY", kept), "REPLACED")
    finish(c, report(c, "GATEWAY", gone), "REPLACED")
    monkeypatch.setattr(device_board, "FOLLOW_UP_SINCE", AT)
    organization = str(uuid4())
    with c.s.owner() as owner:
        owner.execute("SET LOCAL session_replication_role=replica")  # 只为造数：把这台放到别家公司的基地
        owner.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)",
                      (organization, "别家公司" + organization[:6]))
        station = str(uuid4())
        owner.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type)"
            " VALUES(%s,%s,%s,'别家基地','AQUACULTURE')", (station, organization, "T4-" + station[:12]))
        owner.execute("UPDATE iot.gateways SET station_id=%s WHERE gateway_id=%s", (station, gone))
    assert [i["device_id"] for i in c.run(lambda tx: device_board.devices(tx))["items"]] == [kept]
    assert [n["action"] for n in detail(c, kept)["notices"]] == ["REPLACE_BOX"]

def test_follow_up_rules_for_boxes():
    closed = datetime(2026, 12, 20, tzinfo=UTC)
    box_id = uuid4()

    def follow(resolution, *, retirement=None, kept=True):
        order = {"order_id": uuid4(), "device_kind": "GATEWAY", "device_id": box_id, "status": "DONE",
                 "resolution": resolution, "closed_at": closed}
        box = SimpleNamespace(gateway_id=box_id, retirement=retirement,
                              deployment=None if retirement else {"valid_from": AT})
        return [n["action"] for n in device_board.order_follow_ups(
            [order], {box_id: box}, {}, AT, kept={str(box_id)} if kept else set())]

    assert follow("RETIRED") == ["RETIRE_BOX"]
    assert follow("RETIRED", retirement={"disposition": "DETACHED"}) == ["RETIRE_BOX"]  # 只拆回不算报废
    assert follow("RETIRED", retirement={"disposition": "SCRAPPED"}) == []
    assert follow("REPLACED") == ["REPLACE_BOX"]
    assert follow("REPLACED", kept=False) == []  # 拆回过，或关单以后才装上的
    assert follow("REPLACED", retirement={"disposition": "DETACHED"}) == []


def test_old_probe_registered_later_keeps_its_earlier_readings():
    """补登记的老探头：计划的时间比登记的早，起算取早的，旧读数还算它的。"""
    early, late = AT, AT + timedelta(days=30)
    probe = device_facts.Probe(
        device_id=uuid4(), asset_id="a", name=None, gateway_id=uuid4(), deployment=None, unit=None,
        needs_review=False, device=None, registered_at=late,
        installation={"assignment_basis": "REGISTERED_PLAN", "valid_from": early})
    assert probe.attached_at == early


def access(s):
    contract = s.conn.execute(
        "SELECT r.rolname,p.prosecdef,p.provolatile,p.proconfig,has_function_privilege(%s,p.oid,'EXECUTE'),"
        "has_function_privilege('public',p.oid,'EXECUTE') FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner "
        "WHERE p.oid=to_regprocedure('farm.device_box_records(uuid)')", (RUNTIME,)).fetchall()
    columns = s.conn.execute(
        "SELECT c.relname,array_agg(attname::text ORDER BY attname) FROM pg_attribute JOIN pg_class c ON c.oid=attrelid"
        " WHERE attnum>0 AND NOT attisdropped AND c.relname = ANY(%s) AND has_column_privilege(%s,attrelid,attnum,'SELECT')"
        " GROUP BY 1", (["sensor_app_gateway_state", "sensor_app_deployments", "sensor_app_releases",
                        "sensor_app_gateway_capabilities", "gateway_hardware_models", "channel_calibrations"], OWNER),
    ).fetchall()
    policies = s.conn.execute("SELECT count(*) FROM pg_policy WHERE polname='farm_device_box_read'").fetchone()[0]
    return contract, dict(columns), policies


def test_migration_135_least_privilege_reapply_and_rollback(hardware_scene):
    s = hardware_scene
    healthy = s.conn.execute("SELECT farm._history_contract_ok()").fetchone()
    installed = access(s)
    assert installed[0] == [(OWNER, True, "s", ["search_path=pg_catalog"], True, False)] and installed[2] == 5
    assert not {"content", "notes", "key_hash", "request_hash"} & set(installed[1]["channel_calibrations"])
    for path, expected in ((UP, installed), (DOWN, ([], {}, 0)), (DOWN, ([], {}, 0)), (UP, installed)):
        run_file(s, path)
        assert access(s) == expected
    assert s.conn.execute("SELECT farm._history_contract_ok()").fetchone() == healthy


def test_box_detail_settings_has_wifi_ssid_hex(collection_scene):
    """WiFi 名称取自盒子最新一条 hello（迁移 150）；没报过时为 null。"""
    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway, c.s.ids["ua"])
    assert detail(c, gateway)["settings"]["wifi_ssid_hex"] is None
    with c.s.owner() as owner:
        node = owner.execute("SELECT node_id FROM iot.gateways WHERE gateway_id=%s", (gateway,)).fetchone()[0]
        owner.execute(
            "INSERT INTO iot.sensor_control_hello_events(gateway_id,node_id,control_epoch,boot_nonce,boot_id,"
            "capabilities) VALUES(%s,%s,1,'nonce-1','boot-1',%s)",
            (gateway, node, Jsonb({"wifi_ssid_hex": "e69e9ce59bad"})))
    settings = detail(c, gateway)["settings"]
    assert settings["wifi_ssid_hex"] == "e69e9ce59bad"
    assert set(settings) == {"hardware", "app", "wifi_ssid_hex", "network"}


def test_box_detail_works_before_migration_150(collection_scene, monkeypatch):
    """新后端先于迁移 150 上线：135 版函数没有 wifi_ssid_hex，盒子页照常打开，WiFi 名称为 null。"""
    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway, c.s.ids["ua"])
    real_one = Tx.one

    def one_before_150(tx, sql, params=()):
        row = real_one(tx, sql, params)
        if "device_box_records" in sql:
            row = {**row, "value": {k: v for k, v in row["value"].items() if k != "wifi_ssid_hex"}}
        return row

    monkeypatch.setattr(Tx, "one", one_before_150)
    assert detail(c, gateway)["settings"]["wifi_ssid_hex"] is None
