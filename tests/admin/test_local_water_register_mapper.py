from copy import deepcopy
from uuid import uuid4

import pytest

from huahai_iot.sensor_configuration import Template, decode_block
from huahai_iot_admin.local_template_mapper import map_local_template
from huahai_iot_admin.sensor_catalog import (
    TemplateCatalogError,
    TemplateDraftInput,
    TemplateEvidence,
    draft_payload,
    validate_draft_for_publish,
)


def manual(kind="ammonia"):
    if kind == "ammonia":
        header = ["寄存器地址", "支持功能码", "数据类型", "说明"]
        rows = [
            [
                "0000H",
                "0x03/0x04",
                "16位无符号整数",
                "氨氮浓度值（量程10与100的设备为实际值的100倍，量程1000的设备为实际值的10倍）",
            ],
            ["0001H", "0x03/0x04/0x06", "16位无符号整数", "PH手动补偿值（实际值的100倍）"],
            ["0002H", "0x03/0x04", "16位有符号整数", "温度（实际值的10倍）"],
            ["0052H", "0x03/0x04/0x06/0x10", "16位有符号整数", "氨氮偏移值（实际值的100倍）"],
        ]
        text = "0-10mg/L、0-100mg/L、0-1000mg/L"
    else:
        header = ["寄存器地址", "支持功能码", "说明"]
        rows = [
            [
                "0x0000",
                "0x03/0x04",
                "浊度值（NTU；16位无符号整数，实际值扩大10倍；50NTU量程为实际值扩大100倍）",
            ],
            ["0x0001", "0x03/0x04", "温度（℃；16位有符号整数，实际值扩大10倍）"],
            ["0x0050", "0x03/0x04/0x06/0x10", "浊度偏差值（实际值扩大10倍；4000NTU量程为实际值）"],
        ]
        text = "0~50NTU；0~200NTU；0~1000NTU；0~4000NTU"
    return {
        "pages": [
            {"number": 10, "text": "MODBUS RTU，16bits数据高字节在前。" + text, "tables": [[header, *rows]]}
        ]
    }


def mapped(value):
    return map_local_template(value, template_id="review-only", source_ref="manual:page10")


def selected_template(candidate, choice):
    template = {
        key: value
        for key, value in deepcopy(candidate).items()
        if key not in ("range_options", "review_fields")
    }
    option = candidate["range_options"][0]
    scale = next(item["scale"] for item in option["options"] if item["value"] == choice)
    next(item for item in template["outputs"] if item["channel_key"] == option["channel_key"])["scale"] = (
        scale
    )
    return Template.model_validate(template)


@pytest.mark.parametrize(
    "kind,codes,count", [("ammonia", [41207, 41201], 3), ("turbidity", [41203, 41201], 2)]
)
def test_measurements_are_prefilled_without_compensation_or_write_outputs(kind, codes, count):
    result = mapped(manual(kind))
    candidate = result["candidate"]
    assert [o["metric_code"] for o in candidate["outputs"]] == codes
    assert candidate["blocks"] == [{"block_id": "read-1", "function": 3, "start": 0, "count": count}]
    assert candidate["outputs"][0]["scale"] == 0.0
    assert candidate["outputs"][1]["data_type"] == "s16"
    assert result["issues"] and all(field["page"] == 10 for field in candidate["review_fields"])
    incomplete = {
        key: value for key, value in candidate.items() if key not in ("range_options", "review_fields")
    }
    with pytest.raises(ValueError, match="ZERO_SCALE"):
        Template.model_validate(incomplete)


@pytest.mark.parametrize(
    "choice,scale,value", [("10", 0.01, 33.17), ("100", 0.01, 33.17), ("1000", 0.1, 331.7)]
)
def test_ammonia_range_selects_scale_and_does_not_publish_ph_setting(choice, scale, value):
    candidate = mapped(manual())["candidate"]
    template = selected_template(candidate, choice)
    assert template.outputs[0].scale == scale
    decoded = decode_block(template, "read-1", bytes.fromhex("0cf502bcff9b"))
    assert decoded["water_41207_3_0"] == value
    assert decoded["water_41201_3_2"] == -10.1
    assert 41202 not in [item.metric_code for item in template.outputs]


