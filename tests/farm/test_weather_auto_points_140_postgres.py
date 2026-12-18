"""迁移 140：加了气象探头，自动算作基地气象（weather_points.py）。

盒子设置直接写 iot.sensor_configuration_versions（触发器在这张表上），读数直接写 iot.channel_ingest。
前提：本机专用测试库（已执行到 next/140）。名称都是随机假值。"""

# ruff: noqa: F811 -- pytest 显式导入的受控fixture。

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from insurer_scene import ins, platform  # noqa: F401
from people_scene import owner, scene  # noqa: F401
from test_collection_postgres import activate_synthetic_gateway
from test_koi_fast_series_045_postgres import store
from weather_scene import weather_metrics  # noqa: F401

from huahai_iot.metrics import METRIC_REGISTRY
from huahai_iot_farm import alert_engine, alert_weather, weather_points

SQL = Path(__file__).resolve().parents[2] / "sql/baseline/next"
AIR = (41101, 41104)
# 容器里的时钟可能比本机慢一点，读数不能落在数据库的“将来”
LAG = timedelta(seconds=5)


def template(template_id):
    return {
        "template_id": template_id,
        "version": 1,
        "outputs": [
            {"channel_key": f"k{n}", "metric_code": code, "unit": METRIC_REGISTRY[code].unit}
            for n, code in enumerate(AIR)
        ],
    }


@pytest.fixture
def models():
    """平台名单里气象、土壤、水质各一个型号，另有一个不在名单里的气象型号。"""
    value = {use: f"t140-{use.lower()}-{uuid4().hex[:8]}" for use in ("WEATHER", "SOIL", "WATER", "OWN")}
    with owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")  # 只为造数：跳过草稿、发布人外键
        for use in ("WEATHER", "SOIL", "WATER"):
            c.execute(
                "INSERT INTO iot.sensor_template_platform(template_id,version,source_organization_id,"
                "manufacturer,model_name,protocol_type,canonical_template,template_hash,evidence_snapshot,"
                "sample_frames_snapshot,source_draft_id,published_by,published_at,display_name,use_kind,"
                "updated_by) VALUES(%s,1,gen_random_uuid(),'合成','合成','MODBUS_RTU',%s,%s,'{}','[]',"
                "gen_random_uuid(),gen_random_uuid(),now(),'合成型号',%s,gen_random_uuid())",
                (value[use], json.dumps(template(value[use])), "a" * 64, use),
            )
    yield value
    with owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "DELETE FROM iot.sensor_template_platform WHERE template_id=ANY(%s)", (list(value.values()),)
        )


class Box:
    def __init__(self, ins, models, station=None):
        self.ins, self.models, self.station = ins, models, str(station or ins.station)
        self.id, self.revision, self.devices = str(uuid4()), 0, {}
        self.node = "t140-" + self.id
        with platform() as c:
            c.execute(
                "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,serial_no,auth_status) "
                "VALUES(%s,%s,%s,%s,%s,'PENDING')",
                (self.id, self.station, "T140-" + self.id[:8], self.node, "COLLECTION-SYNTHETIC-" + self.id),
            )
            activate_synthetic_gateway(c, self.id, ins.admin)

    def probe(self, use="WEATHER", **changed):
        asset, point = "probe-" + uuid4().hex[:12], str(uuid4())
        with platform() as c:
            c.execute(
                "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,%s,%s)",
                (point, self.station, "合成测点" + point[:4], self.ins.admin),
            )
        self.devices[asset] = {
            "asset_id": asset,
            "point_id": point,
            "bus_id": "rs485-1",
            "modbus_address": len(self.devices) + 1,
            "enabled": True,
            "channels": [
                {"channel_id": f"{asset}-{n}", "channel_key": f"k{n}", "binding_revision": 1, "enabled": True}
                for n in range(len(AIR))
            ],
            "template": template(self.models[use]) | changed,
        }
        return SimpleNamespace(box=self, asset=asset, point=point)

    def save(self, before_140=False):
        """存一版设置，盒子已收到。before_140：触发器不跑，等于迁移之前就装着的。"""
        self.revision += 1
        config = {
            "schema": "HH-CONFIG-v1",
            "revision": self.revision,
            "node_id": self.node,
            "buses": [{"bus_id": "rs485-1", "kind": "MODBUS_RTU", "port": "UART1", "baudrate": 9600}],
            "devices": list(self.devices.values()),
        }
        raw = json.dumps(config, separators=(",", ":"), ensure_ascii=False)
        sha = hashlib.sha256(raw.encode()).hexdigest()
        with platform() as c:
            if before_140:
                c.execute("SET LOCAL session_replication_role=replica")
            c.execute(
                "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,"
                "canonical_payload,payload_hash,created_by) VALUES(%s,%s,%s,%s,%s,%s,%s)",
                (self.id, self.revision, self.node, self.station, raw, sha, self.ins.admin),
            )
            c.execute(
                "INSERT INTO iot.sensor_configuration_state(gateway_id,desired_revision,reported_revision,"
                "reported_hash,sync_status) VALUES(%s,%s,%s,%s,'APPLIED') ON CONFLICT(gateway_id) DO UPDATE "
                "SET desired_revision=excluded.desired_revision,reported_revision=excluded.reported_revision,"
                "reported_hash=excluded.reported_hash",
                (self.id, self.revision, self.revision, sha),
            )


