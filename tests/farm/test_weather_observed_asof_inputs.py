"""真实气象adapter→实时门函数；仅内存RPC事实，不连接数据库或供应商。"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from huahai_iot_farm.alert_rule_worker import _live_result
from huahai_iot_farm.alert_weather_observed import observed_inputs
from huahai_iot_farm.rule_engine import validate_definition

NOW = datetime(2026, 10, 31, 12, tzinfo=UTC)
ORG, UNIT, STATION, SOURCE_UNIT, OTHER = [
    UUID(f"00000000-0000-4000-8000-{index:012d}") for index in range(1, 6)
]


def at(seconds):
    return (NOW + timedelta(seconds=seconds)).isoformat()


def facts(*, received=None, proof_changes=None):
    proof = {
        "managed": True,
        "resolution_state": "RESOLVED",
        "organization_id": str(ORG),
        "business_station_id": str(STATION),
        "unit_id": str(SOURCE_UNIT),
        "effective_from": at(0),
        "effective_until": at(3),
        "is_current": False,
        "physical_asset_id": str(OTHER),
        "supplier_name": "不应向共享气象读取者暴露",
        **(proof_changes or {}),
    }
    return [
        {
            "event_id": f"weather-{seconds}",
            "unit_id": str(UNIT),
            "station_id": str(STATION),
            "metric_code": 41101,
            "value_text": str(value),
            "observed_at": at(seconds),
            "received_at": at(seconds if received is None else received),
            "point_id": "weather-point",
            "gateway_id": "weather-box",
            "channel_id": "air-temperature",
            "source_type": "DEVICE",
            "quality": "GOOD",
            "calibration_state": "VERIFIED",
            "current_source": False,
            "collection_provenance": deepcopy(proof),
        }
        for seconds, value in [(1, 30), (2, 20)]
    ]


class WeatherTx:
    def __init__(self, rows):
        self.rows = rows

    def require(self, permission):
        assert permission == "iot.weather.read"

    def resource(self, kind, selected):
        assert (kind, selected) == ("unit", UNIT)
        return {"station_id": STATION}

    def one(self, _query, _params):
        return {"observations": {"items": self.rows, "has_more": False, "source_version": 7}}


def through_adapter(rows, *, source_version=None):
    adapted = observed_inputs(
        WeatherTx(rows), STATION, UNIT, NOW, NOW + timedelta(seconds=5), source_version=source_version
    )["items"]
    definition = validate_definition(
        {
            "title": "共享气象异常",
            "condition": {
                "op": "compare",
                "source": "WEATHER_OBSERVED",
                "metric_code": 41101,
                "statistic": "LATEST",
                "comparison": "GT",
                "value": "25",
            },
            "severity": "WARNING",
            "sustain_seconds": 0,
            "recovery_seconds": 0,
            "stale_after_seconds": 120,
            "unit_ids": [str(UNIT)],
        }
    )
    state, result, emissions = _live_result(
        definition,
        adapted,
        {},
        now=NOW + timedelta(seconds=5),
        effective=NOW,
        window_start=NOW,
        unit_id=UNIT,
        organization_id=ORG,
        baselines={},
        unavailable=set(),
        truncated=False,
        applicable=True,
    )
    return adapted, state, result, emissions


@pytest.mark.parametrize("source_version", [None, 7])
def test_real_adapter_keeps_same_base_asof_weather_without_exposing_source_pond(source_version):
    rows = facts()
    original = deepcopy(rows)
    adapted, state, result, emissions = through_adapter(rows, source_version=source_version)
    assert [event[1] for event in emissions] == ["OPEN", "RECOVER"]
    assert all(event[3]["notify"] is True for event in emissions)
    assert result["truth"] == "UNKNOWN" and not state.get("active")
    proof = adapted[0]["collection_provenance"]
    assert proof["organization_id"] == str(ORG)
    assert (proof["effective_from"], proof["effective_until"]) == (at(0), at(3))
    assert not {"unit_id", "physical_asset_id", "supplier_name"} & proof.keys()
    assert adapted[0]["current_source"] is False and rows == original


def test_real_adapter_retains_closed_buffered_weather_as_history_without_notification():
    _, state, result, emissions = through_adapter(facts(received=5))
    assert [event[1] for event in emissions] == ["OPEN", "RECOVER"]
    assert all(event[3]["notify"] is False for event in emissions)
    assert result["truth"] == "UNKNOWN" and not state.get("active")


@pytest.mark.parametrize(
    "proof_changes",
    [
        {"resolution_state": "UNPROVEN"},
        {"organization_id": str(OTHER)},
        {"business_station_id": str(OTHER)},
        {"effective_from": at(3)},
        {"effective_until": at(1)},
        {"effective_until": at(2)},
        {"organization_id": None},
        {"effective_from": None},
        {"managed": False},
    ],
)
def test_unproven_foreign_or_outside_period_weather_cannot_be_upgraded(proof_changes):
    _, state, result, emissions = through_adapter(facts(proof_changes=proof_changes))
    assert not emissions
    assert result["truth"] == "UNKNOWN" and not state.get("active")


def test_missing_collection_proof_cannot_upgrade_previous_weather():
    rows = [{**row, "collection_provenance": None} for row in facts()]
    _, state, result, emissions = through_adapter(rows)
    assert not emissions
    assert result["truth"] == "UNKNOWN" and not state.get("active")
