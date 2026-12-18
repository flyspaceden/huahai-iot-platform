"""迁移 next/045：farm.koi_unit_telemetry 与 farm.iot_unit_telemetry(…, false, …) 逐段结果完全相同。

前提：本地专用测试库已执行 next/045。夹具在本地测试库新建一家独立公司（两个基地、两口塘、三个盒子），
数据只增不删，用例结束把公司改成 INACTIVE（不影响同库其他用例）。覆盖：
- 受管来源：盒子真实走“部署 → 登记探头 → 换到别塘 → 换回”（collection_service），部署前一段由显式测点绑定兜底；
- 显式测点绑定：绑定中途换塘、两塘同时绑定（不唯一，不归任何塘）、绑定空档、中途有了“计划落塘”登记；
- 导入清单（LEGACY_CONFIRMED）：清单内、截止时间之后、身份指纹不符三种；
- 读数质量非 GOOD、冻结身份与配置不符的读数、第二个配置版本、恰好落在段边界与登记时间点上的读数；
- 同一通道两个配置版本测点不同（两边同样报 SCREEN_SOURCE_IDENTITY_REQUIRED）、无数据、无权限、参数不合法。
"""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_collection_postgres import activate_synthetic_gateway
from test_farm_postgres import ROOT

from huahai_iot_farm import collection_models as models
from huahai_iot_farm import collection_repository as repository
from huahai_iot_farm import collection_service as service
from huahai_iot_farm.repository import PostgresFarmRepository

OLD = "SELECT farm.iot_unit_telemetry(%s,%s,%s,%s,false,%s,%s,%s) AS value"
NEW = "SELECT farm.koi_unit_telemetry(%s,%s,%s,%s,%s,%s,%s) AS value"
DAY = 86_400_000


def dsn(name):
    return (ROOT / ".local/farm-dev" / name).read_text().strip()


def owner():
    c = psycopg.connect(dsn("owner-dsn"), autocommit=True)
    assert c.info.dbname == "huahai_farm_local_20261015"
    return c


def ms(moment):
    return int(moment.timestamp() * 1000)


def gateway(c, ids, station, author, key, channel, revisions, *, devices=True, extra=()):
    """新建一个盒子：revisions = [(版本号, 测点, 创建时间)]，返回 (gateway_id, {版本: 配置})；devices=False 为空配置。"""
    gw = str(uuid4())
    c.execute(
        "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,serial_no,auth_status)"
        " VALUES(%s,%s,%s,%s,%s,'PENDING')",
        (gw, station, "KF-" + key + "-" + gw[:8], "kf-" + gw, "COLLECTION-SYNTHETIC-" + gw),
    )
    activate_synthetic_gateway(c, gw, author)
    configs = {}
    for revision, point, created in revisions:
        config = {
            "schema": "HH-CONFIG-v1",
            "revision": revision,
            "node_id": "kf-" + gw,
            "buses": [{"bus_id": "rs485-1", "kind": "MODBUS_RTU", "port": "UART1", "baudrate": 9600}],
            "devices": [
                {
                    "asset_id": "probe-" + gw,
                    "point_id": point,
                    "bus_id": "rs485-1",
                    "modbus_address": 3,
                    "enabled": True,
                    "channels": [
                        {"channel_id": cid, "channel_key": ckey, "binding_revision": 1, "enabled": True}
                        for cid, ckey, _, _ in [(channel, "do", 41206, "mg/L"), *extra]
                    ],
                    "template": {
                        "template_id": "synthetic-collection",
                        "version": 1,
                        "outputs": [
                            {"channel_key": ckey, "metric_code": code, "unit": unit}
                            for _, ckey, code, unit in [(channel, "do", 41206, "mg/L"), *extra]
                        ],
                    },
                }
            ]
            if devices
            else [],
        }
        raw = json.dumps(config, separators=(",", ":"), ensure_ascii=False)
        sha = hashlib.sha256(raw.encode()).hexdigest()
        c.execute(
            "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,"
            "canonical_payload,payload_hash,created_by,created_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
            (gw, revision, config["node_id"], station, raw, sha, author, created),
        )
        configs[revision] = {"config": config, "hash": sha}
    last = max(configs)
    c.execute(
        "INSERT INTO iot.sensor_configuration_state(gateway_id,desired_revision,reported_revision,reported_hash,"
        "sync_status) VALUES(%s,%s,%s,%s,'APPLIED')",
        (gw, last, last, configs[last]["hash"]),
    )
    return gw, configs


