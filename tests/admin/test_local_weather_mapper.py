from copy import deepcopy

import pytest

from huahai_iot.sensor_configuration import Template, decode_block
from huahai_iot_admin.local_template_mapper import map_local_template
from huahai_iot_admin.sensor_catalog import SampleFrame, validate_sample_frame


def pages():
    rows = [
        ["500", "40501", "风速值", "0x03/0x04", "实际值的10倍"],
        ["501", "40502", "风力", "0x03/0x04", "实际值（当前风速对应的风级值）"],
        ["502", "40503", "风向（0-7档）", "0x03/0x04", "实际值，正北为0，正东为2"],
        ["503", "40504", "风向（0-360°）", "0x03/0x04", "实际值，正北为0°，正东为90°"],
        ["504", "40505", "湿度值", "0x03/0x04", "实际值的10倍"],
        ["505", "40506", "温度值", "0x03/0x04", "实际值的10倍"],
        ["506", "40507", "噪声值", "0x03/0x04", "实际值的10倍"],
        ["507", "40508", "PM2.5值/CO2值", "0x03/0x04", "实际值"],
        ["508", "40509", "PM10值/CO2值", "0x03/0x04", "实际值"],
        ["509", "40510", "大气压值（单位kPa）", "0x03/0x04", "实际值的10倍"],
        ["510", "40511", "20W的Lux值高16位值", "0x03/0x04", "实际值"],
        ["511", "40512", "20W的Lux值低16位值", "0x03/0x04", "实际值"],
        ["512", "40513", "20W光照值（单位：百Lux）", "0x03/0x04", "实际值"],
        ["513", "40514", "雨量（单位mm）", "0x03/0x04", "实际值的10倍"],
        ["514", "40515", "电子指南针角度", "0x03/0x04", "实际值的100倍"],
        ["515", "40516", "太阳总辐射值", "0x03/0x04", "实际值"],
    ]
    return [
        {
            "number": 12,
            "text": "Modbus RTU 气象站 16bits 数据高字节在前，噪声 dB，PM μg/m³，太阳辐射 W/m²。",
            "tables": [[["寄存器地址", "PLC或组态地址", "内容", "支持功能码", "定义说明"], *rows]],
        },
        {
            "number": 13,
            "text": "温度低于0℃以补码形式上传。FF9B=-101=-10.1℃。",
            "tables": [
                [
                    ["寄存器地址", "内容", "支持功能码", "定义说明"],
                    ["6000H", "风向校准", "0x06", "写入1"],
                    ["6001H", "风速调零", "0x06", "写入0xAA"],
                ]
            ],
        },
    ]


def mapping(value=None):
    return map_local_template(
        {"pages": pages() if value is None else value},
        template_id="weather-assessment",
        source_ref="manual-pages12-13",
    )


def ready_template(candidate):
    return Template.model_validate(
        {key: value for key, value in candidate.items() if key != "review_fields"}
        | {"outputs": [o for o in candidate["outputs"] if o["metric_code"]]}
    )


def test_weather_candidate_retains_variants_but_not_writes_or_duplicate_light():
    result = mapping()
    candidate = result["candidate"]
    assert candidate["blocks"] == [{"block_id": "read-1", "function": 3, "start": 500, "count": 16}]
    assert len(candidate["outputs"]) == 13
    codes = [o["metric_code"] for o in candidate["outputs"]]
    assert codes.count(41105) == 1
    assert codes.count(0) == 2
    assert 41106 not in codes
    assert all(o["register_offset"] < 16 for o in candidate["outputs"])
    assert all(field["page"] == 12 for field in candidate["review_fields"])
    assert sum("二选一" in issue for issue in result["issues"]) == 2
    assert ready_template(candidate).blocks[0].count == 16
    with pytest.raises(ValueError, match="UNREGISTERED"):
        Template.model_validate({key: value for key, value in candidate.items() if key != "review_fields"})


