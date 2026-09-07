from __future__ import annotations

import json

import pytest

from huahai_iot.database import InboxReceipt, InboxStatus
from huahai_iot.persistent_repository import (
    DatabaseTelemetryRepository,
    DurableDomainStorageUnavailable,
)
from huahai_iot.protocol import parse_jsonl_line
from huahai_iot.repository import TelemetryRecord


def _message():
    return parse_jsonl_line(
        json.dumps(
            {
                "code": 41206,
                "data": {
                    "node_id": "pond-01",
                    "timestamp": 1_800_000_000,
                    "value": 6.82,
                },
            }
        )
        + "\n",
        received_at=1_800_000_001,
    )


def _record() -> TelemetryRecord:
    return TelemetryRecord(
        telemetry_id="td-v1-1",
        trace_id="trace-1",
        message_id="NOT_PERSISTED_V1",
        node_id="pond-01",
        code=41206,
        metric_name="溶解氧",
        unit="mg/L",
        value=6.82,
        raw_value="6.82",
        timestamp=1_800_000_000,
        received_at=1_800_000_001,
        source_type="DEVICE",
        quality="GOOD",
        time_source="DEVICE_RTC",
    )


class _Inbox:
    def __init__(self, *, duplicate: bool = False, ready: bool = True) -> None:
        self.duplicate = duplicate
        self.ready = ready
        self.messages = []
        self.probe_calls = 0

    def enqueue(self, message):
        self.messages.append(message)
        return InboxReceipt(
            message_id="00000000-0000-5000-8000-000000000001",
            trace_id="00000000-0000-5000-8000-000000000002",
            fingerprint="a" * 64,
            duplicate=self.duplicate,
            status=None if self.duplicate else InboxStatus.RECEIVED,
        )

    def is_ready(self):
        self.probe_calls += 1
        if isinstance(self.ready, Exception):
            raise self.ready
        return self.ready


class _Query:
    def __init__(self, *, ready: bool = True) -> None:
        self.ready = ready
        self.calls = []
        self.probe_calls = 0

    def latest(self, station_id, codes=None):
        self.calls.append(("latest", station_id, codes))
        return [_record()]

    def series(
        self,
        station_id,
        codes=None,
        *,
        limit=500,
        start_timestamp=None,
        end_timestamp=None,
    ):
        self.calls.append(
            (
                "series",
                station_id,
                codes,
                limit,
                start_timestamp,
                end_timestamp,
            )
        )
        return [_record()]

    def station_ids(self):
        self.calls.append(("station_ids",))
        return ["pond-01"]

    def telemetry_count(self):
        self.calls.append(("telemetry_count",))
        return 1

    def is_ready(self):
        self.probe_calls += 1
        if isinstance(self.ready, Exception):
            raise self.ready
        return self.ready


class _Catalog:
    def __init__(self) -> None:
        self.calls = []

    def stations(self):
        self.calls.append(("stations",))
        return [type("Station", (), {"station_id": "pond-01"})()]

    def inspections(self, station_id, *, limit=100):
        self.calls.append(("inspections", station_id, limit))
        return ["inspection-summary"]


def test_append_enqueues_postgres_and_does_not_claim_tdengine_visibility() -> None:
    inbox = _Inbox()
    query = _Query()
    repository = DatabaseTelemetryRepository(inbox, query)
    message = _message()

    receipt = repository.append_telemetry(message)

    assert inbox.messages == [message]
    assert query.calls == []
    assert receipt.message_id == "00000000-0000-5000-8000-000000000001"
    assert receipt.trace_id == "00000000-0000-5000-8000-000000000002"
    assert receipt.telemetry_id.startswith("PENDING_TDENGINE:")
    assert receipt.status == "QUEUED"
    assert receipt.duplicate is False


def test_append_duplicate_preserves_inbox_deduplication_result() -> None:
    repository = DatabaseTelemetryRepository(_Inbox(duplicate=True), _Query())

    receipt = repository.append_telemetry(_message())

    assert receipt.duplicate is True
    assert receipt.status == "DUPLICATE"


def test_all_dashboard_queries_delegate_only_to_tdengine() -> None:
    inbox = _Inbox()
    query = _Query()
    repository = DatabaseTelemetryRepository(inbox, query)

    assert repository.latest("pond-01", (code for code in [41206])) == [_record()]
    assert repository.series(
        "pond-01",
        [41206],
        limit=25,
        start_timestamp=1_799_999_000,
        end_timestamp=1_800_001_000,
    ) == [_record()]
    assert repository.station_ids() == ["pond-01"]
    assert repository.telemetry_count() == 1

    assert inbox.messages == []
    assert query.calls == [
        ("latest", "pond-01", (41206,)),
        ("series", "pond-01", (41206,), 25, 1_799_999_000, 1_800_001_000),
        ("station_ids",),
        ("telemetry_count",),
    ]


@pytest.mark.parametrize(
    ("method", "arguments"),
    [
        ("save_advice", (object(),)),
        ("get_advice", ("advice-1",)),
        ("advice_for_station", ("pond-01",)),
        ("save_feeding_plan", (object(),)),
        ("get_feeding_plan", ("plan-1",)),
        ("save_feeding_command", (object(),)),
        ("get_feeding_command_for_plan", ("plan-1",)),
    ],
)
def test_unwired_decision_and_control_storage_fails_closed(method, arguments) -> None:
    repository = DatabaseTelemetryRepository(_Inbox(), _Query())

    with pytest.raises(DurableDomainStorageUnavailable, match="not wired"):
        getattr(repository, method)(*arguments)


def test_readiness_checks_both_databases_even_when_one_fails() -> None:
    inbox = _Inbox(ready=RuntimeError("postgres unavailable"))
    query = _Query(ready=True)
    repository = DatabaseTelemetryRepository(inbox, query)

    readiness = repository.readiness()

    assert readiness.postgres is False
    assert readiness.tdengine is True
    assert readiness.ready is False
    assert inbox.probe_calls == 1
    assert query.probe_calls == 1


def test_catalog_queries_use_postgresql_catalog_adapter() -> None:
    catalog = _Catalog()
    repository = DatabaseTelemetryRepository(_Inbox(), _Query(), catalog=catalog)

    assert repository.station_summaries()[0].station_id == "pond-01"
    assert repository.station_ids() == ["pond-01"]
    assert repository.inspections("pond-01", limit=25) == ["inspection-summary"]
    assert catalog.calls == [
        ("stations",),
        ("stations",),
        ("inspections", "pond-01", 25),
    ]
