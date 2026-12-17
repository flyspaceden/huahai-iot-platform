"""142 取下探头：以前的读数归属逐条不变、以后的不归属，登记不能再改，水质预警跟着关，迁移不碰历史合同。

只在显式指定的本机审计库运行（与 test_collection_postgres 同夹具）。"""
# ruff: noqa: F401,F811

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_collection_postgres import AT, collection_scene
from test_gateway_hardware_130_postgres import NEXT, run_file, scene
from test_pond_maps_postgres import iam_client, isolated_scene, maps_scene

from huahai_iot_farm import collection_models as m
from huahai_iot_farm import collection_repository as repo
from huahai_iot_farm import collection_service as service
from huahai_iot_farm import device_facts
from huahai_iot_farm.repository import FarmError

UP = NEXT / "142_collection_probe_removal.sql"
DOWN = NEXT / "rollback/142_collection_probe_removal_down.sql"
DO = 41206


def add_box(c, revisions, address=1):
    """一台 a 基地的盒子，接一只测溶氧的探头。revisions：{设置版本: (保存时间, 通道绑定版本)}。"""
    gateway, point, asset = str(uuid4()), str(uuid4()), "probe-" + uuid4().hex
    author = c.sql("SELECT created_by FROM iot.gateway_credentials WHERE gateway_id=%s", (c.gateways[0],))
    author = author[0]["created_by"]
    c.sql(
        "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,auth_status)"
        " VALUES(%s,%s,%s,%s,'PENDING')",
        (gateway, c.s.ids["a"], "R142-" + gateway, "r142-" + gateway),
    )
    c.sql(
        "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,%s,%s)",
        (point, c.s.ids["a"], "取下测试测点" + point, author),
    )
    configs = {}
    for revision, (created, binding) in revisions.items():
        config = {
            "schema": "HH-CONFIG-v1",
            "revision": revision,
            "node_id": "r142-" + gateway,
            "buses": [{"bus_id": "rs485-1", "kind": "MODBUS_RTU", "port": "UART1", "baudrate": 9600}],
            "devices": [
                {
                    "asset_id": asset,
                    "point_id": point,
                    "bus_id": "rs485-1",
                    "modbus_address": address,
                    "enabled": True,
                    "channels": [
                        {
                            "channel_id": "do-" + gateway,
                            "channel_key": "do",
                            "binding_revision": binding,
                            "enabled": True,
                        }
                    ],
                    "template": {
                        "template_id": "synthetic-collection",
                        "version": binding,
                        "outputs": [{"channel_key": "do", "metric_code": DO, "unit": "mg/L"}],
                    },
                }
            ],
        }
        raw = json.dumps(config, separators=(",", ":"))
        configs[revision] = {
            "config": config,
            "hash": hashlib.sha256(raw.encode()).hexdigest(),
            "binding": binding,
        }
        c.sql(
            "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,"
            "canonical_payload,payload_hash,created_by,created_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                gateway,
                revision,
                config["node_id"],
                c.s.ids["a"],
                raw,
                configs[revision]["hash"],
                author,
                created,
            ),
        )
    last = max(configs)
    c.sql(
        "INSERT INTO iot.sensor_configuration_state(gateway_id,desired_revision,reported_revision,"
        "reported_hash,sync_status) VALUES(%s,%s,%s,%s,'APPLIED')",
        (gateway, last, last, configs[last]["hash"]),
    )
    return {"gateway": gateway, "asset": asset, "point": point, "configs": configs, "author": author}


def plan(c, box, at, declared):
    """装机向导留下的登记计划：盒子 at 起在 ua，各版设置分别在 declared 里的时间登记。没有时间段。"""
    c.sql(
        "INSERT INTO farm.gateway_pond_targets(organization_id,station_id,unit_id,gateway_id,recorded_at,"
        "recorded_by) VALUES(%s,%s,%s,%s,%s,%s)",
        (c.s.ids["org"], c.s.ids["a"], c.s.ids["ua"], box["gateway"], at, box["author"]),
    )
    for revision, recorded in declared.items():
        c.sql(
            "SELECT admin_rpc.pond_declare_configuration_snapshot(%s,%s,%s,%s,(SELECT to_jsonb(v) FROM "
            "iot.sensor_configuration_versions v WHERE gateway_id=%s AND revision=%s))",
            (box["gateway"], c.s.ids["ua"], box["author"], recorded, box["gateway"], revision),
        )
    return c.sql(
        "SELECT physical_asset_id FROM farm.physical_sensor_assets WHERE origin_gateway_id=%s",
        (box["gateway"],),
    )[0]["physical_asset_id"]