def store(c, gw, station, config, revision, when, value, *, quality="GOOD", channel=0, **override):
    device = config["devices"][0]
    frozen = {
        "gateway_id": gw,
        "station_id": station,
        "node_id": config["node_id"],
        "config_epoch": 1,
        "config_revision": revision,
        "binding_revision": 1,
        "asset_id": device["asset_id"],
        "point_id": device["point_id"],
        "channel_id": device["channels"][channel]["channel_id"],
        "metric_code": device["template"]["outputs"][channel]["metric_code"],
        "unit": device["template"]["outputs"][channel]["unit"],
        "value": value,
        "quality": quality,
        "calibration_state": "VERIFIED",
        "control_eligible": True,
        "source_type": "DEVICE",
        "interval_seconds": 1800,
        "metric_name": "溶解氧",
    }
    frozen.update(override)
    event, observed = str(uuid4()), ms(when)
    c.execute(
        "INSERT INTO iot.channel_ingest(event_id,gateway_id,station_id,message_id,payload_hash,"
        "canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) "
        "VALUES(%s,%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',now())",
        (
            event,
            gw,
            station,
            event,
            "a" * 64,
            Jsonb(frozen),
            hashlib.sha256((gw + event).encode()).hexdigest(),
            observed,
            observed,
        ),
    )
    return event


def series(c, gw, station, config, revision, start, end, step, **kw):
    at, events = start, []
    while at < end:
        events.append(
            store(c, gw, station, config, revision, at, round(5 + (len(events) % 17) / 10, 2), **kw)
        )
        at += step
    return events


