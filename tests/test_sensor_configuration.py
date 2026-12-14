"""Bounded tests for the host-side sensor configuration contract.

These tests intentionally stop at validation/compilation/planning and offline
decoding.  They do not publish MQTT messages, write a database, or touch an
ED1 device.
"""

from __future__ import annotations

import hashlib
import json

import pytest
from pydantic import ValidationError

from huahai_iot.sensor_configuration import (
    MAX_BIGINT,
    Bus,
    CapabilityProfile,
    Channel,
    ConfigurationError,
    GatewayConfiguration,
    Output,
    PhysicalSensor,
    ReadBlock,
    Template,
    canonical_spec,
    compile_configuration,
    decode_block,
    encoded,
    plan_configuration,
)

PROFILE = CapabilityProfile()


def soil_template(
    *,
    template_id: str = "USR-SS010-TH",
    version: int = 1,
    source_ref: str = "manual:usr-ss010-th",
    order: str = "moisture_temperature",
    output_scale: float = 0.1,
) -> Template:
    """Build the read-only two-register template used by the ED1 fixture."""

    if order == "moisture_temperature":
        outputs = (
            Output(
                channel_key="soil_moisture_percent",
                metric_code=41302,
                unit="%VWC",
                block_id="soil-read",
                register_offset=0,
                data_type="u16",
                byte_order="AB",
                scale=output_scale,
            ),
            Output(
                channel_key="soil_temperature_c",
                metric_code=41301,
                unit="℃",
                block_id="soil-read",
                register_offset=1,
                data_type="u16",
                byte_order="AB",
                scale=output_scale,
            ),
        )
    elif order == "temperature_moisture":
        outputs = (
            Output(
                channel_key="soil_temperature_c",
                metric_code=41301,
                unit="℃",
                block_id="soil-read",
                register_offset=0,
                data_type="u16",
                byte_order="AB",
                scale=output_scale,
            ),
            Output(
                channel_key="soil_moisture_percent",
                metric_code=41302,
                unit="%VWC",
                block_id="soil-read",
                register_offset=1,
                data_type="u16",
                byte_order="AB",
                scale=output_scale,
            ),
        )
    else:
        raise AssertionError(order)
    return Template(
        template_id=template_id,
        version=version,
        source_ref=source_ref,
        blocks=(ReadBlock(block_id="soil-read", function=3, start=0, count=2),),
        outputs=outputs,
    )


def sensor(
    *,
    asset_id: str = "soil-asset-1",
    point_id: str = "greenhouse-east",
    bus_id: str = "rs485-1",
    address: int = 1,
    interval: int = 30,
    enabled: bool = True,
    template: Template | None = None,
    channels: tuple[Channel, ...] | None = None,
) -> PhysicalSensor:
    template = template or soil_template()
    channels = channels or (
        Channel(channel_id=f"{asset_id}-moisture", channel_key="soil_moisture_percent"),
        Channel(channel_id=f"{asset_id}-temperature", channel_key="soil_temperature_c"),
    )
    return PhysicalSensor(
        asset_id=asset_id,
        point_id=point_id,
        bus_id=bus_id,
        modbus_address=address,
        interval_seconds=interval,
        enabled=enabled,
        template=template,
        channels=channels,
    )


def gateway(*devices: PhysicalSensor, buses: tuple[Bus, ...] | None = None) -> GatewayConfiguration:
    return GatewayConfiguration(
        node_id="ed1-yangjiang-01",
        buses=buses or (Bus(bus_id="rs485-1"),),
        devices=devices,
    )


def edit_device(spec: GatewayConfiguration, device: PhysicalSensor, **updates) -> GatewayConfiguration:
    devices = tuple(device if item.asset_id == device.asset_id else item for item in spec.devices)
    return spec.model_copy(update={"devices": devices, **updates})


