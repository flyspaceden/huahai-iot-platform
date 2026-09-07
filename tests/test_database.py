from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from huahai_iot.database import (
    ClaimedInboxMessage,
    InboxStateConflict,
    InboxStatus,
    PostgresInbox,
    RestResponse,
    TDengineRestWriter,
    TDengineWriteError,
    TelemetryTags,
    message_fingerprint,
)
from huahai_iot.protocol import Quality, SourceType, TimeSource, parse_jsonl_line
from huahai_iot.repository import ObservationConflictError

NOW = datetime(2026, 8, 30, 5, 0, tzinfo=UTC)


def _message(
    *,
    code: int = 41206,
    value: object = 6.82,
    source_type: SourceType = SourceType.DEVICE,
    node_id: str = "aquaculture_station_01",
    quality: Quality = Quality.GOOD,
    time_source: TimeSource = TimeSource.DEVICE_RTC,
):
    line = json.dumps(
        {
            "code": code,
            "type": "json",
            "data": {
                "node_id": node_id,
                "timestamp": 1_800_000_000,
                "value": value,
            },
        },
        ensure_ascii=False,
    ) + "\n"
    return parse_jsonl_line(
        line,
        source_type=source_type,
        quality=quality,
        time_source=time_source,
        received_at=1_800_000_001,
    )


@dataclass
class _Step:
    contains: str
    rows: list[tuple[Any, ...]]
    rowcount: int | None = None


class _FakeDatabase:
    def __init__(self, steps: list[_Step]) -> None:
        self.steps = steps
        self.executions: list[tuple[str, tuple[Any, ...]]] = []
        self.commits = 0
        self.rollbacks = 0
        self.closes = 0

    def connect(self):
        return _FakeConnection(self)


class _FakeConnection:
    def __init__(self, database: _FakeDatabase) -> None:
        self.database = database

    def cursor(self):
        return _FakeCursor(self.database)

    def commit(self) -> None:
        self.database.commits += 1

    def rollback(self) -> None:
        self.database.rollbacks += 1

    def close(self) -> None:
        self.database.closes += 1


class _FakeCursor:
    def __init__(self, database: _FakeDatabase) -> None:
        self.database = database
        self.rows: list[tuple[Any, ...]] = []
        self.rowcount = -1

    def execute(self, query: str, params=None):
        assert self.database.steps, f"unexpected SQL: {query}"
        step = self.database.steps.pop(0)
        assert step.contains in query
        self.rows = list(step.rows)
        bound = tuple(params or ())
        self.database.executions.append((query, bound))
        self.rowcount = len(self.rows) if step.rowcount is None else step.rowcount
        return self

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    def fetchall(self):
        rows = list(self.rows)
        self.rows.clear()
        return rows

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        return None


def _claimed(*, attempts: int = 1) -> ClaimedInboxMessage:
    message = _message()
    return ClaimedInboxMessage(
        message_id=str(uuid4()),
        trace_id=str(uuid4()),
        fingerprint=message_fingerprint(message),
        node_id=message.node_id,
        metric_code=message.code,
        source_type=message.source_type,
        quality=message.quality,
        time_source=message.time_source,
        raw_json=message.raw_json,
        status=InboxStatus.PROCESSING,
        attempts=attempts,
        received_at=datetime.fromtimestamp(message.received_at, tz=UTC),
        lease_until=NOW + timedelta(seconds=60),
    )


def test_enqueue_persists_raw_packet_before_returning_receipt() -> None:
    database = _FakeDatabase([_Step("INSERT INTO iot.ingest_messages", [], rowcount=1)])
    inbox = PostgresInbox(database.connect, clock=lambda: NOW)

    receipt = inbox.enqueue(_message())

    assert receipt.message_id
    assert receipt.trace_id
    assert receipt.duplicate is False
    assert receipt.status is InboxStatus.RECEIVED
    assert len(receipt.fingerprint) == 64
    query, params = database.executions[0]
    assert "ON CONFLICT (observation_key) DO NOTHING" in query
    assert params[0] == receipt.message_id
    assert params[1] == receipt.trace_id
    assert params[2] == receipt.fingerprint
    assert len(params[3]) == 64
    assert params[7] == "GOOD"
    assert params[8] == "DEVICE_RTC"
    assert json.loads(params[9])["code"] == 41206
    assert params[10] == datetime.fromtimestamp(1_800_000_001, tz=UTC)
    assert database.commits == 1
    assert database.rollbacks == 0
    assert database.closes == 1


def test_postgres_inbox_rejects_password_embedded_in_dsn() -> None:
    with pytest.raises(ValueError, match="must not be embedded"):
        PostgresInbox.from_dsn(
            "host=127.0.0.1 dbname=huahai_iot user=runtime password=leaked"
        )