@pytest.fixture(scope="module")
def scene():
    now = datetime.now(UTC).replace(microsecond=0)
    ids = {
        k: str(uuid4())
        for k in ["org", "user", "outsider", "a", "b", "ga", "gb", "ua", "ub", "uc", "ud", "author"]
        + ["forg", "fstation", "fgroup", "funit"]
    }
    try:
        with owner() as c:
            assert c.execute(
                "SELECT to_regprocedure('farm.koi_unit_telemetry(uuid,integer,bigint,bigint,uuid,text,integer)')"
            ).fetchone()[0], "本地测试库需先执行 next/045"
            c.execute(
                "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'锦鲤快速曲线等价测试')",
                (ids["org"],),
            )
            c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (ids["org"],))
            for key, role, scope in [
                ("user", "COMPANY_ADMIN", "ALL_COMPANY"),
                ("outsider", "FARMER", "SCOPED"),
            ]:
                c.execute(
                    "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'等价测试成员')",
                    (ids[key],),
                )
                c.execute(
                    "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) VALUES(%s,%s,%s,%s)",
                    (ids["org"], ids[key], role, scope),
                )
            for k in "ab":
                c.execute(
                    "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type)"
                    " VALUES(%s,%s,%s,%s,'AQUACULTURE')",
                    (ids[k], ids["org"], "KF-" + ids[k][:8], "等价测试基地" + k),
                )
                c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (ids[k],))
                c.execute(
                    "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone)"
                    " VALUES(%s,%s,'Asia/Shanghai')",
                    (ids[k], ids["org"]),
                )
                c.execute(
                    "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name)"
                    " VALUES(%s,%s,%s,'等价测试组')",
                    (ids["g" + k], ids["org"], ids[k]),
                )
                c.execute(
                    "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name)"
                    " VALUES(%s,%s,%s,%s,'POND',%s)",
                    (ids["u" + k], ids["org"], ids[k], ids["g" + k], "等价测试塘" + k),
                )
            c.execute(
                "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name)"
                " VALUES(%s,%s,%s,%s,'POND','等价测试塘c')",
                (ids["uc"], ids["org"], ids["a"], ids["ga"]),
            )
            c.execute(
                "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name)"
                " VALUES(%s,%s,%s,%s,'POND','等价测试塘d')",
                (ids["ud"], ids["org"], ids["a"], ids["ga"]),
            )
            c.execute(
                "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status)"
                " VALUES(%s,%s,'等价测试配置作者','$argon2id$synthetic-only','ACTIVE','NOT_ENROLLED')",
                (ids["author"], "koi-fast-" + ids["author"]),
            )
            points = {}
            for key in ["m", "l", "x1", "x2", "p", "t"]:
                points[key] = str(uuid4())
                c.execute(
                    "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,%s,%s)",
                    (points[key], ids["a"], "等价测试测点" + key, ids["author"]),
                )
            created = now - timedelta(days=20)
            # 受管盒子（基地 a）
            mgw, mconf = gateway(c, ids, ids["a"], ids["author"], "m", "kf-m-do", [(1, points["m"], created)])
            # 显式绑定盒子（基地 a）：第 2 版配置从 1.5 天前起用，测点不变
            lgw, lconf = gateway(
                c,
                ids,
                ids["a"],
                ids["author"],
                "l",
                "kf-l-do",
                [(1, points["l"], created), (2, points["l"], now - timedelta(days=1, hours=12))],
            )
            # 两个配置版本测点不同的盒子：时间范围跨两个版本时两边都报身份不唯一
            xgw, xconf = gateway(
                c,
                ids,
                ids["a"],
                ids["author"],
                "x",
                "kf-x-do",
                [(1, points["x1"], created), (2, points["x2"], now - timedelta(days=2))],
            )
            # 计划登记盒子：配置 −5d 创建；T0=−4d 计划落塘 a；T1=−2d 走 admin_rpc.pond_declare_configuration 登记（不部署、不安装）
            pgw, pconf = gateway(
                c,
                ids,
                ids["a"],
                ids["author"],
                "p",
                "kf-p-do",
                [(1, points["p"], now - timedelta(days=5))],
                extra=[("kf-p-ph", "ph", 41202, "pH")],
            )
            # 探头换盒子：t1 有探头，t2 空配置；探头 −3d 装到 t2
            t1gw, t1conf = gateway(
                c, ids, ids["a"], ids["author"], "t1", "kf-t1-do", [(1, points["t"], created)]
            )
            t2gw, _ = gateway(
                c, ids, ids["a"], ids["author"], "t2", "kf-t2-do", [(1, points["t"], created)], devices=False
            )
            bind = (
                "INSERT INTO farm.unit_point_bindings(organization_id,station_id,unit_id,point_id,valid_from,valid_until)"
                " VALUES(%s,%s,%s,%s,%s,%s)"
            )
            # 受管盒子部署前由显式绑定兜底
            c.execute(bind, (ids["org"], ids["a"], ids["ua"], points["m"], now - timedelta(days=10), None))
            # 显式绑定：塘 a [−7d,−4d)，空档 [−4d,−3d)，塘 c（同基地）从 −3d 起，塘 a 在 [−2d,−1d) 又同时绑定（不唯一）
            c.execute(
                bind,
                (
                    ids["org"],
                    ids["a"],
                    ids["ua"],
                    points["l"],
                    now - timedelta(days=7),
                    now - timedelta(days=4),
                ),
            )
            c.execute(bind, (ids["org"], ids["a"], ids["uc"], points["l"], now - timedelta(days=3), None))
            c.execute(
                bind,
                (
                    ids["org"],
                    ids["a"],
                    ids["ua"],
                    points["l"],
                    now - timedelta(days=2),
                    now - timedelta(days=1, microseconds=-123),
                ),
            )
            # 显式绑定盒子 −2.5d 起有“计划落塘 a”的登记（gateway_pond_targets）：之后的读数只归塘 a（塘 c 的绑定不再生效）
            c.execute(
                "INSERT INTO farm.gateway_pond_targets(organization_id,station_id,unit_id,gateway_id,recorded_at,recorded_by)"
                " VALUES(%s,%s,%s,%s,%s,%s)",
                (ids["org"], ids["a"], ids["ua"], lgw, now - timedelta(days=2, hours=12), ids["author"]),
            )
            c.execute(bind, (ids["org"], ids["a"], ids["ua"], points["x1"], now - timedelta(days=10), None))
            # 计划登记盒子：测点对塘 a 全程显式绑定；T0 计划落塘 a
            c.execute(bind, (ids["org"], ids["a"], ids["ud"], points["p"], now - timedelta(days=10), None))
            c.execute(
                "INSERT INTO farm.gateway_pond_targets(organization_id,station_id,unit_id,gateway_id,recorded_at,recorded_by)"
                " VALUES(%s,%s,%s,%s,%s,%s)",
                (ids["org"], ids["a"], ids["ud"], pgw, now - timedelta(days=4), ids["author"]),
            )
            c.execute(bind, (ids["org"], ids["a"], ids["ua"], points["x2"], now - timedelta(days=10), None))

            step = timedelta(minutes=30)
            m1 = mconf[1]["config"]
            series(c, mgw, ids["a"], m1, 1, now - timedelta(days=8), now, step)
            series(
                c,
                mgw,
                ids["a"],
                m1,
                1,
                now - timedelta(days=8, minutes=7),
                now,
                timedelta(hours=5),
                quality="SUSPECT",
            )
            # 冻结身份与配置不符：两边都不收
            series(
                c,
                mgw,
                ids["a"],
                m1,
                1,
                now - timedelta(days=8, minutes=11),
                now,
                timedelta(hours=7),
                node_id="other-node",
            )
            series(
                c,
                mgw,
                ids["a"],
                m1,
                1,
                now - timedelta(days=8, minutes=13),
                now,
                timedelta(hours=9),
                metric_code=41201,
            )
            series(
                c,
                mgw,
                ids["a"],
                m1,
                1,
                now - timedelta(days=8, minutes=17),
                now,
                timedelta(hours=11),
                config_epoch=0,
            )
            l1, l2 = lconf[1]["config"], lconf[2]["config"]
            series(c, lgw, ids["a"], l1, 1, now - timedelta(days=8), now - timedelta(days=1, hours=12), step)
            series(c, lgw, ids["a"], l2, 2, now - timedelta(days=1, hours=12), now, step)
            series(
                c,
                lgw,
                ids["a"],
                l1,
                1,
                now - timedelta(days=8, minutes=3),
                now,
                timedelta(hours=3),
                quality="BAD",
            )
            # 恰好落在绑定起止时间点与前后 1 毫秒
            for edge in [
                now - timedelta(days=7),
                now - timedelta(days=4),
                now - timedelta(days=3),
                now - timedelta(days=2),
            ]:
                for delta in (-1, 0, 1):
                    store(c, lgw, ids["a"], l1, 1, edge + timedelta(milliseconds=delta), 9.9)
            p1 = pconf[1]["config"]
            series(c, pgw, ids["a"], p1, 1, now - timedelta(days=6), now, step)
            series(c, pgw, ids["a"], p1, 1, now - timedelta(days=6), now, step, channel=1)
            for edge in [now - timedelta(days=5), now - timedelta(days=4), now - timedelta(days=2)]:
                for delta in (-1, 0, 1):
                    store(c, pgw, ids["a"], p1, 1, edge + timedelta(milliseconds=delta), 8.8)
            series(c, t1gw, ids["a"], t1conf[1]["config"], 1, now - timedelta(days=8), now, step)
            # 别家公司：一个盒子和它的读数（本公司塘 + 别家盒子号调用两边都应为空）
            c.execute(
                "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'锦鲤快速曲线等价测试别家')",
                (ids["forg"],),
            )
            c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (ids["forg"],))
            c.execute(
                "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type)"
                " VALUES(%s,%s,%s,'等价测试别家基地','AQUACULTURE')",
                (ids["fstation"], ids["forg"], "KF-" + ids["fstation"][:8]),
            )
            c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (ids["fstation"],))
            fgw, fconf = gateway(
                c, ids, ids["fstation"], ids["author"], "f", "kf-f-do", [(1, points["t"], created)]
            )
            series(c, fgw, ids["fstation"], fconf[1]["config"], 1, now - timedelta(days=2), now, step)
            x1, x2 = xconf[1]["config"], xconf[2]["config"]
            series(
                c, xgw, ids["a"], x1, 1, now - timedelta(days=5), now - timedelta(days=2), timedelta(hours=1)
            )
            series(c, xgw, ids["a"], x2, 2, now - timedelta(days=2), now, timedelta(hours=1))

            # 导入清单：只覆盖显式绑定盒子在空档 [−4d,−3d) 的读数（塘 a）
            gap = c.execute(
                "SELECT event_id,observed_at_ms FROM iot.channel_ingest WHERE gateway_id=%s AND observed_at_ms>=%s "
                "AND observed_at_ms<%s ORDER BY observed_at_ms",
                (lgw, ms(now - timedelta(days=4)), ms(now - timedelta(days=3))),
            ).fetchall()
            c.execute("SELECT set_config('farm.organization_id',%s,false)", (ids["org"],))
            manifest = str(uuid4())
            cutoff = now - timedelta(days=3, hours=8)
            c.execute(
                "INSERT INTO farm.legacy_pond_imports(manifest_id,organization_id,station_id,unit_id,cutoff_at,"
                "manifest_hash,manifest,imported_by_admin_id,reason,recorded_at) VALUES(%s,%s,%s,%s,%s,%s,'[]',%s,%s,now())",
                (
                    manifest,
                    ids["org"],
                    ids["a"],
                    ids["ua"],
                    cutoff,
                    hashlib.sha256(manifest.encode()).hexdigest(),
                    ids["author"],
                    "等价测试导入",
                ),
            )
            for n, (event, _) in enumerate(gap):
                identity = c.execute(
                    "SELECT farm.screen_pond_channel_identity(%s) AS v", (event,)
                ).fetchone()[0]
                text = c.execute("SELECT %s::jsonb::text", (Jsonb(identity),)).fetchone()[0]
                digest = (
                    hashlib.sha256(text.encode()).hexdigest() if n % 5 else "0" * 64
                )  # 每 5 条一条指纹不符
                c.execute(
                    "INSERT INTO farm.legacy_pond_import_items(manifest_id,organization_id,station_id,unit_id,kind,"
                    "resource_id,original_identity_hash,original_identity) VALUES(%s,%s,%s,%s,'CHANNEL_EVENT',%s,%s,%s)",
                    (manifest, ids["org"], ids["a"], ids["ua"], str(event), digest, Jsonb(identity)),
                )
            # 计划登记：admin_rpc.pond_declare_configuration 的登记主体（外层只多“后台会话读配置 + 后台账号看塘”两道闸，
            # 本地无后台会话，照 test_sensor_initialization_postgres 直接调用同一主体，配置快照由 owner 读出）
            declared = c.execute(
                "SELECT admin_rpc.pond_declare_configuration_snapshot(%s,%s,%s,%s,"
                "(SELECT to_jsonb(v) FROM iot.sensor_configuration_versions v WHERE gateway_id=%s AND revision=1))",
                (pgw, ids["ud"], ids["author"], now - timedelta(days=2), pgw),
            ).fetchone()[0]
            assert declared["declared_channels"] == 2, declared
            c.execute("SELECT set_config('farm.organization_id','',false)")

        repo = PostgresFarmRepository(lambda: psycopg.connect(dsn("runtime-dsn")))

        def run(callback):
            return repo.run(UUID(ids["user"]), UUID(ids["org"]), callback, platform_super_admin=True)

        def command(model, resources=None, **values):
            expected = run(lambda tx: repository.expected(tx, resources or {("GATEWAY", mgw)}))
            return model(client_command_id=uuid4(), reason="等价测试", expected=expected, **values)

        def deploy(unit, when, gw=None):
            gw = gw or mgw
            body = command(
                models.DeploymentMove, {("GATEWAY", gw)}, target_unit_id=ids[unit], occurred_at=when
            )
            with pytest.MonkeyPatch.context() as patch:  # 造以前的跨基地历史
                patch.setattr(service, "_require_same_base", lambda *_: None)
                run(lambda tx: service.deploy(tx, gw, body))

        deploy("ua", now - timedelta(days=6))
        body = command(
            models.SensorRegistration,
            gateway_id=mgw,
            config_revision=1,
            technical_asset_id=m1["devices"][0]["asset_id"],
            occurred_at=now - timedelta(days=6),
            name="等价测试探头",
        )
        run(lambda tx: service.register(tx, body))
        deploy("ub", now - timedelta(days=4))
        deploy("ua", now - timedelta(days=2))
        # 探头换盒子：t1、t2 都部署到塘 a，−6d 登记 t1 的探头，−3d 探头装到 t2，−1d t2 换到塘 b
        deploy("ua", now - timedelta(days=6), t1gw)
        deploy("ua", now - timedelta(days=6), t2gw)
        body = command(
            models.SensorRegistration,
            {("GATEWAY", t1gw)},
            gateway_id=t1gw,
            config_revision=1,
            technical_asset_id=t1conf[1]["config"]["devices"][0]["asset_id"],
            occurred_at=now - timedelta(days=6),
            name="等价测试换盒探头",
        )
        sensor = run(lambda tx: service.register(tx, body))["physical_asset_id"]
        body = command(
            models.SensorTransfer,
            {("SENSOR", str(sensor)), ("GATEWAY", t1gw), ("GATEWAY", t2gw)},
            target_gateway_id=t2gw,
            target_bus_id="rs485-1",
            target_modbus_address=7,
            source_config_revision=1,
            target_config_revision=1,
            occurred_at=now - timedelta(days=3),
        )
        run(lambda tx: service.transfer(tx, sensor, body))
        deploy("ub", now - timedelta(days=1), t2gw)
        yield {
            "ids": ids,
            "now": now,
            "m": (mgw, "kf-m-do"),
            "l": (lgw, "kf-l-do"),
            "x": (xgw, "kf-x-do"),
            "p": (pgw, "kf-p-do"),
            "t": (t1gw, "kf-t1-do"),
            "f": (fgw, "kf-f-do"),
            "run": run,
        }
    finally:
        with owner() as c:
            c.execute(
                "UPDATE iot.organizations SET status='INACTIVE' WHERE organization_id = ANY(%s::uuid[])",
                ([ids["org"], ids["forg"]],),
            )


