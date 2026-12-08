"""保险查看地块（地块底座第 2 期 Task 6）：土壤读数、设备、作物、基地气象站实测、保险首页。

真实 HTTP + 本机专用测试库（已执行 097、098）。土壤读数照 test_insurer_monitor_postgres 的造法
（合成盒子 + 测点显式绑定 + 直接写 iot.channel_ingest），气象站照 test_weather_observed_postgres。"""

import pytest
from field_scene import make_field, soil_probe
from insurer_scene import grant, ins, scene  # noqa: F401
from people_scene import PREFIX, data
from test_weather_observed_postgres import _weather_station

from huahai_iot_farm import insurer_insight
from huahai_iot_farm.repository import FarmError


def find_unit(home, unit_id):
    return next(u for g in home["groups"] for u in g["units"] if str(u["unit_id"]) == str(unit_id))


@pytest.fixture
def weather_station(ins):  # noqa: F811
    """东平基地配上气象站：气温 23.4（2 分钟前）。"""
    _weather_station(ins.s, ins.station, "23.4")


def test_field_readings_devices_and_series(ins):  # noqa: F811
    field = make_field(ins, crop="lychee")
    soil_probe(ins, field, {41302: "24.6", 41301: "21.3", 41307: "88"})  # 41307 是探头换算的氮
    grant(ins, [str(field)], ["PROFILE", "READINGS", "DEVICES"])
    base = f"{PREFIX}/insurer/units/{field}"
    items = data(ins.client.get(base + "/readings"))["items"]
    assert [i["metric_code"] for i in items] == [41302, 41301]  # 没有 41307，按土壤四项的顺序
    profile = data(ins.client.get(base))
    assert profile["crop"] == {"code": "lychee", "name": "荔枝"} and profile["species"] == ["荔枝"]
    devices = data(ins.client.get(base + "/devices"))["items"]
    assert devices[0]["status"] == "NORMAL"
    assert all(p["metric_name"] != "速效氮" for d in devices for p in d["probes"])  # 没有 41307 那一路
    assert len(devices[0]["probes"]) == 2
    params = {"channel_key": items[0]["channel_key"], "range": "24h"}
    series = data(ins.client.get(base + "/readings/series", params=params))
    assert series["points"]


def test_field_without_grant_or_category_gets_nothing(ins):  # noqa: F811
    field = make_field(ins)
    soil_probe(ins, field, {41302: "24.6"})
    assert ins.client.get(f"{PREFIX}/insurer/units/{field}/readings").status_code == 404  # 没授权
    grant(ins, [str(field)], ["PROFILE"])
    for path in ("/readings", "/devices", "/weather"):
        assert ins.client.get(f"{PREFIX}/insurer/units/{field}{path}").status_code == 404  # 没开这一类
    assert data(ins.client.get(f"{PREFIX}/insurer/units/{field}"))["crop"] is None  # 没填作物
    grant(ins, [str(field)], ["PROFILE", "READINGS", "ALERTS", "AI", "RECORDS", "DOCUMENTS"])
    base = f"{PREFIX}/insurer/units/{field}"
    assert data(ins.client.get(base + "/alerts"))["available"] is True  # 第 4 期起地块有土壤预警
    documents = data(ins.client.get(base + "/documents"))  # 土壤氮磷钾第 3 期起地块也有报告和检测资料
    assert documents == {"available": True, "reports": [], "lab_documents": []}


def test_weather_carries_station_observed_values(ins, weather_station):  # noqa: F811
    grant(ins, [ins.pond_a], ["PROFILE", "WEATHER"])
    observed = data(ins.client.get(f"{PREFIX}/insurer/units/{ins.pond_a}/weather"))["observed"]
    assert observed["configured"] is True and observed["items"][0]["code"] == "air_temp"
    # 替身事务里按被看单元的公司取到真实读数（farm.company() 在保险查看里解析正确）
    assert (observed["items"][0]["value_text"], observed["items"][0]["state"]) == ("23.4", "AVAILABLE")


def test_weather_observed_error_keeps_forecast(ins, monkeypatch):  # noqa: F811
    def broken(tx, station_id, **_):
        raise FarmError("RESOURCE_NOT_FOUND", "没有找到", 404)

    monkeypatch.setattr(insurer_insight.weather_observed, "read", broken)
    grant(ins, [ins.pond_a], ["PROFILE", "WEATHER"])
    body = data(ins.client.get(f"{PREFIX}/insurer/units/{ins.pond_a}/weather"))
    assert body["observed"] == {"configured": True, "items": [], "error": True}
    assert "forecast" in body and body["current"]


def test_home_shows_field_readings_and_offline(ins):  # noqa: F811
    field = make_field(ins)
    soil_probe(ins, field, {41302: "24.6"}, minutes_ago=7 * 60)
    soil_probe(ins, field, {41307: "88"})  # 换算的氮刚有读数，也不能让地块算在线
    grant(ins, [str(field)], ["PROFILE", "READINGS", "DEVICES", "ALERTS"])
    home = data(ins.client.get(f"{PREFIX}/insurer/home"))
    unit = find_unit(home, field)
    assert unit["readings"][0]["metric_code"] == 41302 and unit["offline"] is True
    assert unit["status"] == "OFFLINE" and home["stats"]["alerting"] == 0  # 地块没有预警
    # 41307 很久以前、41302 刚有读数：不算离线（换算的氮磷钾不计）
    other = make_field(ins, name="荔枝二区")
    soil_probe(ins, other, {41307: "88"}, minutes_ago=7 * 60)
    soil_probe(ins, other, {41302: "24.6"})
    grant(ins, [str(field), str(other)], ["PROFILE", "READINGS", "DEVICES", "ALERTS"])
    assert find_unit(data(ins.client.get(f"{PREFIX}/insurer/home")), other)["offline"] is False
