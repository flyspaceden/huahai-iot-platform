"""Immutable host-side configuration contract for new AND edited sensors.

No database, network, hardware writes, approvals or automatic deployment here.
API callers must authorize scope and resolve published templates server-side.
"""

from __future__ import annotations

import hashlib
import json
import math
import struct
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationInfo,
    model_validator,
)

from .metric_catalog import MetricCatalogSnapshot, current_snapshot

Identifier = Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")]
# Configuration/template/binding revisions are persisted in PostgreSQL BIGINT
# columns and are also serialized into the signed control envelope.  Keep one
# bound in this contract so a value cannot validate here and overflow later.
MAX_BIGINT = (1 << 63) - 1
Positive = Annotated[StrictInt, Field(ge=1, le=MAX_BIGINT)]
Finite = Annotated[float, Field(strict=True, allow_inf_nan=False)]


def _strict_modbus_function(value: object) -> int:
    """Reject float/bool aliases before ``Literal`` compares by equality."""

    if type(value) is not int or value not in (3, 4):
        raise ValueError("UNSUPPORTED_MODBUS_FUNCTION")
    return value


ModbusFunction = Annotated[Literal[3, 4], BeforeValidator(_strict_modbus_function)]


class ConfigurationError(ValueError):
    def __init__(self, reason_code: str):
        self.reason_code = reason_code
        super().__init__(reason_code)


class FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Bus(FrozenModel):
    bus_id: Identifier
    baudrate: StrictInt = 9600
    data_bits: Annotated[StrictInt, Field(ge=8, le=8)] = 8
    parity: Literal["N", "E", "O"] = "N"
    stop_bits: Annotated[StrictInt, Field(ge=1, le=2)] = 1

    @model_validator(mode="after")
    def supported_serial_settings(self):
        if self.baudrate not in (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200):
            raise ValueError("UNSUPPORTED_BAUDRATE")
        return self


class ReadBlock(FrozenModel):
    block_id: Identifier
    function: ModbusFunction
    start: Annotated[StrictInt, Field(ge=0, le=65535)]
    count: Annotated[StrictInt, Field(ge=1, le=125)]

    @model_validator(mode="after")
    def address_range(self):
        if self.start + self.count > 65536:
            raise ValueError("REGISTER_RANGE_OVERFLOW")
        return self


class Output(FrozenModel):
    channel_key: Identifier
    metric_code: StrictInt
    unit: StrictStr
    block_id: Identifier
    register_offset: Annotated[StrictInt, Field(ge=0, le=124)]
    data_type: Literal["u16", "s16", "u32", "s32", "f32"]
    byte_order: Literal["AB", "BA", "ABCD", "BADC", "CDAB", "DCBA"]
    scale: Finite = 1.0
    offset: Finite = 0.0
    # A JSON boolean is part of the contract.  Do not silently turn 0/1 or
    # strings such as ``"false"`` into a policy decision.
    reject_negative: StrictBool = False

    @model_validator(mode="after")
    def compatible(self, info: ValidationInfo):
        catalog = (info.context or {}).get("metric_catalog", current_snapshot())
        if not isinstance(catalog, MetricCatalogSnapshot):
            raise ValueError("METRIC_CATALOG_SNAPSHOT_REQUIRED")
        binding = catalog.get(self.metric_code)
        metric = (binding.definition if binding and (info.context or {}).get("catalog_archive") is True
                  else catalog.get_metric(self.metric_code))
        if metric is None or not metric.is_numeric:
            raise ValueError("UNREGISTERED_OR_NONNUMERIC_METRIC")
        if metric.unit != self.unit:
            raise ValueError("METRIC_UNIT_MISMATCH")
        if len(self.byte_order) != (2 if self.data_type.endswith("16") else 4):
            raise ValueError("BYTE_ORDER_WIDTH_MISMATCH")
        if self.scale == 0:
            raise ValueError("ZERO_SCALE_FORBIDDEN")
        return self