def register(c, box, when):
    body = c.command(
        m.SensorRegistration,
        [("GATEWAY", box["gateway"])],
        gateway_id=box["gateway"],
        config_revision=max(box["configs"]),
        technical_asset_id=box["asset"],
        occurred_at=when,
        name="溶氧探头",
    )
    return c.run(lambda tx: service.register(tx, body))


def store(c, box, revision, observed):
    device = box["configs"][revision]["config"]["devices"][0]
    event, at = str(uuid4()), int(observed.timestamp() * 1000)
    frozen = {
        "gateway_id": box["gateway"],
        "station_id": c.s.ids["a"],
        "node_id": "r142-" + box["gateway"],
        "config_epoch": 1,
        "config_revision": revision,
        "binding_revision": box["configs"][revision]["binding"],
        "asset_id": box["asset"],
        "point_id": box["point"],
        "channel_id": device["channels"][0]["channel_id"],
        "metric_code": DO,
        "unit": "mg/L",
        "value": 5.2,
        "quality": "GOOD",
        "calibration_state": "VERIFIED",
        "control_eligible": False,
        "source_type": "DEVICE",
        "interval_seconds": 1800,
    }
    c.sql(
        "INSERT INTO iot.channel_ingest(event_id,gateway_id,station_id,message_id,payload_hash,"
        "canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) "
        "VALUES(%s,%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',now())",
        (
            event,
            box["gateway"],
            c.s.ids["a"],
            event,
            "a" * 64,
            Jsonb(frozen),
            hashlib.sha256(event.encode()).hexdigest(),
            at,
            at,
        ),
    )


def attribution(c, box):
    """每条已入库读数归到谁：{读数: (是否归属, 塘, 基地, 实物, 通道实例)}。"""
    rows = c.sql(
        "SELECT e.event_id,e.observed_at_ms,farm.resolve_collection_source(e.gateway_id,1,v.revision,"
        "v.payload_hash::text,e.frozen->>'asset_id',e.frozen->>'channel_id',"
        "(e.frozen->>'binding_revision')::bigint,to_timestamp(e.observed_at_ms/1000.0),%s) AS a "
        "FROM iot.channel_ingest e JOIN iot.sensor_configuration_versions v ON v.gateway_id=e.gateway_id "
        "AND v.revision::text=e.frozen->>'config_revision' WHERE e.gateway_id=%s",
        (DO, box["gateway"]),
    )
    keys = ("resolution_state", "unit_id", "business_station_id", "physical_asset_id", "channel_instance_id")
    return {(r["observed_at_ms"], str(r["event_id"])): tuple(r["a"][key] for key in keys) for r in rows}


def curve(c, box, unit, start, end):
    items = c.run(
        lambda tx: tx.one(
            "SELECT farm.iot_unit_telemetry(%s,%s,%s,%s,false,%s,%s,500) AS v",
            (
                unit,
                DO,
                int(start.timestamp() * 1000),
                int(end.timestamp() * 1000),
                box["gateway"],
                "do-" + box["gateway"],
            ),
        )["v"]
    )
    return [(item["telemetry_id"], item["original"]["value_text"]) for item in items]


def removal(c, sensor, gateway, reason_code="BROKEN"):
    return c.command(m.SensorRemoval, [("SENSOR", sensor), ("GATEWAY", gateway)], reason_code=reason_code)


def remove(c, sensor, gateway, user=None):
    body = removal(c, sensor, gateway)
    return c.run(lambda tx: service.remove(tx, sensor, body), user=user)


def refused(callback, code, status=409):
    with pytest.raises(FarmError) as error:
        callback()
    assert (error.value.status, error.value.code) == (status, code)


