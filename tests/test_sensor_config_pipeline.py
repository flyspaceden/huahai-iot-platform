"""Cross-layer fixtures reviewed by the integrating agent; no hardware I/O."""

import importlib.util
import json
from pathlib import Path

import pytest

from huahai_iot.config_control import (
    ControlEnvelopeError,
    sign_control_envelope,
    verify_control_envelope,
)
from huahai_iot.sensor_configuration import (
    CapabilityProfile,
    GatewayConfiguration,
    compile_configuration,
    decode_block,
)


def test_compiled_signed_snapshot_drives_the_same_decoder_as_host_preview():
    path = Path(__file__).resolve().parents[1] / "firmware/ed1_v2/template_codec.py"
    module_spec = importlib.util.spec_from_file_location("pipeline_codec", path)
    codec = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(codec)
    configuration = GatewayConfiguration.model_validate(
        {
            "node_id": "ed1-yangjiang-01",
            "buses": [{"bus_id": "rs485-1"}],
            "devices": [
                {
                    "asset_id": "soil-probe-1",
                    "point_id": "plot-1",
                    "bus_id": "rs485-1",
                    "modbus_address": 1,
                    "template": {
                        "template_id": "soil-fixture",
                        "version": 1,
                        "source_ref": "captured-frame-fixture",
                        "blocks": [{"block_id": "both", "function": 3, "start": 0, "count": 2}],
                        "outputs": [
                            {
                                "channel_key": "temperature",
                                "metric_code": 41301,
                                "unit": "℃",
                                "block_id": "both",
                                "register_offset": 0,
                                "data_type": "u16",
                                "byte_order": "AB",
                                "scale": 0.1,
                            },
                            {
                                "channel_key": "moisture",
                                "metric_code": 41302,
                                "unit": "%VWC",
                                "block_id": "both",
                                "register_offset": 1,
                                "data_type": "u16",
                                "byte_order": "AB",
                                "scale": 0.1,
                            },
                        ],
                    },
                    "channels": [
                        {"channel_id": "t-1", "channel_key": "temperature"},
                        {"channel_id": "m-1", "channel_key": "moisture"},
                    ],
                }
            ],
        }
    )
    compiled = compile_configuration(configuration, 1, CapabilityProfile())
    key = b"unit-test-key-no-production-use!!"
    envelope = sign_control_envelope(
        control_key=key,
        node=configuration.node_id,
        epoch=1,
        nonce="fixture-boot-nonce",
        seq=1,
        kind="CONFIG",
        payload=compiled.payload,
    )
    verification = dict(
        expected_node=configuration.node_id,
        expected_epoch=1,
        current_nonce="fixture-boot-nonce",
        min_seq=1,
        expected_kind="CONFIG",
    )
    verify_control_envelope(envelope, control_key=key, payload=compiled.payload, **verification)
    snapshot = json.loads(compiled.payload)
    device = snapshot["devices"][0]
    block = device["template"]["blocks"][0]
    assert codec.build_read_request(device["modbus_address"], block).hex() == "010300000002c40b"
    frame = bytes.fromhex("010304014e031d5b21")
    device_values = codec.decode_response(
        frame, device["modbus_address"], block, device["template"]["outputs"]
    )
    host_values = decode_block(configuration.devices[0].template, "both", frame[3:-2])
    assert device_values == host_values == {"temperature": 33.4, "moisture": 79.7}
    # Neither signed target identity nor a byte mutation is silently accepted.
    with pytest.raises(ControlEnvelopeError):
        verify_control_envelope(envelope, control_key=key, payload=compiled.payload + b" ", **verification)
    with pytest.raises(ControlEnvelopeError):
        verify_control_envelope(
            envelope,
            control_key=key,
            payload=compiled.payload,
            **{**verification, "expected_node": "another-gateway"},
        )
