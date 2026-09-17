"""Strict device runtime-report wire contract.

Runtime reports are deliberately separate from configuration ACKs.  A report
describes what a gateway says it is running and the last known state of each
configured channel; it never means that a configuration is ``APPLIED``.

The module is intentionally small and side-effect free.  It parses either the
raw MQTT bytes or a primitive mapping supplied by a test/transport adapter,
rejects duplicate/unknown fields, and serializes one bounded report.  The
device publishes at most sixteen channels in one frame; callers that have a
larger configured set can use :func:`split_channel_batches` to roll through at
most sixty-four channels over successive frames.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

REPORT_SCHEMA = "HH-DEVICE-REPORT-v1"
REPORT_TOPIC_PREFIX = "huahai/control/v1/devices"
REPORT_CHANNEL = "reported"
MAX_REPORT_BYTES = 4096
MAX_CHANNELS_PER_REPORT = 16
MAX_CHANNELS_ROLLING = 64
MAX_REPORT_CHANNELS = MAX_CHANNELS_PER_REPORT
MAX_ROLLING_CHANNELS = MAX_CHANNELS_ROLLING
MAX_FRAME_BYTES = MAX_REPORT_BYTES
MAX_COUNTER = (1 << 63) - 1
MIN_UNIX_MS = 946684800000
MAX_UNIX_MS = 4102444800000
MAX_QUEUE_PENDING = 1000000
MAX_APP_VERSION_LENGTH = 64
MAX_CHANNEL_ID_LENGTH = 128
MAX_ERROR_CODE_LENGTH = 64

REPORT_FIELDS = frozenset(
    (
        "schema",
        "node",
        "epoch",
        "nonce",
        "boot_id",
        "report_seq",
        "config_revision",
        "app_version",
        "queue_pending",
        "clock_valid",
        "channels",
    )
)
CHANNEL_FIELDS = frozenset(
    ("channel_id", "status", "error_code", "last_read_at_ms")
)
REQUIRED_CHANNEL_FIELDS = frozenset(("channel_id", "status"))
CHANNEL_STATUSES = frozenset(("OK", "TIMEOUT", "READ_ERROR", "DISABLED"))

_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]*\Z")
_ERROR_RE = re.compile(r"[A-Z0-9][A-Z0-9_.:-]*\Z")


class ReportError(ValueError):
    """Safe, stable report validation failure.

    ``reason_code`` is suitable for logs/metrics.  The exception deliberately
    does not include the untrusted report value or a low-level JSON error.
    """

    def __init__(self, reason_code: str):
        self.reason_code = reason_code
        super().__init__(reason_code)


RuntimeReportError = ReportError
DeviceReportError = ReportError


def _fail(reason: str) -> None:
    raise ReportError(reason)


def _token(value: object, field: str, maximum: int) -> str:
    if type(value) is not str:
        _fail("INVALID_" + field.upper() + "_TYPE")
    if not 1 <= len(value) <= maximum or not value.isascii() or not _TOKEN_RE.fullmatch(value):
        _fail("INVALID_" + field.upper())
    return value


def _counter(value: object, field: str, minimum: int = 0, maximum: int = MAX_COUNTER) -> int:
    # ``bool`` is an ``int`` subclass; exact type is required for every wire
    # counter so true cannot silently become epoch/sequence one.
    if type(value) is not int:
        _fail("INVALID_" + field.upper() + "_TYPE")
    if value < minimum or value > maximum:
        _fail("INVALID_" + field.upper())
    return value


def _bool(value: object, field: str) -> bool:
    if type(value) is not bool:
        _fail("INVALID_" + field.upper() + "_TYPE")
    return value


def _reject_constant(value: str) -> None:
    del value
    _fail("INVALID_REPORT_JSON")


def _unique_object(pairs: list[tuple[object, object]]) -> dict[object, object]:
    result: dict[object, object] = {}
    for key, value in pairs:
        if key in result:
            _fail("DUPLICATE_REPORT_KEY")
        result[key] = value
    return result


def _json_mapping(raw: bytes) -> Mapping[str, object]:
    if type(raw) is not bytes:
        _fail("REPORT_BYTES_REQUIRED")
    if not 1 <= len(raw) <= MAX_REPORT_BYTES:
        _fail("REPORT_SIZE_EXCEEDED")
    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except ReportError:
        raise
    except (UnicodeDecodeError, ValueError, TypeError, RecursionError):
        _fail("INVALID_REPORT_JSON")
    if not isinstance(value, Mapping):
        _fail("INVALID_REPORT_OBJECT")
    return value


def _mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        _fail("INVALID_REPORT_OBJECT")
    return value


def _check_fields(value: Mapping[object, object], expected: frozenset[str], reason: str) -> None:
    keys = frozenset(value.keys())
    if any(type(key) is not str for key in keys) or keys != expected:
        _fail(reason)


def _encoded_size(value: object) -> int:
    try:
        return len(
            json.dumps(
                value, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
                allow_nan=False,
            ).encode("ascii")
        )
    except (TypeError, ValueError, UnicodeError, OverflowError):
        return MAX_REPORT_BYTES + 1


@dataclass(frozen=True, slots=True)
class ChannelReport(Mapping[str, object]):
    """One channel's status, with no measured value field by design."""

    channel_id: str
    status: str
    error_code: str | None = None
    last_read_at_ms: int | None = None

    def __post_init__(self) -> None:
        _token(self.channel_id, "channel_id", MAX_CHANNEL_ID_LENGTH)
        if type(self.status) is not str or self.status not in CHANNEL_STATUSES:
            _fail("INVALID_CHANNEL_STATUS")
        if (
            self.error_code is not None
            and (
                type(self.error_code) is not str
                or not 1 <= len(self.error_code) <= MAX_ERROR_CODE_LENGTH
                or not self.error_code.isascii()
                or not _ERROR_RE.fullmatch(self.error_code)
            )
        ):
            _fail("INVALID_ERROR_CODE")
        if self.last_read_at_ms is not None:
            _counter(
                self.last_read_at_ms,
                "last_read_at_ms",
                MIN_UNIX_MS,
                MAX_UNIX_MS,
            )

    def to_mapping(self) -> dict[str, object]:
        value: dict[str, object] = {
            "channel_id": self.channel_id,
            "status": self.status,
        }
        if self.error_code is not None:
            value["error_code"] = self.error_code
        if self.last_read_at_ms is not None:
            value["last_read_at_ms"] = self.last_read_at_ms
        return value

    def __getitem__(self, key: str) -> object:
        return self.to_mapping()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.to_mapping())

    def __len__(self) -> int:
        return len(self.to_mapping())