class Template(FrozenModel):
    template_id: Identifier
    version: Positive
    source_ref: Annotated[StrictStr, Field(min_length=1, max_length=512)]
    blocks: Annotated[tuple[ReadBlock, ...], Field(min_length=1, max_length=32)]
    outputs: Annotated[tuple[Output, ...], Field(min_length=1, max_length=64)]

    @model_validator(mode="after")
    def references(self):
        blocks = {b.block_id: b for b in self.blocks}
        if len(blocks) != len(self.blocks):
            raise ValueError("DUPLICATE_READ_BLOCK")
        if len({o.channel_key for o in self.outputs}) != len(self.outputs):
            raise ValueError("DUPLICATE_CHANNEL_KEY")
        for output in self.outputs:
            block = blocks.get(output.block_id)
            width = 1 if output.data_type.endswith("16") else 2
            if block is None or output.register_offset + width > block.count:
                raise ValueError("CHANNEL_OUTSIDE_READ_BLOCK")
        return self


class Channel(FrozenModel):
    channel_id: Identifier
    channel_key: Identifier
    binding_revision: Positive = 1
    enabled: StrictBool = True


class PhysicalSensor(FrozenModel):
    asset_id: Identifier
    point_id: Identifier
    bus_id: Identifier
    modbus_address: Annotated[StrictInt, Field(ge=1, le=247)]
    interval_seconds: Annotated[StrictInt, Field(ge=1, le=86400)] = 30
    enabled: StrictBool = True
    template: Template
    channels: Annotated[tuple[Channel, ...], Field(min_length=1, max_length=64)]

    @model_validator(mode="after")
    def channel_selection(self):
        available = {o.channel_key for o in self.template.outputs}
        keys = [c.channel_key for c in self.channels]
        if len(set(keys)) != len(keys) or not set(keys) <= available:
            raise ValueError("INVALID_CHANNEL_SELECTION")
        return self


class GatewayConfiguration(FrozenModel):
    node_id: Identifier
    buses: Annotated[tuple[Bus, ...], Field(min_length=1, max_length=4)]
    devices: Annotated[tuple[PhysicalSensor, ...], Field(max_length=256)]


class CapabilityProfile(FrozenModel):
    """Must come from the server's approved capability profile, not user input."""

    max_buses: Annotated[StrictInt, Field(ge=1, le=4)] = 4
    max_devices: Annotated[StrictInt, Field(ge=1, le=256)] = 16
    max_channels: Annotated[StrictInt, Field(ge=1, le=1024)] = 64
    # Current config/control and SQL journal paths are bounded to 32 KiB.
    max_bytes: Annotated[StrictInt, Field(ge=1024, le=32768)] = 32768
    min_interval_seconds: Annotated[StrictInt, Field(ge=1, le=86400)] = 10
    max_bus_utilization: Annotated[float, Field(strict=True, gt=0, le=0.8, allow_inf_nan=False)] = 0.6
    max_messages_per_second: Annotated[float, Field(strict=True, gt=0, le=100, allow_inf_nan=False)] = 8.0


def _canonical_template(template: Template) -> dict:
    """Return a detached, order-independent representation of a template.

    Block/output order is presentation detail.  A template version is
    immutable by content, so comparing the Pydantic tuples directly would
    incorrectly reject a semantically identical template received in a
    different order.
    """

    body = template.model_dump(mode="json")
    body["blocks"] = sorted(body["blocks"], key=lambda block: block["block_id"])
    body["outputs"] = sorted(body["outputs"], key=lambda output: output["channel_key"])
    return body


def _canonical_template_dict(template: dict) -> dict:
    """Canonicalize a model-dump template while retaining a detached value."""

    return {
        **template,
        "blocks": sorted(template["blocks"], key=lambda block: block["block_id"]),
        "outputs": sorted(template["outputs"], key=lambda output: output["channel_key"]),
    }


