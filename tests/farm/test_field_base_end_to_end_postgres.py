"""地块底座第 2 期贯通测试（Task 11）：只有地块的基地，从建地块到保险人员看见地块。

走真实 HTTP（公司接口、保险接口）+ 本机专用测试库（farm-at-080 + 097、098、099 已提交）：
只有地块的基地 → 公司接口建地块、存作物 → 平台函数给地块登记盒子 → 灌土壤四项和气象七项读数 →
配基地气象站测点 → 只管这块地的成员看首页概览（土壤四项）和气象实测（七项有值）→
保险人员授权后能读地块的读数、设备、气象实测，收回授权后全部 404 → 东平基地塘口的各接口结果和之前一样。
读数的造法照 test_insurer_monitor_postgres / test_weather_observed_postgres
（合成盒子 + 直接写 iot.channel_ingest）。
公司名、人名、手机号都是每次随机的假值。"""

import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from field_scene import soil_probe
from insurer_scene import ALL, grant, ins, leave_admin, platform, revoke, scene  # noqa: F401
from people_scene import PREFIX, RUNTIME_DSN, command, data, new_phone, owner
from test_insurer_monitor_postgres import _probe
from test_koi_fast_series_045_postgres import gateway, store

from huahai_iot.metrics import METRIC_REGISTRY
from huahai_iot_admin.function_permissions import PERMISSION_CATALOG

# 气象七项加二氧化碳：(项, 指标, 最新值)；雨量另造累计值
WEATHER = {41101: "23.4", 41102: "81", 41103: "1006.2", 41104: "2.4", 41105: "12000", 41115: "135"}
WEATHER[41107] = "757"
RAIN = 41117
SOIL = {41302: "24.6", 41301: "21.3", 41303: "0.42", 41304: "6.3"}
DEVICE_ACTIONS = ("gateway.read", "gateway.create", "sensor.read", "sensor.create", "telemetry.read")
# 比较塘口结果前去掉的“随时间变”的键
MOVING = {"freshness_seconds", "generated_at", "expires_at", "age_seconds", "last_seen_at", "updated_at"}


@pytest.fixture(autouse=True)
def weather_metrics():
    """气象七项要在平台指标目录里登记过才收（线上早已登记，本机测试库可能是空表）。
    缺哪个补哪个（照 test_ai_report_end_to_end_postgres），用例结束删掉自己补的。"""
    added = []
    with owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        for code in [*WEATHER, RAIN]:
            if c.execute("SELECT 1 FROM iot.metric_definitions WHERE code=%s", (code,)).fetchone():
                continue
            metric = METRIC_REGISTRY[code]
            version = c.execute(
                "INSERT INTO iot.metric_definition_versions(code,version_no,direction_domain,name,unit,"
                "value_type,registry_status,protocol_version,source_document_ref,snapshot_hash,status,"
                "approved_at,effective_at) VALUES(%s,1,'STATION_REPORT',%s,%s,'NUMBER','ACTIVE','v2.1',"
                "'pre-004 runtime snapshot; requires source reconciliation',%s,'EFFECTIVE',now(),now()) "
                "RETURNING version_id",
                (code, metric.name, metric.unit, hashlib.sha256(f"fb-e2e-{code}".encode()).hexdigest()),
            ).fetchone()["version_id"]
            c.execute(
                "INSERT INTO iot.metric_definitions(code,name,unit,value_type,registry_status,"
                "current_version_id) VALUES(%s,%s,%s,'NUMBER','ACTIVE',%s)",
                (code, metric.name, metric.unit, version),
            )
            added.append(code)
        c.execute("SET LOCAL session_replication_role=origin")
    yield
    if added:
        with owner() as c:
            c.execute("SET LOCAL session_replication_role=replica")
            c.execute("DELETE FROM iot.metric_definition_versions WHERE code=ANY(%s)", (added,))
            c.execute("SET LOCAL session_replication_role=origin")
            c.execute("DELETE FROM iot.metric_definitions WHERE code=ANY(%s)", (added,))


