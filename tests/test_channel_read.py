"""Unit checks for the bounded public channel-read adapter."""

from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from huahai_iot.api import create_app
from huahai_iot.channel_read import (
    MAX_TREND_POINTS_PER_CHANNEL,
    ChannelReadError,
    ChannelReadRepository,
)
from huahai_iot.config import Settings
from huahai_iot.repository import InMemoryPlatformRepository


def record(channel_id: str = "channel-1", *, value: float = 28.2) -> dict[str, object]:
    return {
        "gateway_id": "00000000-0000-0000-0000-000000000001",
        "channel_id": channel_id,
        "channel_key": "temperature",
        "asset_id": "probe-1",
        "point_id": "plot-1",
        "point_label": "一号棚",
        "metric_code": 41301,
        "metric_name": "土壤温度",
        "unit": "℃",
        "value": value,
        "observed_at_ms": 1_800_000_000_000,
        "quality": "SUSPECT",
        "source_type": "TEST_GENERATOR",
        "config_epoch": 1,
        "config_revision": 1,
        "binding_revision": 1,
        "interval_seconds": 30,
    }


def snapshot(station_id: str = "station-1") -> dict[str, object]:
    item = record()
    return {
        "station_id": station_id,
        "latest": [item],
        "trends": [item],
        "active_v2_nodes": ["node-1"],
    }


class Cursor:
    def __init__(self, value):
        self.value = value
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, statement, params):
        self.calls.append((statement, params))

    def fetchone(self):
        return (self.value,)


class Connection:
    def __init__(self, value):
        self.cursor_value = Cursor(value)
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def cursor(self):
        return self.cursor_value

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


def test_read_calls_fixed_rpc_and_preserves_distinct_channel_identity():
    connection = Connection(snapshot())
    repository = ChannelReadRepository(lambda: connection)
    result = repository.read("station-1", max_points_per_channel=17)
    assert result["station_id"] == "station-1"
    assert result["latest"][0]["channel_id"] == "channel-1"
    assert result["trends"][0]["observed_at_ms"] == 1_800_000_000_000
    timeout_statement, timeout_params = connection.cursor_value.calls[0]
    assert timeout_statement == "SET LOCAL statement_timeout = '2500ms'"
    assert timeout_params == ()
    statement, params = connection.cursor_value.calls[1]
    assert statement == "SELECT service_rpc.sensor_channel_public_read(%s::text,%s::integer)"
    assert params == ("station-1", 17)
    assert connection.committed and connection.closed


def test_read_accepts_uuid_like_station_identifiers_without_casting_wire_data():
    station = str(uuid4())
    connection = Connection(snapshot(station))
    result = ChannelReadRepository(lambda: connection).read(station)
    assert result["station_id"] == station


def test_read_rejects_bad_scope_or_limits_before_opening_connection():
    calls = []

    def factory():
        calls.append(True)
        return Connection(snapshot())

    repository = ChannelReadRepository(factory)
    for value in ("../station", "", "station/1"):
        with pytest.raises(ChannelReadError, match="CHANNEL_STATION_INVALID"):
            repository.read(value)
    for value in (True, 0, MAX_TREND_POINTS_PER_CHANNEL + 1):
        with pytest.raises(ChannelReadError, match="CHANNEL_READ_LIMIT_INVALID"):
            repository.read("station-1", max_points_per_channel=value)
    assert calls == []


def test_read_rejects_duplicate_latest_rows_and_untrusted_extra_fields():
    item = record()
    bad = snapshot() | {"latest": [item, dict(item)]}
    with pytest.raises(ChannelReadError, match="CHANNEL_READ_RESPONSE_INVALID"):
        ChannelReadRepository(lambda: Connection(bad)).read("station-1")
    bad_item = record() | {"wire_payload": {"secret": "must not pass"}}
    with pytest.raises(ChannelReadError, match="CHANNEL_READ_RESPONSE_INVALID"):
        ChannelReadRepository(lambda: Connection(snapshot() | {"latest": [bad_item]})).read("station-1")


def test_long_channel_names_and_same_id_on_two_gateways_remain_distinct():
    first = record("c" * 128)
    second = {**first, "gateway_id": "00000000-0000-0000-0000-000000000002", "value": 30.0}
    result = ChannelReadRepository(lambda: Connection(snapshot() | {"latest": [first, second]})).read(
        "station-1"
    )
    assert len(result["latest"]) == 2
    assert {item["value"] for item in result["latest"]} == {28.2, 30.0}


