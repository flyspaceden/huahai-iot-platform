"""Permission-gated, read-only TDengine adapter for the admin API."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from huahai_iot.database import TDengineRestQuery
from huahai_iot.repository import TelemetryRecord

from .metadata_repository import MetadataRepositoryError
from .postgres_repository import PostgresAdminRepository

_ADMIN_COLUMNS = (
    "observed_at",
    "value",
    "received_at",
    "quality",
    "source_type",
    "time_source",
    "raw_value",
    "trace_id",
    "station_code",
    "gateway_code",
    "sensor_code",
    "metric_code",
    "unit",
)


@dataclass(frozen=True, slots=True)
class AdminTelemetryRecord:
    telemetry: TelemetryRecord
    gateway_code: str
    sensor_code: str


class AdminTDengineRestQuery(TDengineRestQuery):
    """Fixed-shape TDengine reads retaining gateway/sensor tag identity."""

    @staticmethod
    def _admin_select(*, latest: bool) -> str:
        wrap = (lambda value: f"LAST_ROW({value})") if latest else (lambda value: value)
        return ", ".join(
            (
                f"{wrap('ts')} AS observed_at",
                f"{wrap('`value`')} AS `value`",
                f"{wrap('received_at')} AS received_at",
                f"{wrap('quality')} AS quality",
                f"{wrap('source_type')} AS source_type",
                f"{wrap('time_source')} AS time_source",
                f"{wrap('raw_value')} AS raw_value",
                f"{wrap('trace_id')} AS trace_id",
                f"{wrap('station_code')} AS station_code",
                f"{wrap('gateway_code')} AS gateway_code",
                f"{wrap('sensor_code')} AS sensor_code",
                f"{wrap('metric_code')} AS metric_code",
                f"{wrap('unit')} AS unit",
            )
        )

    def _admin_rows(self, sql: str) -> list[AdminTelemetryRecord]:
        rows = self._execute(sql, _ADMIN_COLUMNS)
        result: list[AdminTelemetryRecord] = []
        for row in rows:
            telemetry = self._telemetry_from_row(row)
            gateway_code = row["gateway_code"]
            sensor_code = row["sensor_code"]
            if (
                not isinstance(gateway_code, str)
                or not isinstance(sensor_code, str)
                or not gateway_code
                or len(gateway_code) > 64
                or not sensor_code
                or len(sensor_code) > 64
            ):
                raise ValueError("TDengine returned invalid gateway/sensor identity")
            identity = hashlib.sha256(
                (telemetry.telemetry_id + "\x1f" + gateway_code + "\x1f" + sensor_code).encode()
            ).hexdigest()[:32]
            telemetry = replace(telemetry, telemetry_id="td-admin-" + identity)
            result.append(AdminTelemetryRecord(telemetry, gateway_code, sensor_code))
        return result

    def admin_latest(self, station_code: str, metric_code: int | None) -> list[AdminTelemetryRecord]:
        codes = None if metric_code is None else [metric_code]
        where = self._where(station_code, codes)
        sql = (
            f"SELECT {self._admin_select(latest=True)} FROM `telemetry_numeric` "
            f"WHERE {where} PARTITION BY gateway_code, sensor_code, metric_code "
            "ORDER BY gateway_code, sensor_code, metric_code"
        )
        return self._admin_rows(sql)

    def admin_series(
        self,
        station_code: str,
        metric_code: int | None,
        *,
        start_timestamp: int,
        end_timestamp: int,
        limit: int = 1000,
    ) -> list[AdminTelemetryRecord]:
        codes = None if metric_code is None else [metric_code]
        where = self._where(
            station_code,
            codes,
            start_timestamp=start_timestamp,
            end_timestamp=end_timestamp,
        )
        sql = (
            f"SELECT {self._admin_select(latest=False)} FROM `telemetry_numeric` "
            f"WHERE {where} ORDER BY ts DESC, received_at DESC, gateway_code, "
            f"sensor_code, metric_code, trace_id LIMIT {self._safe_limit(limit)}"
        )
        return self._admin_rows(sql)


class PostgresTdengineAdminRepository(PostgresAdminRepository):
    """PostgreSQL IAM/catalog plus a separately credentialed TDengine reader."""

    capabilities = {
        **PostgresAdminRepository.capabilities,
        "phase5.tdengine_read": True,
        "phase6.tdengine_readonly": True,
    }

    def __init__(self, *, tdengine_query: AdminTDengineRestQuery, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self._tdengine_query = tdengine_query

    def _authorized_catalog(self, station_ids: frozenset[str]):
        self._protected_rpc("telemetry.read", "SELECT true")
        if len(station_ids) > 32:
            raise MetadataRepositoryError(422, "TELEMETRY_SCOPE_TOO_LARGE", "Select fewer stations.")
        stations = {station.station_id: station for station in self.list_stations()
                    if station.station_id in station_ids}
        if stations:
            ordered = sorted(stations.values(), key=lambda station: station.station_id)
            # 原有逐基地授权在同一连接执行，保留会话锁并减少反复排队。
            count = self._protected_rpc(
                "telemetry.read",
                "SELECT count(iam.authorize_request(%s,'telemetry.read',organization_id,station_id)) "
                "FROM unnest(%s::uuid[],%s::uuid[]) AS scope(organization_id,station_id)",
                (self._current_token_hash.get(), [station.organization_id for station in ordered],
                 [station.station_id for station in ordered]),
                statement_timeout_ms=5_000,
            )
            if count != len(stations):
                raise MetadataRepositoryError(503, "TELEMETRY_READ_UNAVAILABLE", "Invalid scope projection.")
        gateways = {item.gateway_code: item for item in self.list_gateways() if item.station_id in stations}
        sensors = {
            item.sensor_code: item
            for item in self.list_sensors()
            if item.gateway_id in {gateway.gateway_id for gateway in gateways.values()}
        }
        return stations, gateways, sensors

    @staticmethod
    def _view(
        record: AdminTelemetryRecord, *, station_id: str, gateway_id: str, sensor_id: str
    ) -> dict[str, object]:
        item = record.telemetry
        observed_at = datetime.fromtimestamp(item.timestamp, tz=UTC).isoformat()
        value_text = str(item.raw_value or item.value)
        return {
            "telemetry_id": item.telemetry_id,
            "observation_event_id": None,
            "correction_eligible": False,
            "station_id": station_id,
            "gateway_id": gateway_id,
            "sensor_id": sensor_id,
            "metric_code": item.code,
            "observed_at": observed_at,
            "original": {
                "value_text": value_text,
                "source_type": str(item.source_type),
                "quality": str(item.quality),
                "time_source": str(item.time_source),
                "trace_id": item.trace_id,
            },
            "effective_overlay": None,
            "view_kind": "RAW_OBSERVATION",
            "corrections_applied": False,
            "effective_corrections": {},
            "storage_source": "TDENGINE_READ_ONLY",
            "tdengine_queried": True,
        }

    def _project(self, station_ids: frozenset[str], fetch, *, catalog=None) -> list[dict[str, object]]:
        stations, gateways, sensors = catalog or self._authorized_catalog(station_ids)
        values: list[dict[str, object]] = []
        for station_id, station in sorted(stations.items()):
            for record in fetch(station.station_code):
                gateway = gateways.get(record.gateway_code)
                sensor = sensors.get(record.sensor_code)
                if (
                    gateway is None
                    or sensor is None
                    or gateway.station_id != station_id
                    or record.telemetry.node_id != station.station_code
                    or sensor.gateway_id != gateway.gateway_id
                    or sensor.metric_code != record.telemetry.code
                ):
                    continue
                values.append(
                    self._view(
                        record,
                        station_id=station_id,
                        gateway_id=gateway.gateway_id,
                        sensor_id=sensor.sensor_id,
                    )
                )
        return values

    def _channel_project(
        self,
        stations,
        *,
        metric_code=None,
        time_from=None,
        time_to=None,
        latest_only=True,
        gateway_id=None,
        channel_id=None,
    ):
        values = []
        since_ms = int(time_from.timestamp() * 1000) if time_from is not None else None
        until_ms = int(time_to.timestamp() * 1000) if time_to is not None else None
        latest_by_station = None
        if latest_only and stations:
            # 同一事务复用查询计划；RPC 仍逐基地执行权限、绑定及质量检查。
            latest_by_station = self._protected_rpc(
                "telemetry.read",
                "SELECT jsonb_object_agg(target::text, admin_rpc.telemetry_channel_query("
                "target,%s,%s,%s,true,%s::uuid,%s)) FROM unnest(%s::uuid[]) AS target",
                (metric_code, since_ms, until_ms, gateway_id, channel_id, sorted(stations)),
                statement_timeout_ms=5_000,
            )
            if not isinstance(latest_by_station, dict) or set(latest_by_station) != set(stations):
                raise MetadataRepositoryError(
                    503, "TELEMETRY_READ_UNAVAILABLE", "Invalid channel projection."
                )
        for station_id, station in sorted(stations.items()):
            if latest_by_station is not None:
                rows = latest_by_station[station_id]
            else:
                rows = self._protected_rpc(
                    "telemetry.read",
                    "SELECT admin_rpc.telemetry_channel_query(%s::uuid,%s,%s,%s,%s,%s::uuid,%s)",
                    (station_id, metric_code, since_ms, until_ms, latest_only, gateway_id, channel_id),
                    organization_id=station.organization_id,
                    station_id=station_id,
                    statement_timeout_ms=5_000,
                )
            if not isinstance(rows, list) or any(
                not isinstance(row, dict) or row.get("station_id") != station_id for row in rows
            ):
                raise MetadataRepositoryError(
                    503, "TELEMETRY_READ_UNAVAILABLE", "Invalid channel projection."
                )
            if len(rows) > (10000 if latest_only else 1000):
                raise MetadataRepositoryError(
                    422, "TELEMETRY_RESULT_TOO_LARGE", "Narrow the time range or select a metric."
                )
            values.extend(rows)
        return values

    def query_latest_telemetry(
        self, *, station_ids: frozenset[str], metric_code: int | None, observed_since: datetime | None
    ) -> list[dict[str, object]]:
        catalog = self._authorized_catalog(station_ids)
        values = self._project(
            station_ids, lambda code: self._tdengine_query.admin_latest(code, metric_code), catalog=catalog
        )
        values.extend(self._channel_project(catalog[0], metric_code=metric_code, time_from=observed_since))
        if len(values) > 10000:
            raise MetadataRepositoryError(422, "TELEMETRY_RESULT_TOO_LARGE", "Select a station or metric.")
        if observed_since is not None:
            values = [
                item for item in values if datetime.fromisoformat(str(item["observed_at"])) >= observed_since
            ]
        return sorted(
            values,
            key=lambda item: (
                str(item["station_id"]),
                str(item.get("channel_id") or item["sensor_id"]),
                int(item["metric_code"]),
            ),
        )

    def query_telemetry_series(
        self, *, station_ids: frozenset[str], metric_code: int | None, time_from: datetime, time_to: datetime
    ) -> list[dict[str, object]]:
        def fetch_series(code):
            rows = self._tdengine_query.admin_series(
                code,
                metric_code,
                start_timestamp=int(time_from.timestamp()),
                end_timestamp=int(time_to.timestamp()),
                limit=1001,
            )
            if len(rows) > 1000:
                raise MetadataRepositoryError(
                    422, "TELEMETRY_RESULT_TOO_LARGE", "Narrow the time range or select a metric."
                )
            return rows

        catalog = self._authorized_catalog(station_ids)
        values = self._project(
            station_ids,
            fetch_series,
            catalog=catalog,
        )
        values.extend(
            self._channel_project(
                catalog[0], metric_code=metric_code, time_from=time_from, time_to=time_to, latest_only=False
            )
        )
        if len(values) > 1000:
            raise MetadataRepositoryError(
                422, "TELEMETRY_RESULT_TOO_LARGE", "Narrow the time range or select a metric."
            )
        values = [
            item for item in values if time_from <= datetime.fromisoformat(str(item["observed_at"])) < time_to
        ]
        return sorted(values, key=lambda item: (str(item["observed_at"]), str(item["telemetry_id"])))

    def query_channel_telemetry_series(
        self, *, station_ids, metric_code, time_from, time_to, gateway_id, channel_id
    ):
        catalog = self._authorized_catalog(station_ids)
        return self._channel_project(
            catalog[0],
            metric_code=metric_code,
            time_from=time_from,
            time_to=time_to,
            latest_only=False,
            gateway_id=gateway_id,
            channel_id=channel_id,
        )


__all__ = ["AdminTDengineRestQuery", "PostgresTdengineAdminRepository"]