def _canonical_spec(spec: GatewayConfiguration) -> dict:
    """Build a detached canonical snapshot without mutating ``spec``."""

    body = spec.model_dump(mode="json")
    body["buses"] = sorted(body["buses"], key=lambda bus: bus["bus_id"])
    body["devices"] = sorted(body["devices"], key=lambda device: device["asset_id"])
    for device in body["devices"]:
        device["channels"] = sorted(device["channels"], key=lambda channel: channel["channel_id"])
        device["template"] = _canonical_template_dict(device["template"])
    return body


def canonical_spec(spec: GatewayConfiguration) -> dict:
    """Return a stable, detached representation suitable for hashing.

    The returned mapping is intentionally mutable for callers that need to
    inspect/serialize it, but it is never shared with the frozen Pydantic
    models.  Repeated calls therefore remain stable even if a caller mutates
    a prior returned mapping.
    """

    return _canonical_spec(spec)


def encoded(value) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


@dataclass(frozen=True)
class CompiledConfiguration:
    spec: GatewayConfiguration
    revision: int
    payload: bytes
    sha256: str


def compile_configuration(
    spec: GatewayConfiguration, revision: int, profile: CapabilityProfile
) -> CompiledConfiguration:
    if type(revision) is not int or not 1 <= revision <= MAX_BIGINT:
        raise ConfigurationError("INVALID_CONFIG_REVISION")
    buses = {b.bus_id: b for b in spec.buses}
    if len(buses) != len(spec.buses):
        raise ConfigurationError("DUPLICATE_BUS")
    if len(buses) > profile.max_buses:
        raise ConfigurationError("BUS_COUNT_UNSUPPORTED")
    if len(spec.devices) > profile.max_devices:
        raise ConfigurationError("DEVICE_CAPACITY_EXCEEDED")
    if sum(len(d.channels) for d in spec.devices) > profile.max_channels:
        raise ConfigurationError("CHANNEL_CAPACITY_EXCEEDED")
    assets: set[str] = set()
    bus_load = {bus_id: 0.0 for bus_id in buses}
    message_rate = 0.0
    addresses: set[tuple[str, int]] = set()
    channels: set[str] = set()
    # Keep a canonical fingerprint instead of comparing tuple order.  A
    # published (template_id, version) pair is immutable by content, while
    # the order in which a caller lists blocks/outputs is not content.
    templates: dict[tuple[str, int], bytes] = {}
    for device in spec.devices:
        if device.asset_id in assets:
            raise ConfigurationError("DUPLICATE_ASSET")
        assets.add(device.asset_id)
        if device.bus_id not in buses:
            raise ConfigurationError("UNKNOWN_BUS")
        if device.interval_seconds < profile.min_interval_seconds:
            raise ConfigurationError("SAMPLING_INTERVAL_BELOW_PROFILE")
        address = (device.bus_id, device.modbus_address)
        if device.enabled and address in addresses:
            raise ConfigurationError("MODBUS_ADDRESS_CONFLICT")
        if device.enabled:
            addresses.add(address)
        key = (device.template.template_id, device.template.version)
        fingerprint = encoded(_canonical_template(device.template))
        if key in templates and templates[key] != fingerprint:
            raise ConfigurationError("TEMPLATE_VERSION_MUTATED")
        templates[key] = fingerprint
        for channel in device.channels:
            if channel.channel_id in channels:
                raise ConfigurationError("DUPLICATE_CHANNEL_ID")
            channels.add(channel.channel_id)
        if device.enabled:
            bus = buses[device.bus_id]
            char_bits = 1 + bus.data_bits + (0 if bus.parity == "N" else 1) + bus.stop_bits
            # Request, response, silent intervals and a conservative 50ms
            # turnaround reserve. Real firmware capacity remains a separate gate.
            transaction_seconds = sum(
                (8 + 5 + 2 * block.count + 7) * char_bits / bus.baudrate + 0.05
                for block in device.template.blocks
            )
            bus_load[device.bus_id] += transaction_seconds / device.interval_seconds
            message_rate += sum(channel.enabled for channel in device.channels) / device.interval_seconds
    # 盒子一次只问一个探头，所以多路的通信时间合在一起算。
    if sum(bus_load.values()) > profile.max_bus_utilization:
        raise ConfigurationError("BUS_CAPACITY_EXCEEDED")
    if message_rate > profile.max_messages_per_second:
        raise ConfigurationError("MESSAGE_CAPACITY_EXCEEDED")
    body = {"schema": "HH-CONFIG-v1", "revision": revision, **canonical_spec(spec)}
    raw = encoded(body)
    if len(raw) > profile.max_bytes:
        raise ConfigurationError("CONFIG_SIZE_EXCEEDED")
    return CompiledConfiguration(spec, revision, raw, hashlib.sha256(raw).hexdigest())