def read(*probes):
    """每只探头来一条读数。"""
    with platform() as c:
        for p in probes:
            config = {"node_id": p.box.node, "devices": [p.box.devices[p.asset]]}
            store(c, p.box.id, p.box.station, config, p.box.revision, datetime.now(UTC) - LAG, "21.5")


def run(ins, operation):
    return ins.repository().run(UUID(ins.s.ids.people["超管"]), UUID(ins.org), operation)


def evaluate(ins):
    """用预警评价任务自己的系统身份跑一轮。"""
    with owner() as c:
        c.execute(
            "INSERT INTO farm.site_settings(organization_id,station_id,business_timezone,farm_enabled_at) "
            "VALUES(%s,%s,'Asia/Shanghai',now()) ON CONFLICT DO NOTHING",
            (ins.org, ins.station),
        )
    from people_scene import RUNTIME_DSN
    from psycopg import connect

    with connect(RUNTIME_DSN.read_text().strip()) as c:
        actor = c.execute("SELECT farm.ensure_runtime_task_actor(%s)", (ins.org,)).fetchone()[0]
    assert actor is not None
    return ins.repository().run(actor, UUID(ins.org), lambda tx: alert_engine.evaluate(tx))


def source(ins, station=None):
    with owner() as c:
        return c.execute(
            "SELECT * FROM farm.alert_weather_sources WHERE organization_id=%s AND station_id=%s",
            (ins.org, station or ins.station),
        ).fetchone()


def points(ins, station=None):
    row = source(ins, station)
    return [str(p) for p in row["observed_point_ids"]] if row else []


def state(probe):
    with owner() as c:
        row = c.execute(
            "SELECT state FROM farm.alert_weather_auto_points WHERE gateway_id=%s AND asset_id=%s",
            (probe.box.id, probe.asset),
        ).fetchone()
    return row and row["state"]


def choose(ins, chosen, **values):
    """人在“基地气象站”里勾选。"""
    row = source(ins)
    body = alert_weather.SourceSave(
        client_command_id=uuid4(),
        expected_version=row["version"] if row else 0,
        observed_point_ids=chosen,
        reason="人工选择",
        **values,
    )
    return run(ins, lambda tx: alert_weather.save(tx, UUID(ins.station), body, None))


def install(ins, models, count=1, **kw):
    box = Box(ins, models, **kw)
    probes = [box.probe() for _ in range(count)]
    box.save()
    return box, probes


