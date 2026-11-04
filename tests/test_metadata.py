from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from huahai_iot.metadata import (
    MetadataResolutionError,
    PostgresMetadataResolver,
    PostgresObservationEventWriter,
)
from huahai_iot.protocol import parse_jsonl_line


def _message(code: int, value: object):
    return parse_jsonl_line(
        json.dumps(
            {
                "code": code,
                "data": {
                    "node_id": "aquaculture_station_01",
                    "timestamp": 1_800_000_000,
                    "value": value,
                },
            }
        )
        + "\n",
        received_at=1_800_000_001,
    )


class _Database:
    def __init__(
        self,
        rows,
        *,
        rowcount: int | None = None,
        row_sets=None,
    ) -> None:
        self.rows = list(rows)
        self.row_sets = None if row_sets is None else [list(items) for items in row_sets]
        self.rowcount = len(self.rows) if rowcount is None else rowcount
        self.executions = []
        self.commits = 0
        self.rollbacks = 0
        self.closes = 0

    def connect(self):
        return _Connection(self)


class _Connection:
    def __init__(self, database) -> None:
        self.database = database

    def cursor(self):
        return _Cursor(self.database)

    def commit(self) -> None:
        self.database.commits += 1

    def rollback(self) -> None:
        self.database.rollbacks += 1

    def close(self) -> None:
        self.database.closes += 1


class _Cursor:
    def __init__(self, database) -> None:
        self.database = database
        self.rowcount = database.rowcount

    def execute(self, query, params=None) -> None:
        self.database.executions.append((query, tuple(params or ())))

    def fetchall(self):
        if self.database.row_sets is not None:
            return self.database.row_sets.pop(0)
        return list(self.database.rows)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        return None


def test_resolver_requires_exact_active_sensor_binding() -> None:
    station_id = str(uuid4())
    database = _Database(
        [
            (
                station_id,
                "pond-01",
                "gw-01",
                "do-01",
                "AQUACULTURE",
                "cal-v1",
                datetime(2099, 1, 1, tzinfo=UTC),
            )
        ]
    )
    resolver = PostgresMetadataResolver(database.connect)

    tags = resolver(_message(41206, 6.8))

    assert tags.station_id == station_id
    assert tags.station_code == "pond-01"
    assert tags.sensor_code == "do-01"
    assert tags.calibration_version == "cal-v1"
    query, params = database.executions[0]
    assert "sensor.metric_code" in query
    assert params == ("aquaculture_station_01", 41206)
    seen_query, seen_params = database.executions[1]
    assert "SET last_seen_at" in seen_query
    assert seen_params[1] == "aquaculture_station_01"


def test_resolver_rejects_missing_or_ambiguous_binding() -> None:
    with pytest.raises(MetadataResolutionError, match="exactly one"):
        PostgresMetadataResolver(_Database([]).connect)(_message(41206, 6.8))


def test_resolver_rejects_expired_numeric_sensor_calibration() -> None:
    database = _Database(
        [
            (
                str(uuid4()),
                "pond-01",
                "gw-01",
                "do-01",
                "AQUACULTURE",
                "expired-cal",
                datetime(2020, 1, 1, tzinfo=UTC),
            )
        ]
    )
    with pytest.raises(MetadataResolutionError, match="expired"):
        PostgresMetadataResolver(database.connect)(_message(41206, 6.8))
    assert database.rollbacks == 1


def test_event_writer_is_idempotent_by_inbox_message_id() -> None:
    station_id = str(uuid4())
    resolver_db = _Database(
        [(station_id, "pond-01", "gw-01", "AQUACULTURE")]
    )
    tags = PostgresMetadataResolver(resolver_db.connect)(_message(40105, True))
    assert resolver_db.executions[0][1] == (40105, "aquaculture_station_01")
    writer_db = _Database([], rowcount=1)
    writer = PostgresObservationEventWriter(writer_db.connect)
    message_id = str(uuid4())

    writer.write_event(
        _message(40105, True),
        message_id=message_id,
        trace_id=str(uuid4()),
        tags=tags,
    )

    query, params = writer_db.executions[0]
    assert "ON CONFLICT (ingest_message_id) DO NOTHING" in query
    assert params[1] == message_id
    assert params[2] == station_id
    assert params[3] is None
    assert params[4] == 40105
    assert params[5] == "true"
    assert params[9] == "DEVICE_RTC"
    assert json.loads(params[10])["external_asset_status"] == "NOT_REQUIRED"
    assert writer_db.commits == 1


def test_batch_scoped_metric_resolves_unique_active_batch() -> None:
    station_id = str(uuid4())
    batch_id = str(uuid4())
    database = _Database(
        [],
        rowcount=1,
        row_sets=[
            [(station_id, "pond-01", "gw-01", "AQUACULTURE")],
            [(batch_id, "batch-01")],
        ],
    )
    tags = PostgresMetadataResolver(database.connect)(_message(42413, "adult"))
    assert tags.batch_id == batch_id
    assert tags.batch_code == "batch-01"


@pytest.mark.parametrize("batches", [
    [(str(uuid4()), "FARM-A", True), (str(uuid4()), "FARM-B", True)],
    [(None, None, True)],
])
def test_farm_mode_preserves_v1_observations_without_guessing_a_source_batch(batches) -> None:
    station_id = str(uuid4())
    database = _Database([], rowcount=1, row_sets=[
        [(station_id, "pond-base", "gateway-01", "AQUACULTURE")], batches,
    ])
    message = _message(42413, "adult")
    tags = PostgresMetadataResolver(database.connect)(message)
    assert tags.batch_id is None and tags.batch_code is None
    assert tags.batch_context_status == "UNIT_CONTEXT_REQUIRED"
    assert database.commits == 1
    writer_db = _Database([], rowcount=1)
    PostgresObservationEventWriter(writer_db.connect).write_event(message,
        message_id=str(uuid4()), trace_id=str(uuid4()), tags=tags)
    params = writer_db.executions[0][1]
    assert params[3] is None
    assert json.loads(params[-1])["batch_context_status"] == "UNIT_CONTEXT_REQUIRED"


def test_event_writer_rejects_tdengine_only_metric() -> None:
    writer = PostgresObservationEventWriter(_Database([], rowcount=1).connect)
    with pytest.raises(ValueError, match="not targeted"):
        writer.write_event(
            _message(41206, 6.8),
            message_id=str(uuid4()),
            trace_id=str(uuid4()),
            tags=PostgresMetadataResolver(
                _Database(
                    [
                        (
                            str(uuid4()),
                            "pond-01",
                            "gw-01",
                            "do-01",
                            "AQUACULTURE",
                            "cal-v1",
                            datetime(2099, 1, 1, tzinfo=UTC),
                        )
                    ]
                ).connect
            )(_message(41206, 6.8)),
        )