def call(scene, sql, args, actor="user"):
    """runtime 账号、该公司上下文下调用；返回 ("ok", 结果) 或 ("error", 原因)。"""
    with psycopg.connect(dsn("runtime-dsn")) as c:
        c.execute(
            "SELECT set_config('farm.organization_id',%s,true),set_config('farm.actor_id',%s,true)",
            (scene["ids"]["org"], scene["ids"][actor]),
        )
        try:
            return "ok", c.execute(sql, args).fetchone()[0]
        except psycopg.errors.RaiseException as error:
            return "error", str(error).splitlines()[0]


def both(scene, unit, metric, since, until, source, buckets, actor="user"):
    gw, channel = scene[source] if isinstance(source, str) else source
    unit_id = scene["ids"].get(unit, unit)
    old = call(scene, OLD, (unit_id, metric, since, until, gw, channel, buckets), actor)
    new = call(scene, NEW, (unit_id, metric, since, until, gw, channel, buckets), actor)
    return old, new


def assert_same(old, new):
    assert old[0] == new[0], (old, new)
    if old[0] == "ok":
        assert len(old[1]) == len(new[1])
        for a, b in zip(old[1], new[1], strict=True):
            assert a == b
    else:
        assert old == new


# 受管盒子跨“部署前显式绑定 / 部署后受管”两段的范围，两边同样报来源身份不唯一（显式行没有实物探头号）
RANGES = [(8, 0), (7, 0), (3, 0), (1, 0), (4.5, 3.5), (6.2, 1.9), (2.5, 1.5), (0.5, 0), (8, 6.5), (7.5, 6)]