def test_prior_soil_fixture_decodes_both_channels_with_documented_order() -> None:
    template = soil_template(order="temperature_moisture")
    captures = [
        ("010304011a0000da08", 28.2, 0.0),
        ("01030401180305bb3b", 28.0, 77.3),
        ("0103040140031d3ae2", 32.0, 79.7),
        ("010304014e031d5b21", 33.4, 79.7),
    ]
    for raw, temperature, moisture in captures:
        # Modbus response: address, function, byte count, two registers, CRC.
        body = bytes.fromhex(raw)[3:7]
        assert decode_block(template, "soil-read", body) == {
            "soil_temperature_c": temperature,
            "soil_moisture_percent": moisture,
        }


def test_prior_soil_fixture_alternate_order_keeps_both_channels_distinct() -> None:
    template = soil_template(order="moisture_temperature")
    raw = bytes.fromhex("01030402aa0107")
    assert decode_block(template, "soil-read", raw[3:]) == {
        "soil_moisture_percent": 68.2,
        "soil_temperature_c": 26.3,
    }


def test_compile_new_configuration_is_bounded_and_hashes_exact_payload() -> None:
    spec = gateway(sensor())
    compiled = compile_configuration(spec, 1, PROFILE)
    payload = json.loads(compiled.payload)
    assert compiled.revision == 1
    assert payload["schema"] == "HH-CONFIG-v1"
    assert payload["revision"] == 1
    assert payload["node_id"] == spec.node_id
    assert hashlib.sha256(compiled.payload).hexdigest() == compiled.sha256
    assert compiled.spec is spec
    # Canonicalization never reorders the frozen source model.
    assert [bus.bus_id for bus in spec.buses] == ["rs485-1"]
    assert [device.asset_id for device in spec.devices] == ["soil-asset-1"]


def test_canonical_payload_is_order_independent_and_detached() -> None:
    template = soil_template()
    first = gateway(
        sensor(
            asset_id="asset-b",
            bus_id="rs485-2",
            address=2,
            channels=(
                Channel(channel_id="asset-b-temperature", channel_key="soil_temperature_c"),
                Channel(channel_id="asset-b-moisture", channel_key="soil_moisture_percent"),
            ),
        ),
        sensor(asset_id="asset-a"),
        buses=(Bus(bus_id="rs485-2"), Bus(bus_id="rs485-1")),
    )
    second = gateway(
        sensor(asset_id="asset-a", template=template),
        sensor(
            asset_id="asset-b",
            address=2,
            template=template,
            channels=(
                Channel(channel_id="asset-b-moisture", channel_key="soil_moisture_percent"),
                Channel(channel_id="asset-b-temperature", channel_key="soil_temperature_c"),
            ),
            bus_id="rs485-2",
        ),
        buses=(Bus(bus_id="rs485-1"), Bus(bus_id="rs485-2")),
    )
    first_compiled = compile_configuration(first, 4, PROFILE)
    second_compiled = compile_configuration(second, 4, PROFILE)
    assert first_compiled.payload == second_compiled.payload
    assert first_compiled.sha256 == second_compiled.sha256

    detached = canonical_spec(first)
    detached["devices"].clear()
    assert len(canonical_spec(first)["devices"]) == 2


def test_new_plan_starts_revision_one_and_reports_added_assets() -> None:
    plan = plan_configuration(None, gateway(sensor()), 0, PROFILE)
    assert not plan.noop
    assert plan.configuration.revision == 1
    assert plan.added == ("soil-asset-1",)
    assert plan.removed == ()
    assert plan.changed == ()
    assert plan.state == "PENDING_PERSISTENCE"


