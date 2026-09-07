"""Persistence-backed telemetry repository for the first database milestone.

Validated ingress is enqueued in PostgreSQL before returning. Dashboard reads
come only from rows already persisted in TDengine. PostgreSQL persistence for
AI advice and feeding plans is not wired in this milestone, so those methods
fail closed instead of silently falling back to process memory.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, NoReturn, Protocol

from .database import InboxReceipt
from .protocol import ProtocolMessage
from .repository import IngestReceipt, TelemetryRecord

if TYPE_CHECKING:
    from .advice import DecisionAdvice
    from .catalog import InspectionSummary, StationSummary
    from .feeding import FeedingPlan


class InboxAppender(Protocol):
    def enqueue(self, message: ProtocolMessage) -> InboxReceipt: ...

    def is_ready(self) -> bool: ...


class TelemetryQuery(Protocol):
    def latest(
        self, station_id: str, codes: Sequence[int] | None = None
    ) -> list[TelemetryRecord]: ...

    def series(
        self,
        station_id: str,
        codes: Sequence[int] | None = None,
        *,
        limit: int = 500,
        start_timestamp: int | None = None,
        end_timestamp: int | None = None,
    ) -> list[TelemetryRecord]: ...

    def station_ids(self) -> list[str]: ...

    def telemetry_count(self) -> int: ...

    def is_ready(self) -> bool: ...


class StationCatalog(Protocol):
    def stations(self) -> list[StationSummary]: ...

    def inspections(
        self, station_id: str, *, limit: int = 100
    ) -> list[InspectionSummary]: ...


class DurableDomainStorageUnavailable(RuntimeError):
    """The requested durable domain adapter has not been implemented yet."""


@dataclass(frozen=True, slots=True)
class DatabaseReadiness:
    postgres: bool
    tdengine: bool

    @property
    def ready(self) -> bool:
        return self.postgres and self.tdengine


class DatabaseTelemetryRepository:
    """PostgreSQL-inbox/TDengine-query implementation of telemetry storage.

    The worker is a separate runtime component. A successful enqueue means the
    packet is durable in the inbox, not that it is already queryable from
    TDengine or visible on the dashboard.
    """

    def __init__(
        self,
        inbox: InboxAppender,
        query: TelemetryQuery,
        catalog: StationCatalog | None = None,
    ) -> None:
        self._inbox = inbox
        self._query = query
        self._catalog = catalog

    def append_telemetry(self, message: ProtocolMessage) -> IngestReceipt:
        receipt = self._inbox.enqueue(message)
        return IngestReceipt(
            message_id=receipt.message_id,
            trace_id=receipt.trace_id,
            telemetry_id=f"PENDING_TDENGINE:{receipt.message_id}",
            duplicate=receipt.duplicate,
            status="DUPLICATE" if receipt.duplicate else "QUEUED",
        )

    @staticmethod
    def _codes(codes: Iterable[int] | None) -> tuple[int, ...] | None:
        return None if codes is None else tuple(codes)

    def latest(
        self, node_id: str, codes: Iterable[int] | None = None
    ) -> list[TelemetryRecord]:
        return self._query.latest(node_id, self._codes(codes))

    def series(
        self,
        node_id: str,
        codes: Iterable[int] | None = None,
        *,
        limit: int = 500,
        start_timestamp: int | None = None,
        end_timestamp: int | None = None,
    ) -> list[TelemetryRecord]:
        return self._query.series(
            node_id,
            self._codes(codes),
            limit=limit,
            start_timestamp=start_timestamp,
            end_timestamp=end_timestamp,
        )

    def station_ids(self) -> list[str]:
        if self._catalog is not None:
            return [station.station_id for station in self._catalog.stations()]
        return self._query.station_ids()

    def telemetry_count(self) -> int:
        return self._query.telemetry_count()

    def station_summaries(self) -> list[StationSummary]:
        if self._catalog is None:
            self._unsupported("station catalog")
        return self._catalog.stations()

    def refresh_demo_capabilities(self, now: int) -> int:
        refresh = getattr(self._catalog, "refresh_demo_capabilities", None)
        return refresh(now) if refresh is not None else 0

    def inspections(
        self, station_id: str, *, limit: int = 100
    ) -> list[InspectionSummary]:
        if self._catalog is None:
            self._unsupported("inspection catalog")
        return self._catalog.inspections(station_id, limit=limit)

    def aquaculture_snapshot(self, station_id: str) -> dict:
        read = getattr(self._catalog, "aquaculture_snapshot", None)
        if read is None:
            self._unsupported("aquaculture catalog")
        return read(station_id)

    def readiness(self) -> DatabaseReadiness:
        postgres = self._probe(self._inbox.is_ready)
        tdengine = self._probe(self._query.is_ready)
        return DatabaseReadiness(postgres=postgres, tdengine=tdengine)

    @staticmethod
    def _probe(probe) -> bool:
        try:
            return probe() is True
        except Exception:
            return False

    def save_advice(self, advice: DecisionAdvice) -> None:
        del advice
        self._unsupported("decision advice")

    def get_advice(self, advice_id: str) -> DecisionAdvice | None:
        del advice_id
        self._unsupported("decision advice")

    def advice_for_station(self, station_id: str) -> list[DecisionAdvice]:
        del station_id
        self._unsupported("decision advice")

    def save_feeding_plan(self, plan: FeedingPlan) -> None:
        del plan
        self._unsupported("feeding plan")

    def get_feeding_plan(self, plan_id: str) -> FeedingPlan | None:
        del plan_id
        self._unsupported("feeding plan")

    def save_feeding_command(self, command) -> None:
        del command
        self._unsupported("feeding command")

    def get_feeding_command_for_plan(self, plan_id: str):
        del plan_id
        self._unsupported("feeding command")

    @staticmethod
    def _unsupported(domain: str) -> NoReturn:
        raise DurableDomainStorageUnavailable(
            f"durable {domain} storage is not wired in this database milestone"
        )


__all__ = [
    "DatabaseReadiness",
    "DatabaseTelemetryRepository",
    "DurableDomainStorageUnavailable",
    "InboxAppender",
    "StationCatalog",
    "TelemetryQuery",
]
