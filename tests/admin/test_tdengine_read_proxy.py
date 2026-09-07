from __future__ import annotations

import io
import json
from dataclasses import asdict
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from huahai_iot.database import TDengineQueryError
from huahai_iot.repository import TelemetryRecord
from huahai_iot_admin.tdengine_read_proxy import AdminTDengineProxyQuery, create_tdengine_read_proxy_app
from huahai_iot_admin.tdengine_repository import AdminTelemetryRecord

TOKEN = "a" * 48
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def record():
    return AdminTelemetryRecord(
        telemetry=TelemetryRecord(
            telemetry_id="td-test",
            trace_id="trace-1",
            message_id="NOT_PERSISTED_V1",
            node_id="station-1",
            code=41206,
            metric_name="溶解氧",
            unit="mg/L",
            value=6.8,
            raw_value="6.8",
            timestamp=100,
            received_at=101,
            source_type="TEST_GENERATOR",
            quality="GOOD",
            time_source="DEVICE_RTC",
        ),
        gateway_code="gateway-1",
        sensor_code="sensor-1",
    )


class Query:
    def __init__(self):
        self.calls = []

    def is_ready(self):
        self.calls.append("ready")
        return True

    def admin_latest(self, station_code, metric_code):
        self.calls.append(("latest", station_code, metric_code))
        return [record()]

    def admin_series(self, station_code, metric_code, **kwargs):
        self.calls.append(("series", station_code, metric_code, kwargs))
        return [record()]


@pytest.fixture
def proxy():
    query = Query()
    app = create_tdengine_read_proxy_app(query=query, token=TOKEN)
    with TestClient(app) as client:
        yield client, query, app


def test_authentication_required_for_every_read(proxy):
    client, query, _app = proxy
    for path in ("/healthz", "/latest?station_code=station-1", "/series"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"Authorization": "Bearer invalid"}).status_code == 401
    assert query.calls == []
    assert client.get("/healthz", headers=AUTH).json() == {"ready": True}
    assert query.calls == ["ready"]


def test_fixed_operations_and_no_sql_input(proxy):
    client, query, _app = proxy
    response = client.get("/latest", params={"station_code": "station-1", "metric_code": 41206}, headers=AUTH)
    assert response.json()["data"][0]["sensor_code"] == "sensor-1"
    assert query.calls == [("latest", "station-1", 41206)]
    for params in (
        {"station_code": "x';DROP DATABASE a;--"},
        {"station_code": "station-1", "sql": "SELECT * FROM secret"},
        {"station_code": "station-1", "metric_code": "41206 OR 1=1"},
    ):
        assert client.get("/latest", params=params, headers=AUTH).status_code == 422
    assert client.get("/latest?station_code=a&station_code=b", headers=AUTH).status_code == 422
    assert client.post("/sql", json={"sql": "DROP DATABASE a"}, headers=AUTH).status_code == 404
    assert len(query.calls) == 1


def test_time_and_size_limits_and_concurrency_fail_closed(proxy):
    client, query, app = proxy
    base = {"station_code": "station-1", "start_timestamp": 90, "end_timestamp": 110}
    assert client.get("/series", params={**base, "limit": 1001}, headers=AUTH).status_code == 200
    for changes in ({"limit": 1002}, {"start_timestamp": 110}, {"end_timestamp": 31 * 86400 + 100}):
        assert client.get("/series", params={**base, **changes}, headers=AUTH).status_code == 422
    for _ in range(4):
        app.state.query_slots.acquire()
    try:
        assert client.get("/healthz", headers=AUTH).status_code == 503
        assert query.calls[-1][0] == "series"
    finally:
        for _ in range(4):
            app.state.query_slots.release()


def test_safe_database_errors_do_not_expose_sql_or_password(proxy):
    client, query, _app = proxy

    def fail(*_args):
        raise TDengineQueryError("root:secret SELECT sensitive", retryable=True)

    query.admin_latest = fail
    response = client.get("/latest?station_code=station-1", headers=AUTH)
    assert response.status_code == 503
    assert response.json() == {"detail": "READ_PROXY_UNAVAILABLE"}


class Response(io.BytesIO):
    status = 200


class Opener:
    def __init__(self, payload):
        self.payload = payload
        self.requests = []

    def open(self, request, *, timeout):
        self.requests.append((request, timeout))
        return Response(json.dumps(self.payload).encode())


def test_client_fixed_paths_bearer_and_record_validation():
    query = AdminTDengineProxyQuery("http://127.0.0.1:8082", TOKEN)
    opener = Opener({"data": [asdict(record())]})
    query._opener = opener
    rows = query.admin_latest("station-1", 41206)
    assert rows == [record()]
    request, timeout = opener.requests[0]
    assert urlsplit(request.full_url).path == "/latest"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert timeout == 5
    query.admin_series("station-1", None, start_timestamp=90, end_timestamp=110, limit=1001)
    request, _timeout = opener.requests[-1]
    assert urlsplit(request.full_url).path == "/series"
    assert parse_qs(urlsplit(request.full_url).query)["limit"] == ["1001"]
    opener.payload = {"ready": True}
    assert query.is_ready()


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://127.0.0.1:8082",
        "http://example.com:8082",
        "http://localhost:8082",
        "http://172.17.228.115:8082",
        "http://127.0.0.1:8082/evil",
        "http://u:p@127.0.0.1:8082",
        "http://127.0.0.1:8082?url=evil",
        "http://127.0.0.1:8082#evil",
    ],
)
def test_client_only_accepts_loopback_http_fixed_origin(endpoint):
    with pytest.raises(ValueError):
        AdminTDengineProxyQuery(endpoint, TOKEN)


def test_client_rejects_corrupt_or_misrouted_records():
    query = AdminTDengineProxyQuery("http://127.0.0.1:8082", TOKEN)
    for payload in (
        {"data": "invalid"},
        {"data": [{"telemetry": {}}]},
        {"data": [{**asdict(record()), "sensor_code": "bad';SQL"}]},
        {"data": [{**asdict(record()), "telemetry": {**asdict(record().telemetry), "node_id": "other"}}]},
        {"data": [{**asdict(record()), "telemetry": {**asdict(record().telemetry), "value": "not numeric"}}]},
    ):
        query._opener = Opener(payload)
        with pytest.raises(TDengineQueryError, match="invalid data"):
            query.admin_latest("station-1", 41206)


def test_client_invalid_parameters_make_no_request():
    query = AdminTDengineProxyQuery("http://127.0.0.1:8082", TOKEN)
    opener = Opener({})
    query._opener = opener
    with pytest.raises(ValueError):
        query.admin_latest("x' OR 1=1", None)
    with pytest.raises(ValueError):
        query.admin_series("station-1", None, start_timestamp=100, end_timestamp=90)
    assert not opener.requests
