from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from huahai_iot.database import RestResponse
from huahai_iot_admin.models import (
    DataTruth,
    GatewayRecord,
    GatewayStatus,
    SensorRecord,
    SensorStatus,
    StationRecord,
)
from huahai_iot_admin.tdengine_repository import AdminTDengineRestQuery, PostgresTdengineAdminRepository

META = [
    [name, "VARCHAR", 64]
    for name in (
        "observed_at",
        "value",
        "received_at",
        "quality",
        "source_type",
        "time_source",
        "raw_value",
        "trace_id",
        "station_code",
        "gateway_code",
        "sensor_code",
        "metric_code",
        "unit",
    )
]


class Transport:
    def __init__(self, rows):
        self.rows = rows
        self.sql = ""

    def post(self, _url, body, *, headers, auth, timeout):
        self.sql = body.decode()
        assert headers["Content-Type"].startswith("text/plain")
        assert auth == ("huahai_admin_readonly", "test-only-password")
        assert timeout == 3
        return RestResponse(
            200,
            json.dumps({"code": 0, "column_meta": META, "data": self.rows, "rows": len(self.rows)}).encode(),
        )


def row(*, sensor="sensor-1", observed="2026-09-04T00:00:00Z"):
    return [
        observed,
        6.8,
        "2026-09-04T00:00:01Z",
        0,
        1,
        1,
        "6.8",
        "trace-1",
        "station-code",
        "gateway-1",
        sensor,
        41206,
        "mg/L",
    ]


def test_latest_keeps_sensor_identity_and_partitions_per_sensor():
    transport = Transport([row(sensor="sensor-1"), row(sensor="sensor-2")])
    query = AdminTDengineRestQuery(
        "http://127.0.0.1:6041",
        transport=transport,
        auth=("huahai_admin_readonly", "test-only-password"),
        timeout_seconds=3,
    )
    values = query.admin_latest("station-code", 41206)
    assert [item.sensor_code for item in values] == ["sensor-1", "sensor-2"]
    assert len({item.telemetry.telemetry_id for item in values}) == 2
    assert "PARTITION BY gateway_code, sensor_code, metric_code" in transport.sql
    assert "metric_code IN (41206)" in transport.sql


class FakeRepository(PostgresTdengineAdminRepository):
    def __init__(self, query):
        self._tdengine_query = query
        self.authorizations = []

    def get_station(self, station_id):
        return StationRecord(
            station_id,
            "org-1",
            "station-code",
            "base",
            "ACTIVE",
            "TEST_GENERATOR",
            DataTruth.TEST_ONLY,
            "test",
            False,
        )

    def list_gateways(self):
        return [
            GatewayRecord("gateway-id", "station-id", "gateway-1", "node", auth_status=GatewayStatus.ACTIVE)
        ]

    def list_sensors(self):
        return [SensorRecord("sensor-id", "gateway-id", "sensor-1", 41206, status=SensorStatus.ACTIVE)]

    def _protected_rpc(self, action, statement, params=(), **scope):
        self.authorizations.append((action, statement, scope))
        if 'telemetry_channel_query' in statement:
            return []
        return True


def test_repository_requires_telemetry_permission_and_does_not_fake_observation_id():
    transport = Transport([row()])
    query = AdminTDengineRestQuery(
        "http://127.0.0.1:6041",
        transport=transport,
        auth=("huahai_admin_readonly", "test-only-password"),
        timeout_seconds=3,
    )
    repository = FakeRepository(query)
    values = repository.query_latest_telemetry(
        station_ids=frozenset({"station-id"}), metric_code=41206, observed_since=None
    )
    assert repository.authorizations[:2] == [
        ("telemetry.read", "SELECT true", {}),
        ("telemetry.read", "SELECT true", {"organization_id": "org-1", "station_id": "station-id"}),
    ]
    assert 'telemetry_channel_query' in repository.authorizations[2][1]
    assert repository.authorizations[2][0] == 'telemetry.read'
    assert values[0]["observation_event_id"] is None
    assert values[0]["correction_eligible"] is False
    assert values[0]["tdengine_queried"] is True
    assert values[0]["sensor_id"] == "sensor-id"


def test_series_uses_bounded_query_and_exclusive_upper_time_boundary():
    transport = Transport([row(observed="2026-09-04T00:00:00Z"), row(observed="2026-09-04T00:01:00Z")])
    query = AdminTDengineRestQuery(
        "http://127.0.0.1:6041",
        transport=transport,
        auth=("huahai_admin_readonly", "test-only-password"),
        timeout_seconds=3,
    )
    repository = FakeRepository(query)
    start = datetime(2026, 9, 4, tzinfo=UTC)
    values = repository.query_telemetry_series(
        station_ids=frozenset({"station-id"}),
        metric_code=41206,
        time_from=start,
        time_to=start + timedelta(minutes=1),
    )
    assert len(values) == 1
    assert "LIMIT 1001" in transport.sql