def test_enqueue_duplicate_returns_existing_deterministic_identity() -> None:
    message = _message()
    existing_message_id = uuid4()
    existing_trace_id = uuid4()
    existing = (
        message_fingerprint(message),
        existing_message_id,
        existing_trace_id,
        "PROCESSED",
    )
    database = _FakeDatabase(
        [
            _Step("INSERT INTO iot.ingest_messages", [], rowcount=0),
            _Step("WHERE observation_key = %s", [existing]),
        ]
    )
    inbox = PostgresInbox(database.connect)

    first_calculation = inbox.enqueue(_message())
    assert first_calculation.duplicate is True
    assert first_calculation.status is None
    assert first_calculation.message_id == str(existing_message_id)
    assert first_calculation.trace_id == str(existing_trace_id)
    params = database.executions[0][1]
    assert params[0] != first_calculation.message_id
    assert params[1] != first_calculation.trace_id
    assert "RETURNING" not in database.executions[0][0]


def test_same_timestamp_different_value_or_source_is_a_conflict() -> None:
    existing = _message(value=6.1, source_type=SourceType.DEVICE)
    for incoming in (
        _message(value=8.9, source_type=SourceType.DEVICE),
        _message(value=6.1, source_type=SourceType.MANUAL),
    ):
        database = _FakeDatabase(
            [
                _Step("INSERT INTO iot.ingest_messages", [], rowcount=0),
                _Step(
                    "WHERE observation_key = %s",
                    [(message_fingerprint(existing), uuid4(), uuid4(), "PROCESSED")],
                ),
            ]
        )
        with pytest.raises(ObservationConflictError, match="same node/code/timestamp"):
            PostgresInbox(database.connect).enqueue(incoming)


def test_enqueue_rolls_back_on_unexpected_driver_row_count() -> None:
    database = _FakeDatabase([_Step("INSERT INTO iot.ingest_messages", [], rowcount=-1)])
    inbox = PostgresInbox(database.connect)

    with pytest.raises(RuntimeError, match="row count"):
        inbox.enqueue(_message())

    assert database.commits == 0
    assert database.rollbacks == 1
    assert database.closes == 1


def test_claim_uses_skip_locked_and_sets_recoverable_lease() -> None:
    message = _message(source_type=SourceType.TEST_GENERATOR)
    message_id = uuid4()
    trace_id = uuid4()
    lease = NOW + timedelta(seconds=45)
    row = (
        message_id,
        trace_id,
        message_fingerprint(message),
        message.node_id,
        message.code,
        message.source_type.value,
        message.quality.value,
        message.time_source.value,
        json.loads(message.raw_json),
        "PROCESSING",
        2,
        datetime.fromtimestamp(message.received_at, tz=UTC),
        lease,
    )
    database = _FakeDatabase([_Step("FOR UPDATE SKIP LOCKED", [row])])
    inbox = PostgresInbox(database.connect, clock=lambda: NOW)

    claimed = inbox.claim(limit=20, lease_seconds=45)

    assert len(claimed) == 1
    assert claimed[0].message_id == str(message_id)
    assert claimed[0].attempts == 2
    assert claimed[0].source_type is SourceType.TEST_GENERATOR
    assert claimed[0].quality is Quality.GOOD
    assert claimed[0].time_source is TimeSource.DEVICE_RTC
    assert json.loads(claimed[0].raw_json)["code"] == 41206
    query, params = database.executions[0]
    assert "status = 'PROCESSING'" in query
    assert params == (NOW, NOW, 20, lease)


def test_mark_failed_uses_exponential_retry_then_dead_letter() -> None:
    retry_claim = _claimed(attempts=3)
    retry_at = NOW + timedelta(seconds=8)
    database = _FakeDatabase([_Step("SET status = %s", [("RETRY", retry_at)])])
    inbox = PostgresInbox(database.connect, clock=lambda: NOW)

    transition = inbox.mark_failed(
        retry_claim,
        RuntimeError("  TDengine   unavailable  "),
        max_attempts=5,
        base_backoff_seconds=2,
        max_backoff_seconds=30,
    )

    assert transition.status is InboxStatus.RETRY
    assert transition.next_attempt_at == retry_at
    params = database.executions[0][1]
    assert params[:3] == ("RETRY", retry_at, "TDengine unavailable")
    assert params[-1] == 3

    dead_claim = _claimed(attempts=5)
    dead_db = _FakeDatabase([_Step("SET status = %s", [("DEAD", None)])])
    dead_inbox = PostgresInbox(dead_db.connect, clock=lambda: NOW)
    dead_transition = dead_inbox.mark_failed(dead_claim, "still unavailable", max_attempts=5)

    assert dead_transition.status is InboxStatus.DEAD
    assert dead_transition.next_attempt_at is None
    assert dead_db.executions[0][1][0:2] == ("DEAD", None)


def test_mark_processed_rejects_stale_worker_attempt() -> None:
    database = _FakeDatabase([_Step("SET status = 'PROCESSED'", [])])
    inbox = PostgresInbox(database.connect, clock=lambda: NOW)

    with pytest.raises(InboxStateConflict, match="no longer current"):
        inbox.mark_processed(_claimed())


