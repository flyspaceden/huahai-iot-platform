"""Narrow public read adapter for stored, channel-addressed telemetry.

The public dashboard never reads the MQTT wire envelope or the mutable legacy
``current`` rows from this adapter.  PostgreSQL returns observations only from
the ``STORED`` v2 inbox rows, whose state is advanced after a confirmed
TDengine write.  The RPC also returns the configuration-backed v2 node proof so
callers can retire a legacy view only for explicitly migrated nodes.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Mapping
from typing import Any

MIN_OBSERVED_AT_MS = 946_684_800_000
MAX_OBSERVED_AT_MS = 4_102_444_800_000
MAX_CHANNELS = 64
MAX_TREND_POINTS_PER_CHANNEL = 120
SIX_HOURS_MS = 6 * 60 * 60 * 1000
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
STATEMENT_TIMEOUT_MS = 2_500

_IDENTIFIER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")
_NODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_REASON_RE = re.compile(r"HUAI_REASON:([A-Z0-9_]+)")


class ChannelReadError(ValueError):
    """Safe public-read failure with a stable reason and HTTP status."""

    def __init__(self, reason_code: str, *, status_code: int = 503) -> None:
        self.reason_code = reason_code
        self.status_code = status_code
        super().__init__(reason_code)


def _text(value: object, field: str, *, maximum: int = 128) -> str:
    if type(value) is not str or not 1 <= len(value) <= maximum or not value.isascii():
        raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
    pattern = _NODE_RE if field in {"node_id", "channel_id", "channel_key", "asset_id"} else _IDENTIFIER_RE
    if not pattern.fullmatch(value):
        raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
    return value


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    if type(value) is not str or len(value) > 256:
        raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
    return value


def _counter(value: object) -> int:
    if type(value) is not int or not 1 <= value <= (1 << 63) - 1:
        raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
    return value


def _observed_at(value: object) -> int:
    if type(value) is not int or not MIN_OBSERVED_AT_MS <= value <= MAX_OBSERVED_AT_MS:
        raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
    return value


def _value(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
    result = float(value)
    if not math.isfinite(result):
        raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
    return result


def _channel_record(value: object) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
    allowed = {
        "gateway_id",
        "channel_id",
        "channel_key",
        "asset_id",
        "point_id",
        "point_label",
        "metric_code",
        "metric_name",
        "unit",
        "value",
        "observed_at_ms",
        "quality",
        "source_type",
        "config_epoch",
        "config_revision",
        "binding_revision",
        "interval_seconds",
    }
    if set(value) - allowed:
        raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
    channel_id = _text(value.get("channel_id"), "channel_id")
    channel_key = _text(value.get("channel_key", channel_id), "channel_key")
    asset_id = _text(value.get("asset_id", channel_id), "asset_id")
    point_id = _optional_text(value.get("point_id"))
    point_label = _optional_text(value.get("point_label"))
    metric_code = value.get("metric_code")
    if type(metric_code) is not int or not 10_000 <= metric_code <= 99_999:
        raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
    metric_name = value.get("metric_name")
    unit = value.get("unit")
    if type(metric_name) is not str or not 1 <= len(metric_name) <= 128:
        raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
    if type(unit) is not str or len(unit) > 24:
        raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
    quality = value.get("quality")
    source_type = value.get("source_type")
    if type(quality) is not str or quality not in {"GOOD", "SUSPECT", "BAD", "MISSING"}:
        raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
    if type(source_type) is not str or source_type not in {
        "DEVICE",
        "TEST_GENERATOR",
        "MANUAL",
        "LAB",
        "AI_DERIVED",
    }:
        raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
    interval = value.get("interval_seconds", 30)
    if type(interval) is not int or not 1 <= interval <= 86_400:
        raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
    return {
        "gateway_id": _text(value.get("gateway_id"), "gateway_id"),
        "channel_id": channel_id,
        "channel_key": channel_key,
        "asset_id": asset_id,
        "point_id": point_id,
        "point_label": point_label,
        "metric_code": metric_code,
        "metric_name": metric_name,
        "unit": unit,
        "value": _value(value.get("value")),
        "observed_at_ms": _observed_at(value.get("observed_at_ms")),
        "quality": quality,
        "source_type": source_type,
        "config_epoch": _counter(value.get("config_epoch")),
        "config_revision": _counter(value.get("config_revision")),
        "binding_revision": _counter(value.get("binding_revision")),
        "interval_seconds": interval,
    }


def _snapshot(value: object, requested_station: str) -> dict[str, object]:
    if not isinstance(value, Mapping) or set(value) != {
        "station_id",
        "latest",
        "trends",
        "active_v2_nodes",
    }:
        raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
    station_id = _text(value.get("station_id"), "station_id")
    if station_id != requested_station:
        raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
    latest_raw = value.get("latest")
    trends_raw = value.get("trends")
    nodes_raw = value.get("active_v2_nodes")
    if (
        not isinstance(latest_raw, list)
        or len(latest_raw) > MAX_CHANNELS
        or not isinstance(trends_raw, list)
        or len(trends_raw) > MAX_CHANNELS * MAX_TREND_POINTS_PER_CHANNEL
        or not isinstance(nodes_raw, list)
        or len(nodes_raw) > MAX_CHANNELS
    ):
        raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
    latest: list[dict[str, object]] = []
    seen_latest: set[tuple[str, str]] = set()
    for item in latest_raw:
        record = _channel_record(item)
        channel_id = (record["gateway_id"], record["channel_id"])
        if channel_id in seen_latest:
            raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
        seen_latest.add(channel_id)
        latest.append(record)
    trends = [_channel_record(item) for item in trends_raw]
    active_nodes: list[str] = []
    for node in nodes_raw:
        node_id = _text(node, "node_id")
        if node_id not in active_nodes:
            active_nodes.append(node_id)
    result = {
        "station_id": station_id,
        "latest": latest,
        "trends": trends,
        "active_v2_nodes": active_nodes,
    }
    encoded_result = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded_result) > MAX_RESPONSE_BYTES:
        raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID")
    return result


class ChannelReadRepository:
    """Call only the fixed runtime read RPC; no direct table privileges needed."""

    _READ_SQL = "SELECT service_rpc.sensor_channel_public_read(%s::text,%s::integer)"
    _TIMEOUT_SQL = "SET LOCAL statement_timeout = '2500ms'"

    def __init__(self, connection_factory: Callable[[], Any]) -> None:
        if not callable(connection_factory):
            raise ValueError("channel read connection factory is required")
        self._connection_factory = connection_factory

    @staticmethod
    def _station(value: str) -> str:
        if type(value) is not str or not _IDENTIFIER_RE.fullmatch(value):
            raise ChannelReadError("CHANNEL_STATION_INVALID", status_code=422)
        return value

    @staticmethod
    def _maximum(value: int) -> int:
        if type(value) is not int or not 1 <= value <= MAX_TREND_POINTS_PER_CHANNEL:
            raise ChannelReadError("CHANNEL_READ_LIMIT_INVALID", status_code=422)
        return value

    def read(
        self,
        station_id: str,
        *,
        max_points_per_channel: int = MAX_TREND_POINTS_PER_CHANNEL,
    ) -> dict[str, object]:
        station = self._station(station_id)
        maximum = self._maximum(max_points_per_channel)
        try:
            connection = self._connection_factory()
        except Exception as exc:
            raise ChannelReadError("CHANNEL_READ_UNAVAILABLE") from exc
        try:
            with connection.cursor() as cursor:
                cursor.execute(self._TIMEOUT_SQL, ())
                cursor.execute(self._READ_SQL, (station, maximum))
                row = cursor.fetchone()
            connection.commit()
        except ChannelReadError:
            connection.rollback()
            raise
        except Exception as exc:
            connection.rollback()
            sqlstate = getattr(exc, "sqlstate", None) or getattr(exc, "pgcode", None)
            if str(sqlstate) == "57014":
                raise ChannelReadError("CHANNEL_READ_QUERY_TIMEOUT") from exc
            reason = _REASON_RE.search(str(exc))
            if reason is not None and reason.group(1) == "RESOURCE_NOT_FOUND":
                raise ChannelReadError("RESOURCE_NOT_FOUND", status_code=404) from exc
            if reason is not None and reason.group(1) == "CHANNEL_READ_RESPONSE_TOO_LARGE":
                raise ChannelReadError("CHANNEL_READ_RESPONSE_TOO_LARGE") from exc
            if reason is not None and reason.group(1) == "CHANNEL_READ_TOO_MANY_CHANNELS":
                raise ChannelReadError("CHANNEL_READ_TOO_MANY_CHANNELS") from exc
            raise ChannelReadError("CHANNEL_READ_UNAVAILABLE") from exc
        finally:
            connection.close()
        if not row:
            raise ChannelReadError("CHANNEL_READ_UNAVAILABLE")
        try:
            return _snapshot(row[0], station)
        except ChannelReadError:
            raise
        except Exception as exc:
            raise ChannelReadError("CHANNEL_READ_RESPONSE_INVALID") from exc


# Name used by composition roots which distinguish this from admin readers.
ChannelPublicReadRepository = ChannelReadRepository


__all__ = [
    "ChannelPublicReadRepository",
    "ChannelReadError",
    "ChannelReadRepository",
    "MAX_CHANNELS",
    "MAX_RESPONSE_BYTES",
    "MAX_TREND_POINTS_PER_CHANNEL",
    "SIX_HOURS_MS",
    "STATEMENT_TIMEOUT_MS",
]
