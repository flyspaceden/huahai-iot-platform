"""Versioned, channel-addressed telemetry; decoding uses frozen server bindings."""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, ValidationError

from .metric_catalog import MetricCatalogError, MetricCatalogSnapshot, current_snapshot
from .mqtt_payload_adapter import _finite_float, _reject_constant, _unique_object
from .protocol import ProtocolValidationError
from .sensor_configuration import MAX_BIGINT, ConfigurationError, GatewayConfiguration, decode_block

Token = Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")]
Counter = Annotated[StrictInt, Field(ge=1, le=MAX_BIGINT)]
HISTORY_WINDOW_MS = 7 * 86400000
TOPIC = re.compile(r"huahai/v1/devices/([A-Za-z0-9_-]{1,128})/telemetry\Z")


class Sample(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    node_id: Token
    channel_id: Token
    config_epoch: Counter
    config_revision: Counter
    binding_revision: Counter
    metric_code: StrictInt
    observed_at_ms: Annotated[StrictInt, Field(ge=946684800000, le=4102444800000)]
    value: Annotated[float, Field(strict=True, allow_inf_nan=False)]
    raw_frame_hex: Annotated[StrictStr, Field(pattern=r"^(?:[0-9a-f]{2}){5,255}$")]


class Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    wire_schema: Literal["HH-MQTT-v2"] = Field(alias="schema")
    message_id: Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")]
    payload: Sample


@dataclass(frozen=True)
class V2Packet:
    envelope: Envelope
    payload_hash: str
    canonical: str


def parse_v2(topic: str, raw: bytes) -> V2Packet:
    match = TOPIC.fullmatch(topic) if isinstance(topic, str) else None
    if not match or type(raw) is not bytes or not 1 <= len(raw) <= 4096:
        raise ProtocolValidationError("V2_FRAME_INVALID", "Invalid v2 telemetry frame")
    try:
        body = json.loads(
            raw.decode("utf8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
        )
        envelope = Envelope.model_validate(body)
        if envelope.payload.node_id != match[1]:
            raise ValueError("node mismatch")
        canonical = json.dumps(
            body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
    except (ValueError, UnicodeError, RecursionError, ValidationError) as error:
        raise ProtocolValidationError("V2_FRAME_INVALID", "Invalid v2 telemetry frame") from error
    return V2Packet(envelope, hashlib.sha256(canonical.encode()).hexdigest(), canonical)


def crc16(raw: bytes) -> bytes:
    crc = 65535
    for byte in raw:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
    return crc.to_bytes(2, "little")


def resolve_sample(
    packet: V2Packet, spec: GatewayConfiguration, *, now_ms: int, history_window_ms: int | None = HISTORY_WINDOW_MS,
    metric_catalog: MetricCatalogSnapshot | None = None, preserve_invalid: bool = False,
) -> dict:
    """Caller must authenticate gateway and prove this revision was offered.

    Configuration is an immutable archived snapshot, never the current target.
    The seven-day default bounds offline replay; it is a server policy, not wire input.
    """
    sample = packet.envelope.payload
    if sample.node_id != spec.node_id:
        raise ConfigurationError("V2_NODE_MISMATCH")
    if sample.observed_at_ms > now_ms + 60000 or (
        history_window_ms is not None and sample.observed_at_ms < now_ms - history_window_ms
    ):
        raise ConfigurationError("V2_TIMESTAMP_OUTSIDE_WINDOW")
    matches = [
        (device, channel)
        for device in spec.devices
        for channel in device.channels
        if channel.channel_id == sample.channel_id
    ]
    if len(matches) != 1:
        raise ConfigurationError("V2_CHANNEL_UNKNOWN")
    device, channel = matches[0]
    if not device.enabled or not channel.enabled or channel.binding_revision != sample.binding_revision:
        raise ConfigurationError("V2_BINDING_MISMATCH")
    output = next(item for item in device.template.outputs if item.channel_key == channel.channel_key)
    if output.metric_code != sample.metric_code:
        raise ConfigurationError("V2_METRIC_MISMATCH")
    block = next(item for item in device.template.blocks if item.block_id == output.block_id)
    frame = bytes.fromhex(sample.raw_frame_hex)
    if (
        len(frame) != 5 + 2 * block.count
        or frame[0] != device.modbus_address
        or frame[1] != block.function
        or frame[2] != 2 * block.count
        or crc16(frame[:-2]) != frame[-2:]
    ):
        raise ConfigurationError("V2_SENSOR_FRAME_INVALID")
    catalog = metric_catalog or current_snapshot()
    try:
        binding = catalog.require_binding(sample.metric_code)
    except MetricCatalogError as error:
        raise ConfigurationError(error.reason_code) from error
    values = decode_block(device.template, block.block_id, frame[3:-2], metric_catalog=catalog, check_limits=not preserve_invalid)
    value = values[channel.channel_key]
    if not math.isclose(value, sample.value, rel_tol=1e-6, abs_tol=1e-6):
        raise ConfigurationError("V2_VALUE_MISMATCH")
    lower, upper = catalog.physical_sanity_range(output.metric_code) or (None, None)
    outside_range = (output.reject_negative and value < 0
                     or lower is not None and value < lower or upper is not None and value > upper)
    return {
        "asset_id": device.asset_id,
        "point_id": device.point_id,
        "channel_id": channel.channel_id,
        "binding_revision": channel.binding_revision,
        "metric_code": output.metric_code,
        "unit": output.unit,
        "value": value,
        "observed_at_ms": sample.observed_at_ms,
        "config_epoch": sample.config_epoch,
        "config_revision": sample.config_revision,
        "interval_seconds": device.interval_seconds,
        "quality": "BAD" if outside_range else "SUSPECT",
        "calibration_state": "UNVERIFIED",
        "control_eligible": False,
        **binding.freeze(),
    }