@pytest.mark.parametrize("source", ["m", "l"])
@pytest.mark.parametrize("unit", ["ua", "ub", "uc"])
def test_segments_identical_across_sources_and_boundaries(scene, source, unit):
    now, kinds = ms(scene["now"]), set()
    for start, end in RANGES:
        for buckets in (1, 7, 48, 120, 288, 500):
            for metric in (41206, None):
                old, new = both(
                    scene, unit, metric, now - int(start * DAY), now - int(end * DAY), source, buckets
                )
                assert_same(old, new)
                if old[0] == "ok":
                    kinds |= {row["collection_provenance"].get("basis") for row in old[1]}
    # 场景确实覆盖到了各来源
    expected = {
        ("m", "ua"): {"EXPLICIT_POINT_BINDING", "ACTUAL_DEPLOYMENT"},
        ("m", "ub"): {"ACTUAL_DEPLOYMENT"},
        ("l", "ua"): {"EXPLICIT_POINT_BINDING", "LEGACY_CONFIRMED"},
        ("l", "ub"): set(),  # 盒子在基地 a，显式绑定来源只认同基地的塘
        ("m", "uc"): set(),
        ("l", "uc"): {"EXPLICIT_POINT_BINDING"},
    }[(source, unit)]
    assert expected <= kinds, kinds


