from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from huahai_iot.database import (
    ClaimedInboxMessage,
    FailureTransition,
    InboxStateConflict,
    InboxStatus,
    TDengineWriteError,
    TelemetryTags,
    message_fingerprint,
)
from huahai_iot.protocol import Quality, SourceType, TimeSource, parse_jsonl_line
from huahai_iot.worker import TelemetryWorker, WorkerConfig


def _message(
    *,
    code: int = 41206,
    value: object = 6.82,
    source_type: SourceType = SourceType.DEVICE,
    quality: Quality = Quality.GOOD,
    time_source: TimeSource = TimeSource.DEVICE_RTC,
):
    line = json.dumps(
        {
            "code": code,
            "type": "json",
            "data": {
                "node_id": "aquaculture_station_01",
                "timestamp": 1_800_000_000,
                "value": value,
            },
        }
    ) + "\n"
    return parse_jsonl_line(
        line,
        received_at=1_800_000_001,
        source_type=source_type,
        quality=quality,
        time_source=time_source,
    )


def _claimed(
    *,
    attempts: int = 1,
    fingerprint: str | None = None,
    code: int = 41206,
    value: object = 6.82,
    source_type: SourceType = SourceType.DEVICE,
    quality: Quality = Quality.GOOD,
    time_source: TimeSource = TimeSource.DEVICE_RTC,
):
    message = _message(
        code=code,
        value=value,
        source_type=source_type,
        quality=quality,
        time_source=time_source,
    )
    return ClaimedInboxMessage(
        message_id=str(uuid4()),
        trace_id=str(uuid4()),
        fingerprint=fingerprint or message_fingerprint(message),
        node_id=message.node_id,
        metric_code=message.code,
        source_type=message.source_type,
        quality=message.quality,
        time_source=message.time_source,
        raw_json=message.raw_json,
        status=InboxStatus.PROCESSING,
        attempts=attempts,
        received_at=datetime.fromtimestamp(message.received_at, tz=UTC),
        lease_until=datetime(2026, 8, 30, 5, 1, tzinfo=UTC),
    )


class _FakeInbox:
    def __init__(self, items, *, lose_on_processed: bool = False) -> None:
        self.items = list(items)
        self.lose_on_processed = lose_on_processed
        self.claim_args = None
        self.processed = []
        self.failed = []

    def claim(self, *, limit: int, lease_seconds: int):
        self.claim_args = (limit, lease_seconds)
        items = list(self.items)
        self.items.clear()
        return items

    def mark_processed(self, claimed):
        if self.lose_on_processed:
            raise InboxStateConflict("lease expired")
        self.processed.append(claimed)

    def mark_failed(
        self,
        claimed,
        error,
        *,
        max_attempts,
        base_backoff_seconds,
        max_backoff_seconds,
    ):
        self.failed.append(
            (
                claimed,
                error,
                max_attempts,
                base_backoff_seconds,
                max_backoff_seconds,
            )
        )
        dead = claimed.attempts >= max_attempts
        status = InboxStatus.DEAD if dead else InboxStatus.RETRY
        next_attempt = None if dead else datetime.now(UTC) + timedelta(seconds=2)
        return FailureTransition(
            message_id=claimed.message_id,
            status=status,
            attempts=claimed.attempts,
            next_attempt_at=next_attempt,
        )


class _FakeWriter:
    def __init__(self, failure: Exception | None = None) -> None:
        self.failure = failure
        self.calls = []

    def write_numeric(self, message, **kwargs):
        self.calls.append((message, kwargs))
        if self.failure is not None:
            raise self.failure
        return object()


class _FakeEventWriter:
    def __init__(self) -> None:
        self.calls = []

    def write_event(self, message, **kwargs) -> None:
        self.calls.append((message, kwargs))


def _tags(_message):
    return TelemetryTags(
        station_code="pond-01",
        gateway_code="gw-01",
        sensor_code="do-01",
        station_type="AQUACULTURE",
        calibration_version="cal-v1",
    )


def test_worker_writes_then_acknowledges_exact_claim() -> None:
    item = _claimed()
    inbox = _FakeInbox([item])
    writer = _FakeWriter()
    worker = TelemetryWorker(
        inbox,
        writer,
        _tags,
        config=WorkerConfig(claim_limit=10, lease_seconds=100),
    )

    result = worker.process_once()

    assert result.claimed == 1
    assert result.processed == 1
    assert result.retried == 0
    assert result.dead == 0
    assert result.lost_lease == 0
    assert inbox.claim_args == (10, 100)
    assert inbox.processed == [item]
    message, kwargs = writer.calls[0]
    assert message.code == item.metric_code
    assert kwargs["trace_id"] == item.trace_id
    assert kwargs["idempotency_key"] == item.fingerprint
    assert kwargs["calibration_version"] == "cal-v1"
    assert len(result.persisted) == 1
    assert result.persisted[0].station_id == "pond-01"
    assert result.persisted[0].code == 41206
    assert result.persisted[0].event == "telemetry.persisted"


