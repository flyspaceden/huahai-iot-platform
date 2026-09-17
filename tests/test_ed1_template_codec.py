import copy
import importlib.util
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).resolve().parents[1] / "firmware/ed1_v2/template_codec.py"
spec = importlib.util.spec_from_file_location("template_codec", MODULE_PATH)
codec = importlib.util.module_from_spec(spec)
spec.loader.exec_module(codec)


BLOCK = {"block_id": "soil", "function": 3, "start": 0, "count": 2}
SOIL_OUTPUTS = [
    {
        "channel_key": "soil_temperature_c",
        "metric_code": 41301,
        "unit": "℃",
        "block_id": "soil",
        "register_offset": 0,
        "data_type": "u16",
        "byte_order": "AB",
        "scale": 0.1,
        "offset": 0.0,
        "reject_negative": True,
    },
    {
        "channel_key": "soil_moisture_percent",
        "metric_code": 41302,
        "unit": "%VWC",
        "block_id": "soil",
        "register_offset": 1,
        "data_type": "u16",
        "byte_order": "AB",
        "scale": 0.1,
        "offset": 0.0,
        "reject_negative": True,
    },
]


def full_frame(body):
    body = bytes.fromhex(body)
    return body + codec.crc16(body)


def output(channel, **overrides):
    value = {
        "channel_key": channel,
        "metric_code": 40001,
        "unit": "unit",
        "block_id": "values",
        "register_offset": 0,
        "data_type": "u16",
        "byte_order": "AB",
        "scale": 1.0,
        "offset": 0.0,
        "reject_negative": False,
    }
    value.update(overrides)
    return value


def test_known_yangjiang_soil_frames_decode_with_explicit_zero_based_mapping():
    captures = [
        ("010304011a0000da08", 28.2, 0.0),
        ("01030401180305bb3b", 28.0, 77.3),
        ("0103040140031d3ae2", 32.0, 79.7),
        ("010304014e031d5b21", 33.4, 79.7),
    ]
    for raw, temperature, moisture in captures:
        values = codec.decode_response(
            bytes.fromhex(raw), address=1, block=BLOCK, outputs=SOIL_OUTPUTS
        )
        assert values["soil_temperature_c"] == pytest.approx(temperature)
        assert values["soil_moisture_percent"] == pytest.approx(moisture)


def test_codec_matches_host_template_decoder_for_the_same_soil_fixture():
    from huahai_iot.sensor_configuration import Output, ReadBlock, Template, decode_block

    template = Template(
        template_id="soil",
        version=1,
        source_ref="test://yangjiang-soil",
        blocks=(ReadBlock(block_id="soil", function=3, start=0, count=2),),
        outputs=tuple(Output(**item) for item in SOIL_OUTPUTS),
    )
    raw_registers = bytes.fromhex("01 18 03 05")
    host_values = decode_block(template, "soil", raw_registers)
    device_values = codec.decode_register_bytes(BLOCK, SOIL_OUTPUTS, raw_registers)
    assert device_values == host_values


def test_request_builder_supports_read_holding_and_input_registers():
    assert codec.build_read_request(1, BLOCK) == bytes.fromhex(
        "01 03 00 00 00 02 C4 0B"
    )
    input_block = {"block_id": "input", "function": 4, "start": 0x10, "count": 1}
    assert codec.build_read_request(1, input_block) == bytes.fromhex(
        "01 04 00 10 00 01 30 0F"
    )
    # The block-first spelling is a convenience alias, not a different codec.
    assert codec.read_request(input_block, 1) == codec.build_read_request(1, input_block)


@pytest.mark.parametrize("address", [0, 248, 255, True, "1", 1.0])
def test_request_rejects_non_unicast_or_non_integer_address(address):
    with pytest.raises(codec.TemplateValidationError) as error:
        codec.build_read_request(address, BLOCK)
    assert error.value.reason_code == "INVALID_MODBUS_ADDRESS"


@pytest.mark.parametrize(
    "field,value",
    [
        ("function", 2),
        ("function", True),
        ("start", -1),
        ("start", 65536),
        ("start", True),
        ("count", 0),
        ("count", 126),
        ("count", True),
        ("count", 2.0),
    ],
)
def test_block_ranges_and_booleans_are_strict(field, value):
    block = dict(BLOCK)
    block[field] = value
    with pytest.raises(codec.TemplateValidationError):
        codec.validate_block(block)

    if field == "start":
        block = dict(BLOCK, start=65535, count=2)
        with pytest.raises(codec.TemplateValidationError) as error:
            codec.validate_block(block)
        assert error.value.reason_code == "REGISTER_RANGE_OVERFLOW"