def test_quality_identity_mismatch_and_no_data(scene):
    now = ms(scene["now"])
    old, new = both(scene, "ua", 41206, now - int(5.9 * DAY), now, "m", 500)
    assert_same(old, new)
    qualities = {row["original"]["quality"] for row in old[1]}
    assert {"GOOD", "SUSPECT"} <= qualities
    # 无数据：范围在全部读数之前、或换了没有读数的通道
    assert_same(*both(scene, "ua", 41206, now - 30 * DAY, now - 25 * DAY, "m", 120))
    assert both(scene, "ua", 41206, now - 30 * DAY, now - 25 * DAY, "m", 120)[1] == ("ok", [])
    assert_same(*both(scene, "ua", 41206, now - DAY, now, (scene["m"][0], "kf-none"), 120))
    # 塘 b 在受管盒子回 a 之后没有读数
    assert_same(*both(scene, "ub", 41206, now - DAY, now, "m", 48))


def test_identity_conflict_raises_on_both(scene):
    now = ms(scene["now"])
    old, new = both(scene, "ua", 41206, now - 3 * DAY, now, "x", 48)
    assert old == new == ("error", "HUAI_REASON:SCREEN_SOURCE_IDENTITY_REQUIRED")
    for start, end in [(5, 2.5), (1.5, 0)]:
        assert_same(*both(scene, "ua", 41206, now - int(start * DAY), now - int(end * DAY), "x", 48))