@dataclass(frozen=True, slots=True)
class RuntimeReport(Mapping[str, object]):
    """Validated report metadata and a bounded tuple of channel statuses."""

    node: str
    epoch: int
    nonce: str
    boot_id: str
    report_seq: int
    config_revision: int
    app_version: str
    queue_pending: int
    clock_valid: bool
    channels: tuple[ChannelReport, ...]
    schema: str = REPORT_SCHEMA

    def __post_init__(self) -> None:
        if self.schema != REPORT_SCHEMA:
            _fail("INVALID_REPORT_SCHEMA")
        _token(self.node, "node", 64)
        _counter(self.epoch, "epoch")
        _token(self.nonce, "nonce", 128)
        _token(self.boot_id, "boot_id", 128)
        _counter(self.report_seq, "report_seq", 1)
        _counter(self.config_revision, "config_revision")
        _token(self.app_version, "app_version", MAX_APP_VERSION_LENGTH)
        _counter(self.queue_pending, "queue_pending", 0, MAX_QUEUE_PENDING)
        _bool(self.clock_valid, "clock_valid")
        if not 0 <= len(self.channels) <= MAX_CHANNELS_PER_REPORT:
            _fail("REPORT_CHANNEL_COUNT_EXCEEDED")
        seen: set[str] = set()
        for channel in self.channels:
            if not isinstance(channel, ChannelReport):
                _fail("INVALID_CHANNEL_REPORT")
            if channel.channel_id in seen:
                _fail("DUPLICATE_CHANNEL_ID")
            seen.add(channel.channel_id)
        if _encoded_size(self.to_mapping()) > MAX_REPORT_BYTES:
            _fail("REPORT_SIZE_EXCEEDED")

    def to_mapping(self) -> dict[str, object]:
        return {
            "schema": self.schema,
            "node": self.node,
            "epoch": self.epoch,
            "nonce": self.nonce,
            "boot_id": self.boot_id,
            "report_seq": self.report_seq,
            "config_revision": self.config_revision,
            "app_version": self.app_version,
            "queue_pending": self.queue_pending,
            "clock_valid": self.clock_valid,
            "channels": [channel.to_mapping() for channel in self.channels],
        }

    def __getitem__(self, key: str) -> object:
        return self.to_mapping()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.to_mapping())

    def __len__(self) -> int:
        return len(REPORT_FIELDS)

    @property
    def channel_ids(self) -> tuple[str, ...]:
        return tuple(channel.channel_id for channel in self.channels)


DeviceReport = RuntimeReport


