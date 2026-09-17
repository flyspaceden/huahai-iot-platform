import pytest

from huahai_iot.sensor_configuration import (
    CapabilityProfile,
    ConfigurationError,
    GatewayConfiguration,
    compile_configuration,
)


def configuration(block_count=1, enabled=True):
    return GatewayConfiguration.model_validate(
        {
            "node_id": "node-1",
            "buses": [{"bus_id": "b"}],
            "devices": [
                {
                    "asset_id": "a",
                    "point_id": "p",
                    "bus_id": "b",
                    "modbus_address": 1,
                    "interval_seconds": 10,
                    "enabled": enabled,
                    "template": {
                        "template_id": "t",
                        "version": 1,
                        "source_ref": "isolated budget fixture",
                        "blocks": [
                            {"block_id": f"b{i}", "function": 3, "start": 0, "count": 125}
                            for i in range(block_count)
                        ],
                        "outputs": [
                            {
                                "channel_key": "t",
                                "metric_code": 41301,
                                "unit": "℃",
                                "block_id": "b0",
                                "register_offset": 0,
                                "data_type": "u16",
                                "byte_order": "AB",
                                "scale": 0.1,
                            }
                        ],
                    },
                    "channels": [{"channel_id": "t", "channel_key": "t"}],
                }
            ],
        }
    )


def test_rejects_impossible_serial_schedule_before_device_dispatch():
    with pytest.raises(ConfigurationError, match="BUS_CAPACITY_EXCEEDED"):
        compile_configuration(configuration(32), 1, CapabilityProfile())


def test_disabled_devices_do_not_consume_bus_time():
    compile_configuration(configuration(32, False), 1, CapabilityProfile())


def test_configured_message_rate_budget_is_enforced():
    with pytest.raises(ConfigurationError, match="MESSAGE_CAPACITY_EXCEEDED"):
        compile_configuration(configuration(), 1, CapabilityProfile(max_messages_per_second=0.05))
