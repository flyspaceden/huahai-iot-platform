"""Offline checks for the scoped operator workflow; no network or credentials."""

import importlib
import json
from pathlib import Path
import struct

import pytest

from huahai_iot_admin.sensor_catalog import (
    SampleFrame, TemplateCatalogError, modbus_crc16,
    validate_draft_for_publish, validate_sample_frame,
)


@pytest.fixture
def flow(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts"))
    return importlib.import_module("live_hk_air_collection")


def test_factory_source_and_real_sample(flow):
    d = flow.draft()
    template = validate_draft_for_publish(d)
    assert template.source_ref == "sensor-document:" + flow.DOCUMENT
    assert [(b.function, b.start, b.count) for b in template.blocks] == [(3, 2, 4)]
    assert [(o.metric_code, o.unit, o.register_offset, o.data_type, o.byte_order)
            for o in template.outputs] == [(41101, "℃", 0, "f32", "ABCD"),
                                          (41102, "%", 2, "f32", "ABCD")]
    values = validate_sample_frame(template, d.sample_frames[0])
    assert values["air_temperature"] == pytest.approx(27.23569107055664)
    assert values["relative_humidity"] == pytest.approx(60.04485321044922)


def test_synthetic_negative_float_is_not_u16_encoding(flow):
    template = validate_draft_for_publish(flow.draft())
    # Synthetic decoder vector only. Never submitted as field or calibration evidence.
    frame = b"\x04\x03\x08" + struct.pack(">ff", -5.5, 40.0)
    sample = SampleFrame(sample_id="synthetic-only", block_id=flow.BLOCK,
                         raw_hex=(frame + modbus_crc16(frame)).hex(), address=4)
    values = validate_sample_frame(template, sample)
    assert values == {"air_temperature": -5.5, "relative_humidity": 40.0}


def test_corrupt_crc_is_rejected(flow):
    d = flow.draft()
    sample = d.sample_frames[0].model_copy(update={"raw_hex": flow.RAW[:-4] + "0000"})
    with pytest.raises(TemplateCatalogError, match="SAMPLE_FRAME_CRC_INVALID"):
        validate_sample_frame(validate_draft_for_publish(d), sample)


@pytest.mark.parametrize("invalid_diff", [False, True])
def test_config_appends_one_asset_two_channels_and_preserves_four(flow, monkeypatch, invalid_diff):
    original = {
        "node_id": "pending-node-0a2ba766c9fb4a97f72cf1af",
        "buses": [{"bus_id": "rs485-1", "baudrate": 9600,
                   "data_bits": 8, "parity": "N", "stop_bits": 1}],
        "devices": [{"asset_id": f"existing-{addr}", "modbus_address": addr,
                     "enabled": addr != 1, "keep": "unchanged"} for addr in (1, 2, 3, 5)],
    }
    saved = []

    class FakeAdmin:
        def login(self):
            pass

        def close(self):
            pass

        def call(self, path, body=None, *, key=None):
            if path.endswith("application-state"):
                return {"active_version": "1.1.1", "desired_version": "1.1.1", "status": "HEALTHY"}
            if path.endswith("configuration") and body is None:
                return {"desired_revision": 9 if saved else 8, "reported_revision": 9 if saved else 8,
                        "sync_status": "APPLIED", "payload": json.dumps(original)}
            if path.startswith("/sensor-model-templates"):
                return {"published": [{"template": flow.candidate()}]}
            if path.startswith("/measurement-points"):
                return [{"point_id": flow.POINT, "name": "永兴1号鱼塘东侧"}]
            if path.endswith("configuration/preview"):
                return {"configuration": body["desired"], "added": [flow.identity("asset")],
                        "changed": ["existing-1"] if invalid_diff else [], "removed": []}
            if path.endswith("configuration") and body is not None:
                assert key == flow.KEY + "-config8"
                saved.append(body)
                return {"revision": 9, "device_applied": False}
            raise AssertionError("Unexpected API route")

    monkeypatch.setattr(flow, "Admin", FakeAdmin)
    monkeypatch.setattr("sys.argv", ["live_hk_air_collection.py", "--configure"])
    if invalid_diff:
        with pytest.raises(AssertionError):
            flow.main()
        assert not saved
    else:
        flow.main()
        assert len(saved) == 1 and saved[0]["expected_revision"] == 8
        target = saved[0]["desired"]
        assert target["devices"][:4] == original["devices"]
        assert target["buses"] == original["buses"]
        new = target["devices"][4]
        assert new["modbus_address"] == 4 and new["interval_seconds"] == 30
        assert len(new["channels"]) == 2
        assert len({new["asset_id"], *(c["channel_id"] for c in new["channels"])}) == 3