def _bindings(spec):
    buses = {b.bus_id: b.model_dump(mode="json") for b in spec.buses}
    result = {}
    for device in spec.devices:
        outputs = {o.channel_key: o.model_dump(mode="json") for o in device.template.outputs}
        for channel in device.channels:
            # Sampling cadence/enable are config changes, not reinterpretations
            # of already measured values. Address/decode/point changes are.
            semantic = {
                "asset_id": device.asset_id,
                "point_id": device.point_id,
                "bus": buses[device.bus_id],
                "address": device.modbus_address,
                "template_id": device.template.template_id,
                "template_version": device.template.version,
                "output": outputs[channel.channel_key],
                "blocks": sorted(
                    [b.model_dump(mode="json") for b in device.template.blocks],
                    key=lambda b: b["block_id"],
                ),
            }
            result[channel.channel_id] = (channel.binding_revision, semantic)
    return result


def _canonical_device(device: PhysicalSensor) -> dict:
    """Return a detached canonical device snapshot for change reporting."""

    body = device.model_dump(mode="json")
    body["channels"] = sorted(body["channels"], key=lambda channel: channel["channel_id"])
    body["template"] = _canonical_template_dict(body["template"])
    return body


@dataclass(frozen=True)
class ConfigurationPlan:
    configuration: CompiledConfiguration
    noop: bool
    added: tuple[str, ...]
    removed: tuple[str, ...]
    changed: tuple[str, ...]
    state: str  # A local plan is NEVER proof of device application.


