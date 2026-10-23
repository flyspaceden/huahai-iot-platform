from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from huahai_iot_farm.alert_weather_observed import observed_inputs
from huahai_iot_farm.repository import FarmError

NOW = datetime(2026, 10, 22, tzinfo=UTC)
UNIT, STATION = str(uuid4()), str(uuid4())


class Tx:
    def __init__(self, value):
        self.value, self.calls = value, []

    def require(self, permission):
        assert permission == "iot.weather.read"

    def resource(self, kind, selected):
        assert (kind, selected) == ("unit", UNIT)
        return {"station_id": STATION}

    def one(self, query, args):
        self.calls.append((query, args))
        return {"observations": self.value}


def fact(**changes):
    return {
        "metric_code": 41101,
        "unit_id": UNIT,
        "station_id": STATION,
        "source_type": "TEST_GENERATOR",
        "quality": "BAD",
        **changes,
    }


def test_shared_read_preserves_truth_and_quality_and_exposes_truncation():
    tx = Tx(
        {
            "items": [
                fact(
                    collection_provenance={
                        "managed": True,
                        "unit_id": "other-pond",
                        "resolution_state": "RESOLVED",
                    }
                )
            ],
            "has_more": True,
            "source_version": 2,
        }
    )
    value = observed_inputs(tx, STATION, UNIT, NOW - timedelta(hours=1), NOW)
    assert value["has_more"] and value["items"][0]["input_source"] == "WEATHER_OBSERVED"
    assert value["items"][0]["source_type"] == "TEST_GENERATOR"
    assert value["items"][0]["quality"] == "BAD" and value["source_version"] == 2
    assert "unit_id" not in value["items"][0]["collection_provenance"]
    assert "alert_weather_observations" in tx.calls[0][0]


@pytest.mark.parametrize(
    "change",
    [{"metric_code": 41206}, {"metric_code": True}, {"unit_id": str(uuid4())}, {"station_id": str(uuid4())}],
)
def test_water_or_other_resource_data_is_not_accepted_as_shared_weather(change):
    tx = Tx({"items": [fact(**change)], "has_more": False})
    with pytest.raises(FarmError, match="不匹配"):
        observed_inputs(tx, STATION, UNIT, NOW - timedelta(hours=1), NOW)


def test_other_station_and_unbounded_range_do_not_execute_rpc():
    tx = Tx({"items": [], "has_more": False})
    with pytest.raises(FarmError):
        observed_inputs(tx, str(uuid4()), UNIT, NOW - timedelta(hours=1), NOW)
    with pytest.raises(FarmError):
        observed_inputs(tx, STATION, UNIT, NOW - timedelta(days=8), NOW)
    assert not tx.calls