@pytest.mark.parametrize("kind", ["registered", "planned", "calibrated", "moved"])
def test_past_readings_keep_their_owner_and_later_ones_have_none(collection_scene, kind):
    c = collection_scene
    now = datetime.now(UTC)
    day = timedelta(days=1)
    revisions = {1: (now - 10 * day, 1)}
    if kind == "calibrated":
        revisions[2] = (now - 5 * day, 2)  # 标定后绑定版本 +1
    box = add_box(c, revisions)
    if kind == "registered":
        c.deploy(box["gateway"], c.s.ids["ua"], now - 9 * day)
        sensor = register(c, box, now - 8 * day)["physical_asset_id"]
    else:
        sensor = plan(c, box, now - 9 * day, {r: max(at, now - 9 * day) for r, (at, _) in revisions.items()})
    if kind == "moved":
        c.deploy(box["gateway"], c.s.ids["ua2"], now - 3 * day)
    for hours in range(12, 11 * 24, 12):  # 含登记之前的
        observed = now - timedelta(hours=hours)
        store(c, box, 1, observed)  # 标定过的：-5 天以后这些是离线补传的旧版读数
        if kind == "calibrated" and observed >= now - 5 * day:
            store(c, box, 2, observed + timedelta(minutes=1))

    units = {c.s.ids["ua"], c.s.ids["ua2"]}
    before = attribution(c, box)
    curves = {unit: curve(c, box, unit, now - 12 * day, now) for unit in units}
    owned = [value for value in before.values() if value[0] == "RESOLVED"]
    assert owned and len(owned) < len(before)
    assert {value[1] for value in owned} == (units if kind == "moved" else {c.s.ids["ua"]})

    result = remove(c, sensor, box["gateway"])
    assert attribution(c, box) == before
    assert {unit: curve(c, box, unit, now - 12 * day, now) for unit in units} == curves
    removed_at = c.sql(
        "SELECT occurred_at,change_kind FROM farm.collection_changes WHERE change_id=%s",
        (result["change_id"],),
    )[0]
    assert removed_at["change_kind"] == "REMOVE"
    for minutes in (1, 600):
        store(c, box, max(revisions), removed_at["occurred_at"] + timedelta(minutes=minutes))
    later = {key: value for key, value in attribution(c, box).items() if key not in before}
    assert len(later) == 2 and all(value[:3] == ("UNPROVEN", None, None) for value in later.values())
    end = now + 2 * day
    assert {unit: curve(c, box, unit, now - 12 * day, end) for unit in units} == curves

    assert c.run(lambda tx: repo.current(tx, "SENSOR", sensor)) is None
    facts = c.run(lambda tx: device_facts.load(tx, [UUID(box["gateway"])]))
    assert facts.probes == {} and not facts.boxes[UUID(box["gateway"])].has_probe
    # 历史重算从最早可能变动的时刻开始
    starts = {
        "registered": removed_at["occurred_at"],
    }.get(kind, now - 9 * day)
    assert c.sql(
        "SELECT 1 FROM farm.history_projection_tasks WHERE gateway_id=%s AND since_ms=%s",
        (box["gateway"], int(starts.timestamp() * 1000)),
    )


def test_changes_before_a_removal_are_frozen_and_it_cannot_be_undone(collection_scene):
    c = collection_scene
    gateway = c.gateways[0]
    for box in c.gateways:
        c.deploy(box)
    registered = c.register(AT + timedelta(days=1))
    sensor = registered["physical_asset_id"]
    both = [("SENSOR", sensor), ("GATEWAY", gateway)]
    removed = remove(c, sensor, gateway)

    def correct(change, when):
        body = c.command(m.ChangeCorrection, both, occurred_at=when)
        return c.run(lambda tx: service.correct(tx, change, body))

    def void(change):
        body = c.command(m.ChangeVoid, both)
        return c.run(lambda tx: service.void(tx, change, body))

    def transfer():  # 倒填到取下之前
        body = c.command(
            m.SensorTransfer,
            [*both, ("GATEWAY", c.gateways[1])],
            target_gateway_id=c.gateways[1],
            target_bus_id="rs485-1",
            target_modbus_address=7,
            source_config_revision=1,
            target_config_revision=1,
            occurred_at=AT + timedelta(days=2),
        )
        return c.run(lambda tx: service.transfer(tx, sensor, body))

    def restore(when):
        body = c.command(
            m.SensorRegistration,
            both,
            physical_asset_id=sensor,
            gateway_id=gateway,
            config_revision=1,
            technical_asset_id=c.payloads[gateway]["config"]["devices"][0]["asset_id"],
            occurred_at=when,
        )
        return c.run(lambda tx: service.register(tx, body))

    frozen = "COLLECTION_PROBE_REMOVED"
    refused(lambda: correct(registered["change_id"], AT + timedelta(days=2)), frozen)
    refused(lambda: void(registered["change_id"]), frozen)
    refused(transfer, frozen)
    refused(lambda: restore(AT + timedelta(hours=1)), frozen)
    refused(lambda: remove(c, sensor, gateway), frozen)
    refused(lambda: void(removed["change_id"]), "VALIDATION_FAILED", 422)
    assert c.run(lambda tx: repo.current(tx, "SENSOR", sensor)) is None
    # 装回去是新的一段；这一段自己还能更正，但不能挪到取下之前
    again = restore(datetime.now(UTC))
    assert c.run(lambda tx: repo.current(tx, "SENSOR", sensor))["gateway_id"] == gateway
    refused(lambda: correct(again["change_id"], AT + timedelta(days=3)), frozen)


