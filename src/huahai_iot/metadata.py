"""Trusted PostgreSQL metadata resolution and low-frequency event storage."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from .database import TelemetryTags
from .metrics import StorageTarget
from .protocol import ProtocolMessage


class MetadataResolutionError(ValueError):
    """A packet cannot be mapped unambiguously to registered metadata."""


class Cursor(Protocol):
    rowcount: int

    def execute(self, query: str, params: Sequence[Any] | None = None) -> Any: ...

    def fetchall(self) -> Sequence[Sequence[Any]]: ...

    def __enter__(self): ...

    def __exit__(self, exc_type, exc, traceback) -> None: ...


class Connection(Protocol):
    def cursor(self) -> Cursor: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def close(self) -> None: ...


ConnectionFactory = Callable[[], Connection]


class PostgresMetadataResolver:
    """Resolve node/code only through ACTIVE gateway/sensor registrations."""

    _TD_QUERY = """
        SELECT st.station_id::text, st.station_code, gw.gateway_code,
               sensor.sensor_code, st.station_type,
               sensor.calibration_version, sensor.calibration_due_at
        FROM iot.gateways AS gw
        JOIN iot.stations AS st ON st.station_id = gw.station_id
        JOIN iot.sensors AS sensor ON sensor.gateway_id = gw.gateway_id
        JOIN iot.metric_definitions AS definition
          ON definition.code = sensor.metric_code
        WHERE gw.node_id = %s
          AND sensor.metric_code = %s
          AND gw.auth_status = 'ACTIVE'
          AND st.status = 'ACTIVE'
          AND sensor.status = 'ACTIVE'
        ORDER BY sensor.sensor_code
        LIMIT 2
    """
    _EVENT_QUERY = """
        SELECT st.station_id::text, st.station_code, gw.gateway_code,
               st.station_type
        FROM iot.gateways AS gw
        JOIN iot.stations AS st ON st.station_id = gw.station_id
        JOIN iot.metric_definitions AS definition ON definition.code = %s
        WHERE gw.node_id = %s
          AND gw.auth_status = 'ACTIVE'
          AND st.status = 'ACTIVE'
        ORDER BY gw.gateway_code
        LIMIT 2
    """
    _MARK_SEEN_SQL = """
        UPDATE iot.gateways
        SET last_seen_at = GREATEST(
            COALESCE(last_seen_at, to_timestamp(0)), %s
        )
        WHERE node_id = %s AND auth_status = 'ACTIVE'
    """
    _BATCH_QUERY = """
        WITH farm_mode AS (
            SELECT EXISTS(SELECT 1 FROM iot.production_batches history
                WHERE history.station_id = %s
                  AND coalesce((to_jsonb(history)->>'farm_managed')::boolean, false)) AS enabled
        )
        SELECT candidate.batch_id::text, candidate.batch_code, farm_mode.enabled
        FROM farm_mode LEFT JOIN LATERAL (
            SELECT batch_id, batch_code FROM iot.production_batches
            WHERE station_id = %s AND status = 'ACTIVE'
            ORDER BY start_date DESC, batch_code LIMIT 2
        ) candidate ON true
    """

    def __init__(self, connection_factory: ConnectionFactory) -> None:
        self._connection_factory = connection_factory

    def __call__(self, message: ProtocolMessage) -> TelemetryTags:
        needs_sensor = StorageTarget.TDENGINE in message.metric.storage
        query = self._TD_QUERY if needs_sensor else self._EVENT_QUERY
        params = (
            (message.node_id, message.code)
            if needs_sensor
            else (message.code, message.node_id)
        )
        connection = self._connection_factory()
        try:
            with connection.cursor() as cursor:
                cursor.execute(query, params)
                rows = list(cursor.fetchall())
                if len(rows) != 1:
                    kind = "sensor" if needs_sensor else "gateway"
                    raise MetadataResolutionError(
                        f"expected exactly one ACTIVE {kind} binding for node/code"
                    )
                row = rows[0]
                station_id = _uuid_text(row[0], "station_id")
                station_code = _required_text(row[1], "station_code", 64)
                gateway_code = _required_text(row[2], "gateway_code", 64)
                if needs_sensor:
                    sensor_code = _required_text(row[3], "sensor_code", 64)
                    station_type = _required_text(row[4], "station_type", 24)
                    calibration_version = _required_text(
                        row[5], "calibration_version", 32
                    )
                    calibration_due_at = row[6]
                    if (
                        not isinstance(calibration_due_at, datetime)
                        or calibration_due_at.tzinfo is None
                    ):
                        raise MetadataResolutionError(
                            "calibration_due_at is required for numeric sensors"
                        )
                    received_at = datetime.fromtimestamp(message.received_at, tz=UTC)
                    if received_at > calibration_due_at.astimezone(UTC):
                        raise MetadataResolutionError("sensor calibration has expired")
                else:
                    sensor_code = f"gateway-event-{message.code}"
                    station_type = _required_text(row[3], "station_type", 24)
                    calibration_version = None
                batch_id = None
                batch_code = None
                batch_context_status = None
                if message.code // 100 in {422, 423, 424}:
                    cursor.execute(self._BATCH_QUERY, (station_id, station_id))
                    batch_rows = list(cursor.fetchall())
                    farm_managed = any(len(row) > 2 and row[2] is True for row in batch_rows)
                    batch_rows = [row for row in batch_rows if row[0] is not None]
                    if farm_managed:
                        # V1 has no trusted unit identifier; preserve the raw fact without inventing source attribution.
                        batch_context_status = "UNIT_CONTEXT_REQUIRED"
                    elif len(batch_rows) != 1:
                        raise MetadataResolutionError(
                            "batch-scoped metric requires exactly one ACTIVE batch"
                        )
                    else:
                        batch_id = _uuid_text(batch_rows[0][0], "batch_id")
                        batch_code = _required_text(batch_rows[0][1], "batch_code", 64)
                cursor.execute(
                    self._MARK_SEEN_SQL,
                    (
                        datetime.fromtimestamp(message.received_at, tz=UTC),
                        message.node_id,
                    ),
                )
                if cursor.rowcount != 1:
                    raise MetadataResolutionError(
                        "ACTIVE gateway binding changed during resolution"
                    )
            connection.commit()
            return TelemetryTags(
                station_code=station_code,
                gateway_code=gateway_code,
                sensor_code=sensor_code,
                station_type=station_type,
                station_id=station_id,
                calibration_version=calibration_version,
                batch_id=batch_id,
                batch_code=batch_code,
                batch_context_status=batch_context_status,
            )
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()


class PostgresObservationEventWriter:
    """Idempotently fan PostgreSQL-targeted metrics out of the durable inbox."""

    _INSERT_SQL = """
        INSERT INTO iot.observation_events (
            event_id, ingest_message_id, station_id, batch_id,
            metric_code, value_text,
            observed_at, source_type, quality, time_source, metadata
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
        ON CONFLICT (ingest_message_id) DO NOTHING
    """

    def __init__(self, connection_factory: ConnectionFactory) -> None:
        self._connection_factory = connection_factory

    def write_event(
        self,
        message: ProtocolMessage,
        *,
        message_id: str,
        trace_id: str,
        tags: TelemetryTags,
    ) -> None:
        if StorageTarget.POSTGRESQL not in message.metric.storage:
            raise ValueError("metric is not targeted to PostgreSQL observation events")
        if tags.station_id is None:
            raise MetadataResolutionError("resolved station UUID is required")
        normalized_message_id = _uuid_text(message_id, "message_id")
        event_id = str(uuid5(NAMESPACE_URL, f"huahai-event:{normalized_message_id}"))
        observed_at = datetime.fromtimestamp(message.timestamp, tz=UTC)
        metadata = json.dumps(
            {
                "trace_id": trace_id,
                "unit": message.metric.unit,
                **({"batch_context_status": tags.batch_context_status} if tags.batch_context_status else {}),
                "external_asset_status": (
                    "NOT_ATTACHED"
                    if StorageTarget.OSS in message.metric.storage
                    else "NOT_REQUIRED"
                ),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        params = (
            event_id,
            normalized_message_id,
            tags.station_id,
            tags.batch_id,
            message.code,
            message.raw_value,
            observed_at,
            message.source_type.value,
            message.quality.value,
            message.time_source.value,
            metadata,
        )
        connection = self._connection_factory()
        try:
            with connection.cursor() as cursor:
                cursor.execute(self._INSERT_SQL, params)
                if cursor.rowcount not in (0, 1):
                    raise RuntimeError("unexpected PostgreSQL event insert row count")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()


def _uuid_text(value: object, field: str) -> str:
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError, AttributeError) as exc:
        raise MetadataResolutionError(f"invalid {field}") from exc


def _required_text(value: object, field: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise MetadataResolutionError(f"invalid {field}")
    return value


__all__ = [
    "MetadataResolutionError",
    "PostgresMetadataResolver",
    "PostgresObservationEventWriter",
]
