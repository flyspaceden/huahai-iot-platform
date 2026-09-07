"""Thread-safe demo repository and persistence-neutral domain records."""

from __future__ import annotations

import hashlib
import threading
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol
from uuid import uuid4

from .protocol import ProtocolMessage

if TYPE_CHECKING:
    from .advice import DecisionAdvice
    from .feeding import FeedingCommand, FeedingPlan


class ObservationConflictError(ValueError):
    """Two different values claim the same v2.1 node/code/second identity."""


@dataclass(frozen=True, slots=True)
class TelemetryRecord:
    telemetry_id: str
    trace_id: str
    message_id: str
    node_id: str
    code: int
    metric_name: str
    unit: str
    value: float | str | bool
    raw_value: str
    timestamp: int
    received_at: int
    source_type: str
    quality: str
    time_source: str

    @property
    def observed_at(self) -> datetime:
        return datetime.fromtimestamp(self.timestamp, tz=UTC)


@dataclass(frozen=True, slots=True)
class IngestReceipt:
    message_id: str
    trace_id: str
    telemetry_id: str
    duplicate: bool
    status: str = "ACCEPTED"


class PlatformRepository(Protocol):
    def append_telemetry(self, message: ProtocolMessage) -> IngestReceipt: ...

    def latest(self, node_id: str, codes: Iterable[int] | None = None) -> list[TelemetryRecord]: ...

    def series(
        self,
        node_id: str,
        codes: Iterable[int] | None = None,
        *,
        limit: int = 500,
        start_timestamp: int | None = None,
        end_timestamp: int | None = None,
    ) -> list[TelemetryRecord]: ...

    def station_ids(self) -> list[str]: ...

    def telemetry_count(self) -> int: ...

    def save_advice(self, advice: DecisionAdvice) -> None: ...

    def get_advice(self, advice_id: str) -> DecisionAdvice | None: ...

    def advice_for_station(self, station_id: str) -> list[DecisionAdvice]: ...

    def save_feeding_plan(self, plan: FeedingPlan) -> None: ...

    def get_feeding_plan(self, plan_id: str) -> FeedingPlan | None: ...

    def save_feeding_command(self, command: FeedingCommand) -> None: ...

    def get_feeding_command_for_plan(self, plan_id: str) -> FeedingCommand | None: ...


