"""基地气象站测试帮手（四期“数据约定 E”，Task 3 建，Task 4、6、10 复用）。

- weather_station(scene_or_ins, *, station=None)：在基地（默认东平基地）建一个合成气象盒子（气温 41101、
  风速 41104、雨量 41117、二氧化碳 41107 各一路），
  把它的测点配成这个基地的气象站（写 farm.alert_weather_sources）。
- weather_rows(scene_or_ins, code, values, *, station=None)：按 [(几分钟前, 值文本)]
  给这个基地的气象盒子灌读数，灌法照二期 test_station_weather_098_postgres /
  test_field_base_end_to_end_postgres（直接写 iot.channel_ingest）。
- weather_metrics：pytest 夹具，这几项要在平台指标目录里登记过才收（本机测试库可能是空表），
  缺哪个补哪个，用例结束删掉自己补的（照 test_field_base_end_to_end_postgres.weather_metrics）。
scene_or_ins 可以是 insurer_scene 的 ins，也可以是 people_scene 的 scene（取 .s 或本身）。
数据提交进本机测试库（每次一家新公司），名称都是随机假值。"""

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from people_scene import owner
from test_koi_fast_series_045_postgres import gateway, store

from huahai_iot.metrics import METRIC_REGISTRY

# 气象站几项：气温、风速、雨量（累计值）、二氧化碳
CODES = (41101, 41104, 41117, 41107)


def _scene(scene_or_ins):
    return getattr(scene_or_ins, "s", scene_or_ins)


@pytest.fixture
def weather_metrics():
    added = []
    with owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        for code in CODES:
            if c.execute("SELECT 1 FROM iot.metric_definitions WHERE code=%s", (code,)).fetchone():
                continue
            metric = METRIC_REGISTRY[code]
            version = c.execute(
                "INSERT INTO iot.metric_definition_versions(code,version_no,direction_domain,name,unit,"
                "value_type,registry_status,protocol_version,source_document_ref,snapshot_hash,status,"
                "approved_at,effective_at) VALUES(%s,1,'STATION_REPORT',%s,%s,'NUMBER','ACTIVE','v2.1',"
                "'pre-004 runtime snapshot; requires source reconciliation',%s,'EFFECTIVE',now(),now()) "
                "RETURNING version_id",
                (code, metric.name, metric.unit, hashlib.sha256(f"p4-weather-{code}".encode()).hexdigest()),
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


def weather_station(scene_or_ins, *, station=None) -> None:
    """建合成气象盒子并配成基地气象站；盒子记在 scene.ids.weather[基地]，供 weather_rows 灌读数。"""
    from insurer_scene import platform

    s = _scene(scene_or_ins)
    station = str(station or s.ids.east)
    admin = s.ids.platform_admin
    now = datetime.now(UTC).replace(microsecond=0)
    point = str(uuid4())
    with platform() as c:
        c.execute(
            "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) "
            "VALUES(%s,%s,'气象站',%s)",
            (point, station, admin),
        )
        gw, configs = gateway(
            c,
            None,
            station,
            admin,
            "w" + uuid4().hex[:6],
            "do-" + point[:8],
            [(1, point, now - timedelta(days=3))],
            extra=[(f"w{code}-{point[:8]}", f"w{code}", code, METRIC_REGISTRY[code].unit) for code in CODES],
        )
        c.execute("SET LOCAL session_replication_role=replica")  # 只为造数：跳过修订记录外键
        c.execute(
            "INSERT INTO farm.alert_weather_sources(organization_id,station_id,version,observed_point_ids,"
            "location_proof,station_snapshot,record_id,updated_by) "
            "VALUES(%s,%s,1,%s::uuid[],'{}','{}',gen_random_uuid(),gen_random_uuid())",
            (str(s.ids.org), station, [point]),
        )
        c.execute("SET LOCAL session_replication_role=origin")
    if not hasattr(s.ids, "weather"):
        s.ids.weather = {}
    s.ids.weather[station] = (gw, configs[1]["config"])


def weather_rows(scene_or_ins, code: int, values: list[tuple[int, str]], *, station=None) -> None:
    """给基地气象盒子灌读数：values = [(几分钟前, 值文本)]。雨量是累计值（照探头实际上报）。"""
    from insurer_scene import platform

    s = _scene(scene_or_ins)
    station = str(station or s.ids.east)
    gw, config = s.ids.weather[station]
    channel = CODES.index(code) + 1  # 第 0 路是 gateway() 自带的溶解氧，不写读数
    now = datetime.now(UTC).replace(microsecond=0)
    with platform() as c:
        for minutes_ago, value in values:
            store(
                c, gw, station, config, 1, now - timedelta(minutes=minutes_ago), value,
                channel=channel, metric_name=METRIC_REGISTRY[code].name,
            )