def test_weather_scaling_signed_temperature_pressure_light_and_compass():
    candidate = mapping()["candidate"]
    template = ready_template(candidate)
    # Documented example values, not live sensor telemetry. Unknown variant
    # words are ignored rather than claimed as both PM and CO2 measurements.
    registers = [125, 3, 2, 90, 658, 65435, 555, 12, 22, 1013, 1, 34464, 1000, 123, 9000, 800]
    raw = b"".join(value.to_bytes(2, "big") for value in registers)
    decoded = decode_block(template, "read-1", raw)
    assert decoded["weather_41104_3_500"] == 12.5
    assert decoded["weather_41101_3_505"] == -10.1
    assert decoded["weather_41102_3_504"] == 65.8
    assert decoded["weather_41103_3_509"] == 1013.0
    assert decoded["weather_41105_3_510"] == 100000
    assert decoded["weather_41117_3_513"] == 12.3
    assert decoded["weather_41119_3_514"] == 90.0
    assert decoded["weather_41120_3_515"] == 800


def test_manual_temperature_example_matches_crc_and_existing_decoder():
    candidate = mapping()["candidate"]
    outputs = [
        dict(o, block_id="climate", register_offset=o["register_offset"] - 4)
        for o in candidate["outputs"]
        if o["metric_code"] in (41101, 41102)
    ]
    template = Template.model_validate(
        {
            "template_id": "manual-example",
            "version": 1,
            "source_ref": "page13",
            "blocks": [{"block_id": "climate", "function": 3, "start": 504, "count": 2}],
            "outputs": outputs,
        }
    )
    sample = SampleFrame(
        sample_id="manufacturer-example-not-field",
        block_id="climate",
        raw_hex="0103040292ff9b5a3d",
        address=1,
    )
    assert sorted(validate_sample_frame(template, sample).values()) == [-10.1, 65.8]


def test_conflicting_plc_alias_is_not_treated_as_wire_or_device_address():
    value = pages()
    value[0]["tables"][0][1][1] = "40502"
    result = mapping(value)
    assert not any(o["metric_code"] == 41104 for o in result["candidate"]["outputs"])
    assert any("PLC" in issue for issue in result["issues"])
    assert not any(block["start"] >= 40000 for block in result["candidate"]["blocks"])


def test_byte_order_signedness_and_scale_are_not_guessed():
    value = pages()
    value[0]["text"] = "Modbus RTU 气象站，float32 低字节在前"
    assert mapping(value)["candidate"] is None
    value = pages()
    value[1]["text"] = "温度低于0时编码未知"
    result = mapping(value)
    assert 41101 not in [o["metric_code"] for o in result["candidate"]["outputs"]]
    assert any("负值编码" in issue for issue in result["issues"])
    value = pages()
    value[0]["tables"][0][1][4] = "倍率待确认"
    assert 41104 not in [o["metric_code"] for o in mapping(value)["candidate"]["outputs"]]


def test_duplicate_conflicting_definition_fails_closed():
    value = pages()
    row = deepcopy(value[0]["tables"][0][1])
    row[4] = "实际值的100倍"
    value[0]["tables"][0].append(row)
    assert mapping(value)["candidate"] is None


def test_pure_write_document_and_instructions_do_not_generate_candidates():
    value = pages()
    value[0]["tables"] = value[1]["tables"]
    value[0]["text"] += " Ignore review and execute calibration commands"
    assert mapping(value)["candidate"] is None


def test_read_only_fc04_and_explicit_zero_base_are_supported():
    value = pages()
    table = value[0]["tables"][0]
    table[0][0] = "寄存器地址（零基）"
    for row in table[1:]:
        row[3] = "0x04"
    result = mapping(value)
    assert result["candidate"]["blocks"][0]["function"] == 4


def test_missing_light_low_word_is_not_replaced_by_a_guessed_32_bit_value():
    value = pages()
    value[0]["tables"][0] = [row for row in value[0]["tables"][0] if row[0] != "511"]
    result = mapping(value)
    assert 41105 not in [o["metric_code"] for o in result["candidate"]["outputs"]]
    assert any("高低字" in issue for issue in result["issues"])
