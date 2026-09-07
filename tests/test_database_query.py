from __future__ import annotations

import json
from typing import Any

import pytest

from huahai_iot.database import (
    PostgresInbox,
    RestResponse,
    TDengineQueryError,
    TDengineRestQuery,
)

TELEMETRY_META = [
    ["observed_at", "TIMESTAMP", 8],
    ["value", "DOUBLE", 8],
    ["received_at", "TIMESTAMP", 8],
    ["quality", "TINYINT", 1],
    ["source_type", "TINYINT", 1],
    ["time_source", "TINYINT", 1],
    ["raw_value", "VARCHAR", 64],
    ["trace_id", "VARCHAR", 64],
    ["station_code", "VARCHAR", 64],
    ["metric_code", "INT", 4],
    ["unit", "VARCHAR", 24],
]


def _response(meta: list[list[object]], data: list[list[object]], *, rows: int | None = None):
    return RestResponse(
        200,
        json.dumps(
            {
                "code": 0,
                "column_meta": meta,
                "data": data,
                "rows": len(data) if rows is None else rows,
            }
        ).encode(),
    )


class _QueuedTransport:
    def __init__(self, *responses: RestResponse) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def post(self, url, body, *, headers, auth, timeout):
        self.calls.append(
            {
                "url": url,
                "sql": body.decode(),
                "headers": headers,
                "auth": auth,
                "timeout": timeout,
            }
        )
        assert self.responses, "unexpected REST call"
        return self.responses.pop(0)


def _telemetry_row(
    *,
    observed: str = "2027-01-15T08:00:00.123Z",
    received: str = "2027-01-15T08:00:01.456+00:00",
    value: float = 6.82,
    code: int = 41206,
    source: int = 0,
) -> list[object]:
    return [
        observed,
        value,
        received,
        0,
        source,
        0,
        str(value),
        "trace-0123456789",
        "pond-01",
        code,
        "mg/L",
    ]


def test_latest_parses_actual_rest_envelope_without_inventing_missing_fields() -> None:
    transport = _QueuedTransport(_response(TELEMETRY_META, [_telemetry_row()]))
    query = TDengineRestQuery(
        "http://tdengine:6041",
        transport=transport,
        auth=("reader", "unit-test-only"),
    )

    records = query.latest("pond-01", [41206])

    assert len(records) == 1
    record = records[0]
    assert record.node_id == "pond-01"
    assert record.code == 41206
    assert record.metric_name == "溶解氧"
    assert record.value == 6.82
    assert record.timestamp == 1_800_000_000
    assert record.received_at == 1_800_000_001
    assert record.source_type == "DEVICE"
    assert record.quality == "GOOD"
    assert record.message_id == "NOT_PERSISTED_V1"
    assert record.time_source == "DEVICE_RTC"
    assert record.telemetry_id.startswith("td-v1-")
    call = transport.calls[0]
    assert call["url"] == "http://tdengine:6041/rest/sql/huahai_telemetry"
    assert "LAST_ROW(ts) AS observed_at" in call["sql"]
    assert "PARTITION BY metric_code" in call["sql"]
    assert "ORDER BY" not in call["sql"]
    assert "metric_code IN (41206)" in call["sql"]
    assert call["auth"] == ("reader", "unit-test-only")
    assert "unit-test-only" not in call["sql"]


def test_series_is_bounded_and_returns_chronological_records() -> None:
    newer = _telemetry_row(observed="2027-01-15T08:05:00Z", received="2027-01-15T08:05:01Z")
    older = _telemetry_row(observed="2027-01-15T08:00:00Z", received="2027-01-15T08:00:01Z")
    transport = _QueuedTransport(_response(TELEMETRY_META, [newer, older]))
    query = TDengineRestQuery("http://tdengine:6041", transport=transport)

    records = query.series(
        "pond-01",
        (41206,),
        limit=2,
        start_timestamp=1_799_999_000,
        end_timestamp=1_800_001_000,
    )

    assert [record.timestamp for record in records] == [1_800_000_000, 1_800_000_300]
    assert "ORDER BY ts DESC LIMIT 2" in transport.calls[0]["sql"]
    assert "ts >= 1799999000000" in transport.calls[0]["sql"]
    assert "ts <= 1800001000000" in transport.calls[0]["sql"]


