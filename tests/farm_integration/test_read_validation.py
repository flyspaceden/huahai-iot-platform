
import pytest

from huahai_iot_admin.farm_read import FarmIotReader
from huahai_iot_farm.repository import FarmError


def no_database():
    raise AssertionError("invalid requests must not connect")

def test_iot_read_rejects_company_mismatch_before_query_and_checks_highest_for_iam_limit(monkeypatch):
    reader = FarmIotReader(no_database)
    unit = {"organization_id": "a", "station_id": "s", "unit_id": "u"}
    with pytest.raises(FarmError, match="公司上下文"):
        reader({"user_id": "x"}, "b", unit, "snapshot", {})
    checks = []
    def check(_repo, actor, org, operation, **kwargs):
        checks.append((actor, org, kwargs))
        return False
    monkeypatch.setattr("huahai_iot_admin.farm_read.PostgresFarmRepository.run", check)
    with pytest.raises(FarmError, match="后台基地"):
        reader({"user_id": "x", "iam_stations": []}, "a", unit, "snapshot", {})
    assert checks == [("x", "a", {"read_only": True})]


@pytest.mark.parametrize("params", [
    {"time_from": "2026-01-01T00:00:00Z", "time_to": "2026-03-01T00:00:00Z"},
    {"time_from": "2026-01-01T00:00:00"},
    {"buckets": 1000000},
    {"gateway_id": "invalid", "channel_id": "x"},
])
def test_bounded_trends_validate_before_query(params):
    reader = FarmIotReader(no_database)
    unit = {"organization_id": "a", "station_id": "s", "unit_id": "u"}
    with pytest.raises(FarmError):
        reader({"user_id": "x"}, "a", unit, "series", params)