def test_mark_failed_redacts_common_secret_forms() -> None:
    claimed = _claimed()
    retry_at = NOW + timedelta(seconds=2)
    database = _FakeDatabase([_Step("SET status = %s", [("RETRY", retry_at)])])
    inbox = PostgresInbox(database.connect, clock=lambda: NOW)

    inbox.mark_failed(
        claimed,
        "password=hunter2 postgresql://worker:private@postgres:5432/iot",
    )

    stored_error = database.executions[0][1][2]
    assert "hunter2" not in stored_error
    assert "private" not in stored_error
    assert stored_error.count("[REDACTED]") == 2


def test_message_fingerprint_is_semantic_and_source_aware() -> None:
    device = _message(source_type=SourceType.DEVICE)
    generated = _message(source_type=SourceType.TEST_GENERATOR)
    suspect_backfill = _message(
        source_type=SourceType.DEVICE,
        quality=Quality.SUSPECT,
        time_source=TimeSource.BACKFILL,
    )

    assert message_fingerprint(device) == message_fingerprint(device)
    assert message_fingerprint(device) != message_fingerprint(generated)
    assert message_fingerprint(device) != message_fingerprint(suspect_backfill)


class _FakeTransport:
    def __init__(self, response: RestResponse) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []

    def post(self, url, body, *, headers, auth, timeout):
        self.calls.append(
            {
                "url": url,
                "body": body,
                "headers": headers,
                "auth": auth,
                "timeout": timeout,
            }
        )
        return self.response


def test_tdengine_writer_builds_safe_deterministic_numeric_insert() -> None:
    transport = _FakeTransport(RestResponse(200, b'{"code":0,"rows":1}'))
    writer = TDengineRestWriter(
        "http://tdengine:6041",
        transport=transport,
        auth=("writer", "not-a-real-secret"),
    )
    message = _message()
    fingerprint = message_fingerprint(message)
    tags = TelemetryTags(
        station_code="pond'01",
        gateway_code="gw-01",
        sensor_code="do-01",
        station_type="AQUACULTURE",
    )

    result = writer.write_numeric(
        message,
        trace_id=str(uuid4()),
        idempotency_key=fingerprint,
        tags=tags,
    )

    assert result.idempotency_key == fingerprint
    assert result.child_table.startswith("t_")
    assert result.affected_rows == 1
    call = transport.calls[0]
    assert call["url"] == "http://tdengine:6041/rest/sql/huahai_telemetry"
    sql = call["body"].decode()
    assert f"INSERT INTO `{result.child_table}` USING `telemetry_numeric`" in sql
    assert "pond''01" in sql
    assert "41206" in sql
    assert "1800000000000" in sql
    assert "not-a-real-secret" not in sql
    assert call["auth"] == ("writer", "not-a-real-secret")


@pytest.mark.parametrize(
    ("status_code", "retryable"),
    [(503, True), (429, True), (400, False), (401, False)],
)
def test_tdengine_writer_classifies_http_failures(status_code: int, retryable: bool) -> None:
    writer = TDengineRestWriter(
        "http://tdengine:6041",
        transport=_FakeTransport(RestResponse(status_code, b"do not echo this body")),
    )

    with pytest.raises(TDengineWriteError) as raised:
        writer.write_numeric(
            _message(),
            trace_id=str(uuid4()),
            idempotency_key=message_fingerprint(_message()),
            tags=TelemetryTags("pond-01", "gw-01", "do-01", "AQUACULTURE"),
        )

    assert raised.value.retryable is retryable
    assert "do not echo" not in str(raised.value)


def test_tdengine_writer_rejects_credentials_in_url_and_non_numeric_metric() -> None:
    with pytest.raises(ValueError, match="must not be embedded"):
        TDengineRestWriter("http://root:secret@tdengine:6041")

    writer = TDengineRestWriter(
        "http://tdengine:6041",
        transport=_FakeTransport(RestResponse(200, b'{"code":0,"rows":1}')),
    )
    heartbeat = _message(code=40105, value=True)
    with pytest.raises(TDengineWriteError, match="not a TDengine numeric") as raised:
        writer.write_numeric(
            heartbeat,
            trace_id=str(uuid4()),
            idempotency_key=message_fingerprint(heartbeat),
            tags=TelemetryTags("pond-01", "gw-01", "online-01", "AQUACULTURE"),
        )
    assert raised.value.retryable is False


def test_tdengine_business_error_is_retried_with_a_finite_attempt_cap() -> None:
    writer = TDengineRestWriter(
        "http://tdengine:6041",
        transport=_FakeTransport(
            RestResponse(200, b'{"code":9731,"desc":"temporary vnode unavailable"}')
        ),
    )
    with pytest.raises(TDengineWriteError, match="rejected") as raised:
        writer.write_numeric(
            _message(),
            trace_id=str(uuid4()),
            idempotency_key=message_fingerprint(_message()),
            tags=TelemetryTags("pond-01", "gw-01", "do-01", "AQUACULTURE"),
        )
    assert raised.value.retryable is True
    assert "vnode" not in str(raised.value)