def test_exact_noop_returns_previous_compiled_object_without_revision_bump() -> None:
    template = soil_template()
    previous_spec = gateway(
        sensor(
            asset_id="asset-b",
            template=template,
            address=2,
            channels=(
                Channel(channel_id="asset-b-temperature", channel_key="soil_temperature_c"),
                Channel(channel_id="asset-b-moisture", channel_key="soil_moisture_percent"),
            ),
        ),
        sensor(asset_id="asset-a", template=template),
        buses=(Bus(bus_id="rs485-2"), Bus(bus_id="rs485-1")),
    )
    previous = compile_configuration(previous_spec, 7, PROFILE)
    reordered = gateway(
        sensor(asset_id="asset-a", template=template),
        sensor(
            asset_id="asset-b",
            template=template,
            address=2,
            channels=(
                Channel(channel_id="asset-b-moisture", channel_key="soil_moisture_percent"),
                Channel(channel_id="asset-b-temperature", channel_key="soil_temperature_c"),
            ),
        ),
        buses=(Bus(bus_id="rs485-1"), Bus(bus_id="rs485-2")),
    )
    plan = plan_configuration(previous, reordered, 7, PROFILE)
    assert plan.noop is True
    assert plan.configuration is previous
    assert plan.configuration.revision == 7
    assert plan.configuration.payload == previous.payload
    assert (plan.added, plan.removed, plan.changed) == ((), (), ())
    assert plan.state == "UNCHANGED"


def test_edit_creates_next_revision_and_reports_device_change() -> None:
    old = gateway(sensor())
    previous = compile_configuration(old, 1, PROFILE)
    changed = old.devices[0].model_copy(update={"interval_seconds": 60})
    desired = gateway(changed)
    plan = plan_configuration(previous, desired, 1, PROFILE)
    assert plan.noop is False
    assert plan.configuration.revision == 2
    assert plan.changed == ("soil-asset-1",)
    assert plan.added == ()
    assert plan.removed == ()
    assert plan.configuration.spec is desired


def test_bus_only_edit_is_reported_for_devices_on_that_bus() -> None:
    old = gateway(sensor())
    previous = compile_configuration(old, 1, PROFILE)
    changed_bus = Bus(bus_id="rs485-1", baudrate=19200)
    changed_device = old.devices[0].model_copy(
        update={
            "channels": tuple(
                channel.model_copy(update={"binding_revision": 2})
                for channel in old.devices[0].channels
            )
        }
    )
    desired = gateway(changed_device, buses=(changed_bus,))
    plan = plan_configuration(previous, desired, 1, PROFILE)
    assert plan.configuration.revision == 2
    assert plan.changed == ("soil-asset-1",)


def test_rollback_is_published_as_next_revision_with_new_binding_revision() -> None:
    original = gateway(sensor(address=1))
    first = compile_configuration(original, 1, PROFILE)
    edited = original.devices[0].model_copy(
        update={
            "modbus_address": 2,
            "channels": tuple(
                channel.model_copy(update={"binding_revision": 2})
                for channel in original.devices[0].channels
            ),
        }
    )
    second = plan_configuration(first, gateway(edited), 1, PROFILE)
    assert second.configuration.revision == 2

    # The old address is restored, but each binding gets a new monotonic
    # revision.  Configuration revision 1 is never reused.
    rollback_device = original.devices[0].model_copy(
        update={
            "channels": tuple(
                channel.model_copy(update={"binding_revision": 3})
                for channel in original.devices[0].channels
            )
        }
    )
    rollback = plan_configuration(second.configuration, gateway(rollback_device), 2, PROFILE)
    assert rollback.configuration.revision == 3
    assert rollback.noop is False
    assert rollback.changed == ("soil-asset-1",)
    assert rollback.configuration.payload != first.payload


def test_revision_conflict_rejects_bool_and_stale_expected_versions() -> None:
    previous = compile_configuration(gateway(sensor()), 3, PROFILE)
    for expected in (True, False, 2, 4, "3"):
        with pytest.raises(ConfigurationError) as error:
            plan_configuration(previous, previous.spec, expected, PROFILE)
        assert error.value.reason_code == "CONFIG_VERSION_CONFLICT"


