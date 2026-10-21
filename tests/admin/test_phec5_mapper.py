"""Explicit PHEC5 protocol rows, not filename-driven or live-device evidence."""

import importlib.util
from copy import deepcopy
from pathlib import Path

import pytest

from huahai_iot.sensor_configuration import Template, decode_block
from huahai_iot_admin.local_template_mapper import map_local_template
from huahai_iot_admin.sensor_catalog import modbus_crc16

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("phec5_codec", ROOT / "firmware/ed1_v2/template_codec.py")
CODEC = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CODEC)


def manual():
    return {
        "pages": [
            {
                "number": 9,
                "text": "Modbus-RTU 高字节在前，电导率 μS/cm；盐度测量范围0~11476ppm，"
                "TDS测量范围0~13400ppm；手动补偿温度。",
                "tables": [
                    [
                        ["寄存器地址", "PLC地址", "支持功能码", "说明"],
                        ["0x0000", "40001", "0x03/0x04", "PH值（16位无符号整数，实际值的100倍）"],
                        [
                            "0x0001",
                            "40002",
                            "0x03/0x04",
                            "电导率值（16位无符号整数，量程1~2000时为实际值的10倍；量程10~20000时为实际值）",
                        ],
                        ["0x0002", "40003", "0x03/0x04", "温度（16位有符号整数，实际值的10倍）"],
                        ["0x0003", "40004", "0x03/0x04", "盐度（16位无符号整数，实际值）"],
                        ["0x0004", "40005", "0x03/0x04", "TDS（16位无符号整数，实际值）"],
                        [
                            "0x0051",
                            "40082",
                            "0x03/0x04/0x06/0x10",
                            "电导率偏差值（16位有符号整数，实际值的100倍）",
                        ],
                        [
                            "0x0061",
                            "40098",
                            "0x03/0x04/0x06/0x10",
                            "手动补偿温度（16位有符号整数，实际值的10倍）",
                        ],
                    ]
                ],
            }
        ]
    }


def mapped(parsed=None):
    return map_local_template(parsed or manual(), template_id="phec5-test", source_ref="manual:page9")


def selected(choice):
    candidate = deepcopy(mapped()["candidate"])
    ranges = candidate.pop("range_options")
    candidate.pop("review_fields")
    candidate["outputs"][1]["scale"] = next(v["scale"] for v in ranges[0]["options"] if v["value"] == choice)
    return Template.model_validate(candidate)


def test_five_values_and_one_read_block_no_bias_compensation_or_write_registers():
    result = mapped()
    c = result["candidate"]
    assert c["blocks"] == [{"block_id": "read-1", "function": 3, "start": 0, "count": 5}]
    assert [o["metric_code"] for o in c["outputs"]] == [41202, 41204, 41201, 41210, 41211]
    assert [o["scale"] for o in c["outputs"]] == [0.01, 0, 0.1, 1, 1]
    assert [o["unit"] for o in c["outputs"]] == ["—", "μS/cm", "℃", "ppm", "ppm"]
    assert any("温度来源" in issue for issue in result["issues"])
    with pytest.raises(ValueError, match="ZERO_SCALE"):
        Template.model_validate({k: v for k, v in c.items() if k not in ("range_options", "review_fields")})


@pytest.mark.parametrize("choice,ec", [("1-2000", 445.6), ("10-20000", 4456)])
def test_existing_firmware_decodes_all_five_and_245_is_not_copied_as_manual_typo_244(choice, ec):
    template = selected(choice)
    frame = bytes.fromhex("09030a02a3116800ff00df00f5")
    frame += modbus_crc16(frame)
    expected = {
        "water_41202_3_0": 6.75,
        "water_41204_3_1": ec,
        "water_41201_3_2": 25.5,
        "water_41210_3_3": 223,
        "water_41211_3_4": 245,
    }
    assert decode_block(template, "read-1", frame[3:-2]) == expected
    assert (
        CODEC.decode_response(
            frame, 9, template.blocks[0].model_dump(), [o.model_dump() for o in template.outputs]
        )
        == expected
    )
    assert modbus_crc16(bytes.fromhex("01030a02a3116800ff00df00f5")).hex() == "a524"


def test_negative_temperature_is_signed_and_low_byte_crc_is_still_checked():
    template = selected("1-2000")
    assert decode_block(template, "read-1", bytes.fromhex("02a31168ff9b00df00f5"))["water_41201_3_2"] == -10.1
    with pytest.raises(CODEC.ModbusFrameError):
        CODEC.decode_response(
            bytes.fromhex("09030a02a3116800ff00df00f50000"),
            9,
            template.blocks[0].model_dump(),
            [o.model_dump() for o in template.outputs],
        )


@pytest.mark.parametrize("change", ["missing_range", "unknown_scale", "duplicate", "soil", "unknown_unit"])
def test_no_guessed_factor_wrong_medium_or_unit_is_promoted(change):
    value = manual()
    page = value["pages"][0]
    table = page["tables"][0]
    if change == "missing_range":
        table[2][-1] = "电导率值（16位无符号整数，量程待确认）"
    elif change == "unknown_scale":
        table[2][-1] = table[2][-1].replace("10倍", "7倍")
    elif change == "duplicate":
        table.append(deepcopy(table[1]))
    elif change == "soil":
        page["text"] += "土壤传感器"
    else:
        page["text"] = page["text"].replace("ppm", "未知单位")
    c = mapped(value)["candidate"]
    if change in ("duplicate", "soil", "unknown_unit"):
        assert c is None
    else:
        assert c["outputs"][1]["scale"] == 0
        assert "range_options" not in c


def test_moved_registers_and_fc04_are_read_from_content_not_a_model_preset():
    value = manual()
    for i, row in enumerate(value["pages"][0]["tables"][0][1:6]):
        row[0], row[2] = f"0x{16 + i:04X}", "0x04"
    assert mapped(value)["candidate"]["blocks"] == [
        {"block_id": "read-1", "function": 4, "start": 16, "count": 5}
    ]