def test_unknown_block_and_output_fields_are_not_interpreted_as_code():
    with pytest.raises(codec.TemplateValidationError):
        codec.validate_block(dict(BLOCK, expression="value * 2"))
    with pytest.raises(codec.TemplateValidationError):
        codec.validate_output(output("temperature", python="return 1"))
    with pytest.raises(codec.TemplateValidationError):
        codec.validate_output(output("temperature", eval="raw + 1"))
    with pytest.raises(codec.TemplateValidationError):
        codec.validate_output(output("temperature", unknown={"nested": True}))


@pytest.mark.parametrize(
    "field,value",
    [
        ("metric_code", True),
        ("metric_code", 39999),
        ("metric_code", 50000),
        ("unit", ""),
        ("register_offset", True),
        ("scale", True),
        ("scale", float("nan")),
        ("scale", float("inf")),
        ("offset", float("nan")),
        ("reject_negative", 1),
        ("reject_negative", "true"),
        ("data_type", "u8"),
        ("byte_order", "ABCD"),
    ],
)
def test_output_scalars_types_and_widths_are_strict(field, value):
    candidate = output("temperature", **{field: value})
    with pytest.raises(codec.TemplateValidationError):
        codec.validate_output(candidate)

    if field == "scale":
        with pytest.raises(codec.TemplateValidationError) as error:
            codec.validate_output(output("temperature", scale=0))
        assert error.value.reason_code == "ZERO_SCALE_FORBIDDEN"


def test_output_count_duplicate_channels_and_block_span_are_rejected():
    with pytest.raises(codec.TemplateValidationError):
        codec.validate_outputs([])
    with pytest.raises(codec.TemplateValidationError):
        codec.validate_outputs([output("temperature"), output("temperature")])
    small = {"block_id": "values", "function": 3, "start": 0, "count": 1}
    with pytest.raises(codec.TemplateValidationError) as error:
        codec.validate_outputs(
            [output("wide", data_type="u32", byte_order="ABCD")], small
        )
    assert error.value.reason_code == "CHANNEL_OUTSIDE_READ_BLOCK"


def test_all_supported_scalar_types_use_explicit_twos_complement_and_ieee754():
    block = {"block_id": "values", "function": 3, "start": 0, "count": 8}
    outputs = [
        output("u16", register_offset=0, data_type="u16", byte_order="AB"),
        output("s16", register_offset=1, data_type="s16", byte_order="AB"),
        output("u32", register_offset=2, data_type="u32", byte_order="ABCD"),
        output("s32", register_offset=4, data_type="s32", byte_order="ABCD"),
        output("f32", register_offset=6, data_type="f32", byte_order="ABCD"),
    ]
    data = bytes.fromhex(
        "12 34 FF 9C 01 02 03 04 FF FF FC 18 BF A0 00 00"
    )
    assert codec.decode_register_bytes(block, outputs, data) == {
        "u16": 0x1234,
        "s16": -100,
        "u32": 0x01020304,
        "s32": -1000,
        "f32": pytest.approx(-1.25),
    }


