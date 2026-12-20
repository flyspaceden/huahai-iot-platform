"""调球机指令的签名信封和盒子回报的严格解析（约定 B）；指令里不带相机地址和密码。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from .config_control import sign_control_envelope
from .config_dispatch import control_topic

SCHEMA = "HH-CAMERA-PTZ-DESIRED-v1"
RESULT_SCHEMA = "HH-CAMERA-PTZ-RESULT-v1"
ACTIONS = ("GOTO", "STEP", "SAVE", "END")
DIRECTIONS = ("LEFT", "RIGHT", "UP", "DOWN", "ZOOM_IN", "ZOOM_OUT")
STEPS = ("SMALL", "LARGE")
MAX_RESULT_BYTES = 2048
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")
_ERROR = re.compile(r"[A-Z0-9_]{1,64}\Z")
_RESULT_KEYS = frozenset((
    "schema", "node", "epoch", "nonce", "boot_id", "seq", "request_id", "payload_sha256",
    "status", "error_code", "pan_deg", "tilt_deg", "zoom", "observed_at_ms",
))  # fmt: skip


class CameraPtzError(ValueError):
    def __init__(self, reason_code: str):
        self.reason_code = reason_code
        super().__init__(reason_code)


def _integer(value: object, low: int, high: int, reason: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise CameraPtzError(reason)
    return value


@dataclass(frozen=True)
class PtzRequest:
    request_id: str
    camera_no: int
    preset_no: int
    action: str
    direction: str | None
    step: str | None
    expires_at_ms: int

    def __post_init__(self) -> None:
        try:
            if str(UUID(self.request_id)) != self.request_id:
                raise ValueError
        except (TypeError, ValueError, AttributeError) as exc:
            raise CameraPtzError("CAMERA_PTZ_REQUEST_ID_INVALID") from exc
        _integer(self.camera_no, 1, 4, "CAMERA_PTZ_CAMERA_INVALID")
        _integer(self.preset_no, 1, 300, "CAMERA_PTZ_PRESET_INVALID")
        if self.action not in ACTIONS:
            raise CameraPtzError("CAMERA_PTZ_ACTION_INVALID")
        is_step = self.action == "STEP"
        if (self.direction in DIRECTIONS) != is_step or (not is_step and self.direction is not None):
            raise CameraPtzError("CAMERA_PTZ_DIRECTION_INVALID")
        if (self.step in STEPS) != is_step or (not is_step and self.step is not None):
            raise CameraPtzError("CAMERA_PTZ_STEP_INVALID")
        _integer(self.expires_at_ms, 946684800000, 4102444800000, "CAMERA_PTZ_EXPIRY_INVALID")

    def payload(self) -> bytes:
        body = {
            "request_id": self.request_id,
            "camera_no": self.camera_no,
            "preset_no": self.preset_no,
            "action": self.action,
            "direction": self.direction,
            "step": self.step,
            "expires_at_ms": self.expires_at_ms,
        }
        return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")

    @classmethod
    def from_job(cls, job: dict) -> PtzRequest:
        return cls(
            request_id=job["request_id"], camera_no=job["camera_no"], preset_no=job["preset_no"],
            action=job["action"], direction=job["direction"], step=job["step"],
            expires_at_ms=job["expires_at_ms"],
        )  # fmt: skip


def signed_message(*, request: PtzRequest, node: str, epoch: int, nonce: str, seq: int, key: bytes) -> bytes:
    control_topic(node, "desired")
    payload = request.payload()
    envelope = sign_control_envelope(
        control_key=key,
        node=node,
        epoch=epoch,
        nonce=nonce,
        seq=seq,
        kind="CAMERA_PTZ",
        payload=payload,
    )
    return json.dumps(
        {"schema": SCHEMA, "envelope": envelope.to_mapping(), "payload": payload.decode("ascii")},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")


_POSITION_STEP = Decimal("0.000001")


def _position(value: object) -> bool:
    """盒子回报的位置：整数或有限小数，绝对值不超过 100000（和库里的范围一致）。

    小数还要限位数：1E-20000 这种值 Postgres numeric 存不下，会让库函数报错、整个控制服务退出。
    浮点数的正常写法（如 4.199999999999999）最多 17 位有效数字、指数不小于 -20。
    """
    if type(value) is int:
        return -100000 <= value <= 100000
    if type(value) is not Decimal or not value.is_finite():
        return False
    shape = value.as_tuple()
    return len(shape.digits) <= 17 and shape.exponent >= -20 and -100000 <= value <= 100000


def _reject_constant(_value):
    raise CameraPtzError("CAMERA_PTZ_RESULT_INVALID")


def parse_result(
    raw: bytes,
    *,
    node: str,
    request: PtzRequest,
    epoch: int,
    nonce: str,
    seq: int,
    digest: str,
) -> dict:
    if type(raw) is not bytes or not 1 <= len(raw) <= MAX_RESULT_BYTES:
        raise CameraPtzError("CAMERA_PTZ_RESULT_INVALID")

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise CameraPtzError("CAMERA_PTZ_RESULT_INVALID")
            result[key] = value
        return result

    try:
        body = json.loads(
            raw.decode("ascii"),
            object_pairs_hook=unique,
            parse_float=Decimal,
            parse_constant=_reject_constant,
        )
    except (UnicodeError, ValueError) as exc:
        if isinstance(exc, CameraPtzError):
            raise
        raise CameraPtzError("CAMERA_PTZ_RESULT_INVALID") from exc
    if type(body) is not dict or set(body) != _RESULT_KEYS:
        raise CameraPtzError("CAMERA_PTZ_RESULT_INVALID")
    if (
        body["schema"] != RESULT_SCHEMA or body["node"] != node
        or type(body["epoch"]) is not int or body["epoch"] != epoch
        or body["nonce"] != nonce
        or type(body["seq"]) is not int or body["seq"] != seq
        or body["request_id"] != request.request_id
        or body["payload_sha256"] != digest
        or type(body["boot_id"]) is not str or not _TOKEN.fullmatch(body["boot_id"])
        or type(body["observed_at_ms"]) is not int
        or not 946684800000 <= body["observed_at_ms"] <= request.expires_at_ms + 10000
    ):  # fmt: skip
        raise CameraPtzError("CAMERA_PTZ_RESULT_INVALID")
    positions = [body["pan_deg"], body["tilt_deg"], body["zoom"]]
    if any(value is not None and not _position(value) for value in positions):
        raise CameraPtzError("CAMERA_PTZ_RESULT_INVALID")
    for key in ("pan_deg", "tilt_deg", "zoom"):  # 入库前统一到 6 位小数
        if type(body[key]) is Decimal:
            body[key] = body[key].quantize(_POSITION_STEP)
    if body["status"] == "OK":
        if body["error_code"] is not None or (request.action != "END" and None in positions):
            raise CameraPtzError("CAMERA_PTZ_RESULT_INVALID")
    elif body["status"] == "FAILED":
        if type(body["error_code"]) is not str or not _ERROR.fullmatch(body["error_code"]):
            raise CameraPtzError("CAMERA_PTZ_RESULT_INVALID")
    else:
        raise CameraPtzError("CAMERA_PTZ_RESULT_INVALID")
    return body
