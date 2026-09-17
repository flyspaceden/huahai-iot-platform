"""Scoped PostgreSQL RPC adapter for device runtime reports.

The MQTT control runner owns transport and calls :meth:`handle_reported` for
the exact per-node ``/reported`` topic.  This adapter parses and bounds the
wire bytes before entering PostgreSQL, then calls only fixed service/admin RPCs
under the dedicated roles.  It never executes report-table DML and never
returns database exception text, report payloads, or credentials in an error.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from huahai_iot.config_reports import (
    MAX_CHANNELS_ROLLING,
    MAX_REPORT_BYTES,
    ReportError,
    RuntimeReport,
    parse_report,
    parse_report_topic,
    serialize_report,
)

from .metadata_repository import MetadataRepositoryError

SERVICE_ROLE = "huahai_config_dispatch"
MAX_RESPONSE_BYTES = MAX_REPORT_BYTES
_REASON_RE = re.compile(r"HUAI_REASON:([A-Z0-9_]{1,64})\Z")
_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_HEX_RE = re.compile(r"[0-9a-f]{64}\Z")

_REPORT_REASONS = frozenset(
    (
        "DEVICE_NOT_ADMITTED",
        "REPORT_INVALID",
        "REPORT_SESSION_MISMATCH",
        "REPORT_EPOCH_MISMATCH",
        "REPORT_BOOT_MISMATCH",
        "REPORT_NONCE_MISMATCH",
        "REPORT_SEQUENCE_REPLAY",
        "REPORT_ID_CONFLICT",
        "REPORT_CONFIG_NOT_FOUND",
        "REPORT_CHANNEL_NOT_CONFIGURED",
        "REPORT_CHANNEL_DUPLICATE",
        "REPORT_CHANNEL_LIMIT",
    )
)


def _safe_error(status: int, reason: str, message: str) -> MetadataRepositoryError:
    return MetadataRepositoryError(status, reason, message)


def _raise_input(error: ReportError) -> None:
    raise _safe_error(422, error.reason_code, "设备运行报告格式无效。") from error


def _mapping(value: object, reason: str = "SENSOR_REPORT_RESPONSE_INVALID") -> Mapping[str, object]:
    if isinstance(value, Mapping):
        return value
    if type(value) is str:
        if len(value.encode("utf-8", "replace")) > MAX_RESPONSE_BYTES:
            raise _safe_error(503, reason, "设备运行报告服务返回无效结果。")
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
            raise _safe_error(503, reason, "设备运行报告服务返回无效结果。") from exc
        if isinstance(parsed, Mapping):
            return parsed
    raise _safe_error(503, reason, "设备运行报告服务返回无效结果。")


def _token(value: object, field: str) -> str:
    if type(value) is not str or not _TOKEN_RE.fullmatch(value):
        raise _safe_error(503, "SENSOR_REPORT_RESPONSE_INVALID", "设备运行报告服务返回无效结果。")
    return value


def _int(value: object, field: str, minimum: int = 0) -> int:
    del field
    if type(value) is not int or value < minimum or value > (1 << 63) - 1:
        raise _safe_error(503, "SENSOR_REPORT_RESPONSE_INVALID", "设备运行报告服务返回无效结果。")
    return value


def _bool(value: object, field: str) -> bool:
    del field
    if type(value) is not bool:
        raise _safe_error(503, "SENSOR_REPORT_RESPONSE_INVALID", "设备运行报告服务返回无效结果。")
    return value


def _hash(value: object) -> str:
    if type(value) is not str or not _HEX_RE.fullmatch(value):
        raise _safe_error(503, "SENSOR_REPORT_RESPONSE_INVALID", "设备运行报告服务返回无效结果。")
    return value


class _MappingRecord(Mapping[str, object]):
    """Tiny immutable-ish Mapping facade used by adapter result records."""

    def _value(self) -> dict[str, object]:
        raise NotImplementedError

    def __getitem__(self, key: str) -> object:
        return self._value()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._value())

    def __len__(self) -> int:
        return len(self._value())

    def to_mapping(self) -> dict[str, object]:
        return dict(self._value())

    as_dict = to_mapping


@dataclass(frozen=True, slots=True)
class ReportRecordResult(_MappingRecord):
    """Safe service RPC result for one accepted/idempotent report."""

    accepted: bool
    duplicate: bool
    reason_code: str
    gateway_id: str | None = None
    node: str | None = None
    report_seq: int | None = None
    channel_count: int | None = None

    def __post_init__(self) -> None:
        if type(self.accepted) is not bool or type(self.duplicate) is not bool:
            raise _safe_error(503, "SENSOR_REPORT_RESPONSE_INVALID", "设备运行报告服务返回无效结果。")
        if type(self.reason_code) is not str or not re.fullmatch(r"[A-Z0-9_]{1,64}", self.reason_code):
            raise _safe_error(503, "SENSOR_REPORT_RESPONSE_INVALID", "设备运行报告服务返回无效结果。")
        if self.gateway_id is not None:
            _token(self.gateway_id, "gateway_id")
        if self.node is not None:
            _token(self.node, "node_id")
        if self.report_seq is not None:
            _int(self.report_seq, "report_seq", 1)
        if self.channel_count is not None:
            _int(self.channel_count, "channel_count")
            if self.channel_count > MAX_CHANNELS_ROLLING:
                raise _safe_error(503, "SENSOR_REPORT_RESPONSE_INVALID", "设备运行报告服务返回无效结果。")

    def _value(self) -> dict[str, object]:
        value: dict[str, object] = {
            "accepted": self.accepted,
            "duplicate": self.duplicate,
            "reason_code": self.reason_code,
        }
        if self.gateway_id is not None:
            value["gateway_id"] = self.gateway_id
        if self.node is not None:
            value["node"] = self.node
        if self.report_seq is not None:
            value["report_seq"] = self.report_seq
        if self.channel_count is not None:
            value["channel_count"] = self.channel_count
        return value


@dataclass(frozen=True, slots=True)
class ReportedStatus(_MappingRecord):
    """Safe latest runtime status returned by the scoped admin RPC."""

    gateway_id: str
    node: str
    epoch: int | None
    nonce: str | None
    boot_id: str | None
    report_seq: int | None
    config_revision: int | None
    app_version: str | None
    queue_pending: int | None
    clock_valid: bool | None
    reported_at: object | None
    channels: tuple[Mapping[str, object], ...]

    def __post_init__(self) -> None:
        _token(self.gateway_id, "gateway_id")
        _token(self.node, "node_id")
        if self.epoch is not None:
            _int(self.epoch, "epoch")
        if self.nonce is not None:
            _token(self.nonce, "nonce")
        if self.boot_id is not None:
            _token(self.boot_id, "boot_id")
        if self.report_seq is not None:
            _int(self.report_seq, "report_seq", 1)
        if self.config_revision is not None:
            _int(self.config_revision, "config_revision")
        if self.app_version is not None:
            _token(self.app_version, "app_version")
        if self.queue_pending is not None:
            _int(self.queue_pending, "queue_pending")
        if self.clock_valid is not None:
            _bool(self.clock_valid, "clock_valid")
        if len(self.channels) > MAX_CHANNELS_ROLLING:
            raise _safe_error(503, "SENSOR_REPORT_RESPONSE_INVALID", "设备运行报告服务返回无效结果。")

    def _value(self) -> dict[str, object]:
        return {
            "gateway_id": self.gateway_id,
            "node": self.node,
            "epoch": self.epoch,
            "nonce": self.nonce,
            "boot_id": self.boot_id,
            "report_seq": self.report_seq,
            "config_revision": self.config_revision,
            "app_version": self.app_version,
            "queue_pending": self.queue_pending,
            "clock_valid": self.clock_valid,
            "reported_at": self.reported_at,
            "channels": [dict(channel) for channel in self.channels],
        }


def _record_result(value: object) -> ReportRecordResult:
    item = _mapping(value)
    accepted = item.get("accepted")
    duplicate = item.get("duplicate")
    reason_code = item.get("reason_code")
    return ReportRecordResult(
        accepted=accepted,
        duplicate=duplicate,
        reason_code=reason_code,
        gateway_id=item.get("gateway_id"),
        node=item.get("node", item.get("node_id")),
        report_seq=item.get("report_seq"),
        channel_count=item.get("channel_count"),
    )


def _status_channel(value: object) -> Mapping[str, object]:
    item = _mapping(value)
    allowed = frozenset(("channel_id", "status", "error_code", "last_read_at_ms", "reported_at"))
    required = frozenset(("channel_id", "status"))
    if frozenset(item.keys()) - allowed or not required <= frozenset(item.keys()):
        raise _safe_error(503, "SENSOR_REPORT_RESPONSE_INVALID", "设备运行报告服务返回无效结果。")
    channel_id = _token(item.get("channel_id"), "channel_id")
    status = item.get("status")
    if type(status) is not str or status not in {"OK", "TIMEOUT", "READ_ERROR", "DISABLED"}:
        raise _safe_error(503, "SENSOR_REPORT_RESPONSE_INVALID", "设备运行报告服务返回无效结果。")
    result: dict[str, object] = {"channel_id": channel_id, "status": status}
    if "error_code" in item:
        error_code = item["error_code"]
        if type(error_code) is not str or not re.fullmatch(r"[A-Z0-9][A-Z0-9_.:-]{0,63}", error_code):
            raise _safe_error(503, "SENSOR_REPORT_RESPONSE_INVALID", "设备运行报告服务返回无效结果。")
        result["error_code"] = error_code
    if "last_read_at_ms" in item:
        timestamp = item["last_read_at_ms"]
        if type(timestamp) is not int or not 946684800000 <= timestamp <= 4102444800000:
            raise _safe_error(503, "SENSOR_REPORT_RESPONSE_INVALID", "设备运行报告服务返回无效结果。")
        result["last_read_at_ms"] = timestamp
    if 'reported_at' in item:
        if not isinstance(item['reported_at'], str) or len(item['reported_at']) > 64:
            raise _safe_error(503, 'SENSOR_REPORT_RESPONSE_INVALID', '设备运行报告服务返回无效结果。')
        result['reported_at'] = item['reported_at']
    return result


def _status(value: object) -> ReportedStatus:
    item = _mapping(value)
    required = frozenset(
        (
            "gateway_id", "node_id", "epoch", "nonce", "boot_id", "report_seq",
            "config_revision", "app_version", "queue_pending", "clock_valid",
            "reported_at", "channels",
        )
    )
    if frozenset(item.keys()) != required:
        raise _safe_error(503, "SENSOR_REPORT_RESPONSE_INVALID", "设备运行报告服务返回无效结果。")
    channels = item.get("channels")
    if type(channels) is not list or len(channels) > MAX_CHANNELS_ROLLING:
        raise _safe_error(503, "SENSOR_REPORT_RESPONSE_INVALID", "设备运行报告服务返回无效结果。")
    checked = tuple(_status_channel(channel) for channel in channels)
    if len({channel["channel_id"] for channel in checked}) != len(checked):
        raise _safe_error(503, "SENSOR_REPORT_RESPONSE_INVALID", "设备运行报告服务返回无效结果。")
    return ReportedStatus(
        gateway_id=_token(item.get("gateway_id"), "gateway_id"),
        node=_token(item.get("node_id"), "node_id"),
        epoch=item.get("epoch"),
        nonce=item.get("nonce"),
        boot_id=item.get("boot_id"),
        report_seq=item.get("report_seq"),
        config_revision=item.get("config_revision"),
        app_version=item.get("app_version"),
        queue_pending=item.get("queue_pending"),
        clock_valid=item.get("clock_valid"),
        reported_at=item.get("reported_at"),
        channels=checked,
    )


class SensorReportRepository:
    """Dedicated service/admin RPC repository for runtime reports."""

    service_role = SERVICE_ROLE

    def __init__(self, connect_factory: Callable[[], Any]) -> None:
        self._connect = connect_factory

    def _rpc(self, statement: str, params: tuple[object, ...] = ()) -> object:
        try:
            with self._connect() as connection:
                row = connection.execute(statement, params).fetchone()
                return None if row is None else row[0]
        except MetadataRepositoryError:
            raise
        except Exception as exc:
            primary = getattr(getattr(exc, "diag", None), "message_primary", "")
            match = _REASON_RE.fullmatch(primary or "")
            if match:
                reason = match.group(1)
                if reason in _REPORT_REASONS:
                    status = 403 if reason == "DEVICE_NOT_ADMITTED" else 409
                    raise _safe_error(status, reason, "设备运行报告未被接受。") from exc
                if reason in {"RESOURCE_NOT_FOUND", "SCOPE_FORBIDDEN"}:
                    raise _safe_error(404, reason, "网关运行状态不存在。") from exc
            raise _safe_error(503, "SENSOR_REPORT_UNAVAILABLE", "设备运行状态服务暂不可用。") from exc

    def handle_reported(
        self,
        topic: str,
        payload: bytes | bytearray | Mapping[str, object] | RuntimeReport,
    ) -> ReportRecordResult:
        """Validate and durably record one exact node ``/reported`` frame."""

        try:
            node = parse_report_topic(topic)
            if type(payload) is bytes:
                raw = payload
                report = parse_report(raw, expected_node=node)
            elif isinstance(payload, (RuntimeReport, Mapping)):
                report = parse_report(payload, expected_node=node)
                raw = serialize_report(report)
            else:
                raise ReportError("REPORT_INPUT_INVALID")
        except ReportError as error:
            _raise_input(error)
        if len(raw) > MAX_REPORT_BYTES:
            raise _safe_error(422, "REPORT_SIZE_EXCEEDED", "设备运行报告格式无效。")
        digest = hashlib.sha256(raw).hexdigest()
        value = self._rpc(
            "SELECT service_rpc.sensor_report_record(%s,%s,%s)",
            (node, raw.decode("ascii"), digest),
        )
        return _record_result(value)

    record_report = handle_reported
    ingest_report = handle_reported
    record_runtime_report = handle_reported
    handle_report = handle_reported

    def get_reported(self, gateway_id: str) -> ReportedStatus | None:
        """Return latest channel state via the scoped read-only admin RPC."""

        if (
            type(gateway_id) is not str
            or not 1 <= len(gateway_id) <= 128
            or not _TOKEN_RE.fullmatch(gateway_id)
        ):
            raise MetadataRepositoryError(422, "GATEWAY_ID_INVALID", "网关编号格式无效。")
        value = self._rpc(
            "SELECT admin_rpc.sensor_report_get(%s::uuid)",
            (gateway_id,),
        )
        if value is None:
            return None
        return _status(value)

    get = get_reported
    reported_status = get_reported
    get_reported_status = get_reported
    get_runtime_status = get_reported


RuntimeReportRepository = SensorReportRepository
ReportedStateRepository = SensorReportRepository


__all__ = [
    "ReportRecordResult",
    "ReportedStateRepository",
    "ReportedStatus",
    "RuntimeReportRepository",
    "SERVICE_ROLE",
    "SensorReportRepository",
]