@pytest.mark.parametrize(
    "data_type,byte_order,canonical,expected",
    [
        ("u16", "AB", "12 34", 0x1234),
        ("u16", "BA", "12 34", 0x1234),
        ("s16", "AB", "FF 9C", -100),
        ("s16", "BA", "FF 9C", -100),
        ("u32", "ABCD", "01 02 03 04", 0x01020304),
        ("u32", "BADC", "01 02 03 04", 0x01020304),
        ("u32", "CDAB", "01 02 03 04", 0x01020304),
        ("u32", "DCBA", "01 02 03 04", 0x01020304),
        ("s32", "ABCD", "FF FF FC 18", -1000),
        ("s32", "BADC", "FF FF FC 18", -1000),
        ("s32", "CDAB", "FF FF FC 18", -1000),
        ("s32", "DCBA", "FF FF FC 18", -1000),
        ("f32", "ABCD", "3F 80 00 00", pytest.approx(1.0)),
        ("f32", "BADC", "3F 80 00 00", pytest.approx(1.0)),
        ("f32", "CDAB", "3F 80 00 00", pytest.approx(1.0)),
        ("f32", "DCBA", "3F 80 00 00", pytest.approx(1.0)),
    ],
)
def test_each_supported_byte_order_is_reversed_into_canonical_order(
    data_type, byte_order, canonical, expected
):
    indexes = {
        "AB": (0, 1),
        "BA": (1, 0),
        "ABCD": (0, 1, 2, 3),
        "BADC": (1, 0, 3, 2),
        "CDAB": (2, 3, 0, 1),
        "DCBA": (3, 2, 1, 0),
    }[byte_order]
    canonical = bytes.fromhex(canonical)
    wire = bytearray(len(canonical))
    for canonical_index, wire_index in enumerate(indexes):
        wire[wire_index] = canonical[canonical_index]
    block = {
        "block_id": "values",
        "function": 3,
        "start": 0,
        "count": 1 if len(canonical) == 2 else 2,
    }
    values = codec.decode_register_bytes(
        block,
        [output("value", data_type=data_type, byte_order=byte_order)],
        bytes(wire),
    )
    assert values["value"] == expected


def test_transform_is_finite_and_reject_negative_applies_to_engineering_value():
    block = {"block_id": "values", "function": 3, "start": 0, "count": 1}
    negative = bytes.fromhex("FF 9C")
    assert codec.decode_register_bytes(
        block,
        [output("adjusted", data_type="s16", scale=0.1, offset=20.0)],
        negative,
    )["adjusted"] == 10.0
    with pytest.raises(codec.ModbusFrameError) as error:
        codec.decode_register_bytes(
            block,
            [output("negative", data_type="s16", reject_negative=True)],
            negative,
        )
    assert error.value.reason_code == "NEGATIVE_VALUE_REJECTED"
    with pytest.raises(codec.ModbusFrameError):
        codec.decode_register_bytes(
            block,
            [output("negative", data_type="s16", scale=-0.1, reject_negative=True)],
            bytes.fromhex("00 64"),
        )


@pytest.mark.parametrize("canonical", ["7F 80 00 00", "FF 80 00 00"])
def test_non_finite_float32_is_rejected(canonical):
    block = {"block_id": "values", "function": 3, "start": 0, "count": 2}
    with pytest.raises(codec.ModbusFrameError) as error:
        codec.decode_register_bytes(
            block,
            [output("value", data_type="f32", byte_order="ABCD")],
            bytes.fromhex(canonical),
        )
    assert error.value.reason_code == "RAW_VALUE_NOT_FINITE"


def test_complete_response_checks_address_function_byte_count_crc_and_length():
    good = full_frame("01 03 04 01 1A 00 00")
    assert codec.decode_response(good, 1, BLOCK, SOIL_OUTPUTS)["soil_temperature_c"] == pytest.approx(28.2)
    bad_cases = [
        good[:-1] + bytes((good[-1] ^ 1,)),
        full_frame("02 03 04 01 1A 00 00"),
        full_frame("01 04 04 01 1A 00 00"),
        full_frame("01 03 02 01 1A"),
        good + b"\x00",
    ]
    for frame in bad_cases:
        with pytest.raises(codec.ModbusFrameError):
            codec.decode_response(frame, 1, BLOCK, SOIL_OUTPUTS)


def test_exception_response_is_rejected_after_crc_verification():
    exception = full_frame("01 83 02")
    with pytest.raises(codec.ModbusFrameError) as error:
        codec.decode_response(exception, address=1, block=BLOCK, outputs=SOIL_OUTPUTS)
    assert error.value.reason_code == "MODBUS_EXCEPTION_2"


def test_oversized_bytearray_frame_is_rejected_before_bytes_conversion():
    with pytest.raises(codec.ModbusFrameError) as error:
        codec.decode_response(bytearray(256), address=1, block=BLOCK, outputs=SOIL_OUTPUTS)
    assert error.value.reason_code == "MODBUS_FRAME_TOO_LARGE"


def test_data_and_template_inputs_are_not_mutated():
    block = copy.deepcopy(BLOCK)
    outputs = copy.deepcopy(SOIL_OUTPUTS)
    original_block, original_outputs = copy.deepcopy(block), copy.deepcopy(outputs)
    codec.decode_response(full_frame("01 03 04 01 1A 00 00"), 1, block, outputs)
    assert block == original_block
    assert outputs == original_outputs
