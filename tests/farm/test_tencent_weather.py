import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from huahai_iot_farm import weather
from huahai_iot_farm.tencent_weather import TencentCurrentWeather

NOW = datetime(2026, 10, 17, 4, 0, tzinfo=UTC)
TEST_KEY = "synthetic-weather-key-never-used-on-network"
POSITION = {
    "organization_id": "synthetic-company",
    "station_id": "synthetic-base",
    "latitude": "39.9",
    "longitude": "116.4",
    "coordinate_system": "GCJ02",
}


def payload(**changes):
    return {
        "status": 0,
        "result": {
            "realtime": [
                {
                    "update_time": "2026-10-17 11:55",
                    "infos": {"temperature": 0, "humidity": 0, "weather": "晴", **changes},
                }
            ]
        },
    }


def test_default_key_and_unknown_coordinates_never_call_transport():
    def forbidden(*args, **kwargs):
        pytest.fail("未配置凭据或坐标系时不得请求外部")

    assert TencentCurrentWeather(transport=forbidden).get_current(**POSITION)["state"] == "NOT_CONFIGURED"
    for invalid in ["", "bad\nkey", True, "x" * 257]:
        with pytest.raises(ValueError, match="凭据配置无效"):
            TencentCurrentWeather(key=invalid, transport=forbidden)
    provider = TencentCurrentWeather(key=TEST_KEY, transport=forbidden, clock=lambda: NOW)
    assert (
        provider.get_current(**{**POSITION, "coordinate_system": "UNKNOWN"})["reason_code"]
        == "COORDINATE_SYSTEM_UNCONFIRMED"
    )
    assert provider.get_current(**{**POSITION, "latitude": True})["reason_code"] == "BASE_LOCATION_MISSING"


def test_now_contract_only_four_fields_zero_values_and_no_key_in_response():
    calls = []

    def transport(url, *, timeout):
        calls.append((url, timeout))
        return payload()

    value = TencentCurrentWeather(key=TEST_KEY, transport=transport, clock=lambda: NOW).get_current(
        **POSITION
    )
    assert value["state"] == "AVAILABLE" and value["current"] == {
        "temperature_c": 0,
        "humidity_pct": 0,
        "condition_text": "晴",
        "observed_at": "2026-10-17T11:55:00+08:00",
    }
    url = urlsplit(calls[0][0])
    assert url.scheme == "https" and url.netloc == "apis.map.qq.com" and url.path == "/ws/weather/v1/"
    assert parse_qs(url.query) == {
        "key": [TEST_KEY],
        "location": ["39.900000,116.400000"],
        "type": ["now"],
        "output": ["json"],
    }
    assert calls[0][1] == 8 and TEST_KEY not in json.dumps(value)
    assert "forecast" not in value and value["provider"]["code"] == "TENCENT_LOCATION"


def test_five_minute_cache_is_scope_position_bound_and_expired_errors_never_return_old_values():
    now, calls, error = [NOW], [], [False]

    def transport(url, **kwargs):
        calls.append(url)
        if error[0]:
            raise TimeoutError(TEST_KEY)
        return payload()

    provider = TencentCurrentWeather(key=TEST_KEY, transport=transport, clock=lambda: now[0])
    first = provider.get_current(**POSITION)
    first["current"]["temperature_c"] = 999
    now[0] += timedelta(seconds=299)
    assert provider.get_current(**POSITION)["current"]["temperature_c"] == 0
    assert len(calls) == 1
    provider.get_current(**{**POSITION, "organization_id": "other-company"})
    provider.get_current(**{**POSITION, "station_id": "other-base"})
    provider.get_current(**{**POSITION, "latitude": "39.91"})
    assert len(calls) == 4
    now[0] += timedelta(seconds=1)
    error[0] = True
    expired = provider.get_current(**POSITION)
    assert (
        expired["state"] == "ERROR"
        and expired["current"] is None
        and expired["reason_code"] == "WEATHER_TIMEOUT"
    )
    assert TEST_KEY not in json.dumps(expired)


