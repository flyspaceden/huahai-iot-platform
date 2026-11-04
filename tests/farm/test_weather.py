from types import SimpleNamespace

import pytest

from huahai_iot_farm import weather
from huahai_iot_farm.repository import FarmError


def fixture(row=None):
    calls = []
    station = {
        "station_id": "base-a",
        "name": "甲基地",
        "latitude": "23.5",
        "longitude": "113.5",
        "source_type": "ADMIN_MANAGED",
        "data_truth": "FIELD_UNVERIFIED",
        **(row or {}),
    }
    tx = SimpleNamespace(
        org="company-a",
        require=lambda code: calls.append(code),
        scope_sql=lambda kind, alias: (f"{alias}.{kind}_id=ANY(%s)", [[kind + "-allowed"]]),
        page=lambda sql, params, **kwargs: calls.append((sql, params)) or [station],
        one=lambda sql, params: calls.append((sql, params)) or station,
    )
    return tx, calls


def test_base_weather_is_explicitly_unconfigured_and_never_creates_weather():
    tx, calls = fixture()
    result = weather.read(tx, "base-a")
    assert result["state"] == "NOT_CONFIGURED" and result["reason_code"] == "WEATHER_PROVIDER_NOT_CONFIGURED"
    assert result["provider"] is result["current"] is None and result["forecast"] == []
    assert result["location_basis"] == "BASE_LOCATION" and result["read_only"] is True
    assert calls[0] == "iot.weather.read"
    sql, params = calls[1]
    assert "s.organization_id=%s" in sql and "u.organization_id=s.organization_id" in sql
    assert "OR EXISTS" in sql and params == ["company-a", ["station-allowed"], ["unit-allowed"], "base-a"]


def test_missing_and_test_positions_stay_distinct_and_no_coordinates_leak_to_catalog():
    for data, state, reason in [
        ({"latitude": None}, "LOCATION_MISSING", "BASE_LOCATION_MISSING"),
        ({"longitude": "nan"}, "LOCATION_MISSING", "BASE_LOCATION_MISSING"),
        ({"data_truth": "TEST_ONLY"}, "TEST_LOCATION", "TEST_BASE_LOCATION"),
    ]:
        tx, _ = fixture(data)
        assert weather.read(tx, "base-a")["reason_code"] == reason
        catalog = weather.stations(tx)
        assert catalog["items"] == [{"station_id": "base-a", "name": "甲基地", "location_state": state}]
    tx, _ = fixture()
    tx.one = lambda *args: None
    with pytest.raises(FarmError) as error:
        weather.read(tx, "unassigned-base")
    assert error.value.status == 404


def test_weather_permission_is_independent_and_denial_does_not_read_base():
    tx, _ = fixture()

    def deny(_code):
        raise FarmError("SCOPE_FORBIDDEN", "无天气权限", 403)

    tx.require = deny
    tx.one = tx.page = lambda *args, **kwargs: pytest.fail("无权时不得读取基地")
    with pytest.raises(FarmError):
        weather.stations(tx)
    with pytest.raises(FarmError):
        weather.read(tx, "base-a")