def test_gateway_move_requires_explicit_migration() -> None:
    previous = compile_configuration(gateway(sensor()), 1, PROFILE)
    desired = GatewayConfiguration(
        node_id="another-node",
        buses=previous.spec.buses,
        devices=previous.spec.devices,
    )
    with pytest.raises(ConfigurationError) as error:
        plan_configuration(previous, desired, 1, PROFILE)
    assert error.value.reason_code == "GATEWAY_MOVE_REQUIRES_MIGRATION"


def test_binding_semantic_change_requires_monotonic_binding_revision() -> None:
    original = gateway(sensor(address=1))
    previous = compile_configuration(original, 1, PROFILE)
    stale = original.devices[0].model_copy(update={"modbus_address": 2})
    with pytest.raises(ConfigurationError) as error:
        plan_configuration(previous, gateway(stale), 1, PROFILE)
    assert error.value.reason_code == "BINDING_REVISION_REQUIRED"

    edited = original.devices[0].model_copy(
        update={
            "modbus_address": 2,
            "channels": tuple(
                channel.model_copy(update={"binding_revision": 2})
                for channel in original.devices[0].channels
            ),
        }
    )
    changed = plan_configuration(previous, gateway(edited), 1, PROFILE)
    assert changed.configuration.revision == 2

    lowered = edited.model_copy(
        update={
            "modbus_address": 3,
            "channels": tuple(
                channel.model_copy(update={"binding_revision": 1})
                for channel in edited.channels
            ),
        }
    )
    with pytest.raises(ConfigurationError) as error:
        plan_configuration(changed.configuration, gateway(lowered), 2, PROFILE)
    assert error.value.reason_code == "BINDING_REVISION_REQUIRED"


def test_channel_id_cannot_move_to_another_metric_or_asset() -> None:
    previous = compile_configuration(gateway(sensor()), 1, PROFILE)
    metric_template = Template(
        template_id="different-template",
        version=1,
        source_ref="manual:different",
        blocks=(ReadBlock(block_id="soil-read", function=3, start=0, count=2),),
        outputs=(
            Output(
                channel_key="soil_moisture_percent",
                metric_code=41302,
                unit="%VWC",
                block_id="soil-read",
                register_offset=0,
                data_type="u16",
                byte_order="AB",
                scale=0.1,
            ),
            Output(
                # Deliberately re-use the existing temperature channel key
                # for a different metric; channel_id must not follow it.
                channel_key="soil_temperature_c",
                metric_code=41303,
                unit="mS/cm",
                block_id="soil-read",
                register_offset=1,
                data_type="u16",
                byte_order="AB",
                scale=0.1,
            ),
        ),
    )
    moved_metric = sensor(template=metric_template)
    with pytest.raises(ConfigurationError) as error:
        plan_configuration(previous, gateway(moved_metric), 1, PROFILE)
    assert error.value.reason_code == "CHANNEL_ID_REUSE_FORBIDDEN"

    moved_asset = sensor(
        asset_id="new-asset",
        address=2,
        channels=(
            Channel(channel_id="soil-asset-1-temperature", channel_key="soil_temperature_c"),
            Channel(channel_id="new-asset-moisture", channel_key="soil_moisture_percent"),
        ),
    )
    desired = gateway(sensor(), moved_asset)
    with pytest.raises(ConfigurationError) as error:
        compile_configuration(desired, 2, PROFILE)
    assert error.value.reason_code == "DUPLICATE_CHANNEL_ID"


def test_same_template_version_is_immutable_but_reordering_is_not_mutation() -> None:
    base = soil_template()
    reordered = Template(
        template_id=base.template_id,
        version=base.version,
        source_ref=base.source_ref,
        blocks=tuple(reversed(base.blocks)),
        outputs=tuple(reversed(base.outputs)),
    )
    assert compile_configuration(
        gateway(
            sensor(asset_id="asset-a", template=base),
            sensor(asset_id="asset-b", address=2, template=reordered),
        ),
        1,
        PROFILE,
    )

    mutated = soil_template(output_scale=0.2)
    with pytest.raises(ConfigurationError) as error:
        compile_configuration(
            gateway(
                sensor(asset_id="asset-a", template=base),
                sensor(asset_id="asset-b", address=2, template=mutated),
            ),
            1,
            PROFILE,
        )
    assert error.value.reason_code == "TEMPLATE_VERSION_MUTATED"

    previous = compile_configuration(gateway(sensor(template=base)), 1, PROFILE)
    with pytest.raises(ConfigurationError) as error:
        plan_configuration(previous, gateway(sensor(template=mutated)), 1, PROFILE)
    assert error.value.reason_code == "TEMPLATE_VERSION_MUTATED"