def test_first_reading_adds_point_and_keeps_manual_choice(ins, models, weather_metrics):
    old = Box(ins, models)
    manual, untouched = old.probe(), old.probe()
    old.save(before_140=True)
    read(manual, untouched)
    choose(ins, [manual.point])
    with owner() as c:  # 已绑定预报来源和位置证明
        c.execute(
            "UPDATE farm.alert_weather_sources SET provider='TENCENT_LOCATION',location_proof='{\"a\":1}',"
            "station_snapshot='{\"b\":2}' WHERE organization_id=%s",
            (ins.org,),
        )
    new = old.probe()
    soil, water, own = old.probe("SOIL"), old.probe("WATER"), old.probe("OWN")
    other = old.probe(poll_seconds=7)  # 编号版本和平台的一样，内容是公司自己的
    old.save()
    assert (state(new), state(untouched), state(soil), state(water), state(own), state(other)) == (
        "PENDING", *[None] * 5,
    )
    evaluate(ins)
    assert points(ins) == [manual.point] and source(ins)["version"] == 1  # 还没来读数

    read(new, soil, water, own, manual, untouched)
    evaluate(ins)
    row = source(ins)
    assert points(ins) == [manual.point, new.point] and state(new) == "ADDED" and row["version"] == 2
    assert (row["provider"], row["location_proof"], row["station_snapshot"]) == (
        "TENCENT_LOCATION", {"a": 1}, {"b": 2},
    )
    evaluate(ins)
    old.save()  # 探头没变的新设置
    evaluate(ins)
    assert source(ins)["version"] == 2 and state(new) == "ADDED"


def test_full_source_is_left_alone_until_there_is_room(ins, models, weather_metrics):
    _, probes = install(ins, models, 31)
    read(*probes[:30])
    evaluate(ins)
    assert len(points(ins)) == 30 and source(ins)["version"] == 1
    read(probes[30])
    evaluate(ins)
    evaluate(ins)
    assert state(probes[30]) == "FULL" and source(ins)["version"] == 1
    choose(ins, points(ins)[1:])
    evaluate(ins)
    assert state(probes[30]) == "ADDED" and probes[30].point in points(ins) and len(points(ins)) == 30


def test_point_removed_by_person_does_not_come_back(ins, models, weather_metrics):
    box, (kept, removed) = install(ins, models, 2)
    read(kept, removed)
    evaluate(ins)
    assert set(points(ins)) == {kept.point, removed.point}
    choose(ins, [kept.point])
    evaluate(ins)
    box.save()
    read(kept, removed)
    evaluate(ins)
    assert points(ins) == [kept.point] and state(removed) == "DISMISSED"


def gone(ins, probe):
    """取下、换走时 Task 12 的调用；先补上实物探头和通道的对应关系。操作的人没有气象来源的权限。"""
    physical = uuid4()
    with owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "INSERT INTO farm.sensor_channel_instances(organization_id,physical_asset_id,gateway_id,"
            "technical_asset_id,point_id,channel_id,binding_revision,config_revision,metric_code,channel_key,"
            "semantic,created_by) VALUES(%s,%s,%s,%s,%s,%s,1,1,41101,'k0','{}',%s)",
            (ins.org, physical, probe.box.id, probe.asset, probe.point, probe.asset + "-0",
             ins.s.ids.people["超管"]),
        )
    if "设备员" not in ins.s.ids.people:
        ins.s.person("设备员", "FARMER", scope_mode="ALL_COMPANY")

    def operation(tx):
        assert alert_weather.PERMISSION not in tx.permissions()
        weather_points.probe_gone(tx, probe.box.id, physical)

    ins.repository().run(UUID(ins.s.ids.people["设备员"]), UUID(ins.org), operation)


def test_removed_or_moved_probe_leaves_and_new_point_joins(ins, models, weather_metrics):
    box, (removed, moved, manual) = install(ins, models, 3)
    read(manual)
    choose(ins, [manual.point])
    read(removed, moved)
    evaluate(ins)
    assert points(ins)[0] == manual.point and len(points(ins)) == 3

    version = source(ins)["version"]
    for probe in (removed, moved):
        gone(ins, probe)
    assert state(moved) == "ENDING"
    assert source(ins)["version"] == version
    other, (arrived,) = install(ins, models)
    read(arrived)
    evaluate(ins)
    assert points(ins) == [manual.point, arrived.point] and source(ins)["version"] == version + 1
    assert (state(removed), state(moved), state(arrived)) == ("ENDED", "ENDED", "ADDED")


def test_save_while_probe_is_not_selectable_does_not_dismiss_it(ins, models, weather_metrics):
    """页面只能带上可选的测点：刚收到新设置还没读数、离线超过 7 天的，保存时会掉出去。"""
    box, (waiting,) = install(ins, models)
    offline_box, (offline,) = install(ins, models)
    _, (other,) = install(ins, models)
    read(waiting, offline, other)
    evaluate(ins)
    assert len(points(ins)) == 3
    box.save()  # 新设置，还没按它来读数
    with platform() as c:  # 离线 8 天
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "UPDATE iot.channel_ingest SET observed_at_ms=observed_at_ms-8*86400000::bigint "
            "WHERE gateway_id=%s",
            (offline_box.id,),
        )
    choose(ins, [other.point])
    evaluate(ins)
    assert (state(waiting), state(offline)) == ("PENDING", "PENDING") and points(ins) == [other.point]
    read(waiting, offline)
    evaluate(ins)
    assert set(points(ins)) == {waiting.point, offline.point, other.point}