class InMemoryPlatformRepository:
    """Deterministic repository used by tests and the zero-infrastructure demo.

    The database deployment uses the same service contracts, but this in-memory
    implementation deliberately keeps the HTTP/TCP demo runnable before Docker
    is available.  It is not advertised as durable storage.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._records: list[TelemetryRecord] = []
        self._dedupe: dict[str, TelemetryRecord] = {}
        self._observation_index: dict[str, TelemetryRecord] = {}
        self._latest: dict[tuple[str, int], TelemetryRecord] = {}
        self._advice: dict[str, DecisionAdvice] = {}
        self._advice_by_station: dict[str, list[str]] = defaultdict(list)
        self._feeding_plans: dict[str, FeedingPlan] = {}
        self._feeding_commands_by_plan: dict[str, FeedingCommand] = {}

    @staticmethod
    def _fingerprint(message: ProtocolMessage) -> str:
        canonical = "\x1f".join(
            (
                message.node_id,
                str(message.code),
                str(message.timestamp),
                message.raw_value,
                message.source_type.value,
                message.quality.value,
                message.time_source.value,
            )
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _observation_key(message: ProtocolMessage) -> str:
        canonical = "\x1f".join(
            (
                message.node_id,
                str(message.code),
                str(message.timestamp),
            )
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def append_telemetry(self, message: ProtocolMessage) -> IngestReceipt:
        fingerprint = self._fingerprint(message)
        observation_key = self._observation_key(message)
        trace_id = f"trace-{fingerprint[:24]}"
        with self._lock:
            existing = self._dedupe.get(fingerprint)
            if existing is not None:
                return IngestReceipt(
                    message_id=existing.message_id,
                    trace_id=existing.trace_id,
                    telemetry_id=existing.telemetry_id,
                    duplicate=True,
                    status="DUPLICATE",
                )
            conflicting = self._observation_index.get(observation_key)
            if conflicting is not None:
                raise ObservationConflictError(
                    "different facts share the same node/code/timestamp identity"
                )
            message_id = f"msg-{uuid4().hex}"
            telemetry_id = f"tel-{uuid4().hex}"
            record = TelemetryRecord(
                telemetry_id=telemetry_id,
                trace_id=trace_id,
                message_id=message_id,
                node_id=message.node_id,
                code=message.code,
                metric_name=message.metric.name,
                unit=message.metric.unit,
                value=message.value,
                raw_value=message.raw_value,
                timestamp=message.timestamp,
                received_at=message.received_at,
                source_type=message.source_type.value,
                quality=message.quality.value,
                time_source=message.time_source.value,
            )
            self._records.append(record)
            self._dedupe[fingerprint] = record
            self._observation_index[observation_key] = record
            latest_key = (record.node_id, record.code)
            current = self._latest.get(latest_key)
            if current is None or (record.timestamp, record.received_at) >= (
                current.timestamp,
                current.received_at,
            ):
                self._latest[latest_key] = record
            return IngestReceipt(message_id, trace_id, telemetry_id, duplicate=False)

    @staticmethod
    def _code_filter(codes: Iterable[int] | None) -> set[int] | None:
        return None if codes is None else {int(code) for code in codes}

    def latest(self, node_id: str, codes: Iterable[int] | None = None) -> list[TelemetryRecord]:
        code_filter = self._code_filter(codes)
        with self._lock:
            values = [
                record
                for (record_node, code), record in self._latest.items()
                if record_node == node_id and (code_filter is None or code in code_filter)
            ]
        return sorted(values, key=lambda item: item.code)

    def series(
        self,
        node_id: str,
        codes: Iterable[int] | None = None,
        *,
        limit: int = 500,
        start_timestamp: int | None = None,
        end_timestamp: int | None = None,
    ) -> list[TelemetryRecord]:
        if isinstance(limit, bool) or limit <= 0:
            raise ValueError("limit must be a positive integer")
        for field, value in (
            ("start_timestamp", start_timestamp),
            ("end_timestamp", end_timestamp),
        ):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value <= 0
            ):
                raise ValueError(f"{field} must be a positive integer")
        if (
            start_timestamp is not None
            and end_timestamp is not None
            and start_timestamp > end_timestamp
        ):
            raise ValueError("start_timestamp must not exceed end_timestamp")
        code_filter = self._code_filter(codes)
        with self._lock:
            values = [
                record
                for record in self._records
                if record.node_id == node_id
                and (code_filter is None or record.code in code_filter)
                and (start_timestamp is None or record.timestamp >= start_timestamp)
                and (end_timestamp is None or record.timestamp <= end_timestamp)
            ]
        values.sort(key=lambda item: (item.timestamp, item.received_at, item.code))
        return values[-limit:]

    def station_ids(self) -> list[str]:
        with self._lock:
            return sorted({record.node_id for record in self._records})

    def telemetry_count(self) -> int:
        with self._lock:
            return len(self._records)

    def save_advice(self, advice: DecisionAdvice) -> None:
        with self._lock:
            is_new = advice.advice_id not in self._advice
            self._advice[advice.advice_id] = advice
            if is_new:
                self._advice_by_station[advice.station_id].append(advice.advice_id)

    def get_advice(self, advice_id: str) -> DecisionAdvice | None:
        with self._lock:
            return self._advice.get(advice_id)

    def advice_for_station(self, station_id: str) -> list[DecisionAdvice]:
        with self._lock:
            return [
                self._advice[advice_id]
                for advice_id in self._advice_by_station.get(station_id, ())
            ]

    def save_feeding_plan(self, plan: FeedingPlan) -> None:
        with self._lock:
            self._feeding_plans[plan.plan_id] = plan

    def get_feeding_plan(self, plan_id: str) -> FeedingPlan | None:
        with self._lock:
            return self._feeding_plans.get(plan_id)

    def save_feeding_command(self, command: FeedingCommand) -> None:
        with self._lock:
            if command.plan_id in self._feeding_commands_by_plan:
                raise ValueError("feeding plan already has a command")
            self._feeding_commands_by_plan[command.plan_id] = command

    def get_feeding_command_for_plan(self, plan_id: str) -> FeedingCommand | None:
        with self._lock:
            return self._feeding_commands_by_plan.get(plan_id)


__all__ = [
    "InMemoryPlatformRepository",
    "IngestReceipt",
    "ObservationConflictError",
    "PlatformRepository",
    "TelemetryRecord",
]
