"""保险查看：档案扩充、当前读数、读数曲线、设备状态（第 2 期 Task 2）。

前提：本地专用测试库（已执行 070–074、next/045）。读数的造法照 test_koi_fast_series_045_postgres：
合成盒子 + 测点显式绑定到塘 + 直接写 iot.channel_ingest。"""

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from insurer_scene import grant, ins, platform, scene  # noqa: F401
from people_scene import PREFIX, command, data, error
from test_koi_fast_series_045_postgres import gateway, store

from huahai_iot_farm import insurer_monitor

READING_KEYS = {"channel_key", "metric_code", "metric_name", "unit", "value_text", "observed_at", "probe_name"}
PROFILE_KEYS = {
    "unit_id", "name", "code", "unit_type", "area_value", "area_unit", "station", "organization",
    "categories", "valid_until", "status", "species", "geometry",
}


def _probe(ins, unit, key, ages_minutes):  # noqa: F811
    """一个合成盒子（一路溶解氧），测点显式绑定到 unit，按 ages_minutes（几分钟前）写读数。"""
    now = datetime.now(UTC).replace(microsecond=0)
    with platform() as c:
        point = str(uuid4())
        c.execute(
            "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,%s,%s)",
            (point, ins.station, "保险测点" + key, ins.admin),
        )
        gw, configs = gateway(
            c, None, ins.station, ins.admin, key, "ins-" + key + "-do", [(1, point, now - timedelta(days=3))]
        )
        c.execute(
            "INSERT INTO farm.unit_point_bindings(organization_id,station_id,unit_id,point_id,valid_from)"
            " VALUES(%s,%s,%s,%s,%s)",
            (ins.org, ins.station, unit, point, now - timedelta(days=2)),
        )
        for age in ages_minutes:
            store(c, gw, ins.station, configs[1]["config"], 1, now - timedelta(minutes=age), 6.5)
    return gw


@pytest.fixture
def probes(ins):  # noqa: F811
    # pond_a：近一天每 30 分钟一条，最新 10 分钟前；pond_b：一条
    _probe(ins, ins.pond_a, "a" + uuid4().hex[:6], range(10, 24 * 60, 30))
    _probe(ins, ins.pond_b, "b" + uuid4().hex[:6], [20])


def _readings(client, unit):
    return data(client.get(f"{PREFIX}/insurer/units/{unit}/readings"))


def test_profile_adds_species_and_geometry(ins):  # noqa: F811
    species = str(uuid4())
    with platform() as c:
        c.execute(
            "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone) "
            "VALUES(%s,%s,'Asia/Shanghai') ON CONFLICT DO NOTHING",
            (ins.station, ins.org),
        )
        c.execute(
            "INSERT INTO farm.species(species_id,organization_id,category,name,code,quantity_unit) "
            "VALUES(%s,%s,'AQUACULTURE','南美白对虾',%s,'尾')",
            (species, ins.org, "shrimp-" + species[:6]),
        )
        creator = c.execute(
            "SELECT user_id FROM farm.company_permission_owners WHERE organization_id=%s", (ins.org,)
        ).fetchone()[0]
        for version, system in ((1, "WGS84"), (2, "GCJ02")):
            c.execute(
                "INSERT INTO farm.unit_geometry_versions(organization_id,unit_id,version,shape,coordinate_system,"
                "source,valid_from,created_by) VALUES(%s,%s,%s,%s,%s,'MANUAL',now(),%s)",
                (ins.org, ins.pond_a, version, json.dumps({"type": "Point", "coordinates": [113, version]}),
                 system, creator),
            )
    data(
        ins.farm.post(
            ins.s.path("/production/events"),
            json=command(event_type="STOCK", occurred_at=datetime.now(UTC).isoformat(), unit_id=ins.pond_a,
                         species_id=species, count="100", cycle_id=str(uuid4())),
        ),
        201,
    )
    grant(ins, [ins.pond_a], ["PROFILE"])
    profile = data(ins.client.get(f"{PREFIX}/insurer/units/{ins.pond_a}"))
    assert set(profile) == PROFILE_KEYS
    assert profile["species"] == ["南美白对虾"]
    assert profile["status"] == "ACTIVE"
    assert profile["geometry"] == {"shape": {"type": "Point", "coordinates": [113, 2]}, "coordinate_system": "GCJ02"}
    # 没有塘期、没有地理范围的塘
    grant(ins, [ins.pond_b], ["PROFILE"])
    other = data(ins.client.get(f"{PREFIX}/insurer/units/{ins.pond_b}"))
    assert other["species"] == [] and other["geometry"] is None


def test_readings_are_whitelisted(ins, probes):  # noqa: F811
    grant(ins, [ins.pond_a], ["PROFILE", "READINGS", "DEVICES", "WEATHER"])
    response = ins.client.get(f"{PREFIX}/insurer/units/{ins.pond_a}/readings")
    body = data(response)
    assert body["available"] is True and len(body["items"]) == 1
    for item in body["items"]:
        assert set(item) == READING_KEYS
    item = body["items"][0]
    assert item["metric_code"] == 41206 and item["value_text"] == "6.5" and item["probe_name"]
    for word in ("modbus", "config_revision", "gateway_code"):
        assert word not in response.text
    # 盒子没起名：设备名不回落成盒子编码
    devices = ins.client.get(f"{PREFIX}/insurer/units/{ins.pond_a}/devices")
    assert data(devices)["items"][0]["name"] == "盒子1" and "KF-" not in devices.text


