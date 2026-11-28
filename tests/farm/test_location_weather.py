"""工作台当前位置天气：成员才能查、未配置不外呼、按用户限频、坐标取整后命中缓存。"""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI

from huahai_iot_farm.api import PREFIX, install_farm_routes
from huahai_iot_farm.location import LocationQuery
from huahai_iot_farm.repository import FarmError
from huahai_iot_farm.tencent_weather import TencentCurrentWeather

NOW = datetime(2026, 11, 25, 4, 0, tzinfo=UTC)
TEST_KEY = "synthetic-weather-key-never-used-on-network"


def weather_payload():
    infos = {"temperature": 19, "humidity": 60, "weather": "多云"}
    return {"status": 0, "result": {"realtime": [{"update_time": "2026-11-25 11:55", "infos": infos}]}}


def address_payload():
    # 地址取自天气接口 realtime 里的省/市/区（同老版确权小程序），不调用逆地址解析
    infos = {"temperature": 19, "humidity": 60, "weather": "多云"}
    return {"status": 0, "result": {"realtime": [{
        "province": "广东省", "city": "深圳市", "district": "南山区", "adcode": 440305,
        "update_time": "2026-11-25 11:55", "infos": infos}]}}


def build(provider, *, member=True):
    state = {"checks": 0}

    class Tx:
        def membership(self):
            state["checks"] += 1
            if not member:
                raise FarmError("SCOPE_FORBIDDEN", "当前公司成员关系无效", 403)
            return {"user_id": "member"}

    service = SimpleNamespace(
        context=lambda *_args, **_kwargs: {"user_id": "member"},
        run=lambda actor, company, callback: callback(Tx()),
        weather_provider=provider,
    )
    app, routers = FastAPI(), []
    app.include_router = routers.append
    install_farm_routes(app, service=service)
    endpoints = {route.path: route.endpoint for route in routers[0].routes}
    prefix = PREFIX + "/organizations/{organization_id}/location/"
    return endpoints[prefix + "weather"], endpoints[prefix + "address"], state


def call(endpoint, latitude=22.58812, longitude=113.99991, company=None):
    request = SimpleNamespace(state=SimpleNamespace(trace_id="location-weather-test"))
    response = endpoint(request, company or uuid4(), LocationQuery(latitude=latitude, longitude=longitude))
    return json.loads(response.body)["data"]


def test_current_location_weather_returns_current_block_and_rechecks_membership():
    calls = []

    def transport(url, **_kwargs):
        calls.append(url)
        return weather_payload()

    weather, _, state = build(TencentCurrentWeather(key=TEST_KEY, transport=transport, clock=lambda: NOW))
    data = call(weather)
    assert data["state"] == "AVAILABLE" and data["location_basis"] == "CURRENT_LOCATION"
    assert data["current"]["temperature_c"] == 19 and data["current"]["condition_text"] == "多云"
    assert state["checks"] == 2 and len(calls) == 1
    assert "location=22.588000%2C114.000000" in calls[0]
    assert TEST_KEY not in json.dumps(data)


def test_non_member_is_forbidden_before_any_external_call():
    def forbidden(*_args, **_kwargs):
        pytest.fail("非成员不得外呼")

    weather, address, _ = build(TencentCurrentWeather(key=TEST_KEY, transport=forbidden, clock=lambda: NOW),
                                member=False)
    for endpoint in (weather, address):
        with pytest.raises(FarmError) as denied:
            call(endpoint)
        assert denied.value.status == 403 and denied.value.code == "SCOPE_FORBIDDEN"


def test_unconfigured_provider_reports_not_configured():
    weather, _, _ = build(TencentCurrentWeather(key=None))
    data = call(weather)
    assert data["state"] == "NOT_CONFIGURED" and data["current"] is None
    assert data["location_basis"] == "CURRENT_LOCATION"


def test_rate_limited_per_user_but_weather_and_address_limits_are_separate():
    provider = TencentCurrentWeather(key=TEST_KEY, clock=lambda: NOW,
                                     transport=lambda url, **_: address_payload())
    weather, address, _ = build(provider)
    company = uuid4()
    assert call(weather, company=company)["state"] == "AVAILABLE"
    assert call(address, company=company)["address_text"] == "广东省深圳市南山区"
    with pytest.raises(FarmError) as limited:
        call(weather, company=company)
    assert limited.value.status == 429 and limited.value.code == "LOCATION_RATE_LIMITED"


def test_rounded_coordinates_hit_cache_and_address_cache_outlives_weather():
    now, calls = [NOW], []

    def transport(url, **_kwargs):
        calls.append(url)
        return address_payload()

    provider = TencentCurrentWeather(key=TEST_KEY, transport=transport, clock=lambda: now[0])
    company = uuid4()
    first = provider.get_address(organization_id=company, user_id="member", latitude=22.588, longitude=114.0)
    assert first["state"] == "AVAILABLE"
    # 路由层取整：22.58812 / 22.58779 都落到 22.588，第二次不再外呼。
    _, address, _ = build(provider)
    cached = call(address, latitude=22.58779, longitude=113.99961, company=company)
    assert cached["cache_state"] == "FRESH_CACHE"
    assert len(calls) == 1
    now[0] = NOW.replace(hour=9)  # 5 小时后地址仍命中缓存
    assert provider.get_address(organization_id=company, user_id="member", latitude=22.588,
                                longitude=114.0)["cache_state"] == "FRESH_CACHE"
    assert len(calls) == 1


def test_address_cache_is_shared_across_users_and_companies_and_failures_cached_briefly():
    now, calls, answer = [NOW], [], [{"status": 121, "message": "此key每日调用量已达到上限"}]

    def transport(url, **_kwargs):
        calls.append(url)
        return answer[0]

    provider = TencentCurrentWeather(key=TEST_KEY, transport=transport, clock=lambda: now[0])
    ask = lambda company, user: provider.get_address(organization_id=company, user_id=user,  # noqa: E731
                                                     latitude=22.588, longitude=114.0)
    # 配额用尽：失败结果短缓存 60 秒，期间别人再查不再撞腾讯
    assert ask(uuid4(), "a")["state"] != "AVAILABLE"
    assert ask(uuid4(), "b")["state"] != "AVAILABLE" and len(calls) == 1
    now[0] = NOW.replace(minute=2)
    answer[0] = address_payload()
    # 失败缓存过期后重新查到；同一格子里其他公司、其他人直接共用这条地址
    assert ask(uuid4(), "c")["address_text"] == "广东省深圳市南山区" and len(calls) == 2
    assert ask(uuid4(), "d")["cache_state"] == "FRESH_CACHE" and len(calls) == 2
    # 基地天气等其它调用不受影响：失败不缓存
    answer[0] = {"status": 121, "message": "x"}
    position = dict(organization_id=uuid4(), station_id=uuid4(), latitude=22.5, longitude=114.0,
                    coordinate_system="GCJ02")
    provider.get_current(**position)
    provider.get_current(**position)
    assert len(calls) == 4


def test_address_uses_weather_endpoint_never_geocoder():
    calls = []

    def transport(url, **_kwargs):
        calls.append(url)
        return address_payload()

    provider = TencentCurrentWeather(key=TEST_KEY, transport=transport, clock=lambda: NOW)
    value = provider.get_address(organization_id=uuid4(), user_id="member", latitude=21.95, longitude=111.9)
    assert value["address_text"] == "广东省深圳市南山区" and value["address"]["street"] == ""
    assert len(calls) == 1 and "/ws/weather/v1/" in calls[0] and "geocoder" not in calls[0]
    assert "type=now" in calls[0]
