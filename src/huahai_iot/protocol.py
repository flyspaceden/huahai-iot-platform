"""Strict, fail-closed parser for Huahai v2.1 UTF-8 JSON Lines.

The parser implements the station-to-server ingestion boundary.  It accepts
only registered five-digit ``4xxxx`` metric codes by default, keeps the wire
value for audit, and normalizes legacy numeric strings without hiding that a
compatibility conversion occurred.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from types import MappingProxyType
from typing import Any, TypeVar

from .metric_catalog import MetricCatalogError, MetricCatalogSnapshot, current_snapshot
from .metrics import (
    MetricDefinition,
    MetricStatus,
    StorageTarget,
    ValueType,
)

DEFAULT_MAX_LINE_BYTES = 64 * 1024
DEFAULT_FUTURE_TOLERANCE_SECONDS = 5 * 60

# Physical-domain sanity checks are deliberately broader than agronomic alert
# thresholds.  Out-of-range facts are retained but marked BAD so they cannot
# authorize AI/control.  Temperature metrics may legitimately be negative;
# the other registered numeric quantities cannot.
_INTEGER_COUNT_CODES = frozenset({42203, 42301, 42305, 42403})


class Direction(IntEnum):
    """First digit of a v2.1 five-digit code."""

    DISPLAY_TO_SERVER = 1
    SERVER_TO_DISPLAY = 2
    SERVER_TO_SITE = 3
    SITE_TO_SERVER = 4
    SERVER_TO_TERMINAL = 5
    TERMINAL_TO_SERVER = 6


class SourceType(StrEnum):
    """Origin of a fact; test and derived data remain distinguishable."""

    DEVICE = "DEVICE"
    TEST_GENERATOR = "TEST_GENERATOR"
    MANUAL = "MANUAL"
    LAB = "LAB"
    AI_DERIVED = "AI_DERIVED"


class Quality(StrEnum):
    """Quality state carried with a normalized observation."""

    GOOD = "GOOD"
    SUSPECT = "SUSPECT"
    BAD = "BAD"
    MISSING = "MISSING"


class TimeSource(StrEnum):
    """How the observation timestamp was obtained."""

    DEVICE_RTC = "DEVICE_RTC"
    SERVER_RECEIVE = "SERVER_RECEIVE"
    BACKFILL = "BACKFILL"


class ProtocolValidationError(ValueError):
    """A safe, classifiable protocol rejection.

    ``reason_code`` is suitable for ``ingest_rejections.reason_code``.  The
    exception deliberately excludes the complete incoming line so callers do
    not accidentally leak arbitrary device payloads into logs.
    """

    def __init__(self, reason_code: str, detail: str) -> None:
        self.reason_code = reason_code
        self.detail = detail
        super().__init__(f"{reason_code}: {detail}")


@dataclass(frozen=True, slots=True)
class ProtocolMessage:
    """Validated and normalized site observation."""

    code: int
    direction: Direction
    node_id: str
    timestamp: int
    value: float | str | bool
    raw_value: str
    source_type: SourceType
    quality: Quality
    time_source: TimeSource
    received_at: int
    metric: MetricDefinition
    data: Mapping[str, Any]
    raw_json: str
    wire_type: str = "json"

    @property
    def used_compatibility_conversion(self) -> bool:
        """Whether a numeric wire string was normalized to a number."""

        return self.metric.is_numeric and isinstance(self.data.get("value"), str)

    @property
    def value_was_inferred(self) -> bool:
        """Whether protocol semantics supplied a value absent from wire data."""

        return "value" not in self.data


_EnumT = TypeVar("_EnumT", SourceType, Quality, TimeSource)


def _coerce_enum(value: _EnumT | str, enum_type: type[_EnumT], field: str) -> _EnumT:
    if isinstance(value, enum_type):
        return value
    try:
        return enum_type(value)
    except (TypeError, ValueError) as exc:
        raise ProtocolValidationError(f"invalid_{field}", f"{field} is not a supported value") from exc


def _coerce_direction(value: Direction | int, field: str) -> Direction:
    if isinstance(value, Direction):
        return value
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProtocolValidationError(f"invalid_{field}", f"{field} must be a Direction or integer")
    try:
        return Direction(value)
    except ValueError as exc:
        raise ProtocolValidationError(f"invalid_{field}", f"{field} must be between 1 and 6") from exc


def validate_code_direction(code: object, expected_direction: Direction | int | None = None) -> Direction:
    """Validate v2.1 code shape/direction and return its direction.

    Three-digit codes receive a dedicated rejection so legacy v1/v2 drafts
    cannot silently mix with the five-digit production namespace.
    """

    if isinstance(code, bool) or not isinstance(code, int):
        raise ProtocolValidationError("invalid_code_type", "code must be an integer")
    if 100 <= code <= 999:
        raise ProtocolValidationError(
            "legacy_three_digit_code",
            "three-digit codes are legacy-only and are not accepted by v2.1",
        )
    if not 10_000 <= code <= 99_999:
        raise ProtocolValidationError("invalid_code", "code must contain five digits")

    try:
        direction = Direction(code // 10_000)
    except ValueError as exc:
        raise ProtocolValidationError(
            "invalid_code_direction", "the first code digit must be between 1 and 6"
        ) from exc

    if expected_direction is not None:
        expected = _coerce_direction(expected_direction, "expected_direction")
        if direction is not expected:
            raise ProtocolValidationError(
                "direction_mismatch",
                f"expected direction {expected.value}, received {direction.value}",
            )
    return direction


class _DuplicateJSONKey(ValueError):
    pass


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJSONKey(key)
        result[key] = value
    return result


def _decode_single_jsonl_record(
    line: bytes | bytearray | memoryview | str, max_line_bytes: int
) -> tuple[str, str]:
    if isinstance(max_line_bytes, bool) or not isinstance(max_line_bytes, int):
        raise TypeError("max_line_bytes must be an integer")
    if max_line_bytes <= 0:
        raise ValueError("max_line_bytes must be positive")

    if isinstance(line, str):
        try:
            encoded = line.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ProtocolValidationError("invalid_utf8", "record is not valid UTF-8") from exc
        text = line
    elif isinstance(line, (bytes, bytearray, memoryview)):
        encoded = bytes(line)
        try:
            text = encoded.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ProtocolValidationError("invalid_utf8", "record is not valid UTF-8") from exc
    else:
        raise TypeError("line must be bytes-like or str")

    if len(encoded) > max_line_bytes:
        raise ProtocolValidationError("line_too_long", f"record exceeds {max_line_bytes} bytes")
    if not text.endswith("\n"):
        raise ProtocolValidationError("missing_newline", "each JSONL record must end with a newline")

    raw_json = text[:-1]
    if raw_json.endswith("\r"):
        raw_json = raw_json[:-1]
    if "\n" in raw_json or "\r" in raw_json:
        raise ProtocolValidationError(
            "multiple_or_multiline_records", "one parser call must contain one JSON line"
        )
    if not raw_json.strip():
        raise ProtocolValidationError("empty_record", "JSONL record is empty")
    return raw_json, text


def _normalize_received_at(received_at: int | float | None) -> int:
    if received_at is None:
        return int(time.time())
    if isinstance(received_at, bool) or not isinstance(received_at, (int, float)):
        raise ProtocolValidationError("invalid_received_at", "received_at must be a Unix timestamp")
    if not math.isfinite(float(received_at)) or received_at <= 0:
        raise ProtocolValidationError(
            "invalid_received_at", "received_at must be a positive finite timestamp"
        )
    return int(received_at)


def _normalize_value(raw_value: Any, metric: MetricDefinition) -> tuple[float | str | bool, str, bool]:
    if isinstance(raw_value, str):
        raw_text = raw_value
    else:
        try:
            raw_text = json.dumps(
                raw_value,
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
        except ValueError as exc:
            raise ProtocolValidationError(
                "non_finite_numeric_value", f"{metric.code} value must be finite"
            ) from exc

    if metric.value_type is ValueType.NUMBER:
        if StorageTarget.TDENGINE in metric.storage and len(raw_text) > 64:
            raise ProtocolValidationError(
                "raw_value_too_long",
                f"{metric.code} raw numeric value exceeds the TDengine 64-character limit",
            )
        if isinstance(raw_value, bool):
            raise ProtocolValidationError(
                "invalid_value_type", f"{metric.code} requires a number, not boolean"
            )
        compatibility_conversion = isinstance(raw_value, str)
        if isinstance(raw_value, str):
            candidate = raw_value.strip()
            if not candidate:
                raise ProtocolValidationError(
                    "invalid_numeric_value", f"{metric.code} has an empty numeric string"
                )
            try:
                normalized = float(candidate)
            except ValueError as exc:
                raise ProtocolValidationError(
                    "invalid_numeric_value", f"{metric.code} value is not numeric"
                ) from exc
        elif isinstance(raw_value, (int, float)):
            normalized = float(raw_value)
        else:
            raise ProtocolValidationError("invalid_value_type", f"{metric.code} requires a numeric value")
        if not math.isfinite(normalized):
            raise ProtocolValidationError("non_finite_numeric_value", f"{metric.code} value must be finite")
        return normalized, raw_text, compatibility_conversion

    if metric.value_type is ValueType.STRING:
        if not isinstance(raw_value, str):
            raise ProtocolValidationError("invalid_value_type", f"{metric.code} requires a string value")
        if not raw_value.strip():
            raise ProtocolValidationError(
                "empty_string_value", f"{metric.code} string value must not be empty"
            )
        if (
            metric.code == 42413
            and re.fullmatch(r"[a-z][a-z0-9_-]*", raw_value) is None
        ):
            raise ProtocolValidationError(
                "invalid_enum_value",
                "42413 growth stage must use a lowercase English enum",
            )
        return raw_value, raw_text, False

    if metric.value_type is ValueType.BOOLEAN:
        if not isinstance(raw_value, bool):
            raise ProtocolValidationError("invalid_value_type", f"{metric.code} requires a boolean value")
        return raw_value, raw_text, False

    raise ProtocolValidationError(
        "unsupported_metric_type", f"{metric.code} has an unsupported registry type"
    )


def _fails_physical_sanity(metric: MetricDefinition, value: float | str | bool,
                           catalog: MetricCatalogSnapshot) -> bool:
    if not metric.is_numeric or isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    numeric = float(value)
    configured_range = catalog.physical_sanity_range(metric.code)
    if configured_range is None:
        return True
    minimum, maximum = configured_range
    if minimum is not None and numeric < minimum:
        return True
    if maximum is not None and numeric > maximum:
        return True
    return metric.code in _INTEGER_COUNT_CODES and not numeric.is_integer()


def parse_jsonl_line(
    line: bytes | bytearray | memoryview | str,
    *,
    expected_direction: Direction | int = Direction.SITE_TO_SERVER,
    source_type: SourceType | str = SourceType.DEVICE,
    received_at: int | float | None = None,
    time_source: TimeSource | str | None = None,
    quality: Quality | str = Quality.GOOD,
    future_tolerance_seconds: int = DEFAULT_FUTURE_TOLERANCE_SECONDS,
    max_line_bytes: int = DEFAULT_MAX_LINE_BYTES,
    metric_catalog: MetricCatalogSnapshot | None = None,
) -> ProtocolMessage:
    """Parse one newline-terminated v2.1 station observation.

    A missing device timestamp is replaced by ``received_at`` and marked as
    ``SERVER_RECEIVE`` plus ``SUSPECT``.  Numeric strings are accepted for the
    existing generator compatibility period, converted to ``float``, retained
    as ``raw_value``, and also marked ``SUSPECT``.
    """

    raw_json, _ = _decode_single_jsonl_record(line, max_line_bytes)
    try:
        payload = json.loads(raw_json, object_pairs_hook=_reject_duplicate_keys)
    except _DuplicateJSONKey as exc:
        raise ProtocolValidationError("duplicate_json_key", f"duplicate JSON key: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ProtocolValidationError("invalid_json", "record is not valid JSON") from exc

    if not isinstance(payload, dict):
        raise ProtocolValidationError("invalid_envelope", "JSON root must be an object")

    direction = validate_code_direction(payload.get("code"), expected_direction)
    code = payload["code"]
    catalog = metric_catalog or current_snapshot()
    metric = catalog.get_metric(code)
    if direction is Direction.SITE_TO_SERVER and metric is None:
        raise ProtocolValidationError(
            "unknown_production_code",
            f"4xxxx code {code} is not present in the frozen metric registry",
        )
    if metric is None:
        raise ProtocolValidationError(
            "unsupported_code",
            f"code {code} has no message schema in this ingestion parser",
        )
    normalized_source_type = _coerce_enum(source_type, SourceType, "source_type")
    try:
        catalog.require_binding(code, wire_schema="V2.1_JSONL", source_type=normalized_source_type.value)
    except MetricCatalogError as error:
        raise ProtocolValidationError(
            error.reason_code, "metric is not executable for this protocol"
        ) from error
    if normalized_source_type is SourceType.DEVICE:
        if metric.status is MetricStatus.COMPUTED:
            raise ProtocolValidationError(
                "computed_metric_not_device_reportable",
                f"metric {code} is computed by the center and is not a device fact",
            )
        if metric.status is MetricStatus.PROTOCOL_REVISION:
            raise ProtocolValidationError(
                "metric_pending_protocol_revision",
                f"metric {code} is not approved for production device ingestion",
            )
    if metric.status is MetricStatus.INSPECTION and normalized_source_type not in {
        SourceType.LAB,
        SourceType.MANUAL,
    }:
        raise ProtocolValidationError(
            "inspection_metric_requires_governed_source",
            f"metric {code} requires LAB or governed MANUAL ingestion",
        )

    wire_type = payload.get("type", "json")
    if wire_type != "json":
        raise ProtocolValidationError("unsupported_wire_type", "type must be 'json' when present")

    data = payload.get("data")
    if not isinstance(data, dict):
        raise ProtocolValidationError("invalid_data", "data must be an object")

    node_id = data.get("node_id")
    if not isinstance(node_id, str) or not node_id.strip():
        raise ProtocolValidationError("invalid_node_id", "data.node_id must be a non-empty string")
    if any(ord(character) < 32 for character in node_id):
        raise ProtocolValidationError("invalid_node_id", "data.node_id must not contain control characters")
    node_id = node_id.strip()
    if len(node_id) > 128:
        raise ProtocolValidationError(
            "node_id_too_long", "data.node_id must contain at most 128 characters"
        )

    normalized_received_at = _normalize_received_at(received_at)
    requested_time_source = (
        None if time_source is None else _coerce_enum(time_source, TimeSource, "time_source")
    )
    if isinstance(future_tolerance_seconds, bool) or not isinstance(future_tolerance_seconds, int):
        raise TypeError("future_tolerance_seconds must be an integer")
    if future_tolerance_seconds < 0:
        raise ValueError("future_tolerance_seconds must not be negative")

    timestamp_missing = "timestamp" not in data
    if timestamp_missing:
        if requested_time_source not in (None, TimeSource.SERVER_RECEIVE):
            raise ProtocolValidationError(
                "incompatible_time_source",
                "a missing device timestamp must use SERVER_RECEIVE",
            )
        timestamp = normalized_received_at
        normalized_time_source = TimeSource.SERVER_RECEIVE
    else:
        timestamp = data["timestamp"]
        if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp <= 0:
            raise ProtocolValidationError(
                "invalid_timestamp",
                "data.timestamp must be a positive integer Unix timestamp in seconds",
            )
        if timestamp > normalized_received_at + future_tolerance_seconds:
            raise ProtocolValidationError(
                "future_timestamp", "data.timestamp is beyond the permitted clock skew"
            )
        normalized_time_source = requested_time_source or TimeSource.DEVICE_RTC

    value_missing = "value" not in data
    if value_missing and code != 40105:
        raise ProtocolValidationError("missing_value", f"data.value is required for metric {code}")
    # v2.1 explicitly permits a 40105 heartbeat to omit the online-state
    # field.  Normalize that semantic heartbeat to true while keeping the
    # original ``data`` mapping untouched for audit.
    wire_value = True if value_missing else data["value"]
    value, raw_value, compatibility_conversion = _normalize_value(wire_value, metric)

    normalized_quality = _coerce_enum(quality, Quality, "quality")
    if normalized_quality is Quality.GOOD and (timestamp_missing or compatibility_conversion):
        normalized_quality = Quality.SUSPECT
    if _fails_physical_sanity(metric, value, catalog):
        normalized_quality = Quality.BAD

    return ProtocolMessage(
        code=code,
        direction=direction,
        node_id=node_id,
        timestamp=timestamp,
        value=value,
        raw_value=raw_value,
        source_type=normalized_source_type,
        quality=normalized_quality,
        time_source=normalized_time_source,
        received_at=normalized_received_at,
        metric=metric,
        data=MappingProxyType(dict(data)),
        raw_json=raw_json,
        wire_type=wire_type,
    )


class JSONLStreamParser:
    """Incrementally split TCP byte chunks into validated JSONL messages."""

    __slots__ = (
        "_buffer",
        "_finished",
        "expected_direction",
        "source_type",
        "time_source",
        "quality",
        "future_tolerance_seconds",
        "max_line_bytes",
    )

    def __init__(
        self,
        *,
        expected_direction: Direction | int = Direction.SITE_TO_SERVER,
        source_type: SourceType | str = SourceType.DEVICE,
        time_source: TimeSource | str | None = None,
        quality: Quality | str = Quality.GOOD,
        future_tolerance_seconds: int = DEFAULT_FUTURE_TOLERANCE_SECONDS,
        max_line_bytes: int = DEFAULT_MAX_LINE_BYTES,
    ) -> None:
        if isinstance(max_line_bytes, bool) or not isinstance(max_line_bytes, int):
            raise TypeError("max_line_bytes must be an integer")
        if max_line_bytes <= 0:
            raise ValueError("max_line_bytes must be positive")
        self.expected_direction = _coerce_direction(expected_direction, "expected_direction")
        self.source_type = _coerce_enum(source_type, SourceType, "source_type")
        self.time_source = (
            None if time_source is None else _coerce_enum(time_source, TimeSource, "time_source")
        )
        self.quality = _coerce_enum(quality, Quality, "quality")
        self.future_tolerance_seconds = future_tolerance_seconds
        self.max_line_bytes = max_line_bytes
        self._buffer = bytearray()
        self._finished = False

    @property
    def buffered_bytes(self) -> int:
        return len(self._buffer)

    def feed(
        self, chunk: bytes | bytearray | memoryview, *, received_at: int | float | None = None
    ) -> list[ProtocolMessage]:
        """Feed a TCP chunk and return every complete message it contains."""

        if self._finished:
            raise RuntimeError("cannot feed a finished JSONL stream parser")
        if not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise TypeError("stream chunk must be bytes-like")
        self._buffer.extend(chunk)

        messages: list[ProtocolMessage] = []
        while True:
            newline_index = self._buffer.find(b"\n")
            if newline_index < 0:
                break
            record_length = newline_index + 1
            if record_length > self.max_line_bytes:
                raise ProtocolValidationError("line_too_long", f"record exceeds {self.max_line_bytes} bytes")
            record = bytes(self._buffer[:record_length])
            del self._buffer[:record_length]
            messages.append(
                parse_jsonl_line(
                    record,
                    expected_direction=self.expected_direction,
                    source_type=self.source_type,
                    received_at=received_at,
                    time_source=self.time_source,
                    quality=self.quality,
                    future_tolerance_seconds=self.future_tolerance_seconds,
                    max_line_bytes=self.max_line_bytes,
                )
            )

        if len(self._buffer) > self.max_line_bytes:
            raise ProtocolValidationError("line_too_long", f"record exceeds {self.max_line_bytes} bytes")
        return messages

    def finish(self) -> list[ProtocolMessage]:
        """Finish the stream, rejecting a non-newline-terminated tail."""

        if self._finished:
            return []
        self._finished = True
        if self._buffer:
            raise ProtocolValidationError("missing_newline", "stream ended before the JSONL record newline")
        return []


__all__ = [
    "DEFAULT_FUTURE_TOLERANCE_SECONDS",
    "DEFAULT_MAX_LINE_BYTES",
    "Direction",
    "JSONLStreamParser",
    "ProtocolMessage",
    "ProtocolValidationError",
    "Quality",
    "SourceType",
    "TimeSource",
    "parse_jsonl_line",
    "validate_code_direction",
]