@pytest.mark.parametrize("field", ["enabled"])
@pytest.mark.parametrize("value", [0, 1, "false", "true", "0", "1", None])
def test_boolean_policy_fields_are_strict(field: str, value: object) -> None:
    kwargs = dict(
        channel_id="channel-1",
        channel_key="soil_temperature_c",
    )
    kwargs[field] = value
    with pytest.raises(ValidationError):
        Channel(**kwargs)

    with pytest.raises(ValidationError):
        PhysicalSensor(
            asset_id="asset-1",
            point_id="point-1",
            bus_id="rs485-1",
            modbus_address=1,
            enabled=value,
            template=soil_template(),
            channels=(Channel(channel_id="channel-1", channel_key="soil_temperature_c"),),
        )

    with pytest.raises(ValidationError):
        Output(
            channel_key="soil-temperature",
            metric_code=41301,
            unit="℃",
            block_id="soil-read",
            register_offset=0,
            data_type="u16",
            byte_order="AB",
            reject_negative=value,
        )


def test_duplicate_buses_assets_channels_and_active_addresses_are_rejected() -> None:
    duplicate_bus = gateway(sensor(), buses=(Bus(bus_id="rs485-1"), Bus(bus_id="rs485-1")))
    with pytest.raises(ConfigurationError) as error:
        compile_configuration(duplicate_bus, 1, PROFILE)
    assert error.value.reason_code == "DUPLICATE_BUS"

    duplicate_asset = gateway(sensor(), sensor(asset_id="soil-asset-1", point_id="another-point"))
    with pytest.raises(ConfigurationError) as error:
        compile_configuration(duplicate_asset, 1, PROFILE)
    assert error.value.reason_code == "DUPLICATE_ASSET"

    duplicate_address = gateway(sensor(), sensor(asset_id="soil-asset-2", address=1))
    with pytest.raises(ConfigurationError) as error:
        compile_configuration(duplicate_address, 1, PROFILE)
    assert error.value.reason_code == "MODBUS_ADDRESS_CONFLICT"

    duplicate_channel = gateway(
        sensor(),
        sensor(
            asset_id="soil-asset-2",
            address=2,
            channels=(
                Channel(channel_id="soil-asset-1-moisture", channel_key="soil_moisture_percent"),
            ),
        ),
    )
    with pytest.raises(ConfigurationError) as error:
        compile_configuration(duplicate_channel, 1, PROFILE)
    assert error.value.reason_code == "DUPLICATE_CHANNEL_ID"

    unknown_bus = gateway(sensor(bus_id="missing-bus"))
    with pytest.raises(ConfigurationError) as error:
        compile_configuration(unknown_bus, 1, PROFILE)
    assert error.value.reason_code == "UNKNOWN_BUS"


def test_disabled_duplicate_address_is_not_a_live_bus_conflict() -> None:
    spec = gateway(sensor(), sensor(asset_id="old-asset", address=1, enabled=False))
    assert compile_configuration(spec, 1, PROFILE).revision == 1


@pytest.mark.parametrize(
    ("factory", "reason"),
    [
        (lambda: ReadBlock(block_id="b", function=3, start=65535, count=2), "REGISTER_RANGE_OVERFLOW"),
        (lambda: PhysicalSensor(
            asset_id="asset-1",
            point_id="point-1",
            bus_id="bus-1",
            modbus_address=0,
            template=soil_template(),
            channels=(Channel(channel_id="channel-1", channel_key="soil_temperature_c"),),
        ), "MODBUS_ADDRESS"),
        (lambda: CapabilityProfile(min_interval_seconds=0), "PROFILE"),
        (lambda: CapabilityProfile(min_interval_seconds=86401), "PROFILE"),
    ],
)
def test_model_bounds_fail_closed(factory, reason: str) -> None:
    with pytest.raises(ValidationError):
        factory()


