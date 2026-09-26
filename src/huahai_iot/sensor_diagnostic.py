"""Small signed, data-only request and evidence contract for one Modbus read."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from uuid import UUID

from .config_control import sign_control_envelope
from .config_dispatch import control_topic

SCHEMA = "HH-DIAGNOSTIC-DESIRED-v1"
RESULT_SCHEMA = "HH-DIAGNOSTIC-RESULT-v1"
_BUS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")
_HEX = re.compile(r"[0-9a-f]+\Z")


class DiagnosticError(ValueError):
    def __init__(self, reason_code: str):
        self.reason_code = reason_code
        super().__init__(reason_code)


def _integer(value: object, low: int, high: int, reason: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise DiagnosticError(reason)
    return value


@dataclass(frozen=True)
class ReadRequest:
    request_id: str
    bus_id: str
    address: int
    function: int
    start: int
    count: int
    expires_at_ms: int

    def __post_init__(self) -> None:
        try:
            if str(UUID(self.request_id)) != self.request_id:
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise DiagnosticError("DIAGNOSTIC_REQUEST_ID_INVALID") from exc
        if type(self.bus_id) is not str or not _BUS.fullmatch(self.bus_id):
            raise DiagnosticError("DIAGNOSTIC_BUS_INVALID")
        _integer(self.address, 1, 247, "DIAGNOSTIC_ADDRESS_INVALID")
        _integer(self.function, 3, 4, "DIAGNOSTIC_FUNCTION_INVALID")
        _integer(self.start, 0, 65535, "DIAGNOSTIC_START_INVALID")
        _integer(self.count, 1, 16, "DIAGNOSTIC_COUNT_INVALID")
        if self.start + self.count > 65536:
            raise DiagnosticError("DIAGNOSTIC_RANGE_INVALID")
        _integer(self.expires_at_ms, 946684800000, 4102444800000, "DIAGNOSTIC_EXPIRY_INVALID")

    def payload(self) -> bytes:
        body = {
            "request_id": self.request_id,
            "bus_id": self.bus_id,
            "address": self.address,
            "function": self.function,
            "start": self.start,
            "count": self.count,
            "expires_at_ms": self.expires_at_ms,
        }
        return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def signed_message(*, request: ReadRequest, node: str, epoch: int, nonce: str, seq: int, key: bytes) -> bytes:
    control_topic(node, "desired")
    payload = request.payload()
    envelope = sign_control_envelope(
        control_key=key, node=node, epoch=epoch, nonce=nonce, seq=seq,
        kind="DIAGNOSTIC_READ", payload=payload,
    )
    return json.dumps(
        {"schema": SCHEMA, "envelope": envelope.to_mapping(), "payload": payload.decode("ascii")},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    ).encode("ascii")


def crc16(data: bytes) -> bytes:
    value = 0xFFFF
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ (0xA001 if value & 1 else 0)
    return bytes((value & 0xFF, value >> 8))


def verify_frame(raw_hex: object, request: ReadRequest) -> str:
    if type(raw_hex) is not str or not _HEX.fullmatch(raw_hex) or len(raw_hex) != 10 + 4 * request.count:
        raise DiagnosticError("DIAGNOSTIC_FRAME_INVALID")
    frame = bytes.fromhex(raw_hex)
    if (
        frame[0] != request.address
        or frame[1] != request.function
        or frame[2] != 2 * request.count
        or crc16(frame[:-2]) != frame[-2:]
    ):
        raise DiagnosticError("DIAGNOSTIC_FRAME_INVALID")
    return raw_hex


def parse_result(
    raw: bytes, *, node: str, request: ReadRequest, epoch: int,
    nonce: str, seq: int, digest: str,
) -> dict:
    if type(raw) is not bytes or not 1 <= len(raw) <= 2048:
        raise DiagnosticError("DIAGNOSTIC_RESULT_INVALID")

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise DiagnosticError("DIAGNOSTIC_RESULT_INVALID")
            result[key] = value
        return result

    try:
        body = json.loads(raw.decode("ascii"), object_pairs_hook=unique)
    except (UnicodeError, ValueError) as exc:
        raise DiagnosticError("DIAGNOSTIC_RESULT_INVALID") from exc
    keys = {
        "schema", "node", "epoch", "nonce", "boot_id", "seq", "request_id",
        "payload_sha256", "status", "raw_frame_hex", "error_code", "observed_at_ms",
    }
    if type(body) is not dict or set(body) != keys:
        raise DiagnosticError("DIAGNOSTIC_RESULT_INVALID")
    if (
        body["schema"] != RESULT_SCHEMA or body["node"] != node
        or body["epoch"] != epoch or body["nonce"] != nonce
        or body["seq"] != seq or body["request_id"] != request.request_id
        or body["payload_sha256"] != digest
        or type(body["boot_id"]) is not str or not _BUS.fullmatch(body["boot_id"])
        or type(body["observed_at_ms"]) is not int
        or not 946684800000 <= body["observed_at_ms"] <= request.expires_at_ms + 10000
    ):
        raise DiagnosticError("DIAGNOSTIC_RESULT_INVALID")
    if body["status"] == "OK":
        if body["error_code"] is not None:
            raise DiagnosticError("DIAGNOSTIC_RESULT_INVALID")
        verify_frame(body["raw_frame_hex"], request)
    elif body["status"] == "FAILED":
        frame = body["raw_frame_hex"]
        if (frame is not None and (
            type(frame) is not str or not 2 <= len(frame) <= 74
            or len(frame) % 2 or not _HEX.fullmatch(frame)
        )) or type(body["error_code"]) is not str or not re.fullmatch(
            r"[A-Z0-9_]{1,64}", body["error_code"]
        ):
            raise DiagnosticError("DIAGNOSTIC_RESULT_INVALID")
    else:
        raise DiagnosticError("DIAGNOSTIC_RESULT_INVALID")
    return body