def test_permission_and_validation_identical(scene):
    now = ms(scene["now"])
    old, new = both(scene, "ua", 41206, now - DAY, now, "l", 48, actor="outsider")
    assert old == new == ("error", "HUAI_REASON:RESOURCE_NOT_FOUND")
    assert both(scene, str(uuid4()), 41206, now - DAY, now, "l", 48)[0] == (
        "error",
        "HUAI_REASON:RESOURCE_NOT_FOUND",
    )
    for args in [
        (now - DAY, now, 0),
        (now - DAY, now, 501),
        (now, now - DAY, 48),
        (now - 32 * DAY, now, 48),
        (None, now, 48),
    ]:
        old, new = both(scene, "ua", 41206, args[0], args[1], "l", args[2])
        assert old == new == ("error", "HUAI_REASON:VALIDATION_FAILED")
    old, new = both(scene, "ua", 41206, now - DAY, now, (scene["l"][0], "bad channel!"), 48)
    assert old == new == ("error", "HUAI_REASON:VALIDATION_FAILED")
    # 不传盒子 / 通道时转调原函数
    old = call(scene, OLD, (scene["ids"]["ua"], 41206, now - DAY, now, None, None, 48))
    new = call(scene, NEW, (scene["ids"]["ua"], 41206, now - DAY, now, None, None, 48))
    assert_same(old, new)


def bases(result):
    return {row["collection_provenance"].get("basis") for row in result[1]}


def test_registered_plan_overrides_explicit_binding_from_registration_time(scene):
    """计划落塘 d（T0）+ 平台计划登记（T1）、不部署不安装、测点对塘 d 全程显式绑定：
    T1 起同一读数两条来源都成立，只算受管（REGISTERED_PLAN）；T1 之前是显式绑定。"""
    now = ms(scene["now"])
    t1 = now - 2 * DAY
    for since, until in [(t1, now), (t1, t1 + 1), (t1 - 1, t1), (now - 6 * DAY, t1), (now - 6 * DAY, t1 - 1)]:
        for buckets in (1, 48, 500):
            old, new = both(scene, "ud", 41206, since, until, "p", buckets)
            assert_same(old, new)
            assert old[0] == "ok" and old[1], (since - now, until - now, old)
            assert bases(old) == ({"REGISTERED_PLAN"} if since >= t1 else {"EXPLICIT_POINT_BINDING"})
    # 早于配置创建时间（−5d）的一段：显式绑定
    old, new = both(scene, "ud", 41206, now - 6 * DAY, now - 5 * DAY, "p", 48)
    assert_same(old, new)
    assert bases(old) == {"EXPLICIT_POINT_BINDING"}
    # 跨 T1：显式行没有实物探头号、受管行有，两边报同一个错
    for since, until in [(now - 3 * DAY, now - DAY), (t1 - 1, t1 + 1), (now - 6 * DAY, now)]:
        old, new = both(scene, "ud", 41206, since, until, "p", 48)
        assert old == new == ("error", "HUAI_REASON:SCREEN_SOURCE_IDENTITY_REQUIRED")
    # 别的塘：两边都为空
    assert_same(*both(scene, "uc", 41206, now - 6 * DAY, now, "p", 48))


def test_probe_moved_to_second_box(scene):
    now, kinds = ms(scene["now"]), set()
    for unit in ("ua", "ub"):
        for start, end in RANGES:
            for buckets in (7, 120):
                old, new = both(
                    scene, unit, 41206, now - int(start * DAY), now - int(end * DAY), "t", buckets
                )
                assert_same(old, new)
                if old[0] == "ok":
                    kinds |= bases(old)
        # 第二个盒子（空配置）上没有可用读数
        assert_same(*both(scene, unit, 41206, now - 7 * DAY, now, (scene["t"][0], "kf-t2-do"), 48))
    assert "ACTUAL_DEPLOYMENT" in kinds, kinds


def test_foreign_company_gateway_returns_empty(scene):
    now = ms(scene["now"])
    for unit in ("ua", "uc"):
        old, new = both(scene, unit, 41206, now - 2 * DAY, now, "f", 48)
        assert old == new == ("ok", [])