def field_only_station(ins):  # noqa: F811
    """在这家公司里新建一个只有塘组、没有任何单元的基地，返回 (station, group)。"""
    station = uuid4()
    with owner() as c:
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,%s,'南岭基地','AQUACULTURE')",
            (station, ins.org, "FB11-" + station.hex[:12]),
        )
        c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
        group = c.execute(
            "INSERT INTO farm.management_groups(organization_id,station_id,name) VALUES(%s,%s,'南岭一组') "
            "RETURNING group_id",
            (ins.org, station),
        ).fetchone()["group_id"]
    return str(station), str(group)


def register_box(ins, station, unit):  # noqa: F811
    """以平台超管身份走一遍后台“给塘口 / 地块登记盒子”的函数（097 放开到地块），返回登记结果。"""
    with platform() as c:  # 照 test_field_097_postgres：属主连接 + 本事务的设备登记授权
        added = platform_permissions(c)
        for action in DEVICE_ACTIONS:
            c.execute(
                "INSERT INTO iam.request_capabilities(backend_pid,transaction_id,action,actor_id,session_id) "
                "VALUES(pg_backend_pid(),txid_current(),%s,%s,%s)",
                (action, ins.admin, ins.admin_session),
            )
        options = c.execute("SELECT admin_rpc.pond_options(%s,'gateway.create')", (station,)).fetchone()[0]
        made = c.execute(
            "SELECT admin_rpc.gateway_onboarding_create_for_pond(%s,%s,'地块盒子','',%s,%s,%s)",
            (station, unit, "SN-FB11-" + uuid4().hex[:8], uuid4().hex * 2, str(uuid4())),
        ).fetchone()[0]
        leave_admin(c)
        drop_permissions(c, added)
    return options, made


def platform_permissions(c):
    """本地测试库可能只有表结构、没有功能权限目录：本事务给平台超管角色补齐（照 test_field_097_postgres 的
    _platform_admin），返回本事务新加的行，登记完删掉，不留在库里。"""
    permissions = []
    for item in PERMISSION_CATALOG:
        resource, _, action = item["code"].partition(":")
        row = c.execute(
            "INSERT INTO iam.permissions(permission_code,resource,action,risk_level,maker_checker_required) "
            "VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING permission_id",
            (item["code"], resource, action or "access", item["risk_level"], item["maker_checker_required"]),
        ).fetchone()
        if row:
            permissions.append(row[0])
    links = c.execute(
        "INSERT INTO iam.role_permissions(role_id,permission_id) SELECT r.role_id,p.permission_id "
        "FROM iam.roles r,iam.permissions p WHERE r.role_code='PLATFORM_SUPER_ADMIN' ON CONFLICT DO NOTHING "
        "RETURNING role_id,permission_id"
    ).fetchall()
    return permissions, links


def drop_permissions(c, added):
    permissions, links = added
    for link in links:
        c.execute("DELETE FROM iam.role_permissions WHERE role_id=%s AND permission_id=%s", link)
    if permissions:
        c.execute("DELETE FROM iam.permissions WHERE permission_id=ANY(%s)", (permissions,))


def weather_station(ins, station):  # noqa: F811
    """合成气象盒子：除雨量外各一条 2 分钟前的读数；雨量近 24 小时每 30 分钟一条累计值（共 3.0 mm），
    再把这个测点配成基地气象站。"""
    now = datetime.now(UTC).replace(microsecond=0)
    point = str(uuid4())
    codes = [*WEATHER, RAIN]
    with platform() as c:
        c.execute(
            "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) "
            "VALUES(%s,%s,'气象站',%s)",
            (point, station, ins.admin),
        )
        gw, configs = gateway(
            c,
            None,
            station,
            ins.admin,
            "w" + uuid4().hex[:6],
            "do-" + point[:8],
            [(1, point, now - timedelta(days=3))],
            extra=[(f"w{code}-{point[:8]}", f"w{code}", code, METRIC_REGISTRY[code].unit) for code in codes],
        )
        config = configs[1]["config"]
        for index, code in enumerate(WEATHER, start=1):
            store(
                c,
                gw,
                station,
                config,
                1,
                now - timedelta(minutes=2),
                WEATHER[code],
                channel=index,
                metric_name=METRIC_REGISTRY[code].name,
            )
        rain_channel = len(codes)
        total = 0.0
        for n in range(47, -1, -1):  # 23.5 小时前到刚才，每 30 分钟一条
            if n in (30, 20, 10):
                total += 1.0
            store(
                c,
                gw,
                station,
                config,
                1,
                now - timedelta(minutes=30 * n + 1),
                f"{100 + total:.1f}",
                channel=rain_channel,
                metric_name="雨量",
            )
        c.execute("SET LOCAL session_replication_role=replica")  # 只为造数：跳过修订记录外键
        c.execute(
            "INSERT INTO farm.alert_weather_sources(organization_id,station_id,version,observed_point_ids,"
            "location_proof,station_snapshot,record_id,updated_by) "
            "VALUES(%s,%s,1,%s::uuid[],'{}','{}',gen_random_uuid(),gen_random_uuid())",
            (ins.org, station, [point]),
        )
        c.execute("SET LOCAL session_replication_role=origin")