def test_worker_preserves_manual_backfill_quality_and_time_source() -> None:
    item = _claimed(
        source_type=SourceType.MANUAL,
        quality=Quality.SUSPECT,
        time_source=TimeSource.BACKFILL,
    )
    inbox = _FakeInbox([item])
    writer = _FakeWriter()
    worker = TelemetryWorker(inbox, writer, _tags)

    result = worker.process_once()

    assert result.processed == 1
    restored = writer.calls[0][0]
    assert restored.source_type is SourceType.MANUAL
    assert restored.quality is Quality.SUSPECT
    assert restored.time_source is TimeSource.BACKFILL


def test_worker_retries_retryable_tdengine_failure() -> None:
    item = _claimed(attempts=2)
    inbox = _FakeInbox([item])
    writer = _FakeWriter(TDengineWriteError("service unavailable", retryable=True))
    worker = TelemetryWorker(
        inbox,
        writer,
        _tags,
        config=WorkerConfig(max_attempts=4, base_backoff_seconds=3),
    )

    result = worker.process_once()

    assert result.processed == 0
    assert result.retried == 1
    assert result.dead == 0
    assert result.failures[0].terminal is False
    assert inbox.failed[0][2:] == (4, 3, 300)


def test_worker_dead_letters_nonretryable_tdengine_failure_immediately() -> None:
    item = _claimed(attempts=1)
    inbox = _FakeInbox([item])
    writer = _FakeWriter(TDengineWriteError("invalid telemetry insert", retryable=False))
    worker = TelemetryWorker(inbox, writer, _tags)

    result = worker.process_once()

    assert result.dead == 1
    assert result.retried == 0
    assert result.failures[0].terminal is True
    # A permanent failure sets max_attempts to the current claim attempt.
    assert inbox.failed[0][2] == item.attempts


def test_worker_dead_letters_tampered_inbox_payload_without_writing() -> None:
    item = _claimed(fingerprint="0" * 64)
    inbox = _FakeInbox([item])
    writer = _FakeWriter()
    worker = TelemetryWorker(inbox, writer, _tags)

    result = worker.process_once()

    assert result.dead == 1
    assert writer.calls == []
    assert result.failures[0].error_type == "InboxPayloadMismatch"


def test_worker_does_not_overwrite_a_reclaimed_attempt() -> None:
    inbox = _FakeInbox([_claimed()], lose_on_processed=True)
    writer = _FakeWriter()
    worker = TelemetryWorker(inbox, writer, _tags)

    result = worker.process_once()

    assert result.processed == 0
    assert result.lost_lease == 1
    assert result.retried == 0
    assert result.dead == 0


def test_worker_caps_unexpected_operational_failure() -> None:
    item = _claimed(attempts=5)
    inbox = _FakeInbox([item])
    writer = _FakeWriter(RuntimeError("temporary client failure"))
    worker = TelemetryWorker(inbox, writer, _tags, config=WorkerConfig(max_attempts=5))

    result = worker.process_once()

    assert result.dead == 1
    assert result.failures[0].error_type == "RuntimeError"
    assert inbox.failed[0][2] == 5


def test_worker_empty_batch_is_a_clean_noop() -> None:
    inbox = _FakeInbox([])
    worker = TelemetryWorker(inbox, _FakeWriter(), _tags)

    result = worker.process_once()

    assert result.claimed == 0
    assert result.processed == 0
    assert result.failures == ()


def test_worker_routes_postgresql_event_without_tdengine_write() -> None:
    item = _claimed(code=40105, value=True)
    inbox = _FakeInbox([item])
    numeric = _FakeWriter()
    events = _FakeEventWriter()
    worker = TelemetryWorker(
        inbox,
        numeric,
        _tags,
        event_writer=events,
    )

    result = worker.process_once()

    assert result.processed == 1
    assert numeric.calls == []
    assert events.calls[0][0].code == 40105
    assert events.calls[0][1]["message_id"] == item.message_id
    assert len(result.persisted) == 1
    assert result.persisted[0].event == "observation.persisted"
    assert result.persisted[0].code == 40105


def test_worker_dual_writes_metric_with_both_storage_targets() -> None:
    item = _claimed(code=42403, value=2000)
    inbox = _FakeInbox([item])
    numeric = _FakeWriter()
    events = _FakeEventWriter()
    worker = TelemetryWorker(
        inbox,
        numeric,
        _tags,
        event_writer=events,
    )

    result = worker.process_once()

    assert result.processed == 1
    assert numeric.calls[0][0].code == 42403
    assert events.calls[0][0].code == 42403
    assert result.persisted[0].code == 42403


def test_worker_dead_letters_pg_metric_when_event_writer_missing() -> None:
    inbox = _FakeInbox([_claimed(code=40105, value=True)])
    worker = TelemetryWorker(inbox, _FakeWriter(), _tags)

    result = worker.process_once()

    assert result.dead == 1
    assert result.failures[0].error_type == "ValueError"


def test_worker_preserves_pg_fact_when_optional_oss_asset_is_not_attached() -> None:
    inbox = _FakeInbox(
        [
            _claimed(
                code=42414,
                value="dna-breed-code",
                source_type=SourceType.LAB,
            )
        ]
    )
    numeric = _FakeWriter()
    events = _FakeEventWriter()
    worker = TelemetryWorker(
        inbox,
        numeric,
        _tags,
        event_writer=events,
    )

    result = worker.process_once()

    assert result.processed == 1
    assert numeric.calls == []
    assert events.calls[0][0].code == 42414
    assert events.calls[0][0].source_type is SourceType.LAB