def test_series_needs_channel_of_this_unit(ins, probes):  # noqa: F811
    grant(ins, [ins.pond_a, ins.pond_b], ["PROFILE", "READINGS", "DEVICES", "WEATHER"])
    key_a = _readings(ins.client, ins.pond_a)["items"][0]["channel_key"]
    key_b = _readings(ins.client, ins.pond_b)["items"][0]["channel_key"]
    url = f"{PREFIX}/insurer/units/{ins.pond_a}/readings/series"
    body = data(ins.client.get(url, params={"channel_key": key_a, "range": "24h"}))
    assert body["range"] == "24h" and body["points"]
    assert all(set(point) == {"t", "v"} for point in body["points"])
    assert error(ins.client.get(url, params={"channel_key": key_b, "range": "24h"}), 404) == "RESOURCE_NOT_FOUND"
    assert error(ins.client.get(url, params={"channel_key": key_a, "range": "30d"}), 422) == "VALIDATION_FAILED"


def test_devices_status_follows_last_data(ins):  # noqa: F811
    now = datetime.now(UTC)

    def one(age):
        rows = [{"gateway_id": "g1", "gateway_name": "一号盒子", "probe_name": "溶解氧探头",
                 "metric_name": "溶解氧", "observed_at": (now - age).isoformat()}]
        return insurer_monitor.device_items(rows, now)[0]

    fresh = one(timedelta(minutes=10))
    assert (fresh["name"], fresh["status"], fresh["status_label"]) == ("一号盒子", "NORMAL", "正常")
    assert fresh["probes"][0]["status"] == "NORMAL"
    assert one(timedelta(hours=2))["status"] == "DELAYED"
    stale = one(timedelta(hours=7))
    assert (stale["status"], stale["status_label"]) == ("OFFLINE", "离线")


def test_category_gate_and_non_pond(ins, probes):  # noqa: F811
    grant(ins, [ins.pond_a], ["PROFILE"])
    base = f"{PREFIX}/insurer/units/{ins.pond_a}"
    for path in ("/readings", "/devices"):
        assert error(ins.client.get(base + path), 404) == "RESOURCE_NOT_FOUND"
    assert error(ins.client.get(base + "/readings/series", params={"channel_key": "x~y", "range": "24h"}),
                 404) == "RESOURCE_NOT_FOUND"
    # 地块授权 BASIC：读数和设备可用（地块底座第 2 期），还没有读数时是空列表；
    # 其它类型（COOP）读数和设备仍不可用、空内容
    with platform() as c:
        group = c.execute(
            "SELECT group_id FROM farm.production_units WHERE unit_id=%s", (ins.pond_a,)
        ).fetchone()[0]
        plot, coop = (
            c.execute(
                "INSERT INTO farm.production_units(organization_id,station_id,group_id,unit_type,name) "
                "VALUES(%s,%s,%s,%s,%s) RETURNING unit_id",
                (ins.org, ins.station, group, unit_type, name),
            ).fetchone()[0]
            for unit_type, name in (("FIELD", "一号地块"), ("COOP", "一号棚舍"))
        )
    grant(ins, [str(plot), str(coop)], ["PROFILE", "READINGS", "DEVICES", "WEATHER"])
    assert _readings(ins.client, plot) == {"available": True, "items": []}
    assert data(ins.client.get(f"{PREFIX}/insurer/units/{plot}/devices")) == {"available": True, "items": []}
    assert _readings(ins.client, coop) == {"available": False, "items": []}
    assert data(ins.client.get(f"{PREFIX}/insurer/units/{coop}/devices")) == {"available": False, "items": []}


def test_series_with_changed_probe_is_empty_not_500(ins):  # noqa: F811
    # 同一“盒子+通道”在 7 天窗口内换过测点（两个配置版本测点不同）：曲线函数报 SCREEN_SOURCE_IDENTITY_REQUIRED
    now = datetime.now(UTC).replace(microsecond=0)
    key = "x" + uuid4().hex[:6]
    with platform() as c:
        points = [str(uuid4()), str(uuid4())]
        for point in points:
            c.execute(
                "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,%s,%s)",
                (point, ins.station, "换探头测点" + point[:4], ins.admin),
            )
            c.execute(
                "INSERT INTO farm.unit_point_bindings(organization_id,station_id,unit_id,point_id,valid_from)"
                " VALUES(%s,%s,%s,%s,%s)",
                (ins.org, ins.station, ins.pond_a, point, now - timedelta(days=5)),
            )
        gw, configs = gateway(
            c, None, ins.station, ins.admin, key, "ins-" + key + "-do",
            [(1, points[0], now - timedelta(days=4)), (2, points[1], now - timedelta(days=1))],
        )
        store(c, gw, ins.station, configs[1]["config"], 1, now - timedelta(days=2), 6.1)
        store(c, gw, ins.station, configs[2]["config"], 2, now - timedelta(minutes=10), 6.2)
    grant(ins, [ins.pond_a], ["PROFILE", "READINGS", "DEVICES", "WEATHER"])
    channel = _readings(ins.client, ins.pond_a)["items"][0]["channel_key"]
    url = f"{PREFIX}/insurer/units/{ins.pond_a}/readings/series"
    body = data(ins.client.get(url, params={"channel_key": channel, "range": "7d"}))
    assert body == {"range": "7d", "points": []}
    # 保存点回滚后同一事务仍可用：24 小时内只有新测点，曲线照常有点
    assert data(ins.client.get(url, params={"channel_key": channel, "range": "24h"}))["points"]