def test_unproven_installation_must_be_checked_first(collection_scene):
    c = collection_scene
    for gateway in c.gateways:
        c.deploy(gateway)
    registered = c.register()
    sensor = registered["physical_asset_id"]
    everything = [("SENSOR", sensor), *(("GATEWAY", gateway) for gateway in c.gateways)]
    body = c.command(
        m.SensorTransfer,
        everything,
        target_gateway_id=c.gateways[1],
        target_bus_id="rs485-1",
        target_modbus_address=7,
        source_config_revision=1,
        target_config_revision=1,
        occurred_at=AT + timedelta(days=1),
    )
    c.run(lambda tx: service.transfer(tx, sensor, body))
    undo = c.command(m.ChangeVoid, [("SENSOR", sensor), ("GATEWAY", c.gateways[0])])
    c.run(lambda tx: service.void(tx, registered["change_id"], undo))
    assert c.run(lambda tx: repo.current(tx, "SENSOR", sensor))["resolution_state"] == "UNPROVEN"
    refused(lambda: remove(c, sensor, c.gateways[1]), "COLLECTION_INSTALLATION_UNPROVEN")


def test_needs_the_probe_transfer_permission_and_replays_the_same_command(collection_scene):
    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway)
    sensor = c.register()["physical_asset_id"]
    body = removal(c, sensor, gateway)

    def send():
        return c.run(lambda tx: service.remove(tx, sensor, body))

    c.s.grant(c.s.ids["user"], "collection.transfer", False)
    refused(send, "SCOPE_FORBIDDEN", 403)
    c.s.grant(c.s.ids["user"], "collection.transfer", True)
    first, second = send(), send()
    assert second["replayed"] and not first["replayed"]
    assert second["change_id"] == str(first["change_id"])
    assert (
        c.sql(
            "SELECT count(*) AS n FROM farm.collection_changes WHERE change_kind='REMOVE' AND payload->>"
            "'physical_asset_id'=%s",
            (str(sensor),),
        )[0]["n"]
        == 1
    )


def test_water_alert_closes_with_the_last_probe_of_the_metric(collection_scene):
    c = collection_scene
    now = datetime.now(UTC)
    boxes = [add_box(c, {1: (now - timedelta(days=3), 1)}) for _ in range(3)]
    sensors = []
    for box in boxes:
        c.deploy(box["gateway"], c.s.ids["ua"], now - timedelta(days=2))
        sensors.append(register(c, box, now - timedelta(days=1))["physical_asset_id"])

    def alert(metric=DO):
        return c.sql(
            "INSERT INTO farm.alerts(organization_id,unit_id,station_id,kind,severity,metric_code,gateway_id)"
            " VALUES(%s,%s,%s,'WATER','WARNING',%s,%s) RETURNING alert_id",
            (c.s.ids["org"], c.s.ids["ua"], c.s.ids["a"], metric, boxes[0]["gateway"]),
        )[0]["alert_id"]

    def state(identifier):
        row = c.sql("SELECT condition,closed_reason FROM farm.alerts WHERE alert_id=%s", (identifier,))[0]
        return row["condition"], row["closed_reason"]

    oxygen, other = alert(), alert(41201)
    assert remove(c, sensors[0], boxes[0]["gateway"])["closed_water_alerts"] == 0
    assert state(oxygen) == ("ACTIVE", None)  # 塘里还有别的探头测溶氧
    body = c.command(m.GatewayRetirement, [("GATEWAY", boxes[2]["gateway"])], occurred_at=datetime.now(UTC))
    c.run(lambda tx: service.detach(tx, boxes[2]["gateway"], body))
    assert state(oxygen) == ("ACTIVE", None)
    assert remove(c, sensors[1], boxes[1]["gateway"])["closed_water_alerts"] == 1
    assert state(oxygen) == ("CLOSED", "PROBE_REMOVED") and state(other) == ("ACTIVE", None)
    note = c.sql("SELECT note FROM farm.alert_logs WHERE alert_id=%s AND kind='CLOSED'", (oxygen,))
    assert len(note) == 1 and note[0]["note"].startswith("探头已取下")

    # 盒子拆回：它带走的是这口塘最后一只测溶氧的探头
    last = add_box(c, {1: (now - timedelta(days=3), 1)})
    c.deploy(last["gateway"], c.s.ids["ua"], now - timedelta(days=2))
    register(c, last, now - timedelta(days=1))
    oxygen = alert()
    body = c.command(m.GatewayRetirement, [("GATEWAY", last["gateway"])], occurred_at=datetime.now(UTC))
    assert c.run(lambda tx: service.detach(tx, last["gateway"], body))["closed_water_alerts"] == 1
    assert state(oxygen) == ("CLOSED", "DEVICE_RETIRED")