@pytest.mark.parametrize("field", ["baudrate", "data_bits", "stop_bits"])
def test_bus_numeric_fields_reject_boolean_coercion(field: str) -> None:
    with pytest.raises(ValidationError):
        Bus(bus_id="bus-1", **{field: True})


@pytest.mark.parametrize("value", [3.0, 4.0, True, False, "3", "4"])
def test_modbus_function_is_strict_integer(value: object) -> None:
    with pytest.raises(ValidationError):
        ReadBlock(block_id="block-1", function=value, start=0, count=1)


def test_revision_counters_and_payload_profile_share_bigint_and_32kib_bounds() -> None:
    max_version = soil_template(version=MAX_BIGINT)
    assert max_version.version == MAX_BIGINT
    with pytest.raises(ValidationError):
        soil_template(version=MAX_BIGINT + 1)
    with pytest.raises(ValidationError):
        Channel(channel_id="channel-1", channel_key="soil_temperature_c", binding_revision=MAX_BIGINT + 1)

    compiled = compile_configuration(gateway(sensor()), MAX_BIGINT, PROFILE)
    assert compiled.revision == MAX_BIGINT
    with pytest.raises(ConfigurationError) as error:
        compile_configuration(gateway(sensor()), MAX_BIGINT + 1, PROFILE)
    assert error.value.reason_code == "INVALID_CONFIG_REVISION"

    assert CapabilityProfile(max_bytes=32768).max_bytes == 32768
    for value in (32769, 131072):
        with pytest.raises(ValidationError):
            CapabilityProfile(max_bytes=value)


def test_load_is_summed_across_ports() -> None:
    """一台盒子一次只问一个探头，两路的通信时间合在一起算。"""

    def probe(asset: str, bus_id: str, registers: int) -> PhysicalSensor:
        template = soil_template().model_copy(
            update={
                "template_id": f"{asset}-model",
                "blocks": (ReadBlock(block_id="soil-read", function=3, start=0, count=registers),),
            }
        )
        return sensor(asset_id=asset, bus_id=bus_id, interval=1, template=template)

    profile = CapabilityProfile(min_interval_seconds=1)
    # 2400 波特读 26 个寄存器、每秒一次：单路 0.35
    buses = (Bus(bus_id="rs485-1", baudrate=2400), Bus(bus_id="rs485-2", baudrate=2400))
    first, second = probe("soil-a", "rs485-1", 26), probe("soil-b", "rs485-2", 26)
    compile_configuration(gateway(first, buses=buses), 1, profile)
    with pytest.raises(ConfigurationError, match="BUS_CAPACITY_EXCEEDED"):
        compile_configuration(gateway(first, second, buses=buses), 1, profile)
    # 4800 波特读 119 个寄存器：单路 0.59，仍在 0.6 以内
    slow = (Bus(bus_id="rs485-1", baudrate=4800), Bus(bus_id="rs485-2"))
    compile_configuration(gateway(probe("soil-c", "rs485-1", 119), buses=slow), 1, profile)


