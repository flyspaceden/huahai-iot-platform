"""官方逐小时合同的合成回归；transport全部替身，不发外部请求。"""

import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

from huahai_iot_farm.tencent_weather import TencentCurrentWeather
from huahai_iot_farm.weather_forecast import for_station, parse_hourly

NOW = datetime(2026, 10, 22, 12, tzinfo=UTC)
KEY = "synthetic-weather-key-never-sent"
POSITION = {
    "organization_id": "company",
    "station_id": "station",
    "latitude": 39.9,
    "longitude": 116.4,
    "coordinate_system": "GCJ02",
}


def payload(hours=24):
    return {
        "status": 0,
        "result": {
            "forecast_hours": [
                {
                    "update_time": NOW.isoformat(),
                    "infos": [
                        {
                            "hour": (NOW + timedelta(hours=i)).isoformat(),
                            "info": {
                                "temperature": i,
                                "weather": "晴",
                                "wind_direction": "北风",
                                "wind_power": "微风",
                            },
                        }
                        for i in range(1, hours + 1)
                    ],
                }
            ]
        },
    }


def test_hourly_contract_retains_time_resolution_and_missing_wind_rain_fields():
    result = parse_hourly(payload(), NOW)
    assert result["state"] == "AVAILABLE" and len(result["items"]) == 24
    assert result["issued_at"] == NOW.isoformat() and result["resolution"] == "HOURLY"
    assert "wind_speed_ms" in result["missing_fields"] and "rainfall_mm" in result["missing_fields"]
    assert all("wind_power_text" in r and "wind_speed_ms" not in r for r in result["items"])
    assert "current" not in result


def test_partial_coverage_and_duplicate_conflict_never_look_complete():
    assert parse_hourly(payload(2), NOW)["state"] == "PARTIAL"
    raw = payload()
    raw["result"]["forecast_hours"][0]["infos"].append(
        {**raw["result"]["forecast_hours"][0]["infos"][0], "info": {"temperature": 99, "weather": "雨"}}
    )
    assert parse_hourly(raw, NOW)["state"] == "NO_DATA"


def test_no_key_no_coordinate_proof_or_48_hour_request_never_calls_provider():
    def forbidden(*args, **kwargs):
        raise AssertionError("不可请求外部服务")

    provider = TencentCurrentWeather(transport=forbidden)
    assert provider.get_forecast(**POSITION)["state"] == "NOT_CONFIGURED"
    provider = TencentCurrentWeather(key=KEY, transport=forbidden)
    assert (
        provider.get_forecast(horizon_hours=48, **POSITION)["reason_code"] == "FORECAST_HORIZON_NOT_SUPPORTED"
    )
    station = {**POSITION, "source_type": "ADMIN_MANAGED", "data_truth": "FIELD_UNVERIFIED"}
    assert for_station(station, provider)["reason_code"] == "COORDINATE_SYSTEM_UNCONFIRMED"
    assert (
        for_station({**station, "data_truth": "TEST_ONLY"}, provider)["reason_code"] == "TEST_BASE_LOCATION"
    )


def test_regional_forecast_keeps_position_basis_beside_forecast_not_as_observed_weather():
    from types import SimpleNamespace

    station = {**POSITION, "source_type": "ADMIN_MANAGED", "data_truth": "FIELD_UNVERIFIED"}
    proof = {**POSITION, "basis": "REGIONAL_REFERENCE", "source": "平冈区域参考", "accuracy_m": 1000}
    provider = SimpleNamespace(configured=True, get_forecast=lambda **kwargs: parse_hourly(payload(), NOW))
    result = for_station(station, provider, proof)
    assert result["location_basis"] == "REGIONAL_REFERENCE" and result["location_source"] == "平冈区域参考"
    assert result["location_accuracy_m"] == 1000 and result["resolution"] == "HOURLY"
    assert "current" not in result


def test_hours_request_is_cached_separately_from_now_without_exposing_key():
    calls = []

    def transport(url, *, timeout):
        query = parse_qs(urlsplit(url).query)
        calls.append(query["type"][0])
        assert query["key"] == [KEY] and timeout == 8
        if query["type"] == ["hours"]:
            return payload()
        return {
            "status": 0,
            "result": {
                "realtime": [
                    {
                        "update_time": NOW.isoformat(),
                        "infos": {"temperature": 0, "humidity": 0, "weather": "晴"},
                    }
                ]
            },
        }

    provider = TencentCurrentWeather(key=KEY, transport=transport, clock=lambda: NOW)
    assert provider.get_current(**POSITION)["state"] == "AVAILABLE"
    result = provider.get_forecast(**POSITION)
    assert result["state"] == "AVAILABLE" and KEY not in json.dumps(result)
    assert provider.get_forecast(**POSITION)["cache_state"] == "FRESH_CACHE"
    assert calls == ["now", "hours"]


def test_forecast_errors_do_not_return_expired_cache_or_raw_transport_error():
    current = [NOW]
    broken = [False]

    def transport(*args, **kwargs):
        if broken[0]:
            raise TimeoutError(KEY)
        return payload()

    provider = TencentCurrentWeather(key=KEY, transport=transport, clock=lambda: current[0])
    assert provider.get_forecast(**POSITION)["state"] == "AVAILABLE"
    current[0] += timedelta(minutes=6)
    broken[0] = True
    result = provider.get_forecast(**POSITION)
    assert result["state"] == "ERROR" and result["items"] == []
    assert KEY not in json.dumps(result) and result["reason_code"] == "WEATHER_TIMEOUT"
