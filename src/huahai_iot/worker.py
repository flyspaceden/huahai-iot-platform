"""One-shot reliable worker from PostgreSQL inbox to TDengine.

The worker is intentionally independent from API and CLI startup.  A process
supervisor can call :meth:`TelemetryWorker.process_once` repeatedly; tests can
inject an in-memory queue, tag resolver, and writer without network access.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from .database import (
    ClaimedInboxMessage,
    FailureTransition,
    InboxStateConflict,
    InboxStatus,
    TDengineRestWriter,
    TDengineWriteError,
    TelemetryTags,
    message_fingerprint,
)
from .metric_catalog import MetricCatalogSnapshot, legacy_snapshot
from .metrics import StorageTarget
from .protocol import ProtocolMessage, ProtocolValidationError, parse_jsonl_line


class InboxQueue(Protocol):
    def claim(self, *, limit: int, lease_seconds: int) -> list[ClaimedInboxMessage]: ...

    def mark_processed(self, claimed: ClaimedInboxMessage) -> None: ...

    def mark_failed(
        self,
        claimed: ClaimedInboxMessage,
        error: BaseException | str,
        *,
        max_attempts: int,
        base_backoff_seconds: int,
        max_backoff_seconds: int,
    ) -> FailureTransition: ...


class NumericTelemetryWriter(Protocol):
    def write_numeric(
        self,
        message: ProtocolMessage,
        *,
        trace_id: str,
        idempotency_key: str,
        tags: TelemetryTags,
        sequence_no: int | None = None,
        calibration_version: str | None = None,
    ) -> object: ...


class ObservationEventWriter(Protocol):
    def write_event(
        self,
        message: ProtocolMessage,
        *,
        message_id: str,
        trace_id: str,
        tags: TelemetryTags,
    ) -> None: ...


TagResolver = Callable[[ProtocolMessage], TelemetryTags]


@dataclass(frozen=True, slots=True)
class WorkerConfig:
    claim_limit: int = 10
    lease_seconds: int = 120
    max_attempts: int = 5
    base_backoff_seconds: int = 2
    max_backoff_seconds: int = 300

    def __post_init__(self) -> None:
        if isinstance(self.claim_limit, bool) or not 1 <= self.claim_limit <= 1000:
            raise ValueError("claim_limit must be between 1 and 1000")
        if isinstance(self.lease_seconds, bool) or not 1 <= self.lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 1 and 3600")
        if self.lease_seconds < self.claim_limit * 10:
            raise ValueError(
                "lease_seconds must allow at least ten seconds per claimed item"
            )
        if isinstance(self.max_attempts, bool) or self.max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        if isinstance(self.base_backoff_seconds, bool) or self.base_backoff_seconds < 1:
            raise ValueError("base_backoff_seconds must be positive")
        if (
            isinstance(self.max_backoff_seconds, bool)
            or self.max_backoff_seconds < self.base_backoff_seconds
        ):
            raise ValueError("max_backoff_seconds must be at least base_backoff_seconds")


@dataclass(frozen=True, slots=True)
class WorkerItemFailure:
    message_id: str
    error_type: str
    terminal: bool


@dataclass(frozen=True, slots=True)
class PersistedTelemetryEvent:
    event: str
    station_id: str
    code: int
    metric: str
    value: float | str | bool
    unit: str
    timestamp: int
    quality: str
    source_type: str
    time_source: str
    trace_id: str


@dataclass(frozen=True, slots=True)
class WorkerRunResult:
    claimed: int
    processed: int
    retried: int
    dead: int
    lost_lease: int
    failures: tuple[WorkerItemFailure, ...]
    persisted: tuple[PersistedTelemetryEvent, ...]


class InboxPayloadMismatch(ValueError):
    """Durable fields no longer match the retained raw v2.1 object."""


class TelemetryWorker:
    """Claim, validate again, resolve trusted tags, write, and acknowledge."""

    def __init__(
        self,
        inbox: InboxQueue,
        writer: NumericTelemetryWriter | TDengineRestWriter,
        tag_resolver: TagResolver,
        *,
        event_writer: ObservationEventWriter | None = None,
        config: WorkerConfig | None = None,
    ) -> None:
        self._inbox = inbox
        self._writer = writer
        self._tag_resolver = tag_resolver
        self._event_writer = event_writer
        self._config = config or WorkerConfig()

    def process_once(self) -> WorkerRunResult:
        """Process at most one claimed batch and return exact state counts."""

        claimed_items = self._inbox.claim(
            limit=self._config.claim_limit,
            lease_seconds=self._config.lease_seconds,
        )
        processed = 0
        retried = 0
        dead = 0
        lost_lease = 0
        failures: list[WorkerItemFailure] = []
        persisted: list[PersistedTelemetryEvent] = []

        for claimed in claimed_items:
            try:
                restore_catalog = getattr(self._tag_resolver, "metric_catalog_for", None)
                catalog = restore_catalog(claimed) if callable(restore_catalog) else None
                message = self._restore_and_verify(claimed, metric_catalog=catalog)
                if (
                    StorageTarget.OSS in message.metric.storage
                    and StorageTarget.POSTGRESQL not in message.metric.storage
                ):
                    raise ValueError(
                        "OSS-only metric has no governed asset adapter"
                    )
                tags = self._tag_resolver(message)
                if StorageTarget.TDENGINE in message.metric.storage:
                    self._writer.write_numeric(
                        message,
                        trace_id=claimed.trace_id,
                        idempotency_key=claimed.fingerprint,
                        tags=tags,
                        calibration_version=tags.calibration_version,
                    )
                if StorageTarget.POSTGRESQL in message.metric.storage:
                    if self._event_writer is None:
                        raise ValueError(
                            "PostgreSQL-targeted metric has no observation event writer"
                        )
                    self._event_writer.write_event(
                        message,
                        message_id=claimed.message_id,
                        trace_id=claimed.trace_id,
                        tags=tags,
                    )
                self._inbox.mark_processed(claimed)
                processed += 1
                persisted.append(
                    PersistedTelemetryEvent(
                        event=(
                            "telemetry.persisted"
                            if StorageTarget.TDENGINE in message.metric.storage
                            else "observation.persisted"
                        ),
                        station_id=tags.station_code,
                        code=message.code,
                        metric=message.metric.name,
                        value=message.value,
                        unit=message.metric.unit,
                        timestamp=message.timestamp,
                        quality=message.quality.value,
                        source_type=message.source_type.value,
                        time_source=message.time_source.value,
                        trace_id=claimed.trace_id,
                    )
                )
            except InboxStateConflict:
                # Another worker reclaimed the expired lease.  Its attempt is
                # authoritative; the stable TD child table/time makes an exact
                # repeated write idempotent if it has to run again.
                lost_lease += 1
            except TDengineWriteError as exc:
                transition = self._fail(
                    claimed,
                    exc,
                    permanent=not exc.retryable,
                )
                if transition is None:
                    lost_lease += 1
                else:
                    retried, dead = self._count_transition(transition, retried, dead)
                    failures.append(
                        WorkerItemFailure(
                            message_id=claimed.message_id,
                            error_type=type(exc).__name__,
                            terminal=transition.status is InboxStatus.DEAD,
                        )
                    )
            except (ProtocolValidationError, InboxPayloadMismatch, ValueError) as exc:
                transition = self._fail(claimed, exc, permanent=True)
                if transition is None:
                    lost_lease += 1
                else:
                    retried, dead = self._count_transition(transition, retried, dead)
                    failures.append(
                        WorkerItemFailure(
                            message_id=claimed.message_id,
                            error_type=type(exc).__name__,
                            terminal=transition.status is InboxStatus.DEAD,
                        )
                    )
            except Exception as exc:
                # Unexpected operational failures remain retryable but are
                # still capped by max_attempts, preventing an infinite poison
                # message loop.
                transition = self._fail(claimed, exc, permanent=False)
                if transition is None:
                    lost_lease += 1
                else:
                    retried, dead = self._count_transition(transition, retried, dead)
                    failures.append(
                        WorkerItemFailure(
                            message_id=claimed.message_id,
                            error_type=type(exc).__name__,
                            terminal=transition.status is InboxStatus.DEAD,
                        )
                    )

        return WorkerRunResult(
            claimed=len(claimed_items),
            processed=processed,
            retried=retried,
            dead=dead,
            lost_lease=lost_lease,
            failures=tuple(failures),
            persisted=tuple(persisted),
        )

    @staticmethod
    def _restore_and_verify(claimed: ClaimedInboxMessage, *,
                            metric_catalog: MetricCatalogSnapshot | None = None) -> ProtocolMessage:
        message = parse_jsonl_line(
            claimed.raw_json + "\n",
            source_type=claimed.source_type,
            quality=claimed.quality,
            time_source=claimed.time_source,
            received_at=int(claimed.received_at.timestamp()),
            metric_catalog=metric_catalog or legacy_snapshot(),
        )
        if message.node_id != claimed.node_id:
            raise InboxPayloadMismatch("raw node_id differs from durable inbox metadata")
        if message.code != claimed.metric_code:
            raise InboxPayloadMismatch("raw code differs from durable inbox metadata")
        if message_fingerprint(message) != claimed.fingerprint:
            raise InboxPayloadMismatch("raw message differs from its idempotency fingerprint")
        return message

    def _fail(
        self,
        claimed: ClaimedInboxMessage,
        error: Exception,
        *,
        permanent: bool,
    ) -> FailureTransition | None:
        max_attempts = claimed.attempts if permanent else self._config.max_attempts
        try:
            return self._inbox.mark_failed(
                claimed,
                error,
                max_attempts=max_attempts,
                base_backoff_seconds=self._config.base_backoff_seconds,
                max_backoff_seconds=self._config.max_backoff_seconds,
            )
        except InboxStateConflict:
            return None

    @staticmethod
    def _count_transition(
        transition: FailureTransition, retried: int, dead: int
    ) -> tuple[int, int]:
        if transition.status is InboxStatus.RETRY:
            retried += 1
        elif transition.status is InboxStatus.DEAD:
            dead += 1
        else:
            raise RuntimeError("worker received an invalid failure transition")
        return retried, dead


__all__ = [
    "InboxPayloadMismatch",
    "InboxQueue",
    "NumericTelemetryWriter",
    "ObservationEventWriter",
    "PersistedTelemetryEvent",
    "TagResolver",
    "TelemetryWorker",
    "WorkerConfig",
    "WorkerItemFailure",
    "WorkerRunResult",
]