def test_probe_deleted_from_settings_leaves_unless_point_still_used(ins, models, weather_metrics):
    box, (deleted, moved, kept, back) = install(ins, models, 4)
    read(deleted, moved, kept, back)
    evaluate(ins)
    assert len(points(ins)) == 4
    target = Box(ins, models)  # 换盒：新盒子先存，旧盒子后存，测点没变
    target.devices[moved.asset] = box.devices[moved.asset]
    target.save()
    returning = box.devices.pop(back.asset)
    del box.devices[deleted.asset], box.devices[moved.asset]
    box.save()
    assert state(deleted) == "ENDING"
    box.devices[back.asset] = returning  # 还没处理就又装回来
    box.save()
    evaluate(ins)
    assert set(points(ins)) == {moved.point, kept.point, back.point}
    arrived = SimpleNamespace(box=target, asset=moved.asset)
    assert (state(deleted), state(arrived), state(back)) == ("ENDED", "ADDED", "ADDED")


def test_gone_probe_leaves_even_if_chosen_by_person(ins, models, weather_metrics):
    box = Box(ins, models)
    taken, deleted, stays = box.probe("OWN"), box.probe("OWN"), box.probe("OWN")
    box.save(before_140=True)
    read(taken, deleted, stays)
    choose(ins, [taken.point, deleted.point, stays.point])
    evaluate(ins)
    assert source(ins)["version"] == 1
    gone(ins, taken)
    evaluate(ins)
    assert points(ins) == [deleted.point, stays.point]
    del box.devices[deleted.asset]
    box.save()
    evaluate(ins)
    assert points(ins) == [stays.point]


def test_all_probes_removed_reads_as_not_configured(ins, models, weather_metrics):
    _, (probe,) = install(ins, models)
    read(probe)
    evaluate(ins)
    show = lambda: run(ins, lambda tx: alert_weather.sources(tx, UUID(ins.station)))  # noqa: E731
    assert show()["state"] == "CONFIGURED"
    gone(ins, probe)
    evaluate(ins)
    assert points(ins) == [] and show()["state"] == "CONFIGURATION_REQUIRED"


def test_one_broken_base_does_not_stop_others(ins, models, weather_metrics):
    west = ins.s.ids.west
    _, (here,) = install(ins, models)
    _, (there,) = install(ins, models, station=west)
    read(here, there)
    with owner() as c:  # 东平基地的来源缺审计记录，写不进去
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "INSERT INTO farm.alert_weather_sources(organization_id,station_id,version,observed_point_ids,"
            "location_proof,station_snapshot,record_id,updated_by) "
            "VALUES(%s,%s,1,'{}','{}','{}',gen_random_uuid(),gen_random_uuid())",
            (ins.org, ins.station),
        )
    evaluate(ins)
    assert points(ins, west) == [there.point] and state(there) == "ADDED"
    assert points(ins) == [] and state(here) == "PENDING"


def test_up_down_up():
    def run_file(c, path):
        lines = path.read_text().splitlines()
        c.execute("\n".join(line for line in lines if line not in ("BEGIN;", "COMMIT;")))

    up, down = SQL / "140_weather_auto_points.sql", SQL / "rollback/140_weather_auto_points_down.sql"
    grants = "SELECT relacl::text AS a FROM pg_class WHERE oid='iot.sensor_configuration_versions'::regclass"
    with owner() as c:
        before = c.execute(grants).fetchone()
        for path in (up, down, down, up):
            c.execute("DROP TABLE IF EXISTS pg_temp._m140_contract")
            run_file(c, path)
            there = c.execute("SELECT to_regclass('farm.alert_weather_auto_points') AS t").fetchone()["t"]
            assert (there is not None) == (path is up)
        assert c.execute(grants).fetchone() == before
        c.rollback()