def plan_configuration(
    previous: CompiledConfiguration | None,
    desired: GatewayConfiguration,
    expected_revision: int,
    profile: CapabilityProfile,
) -> ConfigurationPlan:
    current = previous.revision if previous else 0
    if type(expected_revision) is not int or expected_revision != current:
        raise ConfigurationError("CONFIG_VERSION_CONFLICT")
    if previous and desired.node_id != previous.spec.node_id:
        raise ConfigurationError("GATEWAY_MOVE_REQUIRES_MIGRATION")
    compiled = compile_configuration(desired, current + 1, profile)
    before = _bindings(previous.spec) if previous else {}
    after = _bindings(desired)
    if previous:
        old_templates = {
            (d.template.template_id, d.template.version): encoded(_canonical_template(d.template))
            for d in previous.spec.devices
        }
        for device in desired.devices:
            key = (device.template.template_id, device.template.version)
            if key in old_templates and old_templates[key] != encoded(_canonical_template(device.template)):
                raise ConfigurationError("TEMPLATE_VERSION_MUTATED")
        shared_channels = sorted(before.keys() & after.keys())
        # Identity violations are checked before revision bookkeeping.  This
        # gives callers a stable, actionable result even when a malformed
        # request changes both a channel's metric and its revision.
        for key in shared_channels:
            old_rev, old = before[key]
            new_rev, new = after[key]
            if (
                old["asset_id"] != new["asset_id"]
                or old["output"]["metric_code"] != new["output"]["metric_code"]
            ):
                raise ConfigurationError("CHANNEL_ID_REUSE_FORBIDDEN")
        for key in shared_channels:
            old_rev, old = before[key]
            new_rev, new = after[key]
            if new_rev < old_rev or (new != old and new_rev <= old_rev):
                raise ConfigurationError("BINDING_REVISION_REQUIRED")
        # Canonical comparison makes a reordered but otherwise identical
        # request an exact no-op.  Return the existing compiled object so its
        # revision/hash/payload remain unchanged and no journal row can be
        # mistaken for a new desired version.
        if encoded(canonical_spec(previous.spec)) == encoded(canonical_spec(desired)):
            return ConfigurationPlan(previous, True, (), (), (), "UNCHANGED")
    old_devices = {d.asset_id: d for d in previous.spec.devices} if previous else {}
    new_devices = {d.asset_id: d for d in desired.devices}
    changed = {
        asset_id
        for asset_id in old_devices.keys() & new_devices.keys()
        if encoded(_canonical_device(old_devices[asset_id]))
        != encoded(_canonical_device(new_devices[asset_id]))
    }
    # A bus-only edit still changes the runtime target for every device on
    # that bus.  Include those assets in the same stable change report.
    old_buses = {bus.bus_id: bus for bus in previous.spec.buses} if previous else {}
    new_buses = {bus.bus_id: bus for bus in desired.buses}
    changed_bus_ids = {
        bus_id for bus_id in old_buses.keys() & new_buses.keys() if old_buses[bus_id] != new_buses[bus_id]
    }
    prior_devices = previous.spec.devices if previous else ()
    changed.update(
        device.asset_id for device in (*prior_devices, *desired.devices) if device.bus_id in changed_bus_ids
    )
    return ConfigurationPlan(
        compiled,
        False,
        tuple(sorted(new_devices.keys() - old_devices.keys())),
        tuple(sorted(old_devices.keys() - new_devices.keys())),
        tuple(sorted(changed)),
        "PENDING_PERSISTENCE",
    )


def decode_block(template: Template, block_id: str, register_bytes: bytes,
                 *, metric_catalog: MetricCatalogSnapshot | None = None, check_limits: bool = True) -> dict[str, float]:
    """Offline decoding preview; caller checks Modbus framing/CRC separately."""
    block = next((b for b in template.blocks if b.block_id == block_id), None)
    if block is None or not isinstance(register_bytes, bytes) or len(register_bytes) != block.count * 2:
        raise ConfigurationError("REGISTER_BYTES_INVALID")
    result = {}
    formats = {"u16": ">H", "s16": ">h", "u32": ">I", "s32": ">i", "f32": ">f"}
    for output in template.outputs:
        if output.block_id != block_id:
            continue
        width = len(output.byte_order)
        start = output.register_offset * 2
        wire = register_bytes[start : start + width]
        canonical = bytes(wire[output.byte_order.index(letter)] for letter in "ABCD"[:width])
        raw = struct.unpack(formats[output.data_type], canonical)[0]
        # The protocol values in the existing ED1 fixture are decimal tenths.
        # Rounding the engineering result removes binary-float artefacts such
        # as 282 * 0.1 == 28.200000000000003 while retaining ample precision
        # for supported sensor data.
        value = round(raw * output.scale + output.offset, 12)
        limits = (metric_catalog or current_snapshot()).physical_sanity_range(output.metric_code)
        lower, upper = limits or (None, None)
        if (
            not math.isfinite(value)
            or check_limits and (
                (output.reject_negative and value < 0)
                or (lower is not None and value < lower)
                or (upper is not None and value > upper)
            )
        ):
            raise ConfigurationError("DECODED_VALUE_INVALID")
        result[output.channel_key] = value
    return result
