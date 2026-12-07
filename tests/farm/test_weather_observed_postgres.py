"""基地气象站实测（二期 Task 4）：只有地块的基地配了气象站后，公司成员经真实 HTTP 读到气温；
没有天气权限的人 403。

前提：本地专用测试库（已执行 097、098）。读数的造法照 test_station_weather_098_postgres：
合成盒子 + 直接写 iot.channel_ingest；名称、手机号都是随机假值。"""

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from field_scene import make_field
from insurer_scene import platform
from people_scene import data, error, new_phone, owner, scene  # noqa: F401
from test_koi_fast_series_045_postgres import gateway, store


def _metric_41101(c):
    """本机测试库的指标目录可能是空表：补上气温（replica 跳过触发器，同 098 的测试）。"""
    if c.execute("SELECT 1 FROM iot.metric_definitions WHERE code=41101").fetchone():
        return
    c.execute("SET LOCAL session_replication_role=replica")
    version = c.execute(
        "INSERT INTO iot.metric_definition_versions(code,version_no,direction_domain,name,unit,"
        "value_type,registry_status,protocol_version,source_document_ref,snapshot_hash,status,"
        "approved_at,effective_at) VALUES(41101,1,'STATION_REPORT','空气温度','℃','NUMBER','ACTIVE','v2.1',"
        "'pre-004 runtime snapshot; requires source reconciliation',%s,'EFFECTIVE',now(),now()) "
        "RETURNING version_id",
        (hashlib.sha256(b"t4-41101").hexdigest(),),
    ).fetchone()[0]
    c.execute(
        "INSERT INTO iot.metric_definitions(code,name,unit,value_type,registry_status,current_version_id) "
        "VALUES(41101,'空气温度','℃','NUMBER','ACTIVE',%s)",
        (version,),
    )
    c.execute("SET LOCAL session_replication_role=origin")


def _field_only_station(s):
    """在 scene 公司里新建一个只有一块地块的基地，返回 (station, field)。"""
    station = uuid4()
    with owner() as c:
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,%s,'南岭基地','AQUACULTURE')",
            (station, s.ids.org, "T4-" + station.hex[:12]),
        )
        c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
        c.execute(
            "INSERT INTO farm.management_groups(organization_id,station_id,name) VALUES(%s,%s,'南岭一组')",
            (s.ids.org, station),
        )
    return str(station), make_field(s, station=str(station))


def _weather_station(s, station, value):
    """合成气象盒子：气温一条（2 分钟前），并把这个测点配成基地气象站。"""
    now = datetime.now(UTC).replace(microsecond=0)
    point = str(uuid4())
    with platform() as c:
        _metric_41101(c)
        c.execute(
            "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) "
            "VALUES(%s,%s,'气象站',%s)",
            (point, station, s.ids.platform_admin),
        )
        gw, configs = gateway(
            c,
            None,
            station,
            s.ids.platform_admin,
            "w" + uuid4().hex[:6],
            "do-" + point[:8],
            [(1, point, now - timedelta(days=3))],
            extra=[("air-" + point[:8], "air", 41101, "℃")],
        )
        store(c, gw, station, configs[1]["config"], 1, now - timedelta(minutes=2), value, channel=1)
        c.execute("SET LOCAL session_replication_role=replica")  # 只为造数：跳过修订记录外键
        c.execute(
            "INSERT INTO farm.alert_weather_sources(organization_id,station_id,version,observed_point_ids,"
            "location_proof,station_snapshot,record_id,updated_by) "
            "VALUES(%s,%s,1,%s::uuid[],'{}','{}',gen_random_uuid(),gen_random_uuid())",
            (s.ids.org, station, [point]),
        )


def test_field_only_station_weather_observed(scene):  # noqa: F811
    s = scene
    station, field = _field_only_station(s)
    path = s.path(f"/stations/{station}/weather-observed")
    s.person("南岭养殖员", "FARMER", phone=new_phone(), scopes=[("unit", field)])
    member = s.client("南岭养殖员")  # 范围只有这一块地块

    before = data(member.get(path))
    assert before == {"configured": False, "station_name": "南岭基地", "items": []}

    _weather_station(s, station, "23.4")
    body = data(member.get(path))
    assert body["configured"] is True and len(body["items"]) == 7
    air = body["items"][0]
    assert (air["code"], air["value_text"], air["state"]) == ("air_temp", "23.4", "AVAILABLE")

    s.person("南岭养殖员二", "FARMER", phone=new_phone(), scopes=[("unit", field)])
    with owner() as c:
        c.execute(
            "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,"
            "allowed,updated_by) VALUES(%s,%s,'iot.weather.read',false,%s)",
            (s.ids.org, s.ids.members["南岭养殖员二"], s.ids.people["南岭养殖员二"]),
        )
    assert error(s.client("南岭养殖员二").get(path), 403)