def test_migration_rerun_and_down_up(scene):
    signature = "farm.koi_unit_telemetry(uuid,integer,bigint,bigint,uuid,text,integer)"
    up = (ROOT / "sql/baseline/next/045_koi_fast_series.sql").read_text()
    down = (ROOT / "sql/baseline/next/rollback/045_koi_fast_series_down.sql").read_text()
    state = (
        "SELECT pg_get_functiondef(to_regprocedure(%s)),pg_get_userbyid(p.proowner),p.proacl::text,"
        "farm._history_contract_ok() FROM pg_proc p WHERE p.oid=to_regprocedure(%s)"
    )
    with owner() as c:
        before = c.execute(state, (signature, signature)).fetchone()
        contract = c.execute("SELECT farm._history_contract_ok()").fetchone()[0]
        try:
            c.execute(up)
            c.execute(up)
            assert c.execute(state, (signature, signature)).fetchone() == before
            c.execute(down)
            c.execute(down)
            assert c.execute("SELECT to_regprocedure(%s)", (signature,)).fetchone()[0] is None
            assert c.execute("SELECT farm._history_contract_ok()").fetchone()[0] == contract
        finally:
            c.execute(up)
        assert c.execute(state, (signature, signature)).fetchone() == before
        assert before[1] == "huahai_farm_iot_read_owner" and "huahai_farm_runtime=X" in before[2]
        assert "=X/" not in before[2].replace("huahai_farm_runtime=X/", "").replace(
            "huahai_farm_iot_read_owner=X/", ""
        )
        assert c.execute("SELECT farm._history_contract_ok()").fetchone()[0] == contract
    now = ms(scene["now"])
    assert_same(*both(scene, "ua", 41206, now - 7 * DAY, now - 4 * DAY, "l", 48))


def test_source_switching_notice_on_detail_and_board(scene, tmp_path):
    """来源切换（跨计划登记时间 T1 的范围报 SCREEN_SOURCE_IDENTITY_REQUIRED）：详情 200 + series_notice，看板追加 source_switching。"""
    from fastapi.testclient import TestClient
    from test_farm_postgres import PREFIX

    from huahai_iot_farm import create_farm_app, koi_board

    ids, now = scene["ids"], scene["now"]
    with owner() as c:
        c.execute("UPDATE iot.organizations SET business_type='KOI' WHERE organization_id=%s", (ids["org"],))
    try:
        app = create_farm_app(
            lambda: psycopg.connect(dsn("runtime-dsn")),
            private_storage_root=tmp_path,
            local_test_mode=True,
            local_profiles={"member": ids["user"]},
        )
        client = TestClient(app)
        token = client.post(PREFIX + "/auth/local-session", json={"profile": "member"}).json()["data"]
        client.headers["Authorization"] = "Bearer " + token["access_token"]
        token = client.post(PREFIX + "/auth/company-context", json={"organization_id": ids["org"]}).json()
        client.headers["Authorization"] = "Bearer " + token["data"]["access_token"]
        base = f"{PREFIX}/organizations/{ids['org']}/units/{ids['ud']}/koi"

        def detail(key, range_key):
            response = client.get(f"{base}/indicators/{key}", params={"range": range_key})
            assert response.status_code == 200, response.text
            return response.json()["data"]

        # 3 天范围跨 T1（−2d）：曲线取不到，给提示
        switching = detail("do", "3d")
        assert switching["series_notice"] == "探头来源切换中，这段时间的曲线暂不可用"
        assert switching["series"] == []
        # 1 天范围全在 T1 之后：正常
        normal = detail("do", "1d")
        assert normal["series_notice"] is None and normal["series"]
        assert detail("ph_swing", "1d")["series_notice"] is None
        board = client.get(f"{base}/board")
        assert board.status_code == 200, board.text
        assert all(n["key"] != "source_switching" for n in board.json()["data"]["notices"])
        # 看板的 24 小时序列跨 T1：把“现在”放到 T1 后 12 小时
        moment = now - timedelta(days=1, hours=12)
        data = scene["run"](lambda tx: koi_board.board(tx, ids["ud"], moment))
        assert {"key": "source_switching", "level": "INFO", "text": "探头来源切换中，部分曲线暂不可用"} in data[
            "notices"
        ]
        data = scene["run"](lambda tx: koi_board.board(tx, ids["ud"], now))
        assert all(n["key"] != "source_switching" for n in data["notices"])
    finally:
        with owner() as c:
            c.execute(
                "UPDATE iot.organizations SET business_type='AQUACULTURE' WHERE organization_id=%s", (ids["org"],)
            )
