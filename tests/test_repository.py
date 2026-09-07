from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from huahai_iot.protocol import Quality, SourceType, parse_jsonl_line
from huahai_iot.repository import InMemoryPlatformRepository, ObservationConflictError
from huahai_iot.service import telemetry_view


def _message(code: int, value: object, timestamp: int = 1_800_000_000):
    line = json.dumps(
        {
            "code": code,
            "type": "json",
            "data": {
                "node_id": "aquaculture_station_01",
                "timestamp": timestamp,
                "value": value,
            },
        }
    ) + "\n"
    return parse_jsonl_line(line, received_at=timestamp + 1)


def test_append_deduplicates_exact_message() -> None:
    repository = InMemoryPlatformRepository()
    message = _message(41206, 6.8)
    first = repository.append_telemetry(message)
    duplicate = repository.append_telemetry(message)

    assert first.duplicate is False
    assert duplicate.duplicate is True
    assert duplicate.telemetry_id == first.telemetry_id
    assert repository.telemetry_count() == 1


def test_latest_ignores_older_arrival_for_same_metric() -> None:
    repository = InMemoryPlatformRepository()
    repository.append_telemetry(_message(41206, 6.8, timestamp=1_800_000_100))
    repository.append_telemetry(_message(41206, 5.9, timestamp=1_800_000_000))

    latest = repository.latest("aquaculture_station_01", [41206])
    assert len(latest) == 1
    assert latest[0].value == 6.8


def test_same_second_different_value_is_rejected_as_conflict() -> None:
    repository = InMemoryPlatformRepository()
    repository.append_telemetry(_message(41206, 6.1, timestamp=1_800_000_000))
    with pytest.raises(ObservationConflictError, match="same node/code/timestamp"):
        repository.append_telemetry(
            _message(41206, 8.9, timestamp=1_800_000_000)
        )


def test_series_filters_codes_and_keeps_source_quality() -> None:
    repository = InMemoryPlatformRepository()
    line = json.dumps(
        {
            "code": 41202,
            "data": {
                "node_id": "aquaculture_station_01",
                "timestamp": 1_800_000_000,
                "value": "7.4",
            },
        }
    ) + "\n"
    message = parse_jsonl_line(
        line,
        received_at=1_800_000_001,
        source_type=SourceType.TEST_GENERATOR,
    )
    repository.append_telemetry(message)
    repository.append_telemetry(_message(41206, 6.8, timestamp=1_800_000_002))

    series = repository.series("aquaculture_station_01", [41202])
    assert [item.code for item in series] == [41202]
    assert series[0].source_type == SourceType.TEST_GENERATOR.value
    assert series[0].quality == Quality.SUSPECT.value


def test_dashboard_view_uses_registry_sampling_interval_for_freshness() -> None:
    repository = InMemoryPlatformRepository()
    now = datetime.now(UTC)
    repository.append_telemetry(
        _message(41206, 6.8, timestamp=int((now - timedelta(minutes=20)).timestamp()))
    )
    record = repository.latest("aquaculture_station_01", [41206])[0]

    view = telemetry_view(record, at=now)

    assert view["expected_interval_seconds"] == 300
    assert view["freshness"] == "STALE"


def test_series_supports_time_window() -> None:
    repository = InMemoryPlatformRepository()
    for timestamp, value in ((100, 6.0), (200, 6.5), (300, 7.0)):
        repository.append_telemetry(_message(41206, value, timestamp=timestamp))

    series = repository.series(
        "aquaculture_station_01",
        [41206],
        start_timestamp=150,
        end_timestamp=250,
    )

    assert [item.value for item in series] == [6.5]