def _channel(value: object) -> ChannelReport:
    item = _mapping(value)
    keys = frozenset(item.keys())
    if any(type(key) is not str for key in keys) or not (
        keys == REQUIRED_CHANNEL_FIELDS or keys <= CHANNEL_FIELDS and keys >= REQUIRED_CHANNEL_FIELDS
    ):
        _fail("INVALID_CHANNEL_FIELDS")
    error_code = item.get("error_code")
    if "error_code" in item and error_code is None:
        _fail("INVALID_ERROR_CODE")
    if (
        error_code is not None
        and (
            type(error_code) is not str
            or not 1 <= len(error_code) <= MAX_ERROR_CODE_LENGTH
            or not error_code.isascii()
            or not _ERROR_RE.fullmatch(error_code)
        )
    ):
        _fail("INVALID_ERROR_CODE")
    last_read_at_ms = item.get("last_read_at_ms")
    if "last_read_at_ms" in item and last_read_at_ms is None:
        _fail("INVALID_LAST_READ_AT_MS")
    if last_read_at_ms is not None:
        _counter(last_read_at_ms, "last_read_at_ms", MIN_UNIX_MS, MAX_UNIX_MS)
    return ChannelReport(
        channel_id=_token(item.get("channel_id"), "channel_id", MAX_CHANNEL_ID_LENGTH),
        status=item.get("status"),
        error_code=error_code,
        last_read_at_ms=last_read_at_ms,
    )


def validate_report(
    value: Mapping[str, object] | RuntimeReport,
    expected_node: str | None = None,
) -> RuntimeReport:
    """Validate a primitive mapping and return an immutable report object."""

    if isinstance(value, RuntimeReport):
        report = value
    else:
        item = _mapping(value)
        _check_fields(item, REPORT_FIELDS, "INVALID_REPORT_FIELDS")
        if item.get("schema") != REPORT_SCHEMA:
            _fail("INVALID_REPORT_SCHEMA")
        node = _token(item.get("node"), "node", 64)
        channels_value = item.get("channels")
        if type(channels_value) not in (list, tuple):
            _fail("INVALID_CHANNEL_LIST")
        if len(channels_value) > MAX_CHANNELS_PER_REPORT:
            _fail("REPORT_CHANNEL_COUNT_EXCEEDED")
        report = RuntimeReport(
            node=node,
            epoch=_counter(item.get("epoch"), "epoch"),
            nonce=_token(item.get("nonce"), "nonce", 128),
            boot_id=_token(item.get("boot_id"), "boot_id", 128),
            report_seq=_counter(item.get("report_seq"), "report_seq", 1),
            config_revision=_counter(item.get("config_revision"), "config_revision"),
            app_version=_token(item.get("app_version"), "app_version", MAX_APP_VERSION_LENGTH),
            queue_pending=_counter(item.get("queue_pending"), "queue_pending", 0, MAX_QUEUE_PENDING),
            clock_valid=_bool(item.get("clock_valid"), "clock_valid"),
            channels=tuple(_channel(channel) for channel in channels_value),
            schema=REPORT_SCHEMA,
        )
    if expected_node is not None:
        expected = _token(expected_node, "node", 64)
        if report.node != expected:
            _fail("REPORT_NODE_MISMATCH")
    return report


def build_report(
    *,
    node: str,
    epoch: int,
    nonce: str,
    boot_id: str,
    report_seq: int,
    config_revision: int,
    app_version: str,
    queue_pending: int,
    clock_valid: bool,
    channels: list[Mapping[str, object] | ChannelReport] | tuple[Mapping[str, object] | ChannelReport, ...],
) -> RuntimeReport:
    """Build and strictly validate one report from primitive fields."""

    return validate_report(
        {
            "schema": REPORT_SCHEMA,
            "node": node,
            "epoch": epoch,
            "nonce": nonce,
            "boot_id": boot_id,
            "report_seq": report_seq,
            "config_revision": config_revision,
            "app_version": app_version,
            "queue_pending": queue_pending,
            "clock_valid": clock_valid,
            "channels": list(channels),
        },
        expected_node=node,
    )


make_report = build_report
build_runtime_report = build_report


def build_report_bytes(**fields: object) -> bytes:
    """Build one report and return its bounded canonical wire bytes."""

    return serialize_report(build_report(**fields))


def serialize_report(value: RuntimeReport | Mapping[str, object]) -> bytes:
    """Serialize one canonical ASCII-safe report and enforce 4 KiB bound."""

    report = validate_report(value)
    try:
        raw = json.dumps(
            report.to_mapping(), ensure_ascii=True, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        ).encode("ascii")
    except (TypeError, ValueError, UnicodeError, OverflowError):
        _fail("INVALID_REPORT_JSON")
    if len(raw) > MAX_REPORT_BYTES:
        _fail("REPORT_SIZE_EXCEEDED")
    return raw


encode_report = serialize_report
serialize_runtime_report = serialize_report
encode_device_report = serialize_report