@pytest.mark.parametrize("choice,expected", [("50", 33.74), ("200", 337.4), ("1000", 337.4), ("4000", 337.4)])
def test_turbidity_measurement_scale_is_not_taken_from_offset_or_resolution(choice, expected):
    candidate = mapped(manual("turbidity"))["candidate"]
    decoded = decode_block(selected_template(candidate, choice), "read-1", bytes.fromhex("0d2e00db"))
    assert decoded == {"water_41203_3_0": expected, "water_41201_3_1": 21.9}


def test_no_filename_manufacturer_or_fixed_register_positions_are_required():
    value = manual("turbidity")
    value["pages"][0]["tables"][0][1][0] = "0x0010"
    value["pages"][0]["tables"][0][2][0] = "0x0011"
    result = mapped(value)
    assert result["candidate"]["blocks"][0]["start"] == 16


@pytest.mark.parametrize("change", ["missing_order", "conflicting_order", "write_only", "duplicate"])
def test_ambiguous_or_executable_document_definitions_fail_closed(change):
    value = manual()
    page = value["pages"][0]
    if change == "missing_order":
        page["text"] = page["text"].replace("高字节在前", "字节序待确认")
    elif change == "conflicting_order":
        page["text"] += "低字节在前"
    elif change == "write_only":
        for row in page["tables"][0][1:]:
            row[1] = "0x06/0x10"
    else:
        page["tables"][0].append(deepcopy(page["tables"][0][1]))
    assert mapped(value)["candidate"] is None


def test_missing_range_or_zero_multiplier_does_not_guess_a_scale():
    value = manual()
    value["pages"][0]["text"] = "Modbus RTU 高字节在前，浓度单位mg/L。"
    result = mapped(value)
    assert result["candidate"]["outputs"][0]["scale"] == 0
    assert "range_options" not in result["candidate"]
    value = manual()
    value["pages"][0]["tables"][0][3][-1] = "温度（实际值的0倍）"
    assert mapped(value)["candidate"]["outputs"][1]["scale"] == 0


def test_fc04_and_gap_are_preserved_instead_of_reading_unknown_registers():
    value = manual()
    table = value["pages"][0]["tables"][0]
    table.pop(2)
    for row in table[1:]:
        row[1] = "0x04"
    result = mapped(value)
    assert result["candidate"]["blocks"] == [
        {"block_id": "read-1", "function": 4, "start": 0, "count": 1},
        {"block_id": "read-2", "function": 4, "start": 2, "count": 1},
    ]


def test_unknown_range_survives_catalog_round_trip_and_cannot_be_published_by_clearing_issues():
    candidate = mapped(manual())["candidate"]
    draft = TemplateDraftInput(
        organization_id=uuid4(),
        template_id="review-only",
        manufacturer="review",
        model_name="manual",
        source_ref="manual:page10",
        candidate=candidate,
        unresolved_issues=(),
        evidence=(
            TemplateEvidence(
                evidence_id=uuid4(),
                kind="PDF",
                source_ref="manual:page10",
                sha256="a" * 64,
                locator="PDF page 10",
                excerpt="TEST_ONLY documented multiplier",
            ),
        ),
    )
    assert draft_payload(draft)["candidate"] == candidate
    with pytest.raises(TemplateCatalogError, match="TEMPLATE_INVALID"):
        validate_draft_for_publish(draft)


def test_document_numbers_are_bounded_before_integer_conversion():
    value = manual()
    value["pages"][0]["text"] += " 0-" + "9" * 5000 + "mg/L"
    assert mapped(value)["candidate"]["range_options"][0]["options"][0]["value"] == "10"