def steady(value):
    """去掉随时间变化的键，便于前后比较。"""
    if isinstance(value, dict):
        return {k: steady(v) for k, v in value.items() if k not in MOVING}
    if isinstance(value, list):
        return [steady(v) for v in value]
    return value


def overview_unit(client, org, unit, **params):
    body = data(client.get(f"{PREFIX}/organizations/{org}/overview", params=params))
    return next(u for u in body["units"]["items"] if str(u["unit_id"]) == str(unit))


def pond_views(ins):  # noqa: F811
    """东平 1 号塘在保险接口和公司首页上的全部结果（去掉随时间变的键）。"""
    base = f"{PREFIX}/insurer/units/{ins.pond_a}"
    home = data(ins.client.get(f"{PREFIX}/insurer/home"))
    return steady(
        {
            "profile": data(ins.client.get(base)),
            "readings": data(ins.client.get(base + "/readings")),
            "devices": data(ins.client.get(base + "/devices")),
            "weather": data(ins.client.get(base + "/weather")),
            "documents": data(ins.client.get(base + "/documents")),
            "alerts": data(ins.client.get(base + "/alerts")),
            "home": next(u for g in home["groups"] for u in g["units"] if str(u["unit_id"]) == ins.pond_a),
            "overview": overview_unit(ins.farm, ins.org, ins.pond_a, station_id=ins.station),
        }
    )


