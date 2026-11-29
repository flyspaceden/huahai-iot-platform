"""保险查看：AI 分析与增氧建议、天气（第 2 期 Task 4）。真实 HTTP + 本机专用测试库（已执行 070–074）。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from insurer_scene import grant, ins, platform, revoke, scene  # noqa: F401
from psycopg.types.json import Jsonb

ANALYSIS = {
    "status": "OK",
    "reason": None,
    "analyzed_at": "2026-11-29T01:00:00Z",
    "method_version": 1,
    "level": "LOW",
    "fraction_text": "1%",
    "items": [{"key": "tan", "label": "氨氮", "unit": "mg/L", "value_text": "0.2"}],
    "conclusion": "水质平稳。",
    "advice": "照常管理。",
    "inputs": [{"label": "水温", "value_text": "20 ℃", "observed_at": "2026-11-29T00:50:00Z"}],
    "fraction_hours": [[1, 1]],
    "limitation": "仅供参考。",
}


def _store_analysis(case, unit):
    with platform() as c:
        c.execute(
            "INSERT INTO farm.pond_water_analysis"
            "(organization_id,unit_id,computed_at,status,method_version,payload) "
            "VALUES(%s,%s,now(),'OK',1,%s)",
            (case.org, unit, Jsonb(ANALYSIS)),
        )


def _field(case):
    """同一基地里一块地块（非塘口单元）。"""
    with platform() as c:
        group = c.execute(
            "SELECT group_id FROM farm.production_units WHERE unit_id=%s", (case.pond_a,)
        ).fetchone()[0]
        unit = uuid4()
        c.execute(
            "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) "
            "VALUES(%s,%s,%s,%s,'FIELD','东平一号地块')",
            (unit, case.org, case.station, group),
        )
    return str(unit)


def _get(case, path):
    return case.client.get("/api/iot/farm/v1/insurer/units/" + path)


def test_ai_inputs_need_readings(ins):  # noqa: F811
    _store_analysis(ins, ins.pond_a)
    grant(ins, [ins.pond_a], ["PROFILE", "AI"])
    response = _get(ins, f"{ins.pond_a}/ai")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["available"] is True and data["advice"] == []
    analysis = data["analysis"]
    assert set(analysis) == {
        "status", "level", "analyzed_at", "conclusion", "advice", "limitation", "items", "inputs"}
    assert analysis["conclusion"] == "水质平稳。" and analysis["inputs"] is None

    grant(ins, [ins.pond_a], ["PROFILE", "AI", "READINGS"])
    data = _get(ins, f"{ins.pond_a}/ai").json()["data"]
    assert isinstance(data["analysis"]["inputs"], list)
    assert data["analysis"]["inputs"][0]["label"] == "水温"
    assert set(data["analysis"]["inputs"][0]) == {"label", "value_text", "observed_at"}


def test_ai_is_gated_and_pond_only(ins):  # noqa: F811
    grant(ins, [ins.pond_a], ["PROFILE", "READINGS"])
    response = _get(ins, f"{ins.pond_a}/ai")
    assert response.status_code == 404 and response.json()["error"]["reason_code"] == "RESOURCE_NOT_FOUND"

    field = _field(ins)
    grant(ins, [field], ["PROFILE", "AI"])
    response = _get(ins, f"{field}/ai")
    assert response.status_code == 200, response.text
    assert response.json()["data"] == {"available": False, "analysis": None, "advice": []}


def test_weather_for_unit_station(ins):  # noqa: F811
    grant(ins, [ins.pond_a], ["PROFILE", "READINGS", "DEVICES", "WEATHER"])  # 基础监测
    response = _get(ins, f"{ins.pond_a}/weather")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["station_name"] == "东平基地"
    assert set(data["current"]) == {
        "state", "reason_code", "location_basis", "provider", "current", "received_at"}
    assert data["current"]["location_basis"] in {"BASE_LOCATION", "REGIONAL_REFERENCE"}
    assert data["forecast"] is None or set(data["forecast"]) == {
        "state", "issued_at", "valid_from", "valid_until", "items"}

    grant(ins, [ins.pond_b], ["PROFILE"])
    response = _get(ins, f"{ins.pond_b}/weather")
    assert response.status_code == 404 and response.json()["error"]["reason_code"] == "RESOURCE_NOT_FOUND"


def test_weather_calls_provider_outside_and_rechecks_grant(ins, monkeypatch):  # noqa: F811
    """假 provider：取到天气后、回包前授权被收回 → 404，不返回已取到的天气。"""
    from huahai_iot_farm import insurer_insight, weather


    grant_id = grant(ins, [ins.pond_a], ["PROFILE", "WEATHER"])
    received = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()

    def external(station, provider, proof):
        assert station["name"] == "东平基地"
        revoke(ins, grant_id)
        return {"state": "AVAILABLE", "reason_code": None, "location_basis": "BASE_LOCATION",
                "provider": {"name": "假"}, "current": {"temperature_c": 1}, "received_at": received,
                "station_id": station["station_id"], "latitude": 30}

    monkeypatch.setattr(weather, "current", external)
    assert insurer_insight.weather is weather
    response = _get(ins, f"{ins.pond_a}/weather")
    assert response.status_code == 404 and response.json()["error"]["reason_code"] == "RESOURCE_NOT_FOUND"