def parse_report(
    raw_or_mapping: bytes | Mapping[str, object] | RuntimeReport,
    expected_node: str | None = None,
) -> RuntimeReport:
    """Parse bounded MQTT bytes or validate an already-decoded mapping."""

    if type(raw_or_mapping) is bytes:
        return validate_report(_json_mapping(raw_or_mapping), expected_node=expected_node)
    if isinstance(raw_or_mapping, (RuntimeReport, Mapping)):
        return validate_report(raw_or_mapping, expected_node=expected_node)
    _fail("REPORT_INPUT_INVALID")


decode_report = parse_report
parse_runtime_report = parse_report
decode_device_report = parse_report


def report_hash(raw_or_mapping: bytes | Mapping[str, object] | RuntimeReport) -> str:
    """Hash the exact wire bytes, or canonical bytes for a primitive mapping."""

    if type(raw_or_mapping) is bytes:
        # Hashing is part of the admission contract, not a general-purpose
        # byte hash.  Parse first so a caller cannot record an arbitrary blob
        # as a runtime report merely because it is <=4 KiB.
        parse_report(raw_or_mapping)
        raw = raw_or_mapping
    else:
        raw = serialize_report(raw_or_mapping)
    return hashlib.sha256(raw).hexdigest()


payload_hash = report_hash


def report_topic(node: str) -> str:
    return REPORT_TOPIC_PREFIX + "/" + _token(node, "node", 64) + "/" + REPORT_CHANNEL


def parse_report_topic(topic: str) -> str:
    if type(topic) is not str or not topic.isascii() or len(topic) > 256:
        _fail("INVALID_REPORT_TOPIC")
    prefix = REPORT_TOPIC_PREFIX + "/"
    if not topic.startswith(prefix) or not topic.endswith("/" + REPORT_CHANNEL):
        _fail("INVALID_REPORT_TOPIC")
    node = topic[len(prefix): -len("/" + REPORT_CHANNEL)]
    if "/" in node or not node:
        _fail("INVALID_REPORT_TOPIC")
    return _token(node, "node", 64)


def split_channel_batches(
    channels: list[Mapping[str, object] | ChannelReport]
    | tuple[Mapping[str, object] | ChannelReport, ...],
    max_channels: int = MAX_CHANNELS_PER_REPORT,
    max_total: int = MAX_CHANNELS_ROLLING,
) -> tuple[tuple[ChannelReport, ...], ...]:
    """Return bounded rolling batches without silently dropping a channel."""

    if type(max_channels) is not int or not 1 <= max_channels <= MAX_CHANNELS_PER_REPORT:
        _fail("INVALID_REPORT_BATCH_SIZE")
    if type(max_total) is not int or not 1 <= max_total <= MAX_CHANNELS_ROLLING:
        _fail("INVALID_REPORT_ROLLING_LIMIT")
    if not isinstance(channels, (list, tuple)):
        _fail("INVALID_CHANNEL_LIST")
    if len(channels) > max_total:
        _fail("REPORT_ROLLING_LIMIT_EXCEEDED")
    checked: list[ChannelReport] = []
    seen: set[str] = set()
    for item in channels:
        channel = item if isinstance(item, ChannelReport) else _channel(item)
        if channel.channel_id in seen:
            _fail("DUPLICATE_CHANNEL_ID")
        seen.add(channel.channel_id)
        checked.append(channel)
    if not checked:
        return tuple()
    return tuple(
        tuple(checked[start:start + max_channels])
        for start in range(0, len(checked), max_channels)
    )


iter_channel_batches = split_channel_batches
validate_runtime_report = validate_report


__all__ = [
    "CHANNEL_STATUSES",
    "ChannelReport",
    "DeviceReport",
    "DeviceReportError",
    "MAX_CHANNELS_PER_REPORT",
    "MAX_CHANNELS_ROLLING",
    "MAX_FRAME_BYTES",
    "MAX_REPORT_CHANNELS",
    "MAX_REPORT_BYTES",
    "MAX_ROLLING_CHANNELS",
    "REPORT_CHANNEL",
    "REPORT_SCHEMA",
    "REPORT_TOPIC_PREFIX",
    "ReportError",
    "RuntimeReport",
    "RuntimeReportError",
    "build_report",
    "build_report_bytes",
    "build_runtime_report",
    "decode_device_report",
    "decode_report",
    "encode_device_report",
    "encode_report",
    "iter_channel_batches",
    "make_report",
    "parse_report",
    "parse_report_topic",
    "parse_runtime_report",
    "payload_hash",
    "report_hash",
    "report_topic",
    "serialize_report",
    "serialize_runtime_report",
    "split_channel_batches",
    "validate_report",
    "validate_runtime_report",
]