def test_field_only_station_from_field_to_insurer(ins):  # noqa: F811
    from huahai_iot_admin.farm_read import FarmIotReader

    # 首页概览的读数只在服务装了 IoT 读取器时出现（线上 API 进程都装了）
    ins.app.state.farm_service.iot_reader = FarmIotReader(
        lambda: psycopg.connect(RUNTIME_DSN.read_text().strip())
    )
    # 东平塘口：一个溶解氧盒子 + 全部九类授权，先记下现在的样子
    _probe(ins, ins.pond_a, "p" + uuid4().hex[:6], range(10, 6 * 60, 30))
    pond_grant = grant(ins, [ins.pond_a], ALL)
    before = pond_views(ins)

    # 1) 只有地块的基地：公司接口建地块、存作物
    station, group = field_only_station(ins)
    units = f"{PREFIX}/organizations/{ins.org}/units"
    field = data(
        ins.farm.post(
            units,
            json=command(
                group_id=group,
                unit_type="FIELD",
                name="荔枝一区",
                area_value="12",
                area_unit="亩",
            ),
        ),
        201,
    )["unit_id"]
    crops = data(ins.farm.get(f"{PREFIX}/organizations/{ins.org}/crops"))["items"]
    assert {"code": "lychee", "name": "荔枝"} in crops
    profile = data(
        ins.farm.put(
            f"{units}/{field}/field-profile",
            json=command(
                expected_version=0,
                crop_code="lychee",
                soil_texture="LOAM",
                field_capacity_pct="32.5",
            ),
        )
    )
    assert (profile["crop_name"], profile["version"]) == ("荔枝", 1)

    # 2) 平台函数给地块登记盒子：只有地块的基地列得出这块地，登记成功
    options, made = register_box(ins, station, field)
    assert [(i["unit_id"], i["unit_type"]) for i in options["items"]] == [(field, "FIELD")]
    assert made["unit_id"] == field

    # 3) 灌土壤四项（外加探头换算的氮 41307，不能显示）和气象七项，配气象站测点
    soil_probe(SimpleNamespace(station=station, admin=ins.admin, org=ins.org), field, {**SOIL, 41307: "88"})
    weather_station(ins, station)

    # 4) 只管这块地的成员：首页概览里地块是土壤四项，没有预警；气象实测七项和二氧化碳都有值
    ins.s.person("南岭种植员", "FARMER", phone=new_phone(), scopes=[("unit", field)])
    member = ins.s.client("南岭种植员")
    card = overview_unit(member, ins.org, field)
    assert card["unit_type"] == "FIELD" and "alerts" not in card
    assert card["telemetry"]["state"] == "AVAILABLE", card["telemetry"]
    assert [(r["metric_code"], r["value_text"]) for r in card["telemetry"]["items"]] == list(SOIL.items())
    observed = data(member.get(f"{PREFIX}/organizations/{ins.org}/stations/{station}/weather-observed"))
    assert observed["configured"] is True and observed["station_name"] == "南岭基地"
    items = {i["code"]: i for i in observed["items"]}
    assert len(items) == 8 and all(i["value_text"] is not None for i in items.values()), items
    assert (items["air_temp"]["value_text"], items["air_temp"]["state"]) == ("23.4", "AVAILABLE")
    assert (items["rain_24h"]["label"], items["rain_24h"]["value_text"]) == ("近 24 小时雨量", "3.0")
    assert items["wind_dir"]["value_text"] == "东南"
    assert (items["co2"]["value_text"], items["co2"]["unit"]) == ("757", "ppm")

    # 5) 保险人员：没授权时拿不到；授权后读数、设备、作物、气象实测都在；首页地块没有预警、离线是真假值
    base = f"{PREFIX}/insurer/units/{field}"
    paths = ("", "/readings", "/devices", "/weather")
    assert all(ins.client.get(base + p).status_code == 404 for p in paths)
    field_grant = grant(ins, [field], ["PROFILE", "READINGS", "DEVICES", "WEATHER", "ALERTS"])
    assert data(ins.client.get(base))["crop"] == {"code": "lychee", "name": "荔枝"}
    readings = data(ins.client.get(base + "/readings"))["items"]
    assert [(r["metric_code"], r["value_text"]) for r in readings] == list(SOIL.items())
    devices = data(ins.client.get(base + "/devices"))["items"]
    probes = [p for d in devices for p in d["probes"]]
    assert len(probes) == 4 and all(p["metric_name"] != "速效氮" for p in probes)
    weather = data(ins.client.get(base + "/weather"))["observed"]
    assert weather["configured"] is True
    # 保险侧仍是固定七项，没有公司侧多出的二氧化碳
    assert [(i["code"], i["value_text"]) for i in weather["items"]] == [
        (i["code"], i["value_text"]) for i in observed["items"] if i["code"] != "co2"
    ]
    home = data(ins.client.get(f"{PREFIX}/insurer/home"))
    unit = next(u for g in home["groups"] for u in g["units"] if str(u["unit_id"]) == field)
    assert unit["offline"] is False and unit["status"] != "ALERTING"
    assert [r["metric_code"] for r in unit["readings"]] == list(SOIL)

    # 6) 收回授权后，地块的每个接口都 404
    revoke(ins, field_grant)
    assert all(ins.client.get(base + p).status_code == 404 for p in paths)
    home = data(ins.client.get(f"{PREFIX}/insurer/home"))
    assert all(str(u["unit_id"]) != field for g in home["groups"] for u in g["units"])

    # 7) 东平塘口的各接口结果和之前一样（东平基地里再放一块有土壤读数的地块也不影响）
    east_field = data(
        ins.farm.post(
            units,
            json=command(
                group_id=east_group(ins),
                unit_type="FIELD",
                name="东平菜地",
            ),
        ),
        201,
    )["unit_id"]
    soil_probe(ins, east_field, SOIL)
    assert pond_views(ins) == before
    revoke(ins, pond_grant)


def east_group(ins):  # noqa: F811
    with owner() as c:
        return str(
            c.execute(
                "SELECT group_id FROM farm.management_groups WHERE station_id=%s ORDER BY created_at LIMIT 1",
                (ins.station,),
            ).fetchone()["group_id"]
        )