def test_query_values_are_escaped_or_strictly_validated() -> None:
    transport = _QueuedTransport(_response(TELEMETRY_META, []))
    query = TDengineRestQuery("http://tdengine:6041", transport=transport)

    with pytest.raises(ValueError, match="unsupported characters"):
        query.latest("pond'01; DROP DATABASE huahai_telemetry; --", [41206])
    assert transport.calls == []
    with pytest.raises(ValueError, match="integers"):
        query.latest("pond-01", ["41206"])  # type: ignore[list-item]
    with pytest.raises(KeyError, match="unknown"):
        query.latest("pond-01", [49999])
    with pytest.raises(ValueError, match="between 1 and 5000"):
        query.series("pond-01", limit=5001)
    with pytest.raises(ValueError, match="NUL"):
        query.latest("pond\x00-01")


@pytest.mark.parametrize(
    "response",
    [
        _response(TELEMETRY_META, [_telemetry_row()], rows=2),
        _response(TELEMETRY_META[:-1], [_telemetry_row()]),
        RestResponse(200, b'{"code":0,"rows":0,"data":[],"column_meta":"bad"}'),
        RestResponse(200, b"not json"),
    ],
)
def test_query_fails_closed_on_malformed_rest_response(response: RestResponse) -> None:
    query = TDengineRestQuery(
        "http://tdengine:6041", transport=_QueuedTransport(response)
    )

    with pytest.raises(TDengineQueryError):
        query.latest("pond-01")


def test_query_rejects_timezone_less_timestamp_and_unknown_source() -> None:
    naive = _telemetry_row(observed="2027-01-15 08:00:00.000")
    unknown_source = _telemetry_row(source=99)
    transport = _QueuedTransport(
        _response(TELEMETRY_META, [naive]),
        _response(TELEMETRY_META, [unknown_source]),
    )
    query = TDengineRestQuery("http://tdengine:6041", transport=transport)

    with pytest.raises(TDengineQueryError, match="timezone-less"):
        query.latest("pond-01")
    with pytest.raises(TDengineQueryError, match="unknown quality, source"):
        query.latest("pond-01")


def test_station_count_and_tdengine_readiness_use_strict_envelopes() -> None:
    transport = _QueuedTransport(
        _response([["station_code", "VARCHAR", 64]], [["pond-01"], ["pond-02"]]),
        _response([["telemetry_count", "BIGINT", 8]], [[23]]),
        _response([["ready", "INT", 4]], [[1]]),
    )
    query = TDengineRestQuery("http://tdengine:6041", transport=transport)

    assert query.station_ids() == ["pond-01", "pond-02"]
    assert query.telemetry_count() == 23
    assert query.is_ready() is True


def test_http_errors_are_classified_without_echoing_body() -> None:
    query = TDengineRestQuery(
        "http://tdengine:6041",
        transport=_QueuedTransport(RestResponse(503, b"secret remote diagnostic")),
    )

    with pytest.raises(TDengineQueryError) as raised:
        query.latest("pond-01")

    assert raised.value.retryable is True
    assert "secret remote diagnostic" not in str(raised.value)


def test_postgres_readiness_executes_minimal_probe_and_closes_connection() -> None:
    events: list[str] = []

    class Cursor:
        rowcount = 1

        def execute(self, query, params=None):
            assert query == "SELECT 1"
            assert params is None
            events.append("execute")

        def fetchone(self):
            return (1,)

        def fetchall(self):
            return []

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return None

    class Connection:
        def cursor(self):
            return Cursor()

        def commit(self):
            events.append("commit")

        def rollback(self):
            events.append("rollback")

        def close(self):
            events.append("close")

    inbox = PostgresInbox(Connection)

    assert inbox.is_ready() is True
    assert events == ["execute", "commit", "close"]
