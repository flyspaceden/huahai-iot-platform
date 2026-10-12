import importlib.util
import json
from pathlib import Path

import pytest

from huahai_iot.metrics import physical_sanity_range, require_metric
from huahai_iot.sensor_configuration import Template
from huahai_iot_admin.local_template_mapper import map_local_template

ROOT = Path(__file__).resolve().parents[1]
PRESETS = json.loads((ROOT / "src/huahai_iot_admin/data/water_sensor_templates.json").read_text())
SPEC = importlib.util.spec_from_file_location("water_codec", ROOT / "firmware/ed1_v2/template_codec.py")
CODEC = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CODEC)


def test_reviewed_templates_decode_seven_channels_without_conflating_three_temperatures():
    expected = [
        ("000c02ee00e8", {"ammonia": 0.12, "ph": 7.5, "water_temperature": 23.2}),
        ("44ef4f9100e8", {"blue_green_algae": 1914.4864501953125, "water_temperature": 23.2}),
        ("0008ff9b", {"nitrite": 0.08, "water_temperature": -10.1}),
    ]
    assert sum(len(p["template"]["outputs"]) for p in PRESETS) == 7
    for preset, (payload, values) in zip(PRESETS, expected, strict=True):
        template = Template.model_validate(preset["template"])
        block = template.blocks[0].model_dump()
        outputs = [o.model_dump() for o in template.outputs]
        assert CODEC.decode_register_bytes(block, outputs, bytes.fromhex(payload)) == pytest.approx(values)
        assert all(b.function == 3 for b in template.blocks)
    assert require_metric(41209).unit == "cells/mL"
    assert physical_sanity_range(41209) == (0, 300000)


def test_only_exact_reviewed_manuals_get_candidates_and_keep_blocking_review_issues():
    for preset in PRESETS:
        mapped = map_local_template(
            {}, template_id="new-draft", source_ref="source", document_sha256=preset["manual_sha256"]
        )
        assert mapped["candidate"]["outputs"] == preset["template"]["outputs"]
        assert mapped["candidate"]["template_id"] == "new-draft"
        assert mapped["candidate"]["source_ref"] == "source"
        assert mapped["issues"] == preset["issues"]
        assert "sample_frames" not in mapped["candidate"]
    assert (
        map_local_template({}, template_id="other", source_ref="source", document_sha256="0" * 64)[
            "candidate"
        ]
        is None
    )


def test_manual_crc_error_is_rejected_not_silently_repaired():
    algae = PRESETS[1]["template"]
    with pytest.raises(CODEC.ModbusFrameError) as error:
        CODEC.decode_response(
            bytes.fromhex("01030644ef4f9100e8254f"), 1, algae["blocks"][0], algae["outputs"]
        )
    assert error.value.reason_code == "MODBUS_CRC_MISMATCH"
