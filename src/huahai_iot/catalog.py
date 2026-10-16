"""Read-only PostgreSQL station-map and inspection catalog queries."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol


class Cursor(Protocol):
    def execute(self, query: str, params: Sequence[Any] | None = None) -> Any: ...

    def fetchall(self) -> Sequence[Sequence[Any]]: ...

    def __enter__(self): ...

    def __exit__(self, exc_type, exc, traceback) -> None: ...


class Connection(Protocol):
    def cursor(self) -> Cursor: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def close(self) -> None: ...


@dataclass(frozen=True, slots=True)
class StationSummary:
    station_id: str
    name: str
    station_type: str
    province: str | None
    city: str | None
    district: str | None
    latitude: float | None
    longitude: float | None
    status: str
    active_gateways: int
    last_seen_at: datetime | None
    active_batch_code: str | None
    species: str | None
    growth_stage: str | None
    current_quantity: float | None
    source_type: str
    data_truth: str
    truth_label: str
    field_telemetry_verified: bool
    demo_capabilities: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class InspectionSummary:
    inspection_id: str
    batch_code: str
    inspection_type: str
    result_status: str
    result: str | None
    laboratory: str
    sampled_at: datetime
    reported_at: datetime | None
    asset_count: int


class PostgresCatalog:
    _STATIONS_SQL = """
        SELECT st.station_code, st.name, st.station_type, st.province, st.city,
               st.district, st.latitude, st.longitude, st.status,
               COUNT(gw.gateway_id) FILTER (WHERE gw.auth_status = 'ACTIVE') AS active_gateways,
               MAX(gw.last_seen_at) FILTER (WHERE gw.auth_status = 'ACTIVE') AS last_seen_at,
               batch.batch_code, batch.species, batch.growth_stage,
               batch.current_quantity, st.source_type, st.data_truth,
               st.truth_label, st.field_telemetry_verified,
               '[]'::jsonb AS demo_capabilities
        FROM iot.stations AS st
        LEFT JOIN iot.gateways AS gw ON gw.station_id = st.station_id
        LEFT JOIN LATERAL (
            SELECT CASE WHEN count(*) = 1 THEN min(pb.batch_code) END AS batch_code,
                   CASE WHEN count(*) = 1 THEN min(pb.species) END AS species,
                   CASE WHEN count(*) = 1 THEN min(pb.growth_stage) END AS growth_stage,
                   CASE WHEN count(*) = 1 THEN min(pb.current_quantity) END AS current_quantity
            FROM iot.production_batches AS pb
            WHERE pb.station_id = st.station_id AND pb.status = 'ACTIVE'
              AND NOT coalesce((to_jsonb(pb)->>'farm_managed')::boolean, false)
        ) AS batch ON TRUE
        GROUP BY st.station_id, batch.batch_code, batch.species,
                 batch.growth_stage, batch.current_quantity
        ORDER BY st.station_code
    """
    _INSPECTIONS_SQL = """
        SELECT inspection.inspection_id::text, batch.batch_code,
               inspection.inspection_type, inspection.result_status,
               inspection.result, inspection.laboratory,
               inspection.sampled_at, inspection.reported_at,
               COUNT(asset.asset_id) AS asset_count
        FROM iot.inspection_records AS inspection
        JOIN iot.production_batches AS batch ON batch.batch_id = inspection.batch_id
        JOIN iot.stations AS st ON st.station_id = batch.station_id
        LEFT JOIN iot.inspection_assets AS asset
          ON asset.inspection_id = inspection.inspection_id
        WHERE st.station_code = %s
          AND NOT coalesce((to_jsonb(batch)->>'farm_managed')::boolean, false)
        GROUP BY inspection.inspection_id, batch.batch_code
        ORDER BY inspection.sampled_at DESC, inspection.inspection_id
        LIMIT %s
    """

    def __init__(self, connection_factory: Callable[[], Connection]) -> None:
        self._connection_factory = connection_factory

    def stations(self) -> list[StationSummary]:
        sql = self._STATIONS_SQL.replace(
            "'[]'::jsonb AS demo_capabilities",
            "iot.demo_capabilities_for_station(st.station_id) AS demo_capabilities",
        )
        try:
            rows = self._query(sql)
        except Exception as exc:
            if getattr(exc, "sqlstate", None) != "42883":
                raise
            rows = self._query(self._STATIONS_SQL)
        return [self._station(row) for row in rows]

    def refresh_demo_capabilities(self, now: int) -> int:
        from .demo_capabilities import refresh_snapshots

        return refresh_snapshots(self._connection_factory, now)

    def inspections(self, station_id: str, *, limit: int = 100) -> list[InspectionSummary]:
        if not isinstance(station_id, str) or not station_id.strip() or len(station_id) > 64:
            raise ValueError("station_id is invalid")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("inspection limit must be between 1 and 500")
        rows = self._query(self._INSPECTIONS_SQL, (station_id, limit))
        return [self._inspection(row) for row in rows]

    def aquaculture_snapshot(self, station_id: str) -> dict[str, Any]:
        """Read the dedicated, public-safe database projection only."""
        rows = self._query("SELECT iot.aquaculture_public_snapshot(%s)", (station_id,))
        if not rows or not isinstance(rows[0][0], dict):
            raise RuntimeError("AQUACULTURE_SNAPSHOT_UNAVAILABLE")
        return rows[0][0]

    def _query(self, sql: str, params: Sequence[Any] | None = None):
        connection = self._connection_factory()
        try:
            with connection.cursor() as cursor:
                cursor.execute(sql, params)
                rows = list(cursor.fetchall())
            connection.commit()
            return rows
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _station(row: Sequence[Any]) -> StationSummary:
        if len(row) not in (19, 20):
            raise RuntimeError("invalid station catalog row")
        return StationSummary(
            station_id=_text(row[0], "station_code"),
            name=_text(row[1], "station name"),
            station_type=_text(row[2], "station_type"),
            province=_optional_text(row[3]),
            city=_optional_text(row[4]),
            district=_optional_text(row[5]),
            latitude=_optional_float(row[6]),
            longitude=_optional_float(row[7]),
            status=_text(row[8], "station status"),
            active_gateways=_integer(row[9], "active_gateways"),
            last_seen_at=_optional_datetime(row[10]),
            active_batch_code=_optional_text(row[11]),
            species=_optional_text(row[12]),
            growth_stage=_optional_text(row[13]),
            current_quantity=_optional_float(row[14]),
            source_type=_text(row[15], "source_type"),
            data_truth=_text(row[16], "data_truth"),
            truth_label=_text(row[17], "truth_label"),
            field_telemetry_verified=bool(row[18]),
            demo_capabilities=row[19] if len(row) >= 20 and isinstance(row[19], list) else [],
        )

    @staticmethod
    def _inspection(row: Sequence[Any]) -> InspectionSummary:
        if len(row) != 9:
            raise RuntimeError("invalid inspection catalog row")
        return InspectionSummary(
            inspection_id=_text(row[0], "inspection_id"),
            batch_code=_text(row[1], "batch_code"),
            inspection_type=_text(row[2], "inspection_type"),
            result_status=_text(row[3], "result_status"),
            result=_optional_text(row[4]),
            laboratory=_text(row[5], "laboratory"),
            sampled_at=_datetime(row[6], "sampled_at"),
            reported_at=_optional_datetime(row[7]),
            asset_count=_integer(row[8], "asset_count"),
        )


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError(f"invalid {field}")
    return value


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    return _text(value, "optional text")


def _optional_float(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise RuntimeError("invalid numeric catalog value")
    return float(value)


def _integer(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RuntimeError(f"invalid {field}")
    return value


def _datetime(value: object, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise RuntimeError(f"invalid {field}")
    return value.astimezone(UTC)


def _optional_datetime(value: object) -> datetime | None:
    return None if value is None else _datetime(value, "optional datetime")


__all__ = ["InspectionSummary", "PostgresCatalog", "StationSummary"]
