"""Fixed-profile, signed single-probe address change contract.

Manual text never enters this contract.  A profile is reviewed in source and
exists in both host and device code before an administrator may select it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from uuid import UUID

from .config_control import sign_control_envelope
from .config_dispatch import control_topic
from .sensor_diagnostic import crc16

DESIRED_SCHEMA = "HH-ADDRESS-DESIRED-v1"
RESULT_SCHEMA = "HH-ADDRESS-RESULT-v1"
PROFILES = {
    "LD758C_ID_0064_V1": (250, 250, 0x0064),
    "LD764C_ID_0064_V1": (250, 250, 0x0064),
    # EC V1 is retained only for interpreting any historical result.  The
    # reviewed LD764C manual and isolated device both use their current slave
    # address for register 0x0064, not the pH probe's 0xFA service address.
    "LD764C_ID_0064_V2": (None, None, 0x0064),
    "SOIL5_ID_07D0_V1": (None, None, 0x07D0),
    # HK TH series: station number is saved in 000A and requires a power
    # cycle. A verified write echo alone is not an APPLIED address result.
    "HK_TH_ID_000A_V1": (None, None, 0x000A),
}
_BUS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")
_ERROR = re.compile(r"[A-Z0-9_]{1,64}\Z")
_HEX = re.compile(r"[0-9a-f]+\Z")


class AddressMaintenanceError(ValueError):
    def __init__(self, reason_code: str):
        self.reason_code = reason_code
        super().__init__(reason_code)


def _uuid(value: str) -> str:
    try:
        if str(UUID(value)) != value:
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise AddressMaintenanceError("ADDRESS_REQUEST_ID_INVALID") from exc
    return value


def _frame(value: object, maximum: int = 18) -> bytes | None:
    if value is None:
        return None
    if (
        type(value) is not str
        or not 10 <= len(value) <= maximum
        or len(value) % 2
        or not _HEX.fullmatch(value)
    ):
        raise AddressMaintenanceError("ADDRESS_FRAME_INVALID")
    frame = bytes.fromhex(value)
    if crc16(frame[:-2]) != frame[-2:]:
        raise AddressMaintenanceError("ADDRESS_FRAME_CRC_INVALID")
    return frame


def _read_frame(value: object, address: int, expected: int) -> None:
    frame = _frame(value, 14)
    if (
        frame is None
        or len(frame) != 7
        or frame[:3] != bytes((address, 3, 2))
        or frame[3:5] != bytes((0, expected))
    ):
        raise AddressMaintenanceError("ADDRESS_READBACK_INVALID")


@dataclass(frozen=True)
class AddressChangeRequest:
    request_id: str
    bus_id: str
    profile_id: str
    old_address: int
    new_address: int
    expires_at_ms: int
    isolation_confirmed: bool

    def __post_init__(self) -> None:
        _uuid(self.request_id)
        if type(self.bus_id) is not str or not _BUS.fullmatch(self.bus_id):
            raise AddressMaintenanceError("ADDRESS_BUS_INVALID")
        if type(self.profile_id) is not str or self.profile_id not in PROFILES:
            raise AddressMaintenanceError("ADDRESS_PROFILE_UNSUPPORTED")
        if any(
            type(value) is not int or not 1 <= value <= 247 for value in (self.old_address, self.new_address)
        ):
            raise AddressMaintenanceError("ADDRESS_VALUE_INVALID")
        if self.old_address == self.new_address:
            raise AddressMaintenanceError("ADDRESS_NO_CHANGE")
        if type(self.isolation_confirmed) is not bool or not self.isolation_confirmed:
            raise AddressMaintenanceError("ADDRESS_ISOLATION_REQUIRED")
        if type(self.expires_at_ms) is not int or not 946684800000 <= self.expires_at_ms <= 4102444800000:
            raise AddressMaintenanceError("ADDRESS_EXPIRY_INVALID")

    def payload(self) -> bytes:
        value = {
            "request_id": self.request_id,
            "bus_id": self.bus_id,
            "profile_id": self.profile_id,
            "old_address": self.old_address,
            "new_address": self.new_address,
            "expires_at_ms": self.expires_at_ms,
            "isolation_confirmed": self.isolation_confirmed,
        }
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def signed_message(
    *, request: AddressChangeRequest, node: str, epoch: int, nonce: str, seq: int, key: bytes
) -> bytes:
    control_topic(node, "desired")
    payload = request.payload()
    envelope = sign_control_envelope(
        control_key=key,
        node=node,
        epoch=epoch,
        nonce=nonce,
        seq=seq,
        kind="ADDRESS_CHANGE",
        payload=payload,
    )
    return json.dumps(
        {"schema": DESIRED_SCHEMA, "envelope": envelope.to_mapping(), "payload": payload.decode("ascii")},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")


def parse_result(
    raw: bytes,
    *,
    node: str,
    request: AddressChangeRequest,
    epoch: int,
    nonce: str,
    boot_id: str,
    seq: int,
    digest: str,
) -> dict:
    if type(raw) is not bytes or not 1 <= len(raw) <= 2048:
        raise AddressMaintenanceError("ADDRESS_RESULT_INVALID")

    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise AddressMaintenanceError("ADDRESS_RESULT_INVALID")
            value[key] = item
        return value

    try:
        body = json.loads(raw.decode("ascii"), object_pairs_hook=unique)
    except (UnicodeError, ValueError) as exc:
        raise AddressMaintenanceError("ADDRESS_RESULT_INVALID") from exc
    keys = {
        "schema",
        "node",
        "epoch",
        "nonce",
        "boot_id",
        "seq",
        "request_id",
        "payload_sha256",
        "status",
        "before_hex",
        "write_echo_hex",
        "after_hex",
        "probe_hex",
        "write_attempted",
        "error_code",
        "observed_at_ms",
    }
    if (
        type(body) is not dict
        or set(body) != keys
        or type(body["epoch"]) is not int
        or type(body["seq"]) is not int
        or any(
            body[key] != expected
            for key, expected in (
                ("schema", RESULT_SCHEMA),
                ("node", node),
                ("epoch", epoch),
                ("nonce", nonce),
                ("boot_id", boot_id),
                ("seq", seq),
                ("request_id", request.request_id),
                ("payload_sha256", digest),
            )
        )
    ):
        raise AddressMaintenanceError("ADDRESS_RESULT_INVALID")
    if (
        type(body["observed_at_ms"]) is not int
        or not 946684800000 <= body["observed_at_ms"] <= request.expires_at_ms + 10000
    ):
        raise AddressMaintenanceError("ADDRESS_RESULT_INVALID")
    if type(body["write_attempted"]) is not bool or body["status"] not in ("APPLIED", "FAILED", "UNCERTAIN"):
        raise AddressMaintenanceError("ADDRESS_RESULT_INVALID")
    query, write, register = PROFILES[request.profile_id]
    if body["error_code"] == "ADDRESS_POWER_CYCLE_REQUIRED" and (
        request.profile_id != "HK_TH_ID_000A_V1"
        or body["status"] != "UNCERTAIN"
        or body["write_attempted"] is not True
        or body["before_hex"] is None
        or body["write_echo_hex"] is None
        or body["after_hex"] is not None
        or body["probe_hex"] is not None
    ):
        raise AddressMaintenanceError("ADDRESS_RESULT_INVALID")
    query_address = request.old_address if query is None else query
    write_address = request.old_address if write is None else write
    if body["before_hex"] is not None:
        _read_frame(body["before_hex"], query_address, request.old_address)
    if body["write_echo_hex"] is not None:
        frame = _frame(body["write_echo_hex"], 16)
        expected = bytes((write_address, 6, register >> 8, register & 255, 0, request.new_address))
        if frame != expected + crc16(expected):
            raise AddressMaintenanceError("ADDRESS_ECHO_INVALID")
    if body["after_hex"] is not None:
        _read_frame(
            body["after_hex"],
            query_address if query is not None else request.new_address,
            request.new_address,
        )
    if body["probe_hex"] is not None:
        frame = _frame(body["probe_hex"], 14)
        if frame is None or len(frame) != 7 or frame[:3] != bytes((request.new_address, 3, 2)):
            raise AddressMaintenanceError("ADDRESS_PROBE_INVALID")
    if body["status"] == "APPLIED":
        if (
            not body["write_attempted"]
            or body["error_code"] is not None
            or any(body[key] is None for key in ("before_hex", "write_echo_hex", "after_hex", "probe_hex"))
        ):
            raise AddressMaintenanceError("ADDRESS_RESULT_INVALID")
    elif body["status"] == "FAILED":
        if body["write_attempted"] or body["write_echo_hex"] is not None or body["after_hex"] is not None:
            raise AddressMaintenanceError("ADDRESS_RESULT_INVALID")
    elif not body["write_attempted"] or body["before_hex"] is None:
        raise AddressMaintenanceError("ADDRESS_RESULT_INVALID")
    if body["status"] != "APPLIED" and (
        type(body["error_code"]) is not str or not _ERROR.fullmatch(body["error_code"])
    ):
        raise AddressMaintenanceError("ADDRESS_RESULT_INVALID")
    return body