def test_read_rejects_non_finite_or_bool_values():
    for value in (True, float("inf"), float("nan")):
        bad = snapshot() | {"latest": [record(value=value)]}
        with pytest.raises(ChannelReadError, match="CHANNEL_READ_RESPONSE_INVALID"):
            ChannelReadRepository(lambda bad=bad: Connection(bad)).read("station-1")


def test_connection_failure_is_safe_and_503():
    class Broken:
        def __call__(self):
            raise RuntimeError("dsn password must not escape")

    with pytest.raises(ChannelReadError) as error:
        ChannelReadRepository(Broken()).read("station-1")
    assert error.value.reason_code == "CHANNEL_READ_UNAVAILABLE"
    assert error.value.status_code == 503
    assert "password" not in str(error.value)


def test_statement_timeout_is_mapped_to_safe_503():
    class Cancelled(Exception):
        sqlstate = "57014"

    class TimeoutCursor(Cursor):
        def execute(self, statement, params):
            super().execute(statement, params)
            if "sensor_channel_public_read" in statement:
                raise Cancelled()

    class TimeoutConnection(Connection):
        def __init__(self):
            super().__init__(snapshot())
            self.cursor_value = TimeoutCursor(snapshot())

    connection = TimeoutConnection()
    with pytest.raises(ChannelReadError) as error:
        ChannelReadRepository(lambda: connection).read("station-1")
    assert error.value.reason_code == "CHANNEL_READ_QUERY_TIMEOUT"
    assert error.value.status_code == 503
    assert connection.rolled_back and connection.closed


def test_too_many_current_channels_is_a_clear_503():
    class TooManyCursor(Cursor):
        def execute(self, statement, params):
            super().execute(statement, params)
            if "sensor_channel_public_read" in statement:
                raise RuntimeError("HUAI_REASON:CHANNEL_READ_TOO_MANY_CHANNELS")

    class TooManyConnection(Connection):
        def __init__(self):
            super().__init__(snapshot())
            self.cursor_value = TooManyCursor(snapshot())

    connection = TooManyConnection()
    with pytest.raises(ChannelReadError) as error:
        ChannelReadRepository(lambda: connection).read("station-1")
    assert error.value.reason_code == "CHANNEL_READ_TOO_MANY_CHANNELS"
    assert error.value.status_code == 503


def _settings() -> Settings:
    return Settings(
        environment="demo",
        api_host="127.0.0.1",
        api_port=8080,
        tcp_host="127.0.0.1",
        tcp_port=10010,
        max_jsonl_bytes=16_384,
        storage_backend="memory",
        postgres_dsn=None,
        tdengine_url=None,
        tdengine_database="huahai_telemetry",
        allow_test_source=False,
    )


class FakePublicReader:
    def __init__(self, value=None, error=None):
        self.value = value if value is not None else snapshot()
        self.error = error
        self.calls = []

    def read(self, station_id, *, max_points_per_channel):
        self.calls.append((station_id, max_points_per_channel))
        if self.error is not None:
            raise self.error
        return self.value


def test_public_channel_route_is_feature_gated_and_does_not_change_legacy_routes(monkeypatch):
    repository = InMemoryPlatformRepository()
    reader = FakePublicReader()
    repository.channel_read_repository = reader
    monkeypatch.setenv("HUAI_SENSOR_CONFIG_ENABLED", "true")
    with TestClient(create_app(settings=_settings(), repository=repository)) as client:
        response = client.get("/api/iot/v1/stations/station-1/channels?max_points_per_channel=7")
    assert response.status_code == 200
    assert response.json()["latest"][0]["channel_id"] == "channel-1"
    assert reader.calls == [("station-1", 7)]

    monkeypatch.setenv("HUAI_SENSOR_CONFIG_ENABLED", "false")
    with TestClient(create_app(settings=_settings(), repository=repository)) as client:
        disabled = client.get("/api/iot/v1/stations/station-1/channels")
    assert disabled.status_code == 404
    assert disabled.json()["detail"] == "CHANNEL_READ_DISABLED"


def test_public_channel_route_marks_reader_failure_as_503(monkeypatch):
    repository = InMemoryPlatformRepository()
    reader = FakePublicReader(error=ChannelReadError("CHANNEL_READ_UNAVAILABLE"))
    repository.channel_read_repository = reader
    monkeypatch.setenv("HUAI_SENSOR_CONFIG_ENABLED", "true")
    with TestClient(create_app(settings=_settings(), repository=repository)) as client:
        response = client.get("/api/iot/v1/stations/station-1/channels")
    assert response.status_code == 503
    assert response.json()["detail"] == "CHANNEL_READ_UNAVAILABLE"