def test_profile_device_channel_interval_and_payload_bounds() -> None:
    profile = CapabilityProfile(max_devices=1, max_channels=2, min_interval_seconds=60)
    spec = gateway(sensor(interval=30))
    with pytest.raises(ConfigurationError) as error:
        compile_configuration(spec, 1, profile)
    assert error.value.reason_code == "SAMPLING_INTERVAL_BELOW_PROFILE"

    two_devices = gateway(sensor(), sensor(asset_id="soil-asset-2", address=2))
    with pytest.raises(ConfigurationError) as error:
        compile_configuration(two_devices, 1, profile)
    assert error.value.reason_code == "DEVICE_CAPACITY_EXCEEDED"

    one_device_two_channels = gateway(sensor())
    with pytest.raises(ConfigurationError) as error:
        compile_configuration(one_device_two_channels, 1, CapabilityProfile(max_channels=1))
    assert error.value.reason_code == "CHANNEL_CAPACITY_EXCEEDED"

    small_payload_profile = CapabilityProfile(max_bytes=1024)
    with pytest.raises(ConfigurationError) as error:
        compile_configuration(gateway(sensor()), 1, small_payload_profile)
    assert error.value.reason_code == "CONFIG_SIZE_EXCEEDED"


def test_duplicate_channel_keys_and_invalid_template_references_fail_validation() -> None:
    with pytest.raises(ValidationError, match="DUPLICATE_CHANNEL_KEY"):
        Template(
            template_id="t",
            version=1,
            source_ref="manual:t",
            blocks=(ReadBlock(block_id="b", function=3, start=0, count=2),),
            outputs=(
                Output(
                    channel_key="same",
                    metric_code=41301,
                    unit="℃",
                    block_id="b",
                    register_offset=0,
                    data_type="u16",
                    byte_order="AB",
                ),
                Output(
                    channel_key="same",
                    metric_code=41302,
                    unit="%VWC",
                    block_id="b",
                    register_offset=1,
                    data_type="u16",
                    byte_order="AB",
                ),
            ),
        )

    with pytest.raises(ValidationError, match="CHANNEL_OUTSIDE_READ_BLOCK"):
        Template(
            template_id="t",
            version=1,
            source_ref="manual:t",
            blocks=(ReadBlock(block_id="b", function=3, start=0, count=1),),
            outputs=(
                Output(
                    channel_key="temperature",
                    metric_code=41301,
                    unit="℃",
                    block_id="b",
                    register_offset=1,
                    data_type="u16",
                    byte_order="AB",
                ),
            ),
        )


def test_decode_rejects_wrong_block_length_and_impossible_value() -> None:
    template = soil_template()
    with pytest.raises(ConfigurationError) as error:
        decode_block(template, "soil-read", b"\x00\x01")
    assert error.value.reason_code == "REGISTER_BYTES_INVALID"

    with pytest.raises(ConfigurationError) as error:
        decode_block(template, "missing", b"\x00\x00\x00\x00")
    assert error.value.reason_code == "REGISTER_BYTES_INVALID"

    # 100.1 %VWC is outside the registry's physical sanity range once the
    # template's 0.1 scaling is applied.
    with pytest.raises(ConfigurationError) as error:
        decode_block(template, "soil-read", bytes.fromhex("03 e9 00 00"))
    assert error.value.reason_code == "DECODED_VALUE_INVALID"


def test_compile_and_plan_return_deeply_frozen_models() -> None:
    spec = gateway(sensor())
    compiled = compile_configuration(spec, 1, PROFILE)
    with pytest.raises((ValidationError, TypeError, AttributeError)):
        spec.node_id = "changed"  # type: ignore[misc]
    with pytest.raises((ValidationError, TypeError, AttributeError)):
        spec.devices[0].template.outputs[0].unit = "%VWC"  # type: ignore[misc]
    with pytest.raises((AttributeError, TypeError)):
        compiled.payload += b"x"  # type: ignore[misc]

    desired = gateway(sensor(interval=60))
    plan = plan_configuration(compiled, desired, 1, PROFILE)
    with pytest.raises((ValidationError, TypeError, AttributeError)):
        plan.configuration.spec.devices[0].interval_seconds = 2  # type: ignore[misc]
    assert compiled.revision == 1
    assert plan.configuration.revision == 2


def test_encoded_rejects_nonfinite_values() -> None:
    with pytest.raises(ValueError):
        encoded({"value": float("nan")})
    with pytest.raises(ValueError):
        encoded({"value": float("inf")})
