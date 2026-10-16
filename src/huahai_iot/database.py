"""Durable PostgreSQL inbox and TDengine REST write adapter.

The ingest boundary persists every validated v2.1 message in PostgreSQL before
the asynchronous worker attempts a TDengine write.  The adapters in this
module are deliberately dependency-injectable: unit tests use fake database
connections and a fake HTTP transport, while deployment code may construct a
``PostgresInbox`` from a DSN and inject credentials from secret files.

No adapter in this module logs connection strings, passwords, raw HTTP
authorization headers, or complete remote response bodies.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request
from uuid import NAMESPACE_URL, UUID, uuid5

from .metrics import StorageTarget, require_metric
from .protocol import ProtocolMessage, Quality, SourceType, TimeSource
from .repository import ObservationConflictError, TelemetryRecord


class InboxStatus(StrEnum):
    """States supported by ``iot.ingest_messages`` for valid inbox records."""

    RECEIVED = "RECEIVED"
    PROCESSING = "PROCESSING"
    PROCESSED = "PROCESSED"
    RETRY = "RETRY"
    REJECTED = "REJECTED"
    DEAD = "DEAD"


@dataclass(frozen=True, slots=True)
class InboxReceipt:
    """Result returned after the raw v2.1 packet is durably enqueued."""

    message_id: str
    trace_id: str
    fingerprint: str
    duplicate: bool
    # The ingest role can read only identity columns needed to distinguish an
    # exact duplicate from a same-second value/source conflict; payload and
    # mutable processing details remain outside its read grant.
    status: InboxStatus | None


@dataclass(frozen=True, slots=True)
class ClaimedInboxMessage:
    """A leased inbox record owned by one worker attempt."""

    message_id: str
    trace_id: str
    fingerprint: str
    node_id: str
    metric_code: int
    source_type: SourceType
    quality: Quality
    time_source: TimeSource
    raw_json: str
    status: InboxStatus
    attempts: int
    received_at: datetime
    lease_until: datetime | None


@dataclass(frozen=True, slots=True)
class FailureTransition:
    """Retry/dead-letter decision committed for one claimed record."""

    message_id: str
    status: InboxStatus
    attempts: int
    next_attempt_at: datetime | None


class InboxStateConflict(RuntimeError):
    """The worker no longer owns the claimed attempt it tried to update."""


class DatabaseCursor(Protocol):
    rowcount: int

    def execute(self, query: str, params: Sequence[Any] | None = None) -> Any: ...

    def fetchone(self) -> Sequence[Any] | None: ...

    def fetchall(self) -> Sequence[Sequence[Any]]: ...

    def __enter__(self) -> DatabaseCursor: ...

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None: ...


class DatabaseConnection(Protocol):
    def cursor(self) -> DatabaseCursor: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def close(self) -> None: ...


ConnectionFactory = Callable[[], DatabaseConnection]
Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("datetime values must be timezone-aware")
    return value.astimezone(UTC)


def _uuid_text(value: object, field: str) -> str:
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError, AttributeError) as exc:
        raise RuntimeError(f"database returned an invalid {field}") from exc


def _json_text(value: object) -> str:
    # Verify that a text value returned by the driver still contains one JSON
    # object.  Keeping the original compact form is not required once it has
    # crossed the durable JSONB boundary.
    decoded = json.loads(value) if isinstance(value, str) else value
    if not isinstance(decoded, dict):
        raise RuntimeError("inbox raw_json must decode to an object")
    return json.dumps(decoded, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def message_fingerprint(message: ProtocolMessage) -> str:
    """Return the semantic first-phase idempotency key for a v2.1 message.

    v2.1 has no mandatory gateway sequence/message id yet.  The frozen design
    therefore uses node, metric, observation time, unmodified wire value, and
    source as its internal deduplication tuple.
    """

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


def observation_key(message: ProtocolMessage) -> str:
    """Identity available before v2.2 adds sensor sequence/message IDs."""

    canonical = "\x1f".join(
        (
            message.node_id,
            str(message.code),
            str(message.timestamp),
        )
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class PostgresInbox:
    """Reliable ``iot.ingest_messages`` queue using short transactions."""

    _INSERT_SQL = """
        INSERT INTO iot.ingest_messages (
            message_id, trace_id, fingerprint, observation_key,
            node_id, metric_code, source_type,
            quality, time_source, raw_json, status, attempts, received_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, 'RECEIVED', 0, %s)
        ON CONFLICT (observation_key) DO NOTHING
    """
    _EXISTING_SQL = """
        SELECT fingerprint, message_id, trace_id, status
        FROM iot.ingest_messages
        WHERE observation_key = %s
    """
    _CLAIM_SQL = """
        WITH claimable AS (
            SELECT message_id
            FROM iot.ingest_messages
            WHERE (
                status IN ('RECEIVED', 'RETRY')
                AND COALESCE(next_attempt_at, received_at) <= %s
            ) OR (
                status = 'PROCESSING'
                AND next_attempt_at IS NOT NULL
                AND next_attempt_at <= %s
            )
            ORDER BY COALESCE(next_attempt_at, received_at), received_at, message_id
            FOR UPDATE SKIP LOCKED
            LIMIT %s
        )
        UPDATE iot.ingest_messages AS inbox
        SET status = 'PROCESSING',
            attempts = inbox.attempts + 1,
            next_attempt_at = %s,
            processed_at = NULL,
            last_error = NULL
        FROM claimable
        WHERE inbox.message_id = claimable.message_id
        RETURNING inbox.message_id, inbox.trace_id, inbox.fingerprint,
                  inbox.node_id, inbox.metric_code, inbox.source_type,
                  inbox.quality, inbox.time_source, inbox.raw_json,
                  inbox.status, inbox.attempts,
                  inbox.received_at, inbox.next_attempt_at
    """
    _MARK_PROCESSED_SQL = """
        UPDATE iot.ingest_messages
        SET status = 'PROCESSED', processed_at = %s,
            next_attempt_at = NULL, last_error = NULL
        WHERE message_id = %s
          AND status = 'PROCESSING'
          AND attempts = %s
        RETURNING status
    """
    _MARK_FAILED_SQL = """
        UPDATE iot.ingest_messages
        SET status = %s, next_attempt_at = %s,
            processed_at = NULL, last_error = %s
        WHERE message_id = %s
          AND status = 'PROCESSING'
          AND attempts = %s
        RETURNING status, next_attempt_at
    """

    def __init__(self, connection_factory: ConnectionFactory, *, clock: Clock = utc_now) -> None:
        self._connection_factory = connection_factory
        self._clock = clock

    @classmethod
    def from_dsn(cls, dsn: str, *, clock: Clock = utc_now) -> PostgresInbox:
        """Build an inbox from a password-free libpq DSN.

        Deployment composition uses :mod:`huahai_iot.runtime` so the password
        comes from a protected file. This convenience constructor rejects an
        embedded password rather than normalizing an unsafe example.
        """

        if not isinstance(dsn, str) or not dsn.strip():
            raise ValueError("PostgreSQL DSN must not be empty")

        import psycopg
        from psycopg.conninfo import conninfo_to_dict

        try:
            parsed = conninfo_to_dict(dsn)
        except Exception as exc:
            raise ValueError("PostgreSQL DSN is invalid") from exc
        if parsed.get("password"):
            raise ValueError("PostgreSQL password must not be embedded in the DSN")

        def connect() -> DatabaseConnection:
            return psycopg.connect(dsn)  # type: ignore[return-value]

        return cls(connect, clock=clock)

    @contextmanager
    def _connection(self):
        connection = self._connection_factory()
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def enqueue(self, message: ProtocolMessage) -> InboxReceipt:
        """Persist one validated packet before any downstream write occurs."""

        fingerprint = message_fingerprint(message)
        identity = observation_key(message)
        message_id = str(uuid5(NAMESPACE_URL, f"huahai-message:{identity}"))
        trace_id = str(uuid5(NAMESPACE_URL, f"huahai-ingest:{identity}"))
        received_at = datetime.fromtimestamp(message.received_at, tz=UTC)
        params = (
            message_id,
            trace_id,
            fingerprint,
            identity,
            message.node_id,
            message.code,
            message.source_type.value,
            message.quality.value,
            message.time_source.value,
            message.raw_json,
            received_at,
        )
        with self._connection() as connection, connection.cursor() as cursor:
            cursor.execute(self._INSERT_SQL, params)
            if cursor.rowcount not in (0, 1):
                raise RuntimeError("unexpected PostgreSQL inbox insert row count")
            duplicate = cursor.rowcount == 0
            status = None if duplicate else InboxStatus.RECEIVED
            if duplicate:
                cursor.execute(self._EXISTING_SQL, (identity,))
                existing = cursor.fetchone()
                if existing is None:
                    raise RuntimeError("conflicting observation disappeared during enqueue")
                if str(existing[0]) != fingerprint:
                    raise ObservationConflictError(
                        "different facts share the same node/code/timestamp identity"
                    )
                message_id = _uuid_text(existing[1], "message_id")
                trace_id = _uuid_text(existing[2], "trace_id")
            return InboxReceipt(
                message_id=message_id,
                trace_id=trace_id,
                fingerprint=fingerprint,
                duplicate=duplicate,
                status=status,
            )

    def is_ready(self) -> bool:
        """Return whether PostgreSQL accepts a minimal query.

        This is a connectivity/readiness probe only. It does not prove that
        migrations, grants, the worker, or downstream TDengine writes are
        correct.
        """

        with self._connection() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            row = cursor.fetchone()
            return row is not None and len(row) == 1 and row[0] == 1

    def claim(self, *, limit: int = 100, lease_seconds: int = 60) -> list[ClaimedInboxMessage]:
        """Atomically lease due rows, including expired PROCESSING leases."""

        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer between 1 and 1000")
        if (
            isinstance(lease_seconds, bool)
            or not isinstance(lease_seconds, int)
            or not 1 <= lease_seconds <= 3600
        ):
            raise ValueError("lease_seconds must be an integer between 1 and 3600")
        now = _aware_utc(self._clock())
        lease_until = now + timedelta(seconds=lease_seconds)
        with self._connection() as connection, connection.cursor() as cursor:
            cursor.execute(self._CLAIM_SQL, (now, now, limit, lease_until))
            return [self._claimed_from_row(row) for row in cursor.fetchall()]

    @staticmethod
    def _claimed_from_row(row: Sequence[Any]) -> ClaimedInboxMessage:
        received_at = _aware_utc(row[11])
        lease_until = None if row[12] is None else _aware_utc(row[12])
        return ClaimedInboxMessage(
            message_id=_uuid_text(row[0], "message_id"),
            trace_id=_uuid_text(row[1], "trace_id"),
            fingerprint=str(row[2]),
            node_id=str(row[3]),
            metric_code=int(row[4]),
            source_type=SourceType(str(row[5])),
            quality=Quality(str(row[6])),
            time_source=TimeSource(str(row[7])),
            raw_json=_json_text(row[8]),
            status=InboxStatus(str(row[9])),
            attempts=int(row[10]),
            received_at=received_at,
            lease_until=lease_until,
        )

    def mark_processed(self, claimed: ClaimedInboxMessage) -> None:
        """Acknowledge only the exact attempt that still owns the lease."""

        processed_at = _aware_utc(self._clock())
        with self._connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                self._MARK_PROCESSED_SQL,
                (processed_at, claimed.message_id, claimed.attempts),
            )
            if cursor.fetchone() is None:
                raise InboxStateConflict("claimed inbox lease is no longer current")

    def mark_failed(
        self,
        claimed: ClaimedInboxMessage,
        error: BaseException | str,
        *,
        max_attempts: int = 5,
        base_backoff_seconds: int = 2,
        max_backoff_seconds: int = 300,
    ) -> FailureTransition:
        """Schedule exponential retry or move the current attempt to DEAD."""

        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or max_attempts < 1:
            raise ValueError("max_attempts must be a positive integer")
        if (
            isinstance(base_backoff_seconds, bool)
            or not isinstance(base_backoff_seconds, int)
            or base_backoff_seconds < 1
        ):
            raise ValueError("base_backoff_seconds must be a positive integer")
        if (
            isinstance(max_backoff_seconds, bool)
            or not isinstance(max_backoff_seconds, int)
            or max_backoff_seconds < base_backoff_seconds
        ):
            raise ValueError("max_backoff_seconds must be at least the base backoff")

        now = _aware_utc(self._clock())
        dead = claimed.attempts >= max_attempts
        status = InboxStatus.DEAD if dead else InboxStatus.RETRY
        if dead:
            next_attempt_at = None
        else:
            exponent = max(0, claimed.attempts - 1)
            delay = min(max_backoff_seconds, base_backoff_seconds * (2**exponent))
            next_attempt_at = now + timedelta(seconds=delay)
        safe_error = _safe_error(error)

        with self._connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                self._MARK_FAILED_SQL,
                (
                    status.value,
                    next_attempt_at,
                    safe_error,
                    claimed.message_id,
                    claimed.attempts,
                ),
            )
            row = cursor.fetchone()
            if row is None:
                raise InboxStateConflict("claimed inbox lease is no longer current")
        return FailureTransition(
            message_id=claimed.message_id,
            status=status,
            attempts=claimed.attempts,
            next_attempt_at=next_attempt_at,
        )


def _safe_error(error: BaseException | str) -> str:
    message = str(error)
    normalized = " ".join(message.split())
    if not normalized:
        normalized = type(error).__name__ if isinstance(error, BaseException) else "unknown error"
    normalized = re.sub(
        r"(?i)\b(password|passwd|authorization|token|secret)\s*[:=]\s*[^\s,;]+",
        r"\1=[REDACTED]",
        normalized,
    )
    normalized = re.sub(r"(://[^:/\s]+:)[^@\s]+(@)", r"\1[REDACTED]\2", normalized)
    return normalized[:1000]


@dataclass(frozen=True, slots=True)
class TelemetryTags:
    """Identity tags resolved from trusted station/gateway/sensor metadata."""

    station_code: str
    gateway_code: str
    sensor_code: str
    station_type: str
    station_id: str | None = None
    calibration_version: str | None = None
    batch_id: str | None = None
    batch_code: str | None = None
    batch_context_status: str | None = None


@dataclass(frozen=True, slots=True)
class RestResponse:
    status_code: int
    body: bytes


class RestTransport(Protocol):
    def post(
        self,
        url: str,
        body: bytes,
        *,
        headers: Mapping[str, str],
        auth: tuple[str, str] | None,
        timeout: float,
    ) -> RestResponse: ...


class UrllibRestTransport:
    """Small standard-library transport; callers inject auth from secrets."""

    def post(
        self,
        url: str,
        body: bytes,
        *,
        headers: Mapping[str, str],
        auth: tuple[str, str] | None,
        timeout: float,
    ) -> RestResponse:
        request_headers = dict(headers)
        if auth is not None:
            token = base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode("ascii")
            request_headers["Authorization"] = f"Basic {token}"
        request = urllib_request.Request(url, data=body, headers=request_headers, method="POST")
        try:
            with urllib_request.urlopen(request, timeout=timeout) as response:  # noqa: S310
                return RestResponse(status_code=int(response.status), body=response.read())
        except urllib_error.HTTPError as exc:
            return RestResponse(status_code=exc.code, body=exc.read(2048))
        except urllib_error.URLError as exc:
            raise TDengineWriteError("TDengine REST transport failed", retryable=True) from exc


class TDengineWriteError(RuntimeError):
    """Safe write failure classification used by the retry worker."""

    def __init__(self, message: str, *, retryable: bool) -> None:
        self.retryable = retryable
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class TDengineWriteResult:
    idempotency_key: str
    trace_id: str
    child_table: str
    affected_rows: int


class TDengineQueryError(RuntimeError):
    """Safe query failure classification for the dashboard read path."""

    def __init__(self, message: str, *, retryable: bool) -> None:
        self.retryable = retryable
        super().__init__(message)


_DATABASE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_HEX_64 = re.compile(r"^[0-9a-f]{64}$")
_QUALITY_CODE = {
    Quality.GOOD: 0,
    Quality.SUSPECT: 1,
    Quality.BAD: 2,
    Quality.MISSING: 3,
}
_SOURCE_CODE = {
    SourceType.DEVICE: 0,
    SourceType.TEST_GENERATOR: 1,
    SourceType.MANUAL: 2,
    SourceType.LAB: 3,
    SourceType.AI_DERIVED: 4,
}
_TIME_SOURCE_CODE = {
    TimeSource.DEVICE_RTC: 0,
    TimeSource.SERVER_RECEIVE: 1,
    TimeSource.BACKFILL: 2,
}


class TDengineRestWriter:
    """Write one numeric v2.1 observation through taosAdapter REST SQL."""

    def __init__(
        self,
        endpoint: str,
        *,
        transport: RestTransport | None = None,
        auth: tuple[str, str] | None = None,
        database: str = "huahai_telemetry",
        timeout_seconds: float = 5.0,
    ) -> None:
        parsed = urllib_parse.urlsplit(endpoint)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("TDengine endpoint must be an absolute HTTP(S) URL")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("TDengine credentials must not be embedded in the endpoint URL")
        if parsed.query or parsed.fragment:
            raise ValueError("TDengine endpoint must not contain a query or fragment")
        if not _DATABASE_NAME.fullmatch(database):
            raise ValueError("invalid TDengine database name")
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be a positive finite number")
        if auth is not None and (not auth[0] or not auth[1]):
            raise ValueError("TDengine auth requires non-empty username and password")
        self._url = f"{endpoint.rstrip('/')}/rest/sql/{database}"
        self._transport = transport or UrllibRestTransport()
        self._auth = auth
        self._timeout = float(timeout_seconds)

    def write_numeric(
        self,
        message: ProtocolMessage,
        *,
        trace_id: str,
        idempotency_key: str,
        tags: TelemetryTags,
        sequence_no: int | None = None,
        calibration_version: str | None = None,
    ) -> TDengineWriteResult:
        if not message.metric.is_numeric or StorageTarget.TDENGINE not in message.metric.storage:
            raise TDengineWriteError("metric is not a TDengine numeric observation", retryable=False)
        if isinstance(message.value, bool) or not isinstance(message.value, (int, float)):
            raise TDengineWriteError("numeric metric has a non-numeric value", retryable=False)
        value = float(message.value)
        if not math.isfinite(value):
            raise TDengineWriteError("numeric metric value is not finite", retryable=False)
        if not _HEX_64.fullmatch(idempotency_key):
            raise ValueError("idempotency_key must be a lowercase SHA-256 hex digest")
        trace_id = _bounded_text(trace_id, "trace_id", 64)
        raw_value = _bounded_text(message.raw_value, "raw_value", 64, allow_empty=True)
        calibration = _optional_bounded_text(calibration_version, "calibration_version", 32)
        station_code = _bounded_text(tags.station_code, "station_code", 64)
        gateway_code = _bounded_text(tags.gateway_code, "gateway_code", 64)
        sensor_code = _bounded_text(tags.sensor_code, "sensor_code", 64)
        station_type = _bounded_text(tags.station_type, "station_type", 24)
        unit = _bounded_text(message.metric.unit, "unit", 24, allow_empty=True)
        if sequence_no is not None and (isinstance(sequence_no, bool) or not isinstance(sequence_no, int)):
            raise ValueError("sequence_no must be an integer when supplied")

        child_table = "t_" + hashlib.sha256(
            "\x1f".join(
                (station_code, gateway_code, sensor_code, str(message.code))
            ).encode("utf-8")
        ).hexdigest()[:24]
        sql = self._insert_sql(
            child_table=child_table,
            message=message,
            value=value,
            trace_id=trace_id,
            raw_value=raw_value,
            sequence_no=sequence_no,
            calibration_version=calibration,
            station_code=station_code,
            gateway_code=gateway_code,
            sensor_code=sensor_code,
            station_type=station_type,
            unit=unit,
        )
        response = self._transport.post(
            self._url,
            sql.encode("utf-8"),
            headers={"Content-Type": "text/plain; charset=utf-8"},
            auth=self._auth,
            timeout=self._timeout,
        )
        if not 200 <= response.status_code < 300:
            retryable = response.status_code == 429 or response.status_code >= 500
            raise TDengineWriteError(
                f"TDengine REST returned HTTP {response.status_code}", retryable=retryable
            )
        try:
            payload = json.loads(response.body)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise TDengineWriteError("TDengine REST returned invalid JSON", retryable=True) from exc
        if not isinstance(payload, dict) or payload.get("code") != 0:
            raise TDengineWriteError(
                "TDengine rejected the telemetry insert", retryable=True
            )
        rows = payload.get("rows", 0)
        if isinstance(rows, bool) or not isinstance(rows, int) or rows < 0:
            raise TDengineWriteError("TDengine REST returned an invalid row count", retryable=True)
        return TDengineWriteResult(
            idempotency_key=idempotency_key,
            trace_id=trace_id,
            child_table=child_table,
            affected_rows=rows,
        )

    @staticmethod
    def _insert_sql(
        *,
        child_table: str,
        message: ProtocolMessage,
        value: float,
        trace_id: str,
        raw_value: str,
        sequence_no: int | None,
        calibration_version: str | None,
        station_code: str,
        gateway_code: str,
        sensor_code: str,
        station_type: str,
        unit: str,
    ) -> str:
        observed_ms = message.timestamp * 1000
        received_ms = message.received_at * 1000
        sequence_sql = "NULL" if sequence_no is None else str(sequence_no)
        calibration_sql = _sql_literal(calibration_version)
        tags = ", ".join(
            (
                _sql_literal(station_code),
                _sql_literal(gateway_code),
                _sql_literal(sensor_code),
                str(message.code),
                _sql_literal(unit),
                _sql_literal(station_type),
            )
        )
        values = ", ".join(
            (
                str(observed_ms),
                repr(value),
                str(received_ms),
                str(_QUALITY_CODE[message.quality]),
                str(_SOURCE_CODE[message.source_type]),
                str(_TIME_SOURCE_CODE[message.time_source]),
                sequence_sql,
                _sql_literal(raw_value),
                calibration_sql,
                _sql_literal(trace_id),
            )
        )
        return (
            f"INSERT INTO `{child_table}` USING `telemetry_numeric` "
            f"TAGS ({tags}) VALUES ({values})"
        )


_TELEMETRY_COLUMNS = (
    "observed_at",
    "value",
    "received_at",
    "quality",
    "source_type",
    "time_source",
    "raw_value",
    "trace_id",
    "station_code",
    "metric_code",
    "unit",
)
_QUALITY_FROM_CODE = {value: key.value for key, value in _QUALITY_CODE.items()}
_SOURCE_FROM_CODE = {value: key.value for key, value in _SOURCE_CODE.items()}
_TIME_SOURCE_FROM_CODE = {value: key.value for key, value in _TIME_SOURCE_CODE.items()}


class TDengineRestQuery:
    """Read persisted numeric telemetry from taosAdapter REST SQL.

    Only fixed query shapes are exposed. Identifiers are static, values are
    validated and escaped, and responses are checked against TDengine's
    ``column_meta``/``data``/``rows`` envelope. This synchronous first-stage
    adapter does not imply a streaming or production-scale dashboard path.
    """

    def __init__(
        self,
        endpoint: str,
        *,
        transport: RestTransport | None = None,
        auth: tuple[str, str] | None = None,
        database: str = "huahai_telemetry",
        timeout_seconds: float = 5.0,
    ) -> None:
        parsed = urllib_parse.urlsplit(endpoint)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("TDengine endpoint must be an absolute HTTP(S) URL")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("TDengine credentials must not be embedded in the endpoint URL")
        if parsed.query or parsed.fragment:
            raise ValueError("TDengine endpoint must not contain a query or fragment")
        if not _DATABASE_NAME.fullmatch(database):
            raise ValueError("invalid TDengine database name")
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be a positive finite number")
        if auth is not None and (not auth[0] or not auth[1]):
            raise ValueError("TDengine auth requires non-empty username and password")
        self._url = f"{endpoint.rstrip('/')}/rest/sql/{database}"
        self._transport = transport or UrllibRestTransport()
        self._auth = auth
        self._timeout = float(timeout_seconds)

    def latest(
        self, station_id: str, codes: Sequence[int] | None = None
    ) -> list[TelemetryRecord]:
        where = self._where(station_id, codes)
        sql = (
            f"SELECT {self._latest_select()} FROM `telemetry_numeric` "
            f"WHERE {where} PARTITION BY metric_code"
        )
        rows = self._execute(sql, _TELEMETRY_COLUMNS)
        records = [self._telemetry_from_row(row) for row in rows]
        return sorted(records, key=lambda record: record.code)

    def series(
        self,
        station_id: str,
        codes: Sequence[int] | None = None,
        *,
        limit: int = 500,
        start_timestamp: int | None = None,
        end_timestamp: int | None = None,
    ) -> list[TelemetryRecord]:
        safe_limit = self._safe_limit(limit)
        where = self._where(
            station_id,
            codes,
            start_timestamp=start_timestamp,
            end_timestamp=end_timestamp,
        )
        sql = (
            f"SELECT {self._telemetry_select()} FROM `telemetry_numeric` "
            f"WHERE {where} ORDER BY ts DESC LIMIT {safe_limit}"
        )
        rows = self._execute(sql, _TELEMETRY_COLUMNS)
        records = [self._telemetry_from_row(row) for row in rows]
        return sorted(
            records,
            key=lambda record: (record.timestamp, record.received_at, record.code),
        )

    def station_ids(self) -> list[str]:
        rows = self._execute(
            "SELECT DISTINCT station_code FROM `telemetry_numeric` ORDER BY station_code",
            ("station_code",),
        )
        stations: list[str] = []
        for row in rows:
            stations.append(_query_text(row["station_code"], "station_code", 64))
        return stations

    def telemetry_count(self) -> int:
        rows = self._execute(
            "SELECT COUNT(*) AS telemetry_count FROM `telemetry_numeric`",
            ("telemetry_count",),
        )
        if len(rows) != 1:
            raise TDengineQueryError("TDengine returned an invalid count result", retryable=True)
        value = rows[0]["telemetry_count"]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise TDengineQueryError("TDengine returned an invalid telemetry count", retryable=True)
        return value

    def is_ready(self) -> bool:
        """Check taosAdapter/database query reachability only."""

        rows = self._execute("SELECT 1 AS ready", ("ready",))
        return len(rows) == 1 and rows[0]["ready"] == 1

    @staticmethod
    def _telemetry_select() -> str:
        return ", ".join(
            (
                "ts AS observed_at",
                "`value` AS `value`",
                "received_at",
                "quality",
                "source_type",
                "time_source",
                "raw_value",
                "trace_id",
                "station_code",
                "metric_code",
                "unit",
            )
        )

    @staticmethod
    def _latest_select() -> str:
        return ", ".join(
            (
                "LAST_ROW(ts) AS observed_at",
                "LAST_ROW(`value`) AS `value`",
                "LAST_ROW(received_at) AS received_at",
                "LAST_ROW(quality) AS quality",
                "LAST_ROW(source_type) AS source_type",
                "LAST_ROW(time_source) AS time_source",
                "LAST_ROW(raw_value) AS raw_value",
                "LAST_ROW(trace_id) AS trace_id",
                "LAST_ROW(station_code) AS station_code",
                "LAST_ROW(metric_code) AS metric_code",
                "LAST_ROW(unit) AS unit",
            )
        )

    @classmethod
    def _where(
        cls,
        station_id: str,
        codes: Sequence[int] | None,
        *,
        start_timestamp: int | None = None,
        end_timestamp: int | None = None,
    ) -> str:
        station = _safe_station_id(station_id)
        clauses = [f"station_code = {_sql_literal(station)}"]
        safe_codes = cls._safe_codes(codes)
        if safe_codes:
            clauses.append("metric_code IN (" + ", ".join(str(code) for code in safe_codes) + ")")
        safe_start = cls._safe_timestamp(start_timestamp, "start_timestamp")
        safe_end = cls._safe_timestamp(end_timestamp, "end_timestamp")
        if safe_start is not None and safe_end is not None and safe_start > safe_end:
            raise ValueError("start_timestamp must not exceed end_timestamp")
        if safe_start is not None:
            clauses.append(f"ts >= {safe_start * 1000}")
        if safe_end is not None:
            clauses.append(f"ts <= {safe_end * 1000}")
        return " AND ".join(clauses)

    @staticmethod
    def _safe_timestamp(value: int | None, field: str) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{field} must be a positive integer")
        return value

    @staticmethod
    def _safe_codes(codes: Sequence[int] | None) -> tuple[int, ...]:
        if codes is None:
            return ()
        if isinstance(codes, (str, bytes, bytearray)):
            raise ValueError("codes must be a sequence of registered integer metric codes")
        values: set[int] = set()
        for code in codes:
            if isinstance(code, bool) or not isinstance(code, int):
                raise ValueError("codes must contain integers")
            require_metric(code)
            values.add(code)
            if len(values) > 100:
                raise ValueError("codes may contain at most 100 unique values")
        return tuple(sorted(values))

    @staticmethod
    def _safe_limit(limit: int) -> int:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 5000:
            raise ValueError("limit must be an integer between 1 and 5000")
        return limit

    def _execute(
        self, sql: str, expected_columns: tuple[str, ...]
    ) -> list[dict[str, object]]:
        try:
            response = self._transport.post(
                self._url,
                sql.encode("utf-8"),
                headers={"Content-Type": "text/plain; charset=utf-8"},
                auth=self._auth,
                timeout=self._timeout,
            )
        except TDengineWriteError as exc:
            raise TDengineQueryError("TDengine REST transport failed", retryable=True) from exc
        if not 200 <= response.status_code < 300:
            retryable = response.status_code == 429 or response.status_code >= 500
            raise TDengineQueryError(
                f"TDengine REST returned HTTP {response.status_code}", retryable=retryable
            )
        try:
            payload = json.loads(response.body)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise TDengineQueryError("TDengine REST returned invalid JSON", retryable=True) from exc
        return self._parse_response(payload, expected_columns)

    @staticmethod
    def _parse_response(
        payload: object, expected_columns: tuple[str, ...]
    ) -> list[dict[str, object]]:
        if not isinstance(payload, dict) or payload.get("code") != 0:
            raise TDengineQueryError("TDengine rejected the telemetry query", retryable=False)
        metadata = payload.get("column_meta")
        data = payload.get("data")
        row_count = payload.get("rows")
        if not isinstance(metadata, list) or not isinstance(data, list):
            raise TDengineQueryError("TDengine returned an invalid query envelope", retryable=True)
        if isinstance(row_count, bool) or not isinstance(row_count, int) or row_count < 0:
            raise TDengineQueryError("TDengine returned an invalid row count", retryable=True)
        if row_count != len(data):
            raise TDengineQueryError("TDengine row count does not match data", retryable=True)

        columns: list[str] = []
        for item in metadata:
            if not isinstance(item, list) or len(item) < 3 or not isinstance(item[0], str):
                raise TDengineQueryError("TDengine returned invalid column metadata", retryable=True)
            columns.append(item[0])
        if len(columns) != len(set(columns)) or tuple(columns) != expected_columns:
            raise TDengineQueryError("TDengine returned unexpected query columns", retryable=False)

        result: list[dict[str, object]] = []
        for row in data:
            if not isinstance(row, list) or len(row) != len(columns):
                raise TDengineQueryError("TDengine returned an invalid data row", retryable=True)
            result.append(dict(zip(columns, row, strict=True)))
        return result

    @staticmethod
    def _telemetry_from_row(row: Mapping[str, object]) -> TelemetryRecord:
        observed_ms = _timestamp_ms(row["observed_at"], "observed_at")
        received_ms = _timestamp_ms(row["received_at"], "received_at")
        code = _integer_field(row["metric_code"], "metric_code", minimum=40_000)
        try:
            metric = require_metric(code)
        except KeyError as exc:
            raise TDengineQueryError(
                "TDengine returned an unknown metric code", retryable=False
            ) from exc

        value = row["value"]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TDengineQueryError("TDengine returned a non-numeric value", retryable=False)
        numeric_value = float(value)
        if not math.isfinite(numeric_value):
            raise TDengineQueryError("TDengine returned a non-finite value", retryable=False)

        quality_code = _integer_field(row["quality"], "quality", minimum=0)
        source_code = _integer_field(row["source_type"], "source_type", minimum=0)
        time_source_code = _integer_field(row["time_source"], "time_source", minimum=0)
        try:
            quality = _QUALITY_FROM_CODE[quality_code]
            source_type = _SOURCE_FROM_CODE[source_code]
            time_source = _TIME_SOURCE_FROM_CODE[time_source_code]
        except KeyError as exc:
            raise TDengineQueryError(
                "TDengine returned an unknown quality, source, or time-source code",
                retryable=False,
            ) from exc
        station = _query_text(row["station_code"], "station_code", 64)
        unit = _query_text(row["unit"], "unit", 24, allow_empty=True)
        raw_value = _query_text(row["raw_value"], "raw_value", 64, allow_empty=True)
        trace_id = _query_text(row["trace_id"], "trace_id", 64)
        identity = hashlib.sha256(
            f"{station}\x1f{code}\x1f{observed_ms}\x1f{received_ms}\x1f{trace_id}".encode()
        ).hexdigest()[:32]
        return TelemetryRecord(
            telemetry_id=f"td-v1-{identity}",
            trace_id=trace_id,
            # The v1 stable does not persist the PostgreSQL message ID.
            message_id="NOT_PERSISTED_V1",
            node_id=station,
            code=code,
            metric_name=metric.name,
            unit=unit,
            value=numeric_value,
            raw_value=raw_value,
            timestamp=observed_ms // 1000,
            received_at=received_ms // 1000,
            source_type=source_type,
            quality=quality,
            time_source=time_source,
        )


def _integer_field(value: object, field: str, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise TDengineQueryError(f"TDengine returned an invalid {field}", retryable=False)
    return value


def _safe_station_id(value: object) -> str:
    station = _bounded_text(value, "station_id", 64)
    if not station[0].isalnum() or any(
        not (character.isalnum() or character in "_.:-") for character in station
    ):
        raise ValueError("station_id contains unsupported characters")
    return station


def _timestamp_ms(value: object, field: str) -> int:
    if not isinstance(value, str) or not value.strip():
        raise TDengineQueryError(f"TDengine returned an invalid {field}", retryable=False)
    candidate = value.strip()
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise TDengineQueryError(
            f"TDengine returned an invalid {field}", retryable=False
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise TDengineQueryError(
            f"TDengine returned a timezone-less {field}", retryable=False
        )
    milliseconds = int(parsed.timestamp()) * 1000 + parsed.microsecond // 1000
    if milliseconds <= 0:
        raise TDengineQueryError(f"TDengine returned an invalid {field}", retryable=False)
    return milliseconds


def _query_text(
    value: object, field: str, limit: int, *, allow_empty: bool = False
) -> str:
    try:
        return _bounded_text(value, field, limit, allow_empty=allow_empty)
    except ValueError as exc:
        raise TDengineQueryError(
            f"TDengine returned an invalid {field}", retryable=False
        ) from exc


def _bounded_text(value: object, field: str, limit: int, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    if not allow_empty and not value.strip():
        raise ValueError(f"{field} must not be empty")
    if "\x00" in value:
        raise ValueError(f"{field} must not contain NUL")
    if len(value) > limit:
        raise ValueError(f"{field} exceeds {limit} characters")
    return value


def _optional_bounded_text(value: object, field: str, limit: int) -> str | None:
    if value is None:
        return None
    return _bounded_text(value, field, limit)


def _sql_literal(value: str | None) -> str:
    if value is None:
        return "NULL"
    return "'" + value.replace("'", "''") + "'"


__all__ = [
    "ClaimedInboxMessage",
    "FailureTransition",
    "InboxReceipt",
    "InboxStateConflict",
    "InboxStatus",
    "PostgresInbox",
    "RestResponse",
    "RestTransport",
    "TDengineQueryError",
    "TDengineRestQuery",
    "TDengineRestWriter",
    "TDengineWriteError",
    "TDengineWriteResult",
    "TelemetryTags",
    "UrllibRestTransport",
    "message_fingerprint",
    "observation_key",
]