@pytest.mark.parametrize(
    "code,reason",
    [
        (110, "WEATHER_AUTH_UNAVAILABLE"),
        (190, "WEATHER_AUTH_UNAVAILABLE"),
        (199, "WEATHER_AUTH_UNAVAILABLE"),
        (120, "WEATHER_RATE_LIMITED"),
        (121, "WEATHER_RATE_LIMITED"),
        (500, "WEATHER_PROVIDER_ERROR"),
    ],
)
def test_provider_auth_and_limits_are_not_fake_weather(code, reason):
    value = TencentCurrentWeather(
        key=TEST_KEY,
        transport=lambda *args, **kwargs: {"status": code, "message": TEST_KEY},
        clock=lambda: NOW,
    ).get_current(**POSITION)
    assert value["reason_code"] == reason and value["current"] is None
    assert TEST_KEY not in json.dumps(value)


@pytest.mark.parametrize(
    "raw",
    [
        {"status": "0"},
        {"status": False},
        {"status": 0, "result": []},
        {"status": 0, "result": {"realtime": []}},
        payload(humidity=101),
        payload(temperature="nan"),
        payload(weather=""),
    ],
)
def test_invalid_weather_has_no_success_or_zero_fallback(raw):
    result = TencentCurrentWeather(
        key=TEST_KEY, transport=lambda *args, **kwargs: raw, clock=lambda: NOW
    ).get_current(**POSITION)
    assert result["state"] in {"ERROR", "NO_DATA"} and result["current"] is None
    assert result["reason_code"] == "WEATHER_RESPONSE_INVALID"


def test_known_wgs84_is_converted_once_and_http_auth_errors_are_sanitized():
    calls = []

    def transport(url, **kwargs):
        calls.append(url)
        raise HTTPError(url, 401, TEST_KEY, None, None)

    result = TencentCurrentWeather(key=TEST_KEY, transport=transport, clock=lambda: NOW).get_current(
        **{**POSITION, "coordinate_system": "WGS84"}
    )
    assert parse_qs(urlsplit(calls[0]).query)["location"] != ["39.900000,116.400000"]
    assert result["reason_code"] == "WEATHER_AUTH_UNAVAILABLE" and TEST_KEY not in json.dumps(result)


def test_transport_disallows_redirect_and_incomplete_or_future_update_times():
    from huahai_iot_farm.tencent_weather import _NoRedirect

    assert _NoRedirect().redirect_request(None, None, 302, None, None, "http://example.invalid") is None
    for stamp in ["2026-10-17", "2026-10-18 10:00", "invalid"]:
        raw = payload()
        raw["result"]["realtime"][0]["update_time"] = stamp
        value = TencentCurrentWeather(
            key=TEST_KEY, transport=lambda *args, _raw=raw, **kwargs: _raw, clock=lambda: NOW
        ).get_current(**POSITION)
        assert value["state"] == "NO_DATA" and value["current"] is None


def test_current_requires_proof_bound_to_original_base_and_coordinates():
    calls = []
    provider = TencentCurrentWeather(
        key=TEST_KEY, transport=lambda *args, **kwargs: calls.append(args) or payload(), clock=lambda: NOW
    )
    station = {**POSITION, "name": "合成基地", "data_truth": "FIELD_UNVERIFIED"}
    for proof in [
        None,
        {**POSITION, "organization_id": "foreign"},
        {**POSITION, "latitude": "40.0"},
        {**POSITION, "coordinate_system": "UNKNOWN"},
    ]:
        assert weather.current(station, provider, proof)["reason_code"] == "COORDINATE_SYSTEM_UNCONFIRMED"
    assert calls == []
    value = weather.current(station, provider, POSITION)
    assert (
        value["state"] == "AVAILABLE"
        and value["forecast"] == []
        and value["station_id"] == POSITION["station_id"]
    )
    assert "latitude" not in value and "longitude" not in value and TEST_KEY not in json.dumps(value)
    assert (
        weather.current({**station, "data_truth": "TEST_ONLY"}, provider, POSITION)["reason_code"]
        == "TEST_BASE_LOCATION"
    )
    assert len(calls) == 1


def test_same_base_simultaneous_reads_share_one_external_request():
    started, release = Event(), Event()
    calls = []

    def transport(url, **kwargs):
        calls.append(url)
        started.set()
        assert release.wait(2)
        return payload()

    provider = TencentCurrentWeather(key=TEST_KEY, transport=transport, clock=lambda: NOW)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(provider.get_current, **POSITION)
        assert started.wait(1)
        second = pool.submit(provider.get_current, **POSITION)
        release.set()
        assert first.result()["state"] == second.result()["state"] == "AVAILABLE"
    assert len(calls) == 1