def test_correction_cannot_drop_the_box_into_a_stopped_unit(collection_scene):
    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway, when=AT + timedelta(days=1))
    moved = c.deploy(gateway, c.s.ids["ua2"], AT + timedelta(days=2))
    c.sql("UPDATE farm.production_units SET status='INACTIVE' WHERE unit_id=%s", (c.s.ids["ua"],))
    body = c.command(m.ChangeCorrection, [("GATEWAY", gateway)], occurred_at=AT)
    refused(
        lambda: c.run(lambda tx: service.correct(tx, moved["change_id"], body)),
        "COLLECTION_TARGET_UNIT_INACTIVE",
    )
    assert c.run(lambda tx: repo.current(tx, "GATEWAY", gateway))["unit_id"] == c.s.ids["ua2"]


def fingerprints(s):
    """farm / iot / iam / admin_rpc 里全部函数（定义、属主、授权）和触发器，外加合同登记了授权的那张表。
    合同里的对象都在其中；本机测试库的合同表是空的，所以直接比全部。"""
    return dict(
        s.conn.execute(
            "SELECT p.oid::regprocedure::text,md5(pg_get_functiondef(p.oid)||p.proowner::regrole"
            "  ||coalesce(p.proacl::text,'')) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace"
            "  WHERE n.nspname IN('farm','iot','iam','admin_rpc') AND p.prokind='f'"
            " UNION ALL SELECT 'trigger:'||n.nspname||'.'||r.relname||'.'||t.tgname,"
            "  t.tgenabled::text||pg_get_triggerdef(t.oid) FROM pg_trigger t"
            "  JOIN pg_class r ON r.oid=t.tgrelid JOIN pg_namespace n ON n.oid=r.relnamespace"
            "  WHERE NOT t.tgisinternal AND n.nspname IN('farm','iot','iam','admin_rpc')"
            " UNION ALL SELECT 'table_acl:'||oid::regclass,relacl::text FROM pg_class"
            "  WHERE oid='iot.sensor_configuration_versions'::regclass"
        ).fetchall()
    )


def test_migration_leaves_contract_objects_alone_and_rolls_back(scene):
    s = scene
    # 别的用例提交过的取下记录不可改，只在本事务里拿掉（结束时回滚）
    s.conn.execute("SET LOCAL session_replication_role=replica")
    s.conn.execute("DELETE FROM farm.collection_changes WHERE change_kind='REMOVE'")
    s.conn.execute("SET LOCAL session_replication_role=origin")
    installed = fingerprints(s)
    run_file(s, DOWN)
    run_file(s, DOWN)
    old = fingerprints(s)
    for _ in range(2):  # 可重复执行
        s.conn.execute("DROP TABLE IF EXISTS _m142_contract")  # 正式执行时随提交消失
        run_file(s, UP)
    assert fingerprints(s) == installed
    assert all(old.values()) and {key: installed.get(key) for key in old} == old
    assert set(installed) - set(old) == {
        "farm.collection_probe_plan_span(uuid)",
        "farm._history_collection_remove_dirty()",
        "trigger:farm.collection_changes.history_collection_remove_dirty",
    }
    grants = s.conn.execute(
        "SELECT p.proowner::regrole::text,p.prosecdef,has_function_privilege('public',p.oid,'EXECUTE'),"
        "has_function_privilege('huahai_farm_runtime',p.oid,'EXECUTE') FROM pg_proc p WHERE p.oid IN("
        "'farm.collection_probe_plan_span(uuid)'::regprocedure,"
        "'farm._history_collection_remove_dirty()'::regprocedure) ORDER BY p.proname"
    ).fetchall()
    owner = "huahai_farm_iot_read_owner"
    assert grants == [(owner, True, False, False), (owner, True, False, True)]


def test_rollback_refuses_once_a_probe_was_removed(collection_scene, scene):
    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway)
    remove(c, c.register()["physical_asset_id"], gateway)
    with pytest.raises(psycopg.errors.RaiseException, match="142 rollback blocked"):
        run_file(scene, DOWN)
