import ast
import hashlib
import hmac
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "firmware/ed1_v2"))
spec = importlib.util.spec_from_file_location(
    "control_runtime", ROOT / "firmware/ed1_v2/control_runtime.py"
)
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)

KEY = b"0123456789abcdef0123456789abcdef"
NODE = "node-01"
EPOCH = 7
NONCE = "nonce-abc"
SEQ = 42
PAYLOAD = b"raw-config"
PAYLOAD_HASH = hashlib.sha256(PAYLOAD).hexdigest()


def signed(**overrides):
    values = {
        "control_key": KEY,
        "node": NODE,
        "epoch": EPOCH,
        "nonce": NONCE,
        "seq": SEQ,
        "kind": "CONFIG",
        "payload": PAYLOAD,
    }
    values.update(overrides)
    return runtime.sign_control_envelope(**values)


def verified(envelope, **overrides):
    values = {
        "control_key": KEY,
        "expected_node": NODE,
        "expected_epoch": EPOCH,
        "current_nonce": NONCE,
        "min_seq": SEQ,
        "expected_kind": "CONFIG",
    }
    values.update(overrides)
    return runtime.verify_control_envelope(envelope, **values)


def test_hmac_and_exact_signing_bytes_match_host_contract():
    expected_bytes = (
        b"HHCTRL1\nnode-01\n7\nnonce-abc\n42\nCONFIG\n"
        b"f43becbb3020bab2c1a1ded3ced348c8304476922e0d688412a8966f03a1934f"
    )
    envelope = signed()
    assert runtime.canonical_signing_bytes(
        NODE, EPOCH, NONCE, SEQ, "CONFIG", PAYLOAD_HASH
    ) == expected_bytes
    assert envelope.signing_bytes() == expected_bytes
    assert envelope.signature == hmac.new(KEY, expected_bytes, hashlib.sha256).hexdigest()
    assert verified(envelope) is envelope
    assert verified(envelope.to_mapping()) == envelope


def test_hmac_raw_primitive_matches_stdlib_for_long_key():
    key = b"k" * 131
    message = b"long-key-message"
    assert runtime.hmac_sha256(key, message) == hmac.new(key, message, hashlib.sha256).digest()
    short_key = b"Jefe"
    short_message = b"what do ya want for nothing?"
    assert runtime.hmac_sha256(short_key, short_message) == hmac.new(
        short_key, short_message, hashlib.sha256
    ).digest()


def test_control_manifest_matches_host_dispatch_wire_and_fixed_payload_path():
    from huahai_iot.config_dispatch import build_config_manifest

    host_manifest = build_config_manifest(
        control_key=KEY,
        node=NODE,
        control_epoch=EPOCH,
        nonce=NONCE,
        seq=SEQ,
        revision=3,
        payload_sha256=PAYLOAD_HASH,
    )
    parsed = runtime.parse_control_manifest(host_manifest.raw, expected_node=NODE, expected_revision=3)
    assert parsed.to_mapping() == json.loads(host_manifest.raw)
    assert parsed.download_path == runtime.fixed_download_path(NODE, 3)
    assert runtime.verify_control_manifest(
        parsed,
        KEY,
        NODE,
        EPOCH,
        NONCE,
        SEQ,
        payload=PAYLOAD,
        expected_revision=3,
    ) is parsed

    wrapped = json.dumps(
        {"manifest": json.loads(host_manifest.raw), "download_grant": "opaque-grant"},
        separators=(",", ":"),
    ).encode()
    desired = runtime.parse_desired_message(wrapped, expected_node=NODE, expected_revision=3)
    assert desired["manifest"].signature == parsed.signature
    assert desired["download_grant"] == "opaque-grant"


def test_release_offer_matches_host_app_release_wire_and_uses_raw_manifest_hash():
    from huahai_iot.app_release import ReleaseRecord, build_release_offer

    package = {
        "schema": "HH-APP-PACKAGE-v1",
        "version": "1.2.0",
        "files": [{"path": "application.py", "size": 2, "sha256": hashlib.sha256(b"x\n").hexdigest()}],
        "total_size": 2,
        "target_hardware": "ED1-V1",
        "vendor_firmware_min": "1.0.0",
        "vendor_firmware_max": "2.0.0",
        "config_schema_min": "HH-CONFIG-v1",
        "config_schema_max": "HH-CONFIG-v1",
        "min_launcher_version": "1.0.0",
    }
    package_raw = json.dumps(package, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    release = ReleaseRecord(
        "release-1", "1.2.0", package, package_raw,
        hashlib.sha256(package_raw).hexdigest(), "a" * 64,
    )
    offer = build_release_offer(
        control_key=KEY, node=NODE, control_epoch=EPOCH, nonce=NONCE, seq=SEQ,
        release=release,
    )
    parsed = runtime.parse_release_offer(offer.raw, expected_node=NODE, expected_version="1.2.0")
    assert parsed.manifest_path == runtime.fixed_release_manifest_path(NODE, "1.2.0")
    assert runtime.verify_release_offer(
        parsed, KEY, NODE, EPOCH, NONCE, SEQ, payload=package_raw,
    ) is parsed


def test_control_envelope_is_immutable_and_mapping_has_exact_fields():
    envelope = signed()
    with pytest.raises(AttributeError):
        envelope.seq = 43
    assert set(envelope.to_mapping()) == {
        "node", "epoch", "nonce", "seq", "kind", "payload_sha256", "signature"
    }
    with pytest.raises(runtime.ControlRuntimeError, match="INVALID_ENVELOPE_FIELDS"):
        runtime.ControlEnvelope.from_mapping(dict(envelope.to_mapping(), payload=PAYLOAD))


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("node", "node\nforged", "INVALID_NODE"),
        ("epoch", True, "INVALID_EPOCH_TYPE"),
        ("epoch", -1, "INVALID_EPOCH"),
        ("nonce", "nonce with space", "INVALID_NONCE"),
        ("seq", False, "INVALID_SEQ_TYPE"),
        ("kind", "config", "INVALID_KIND"),
        ("payload_sha256", "A" * 64, "INVALID_PAYLOAD_SHA256"),
        ("signature", "0" * 63, "INVALID_SIGNATURE"),
    ],
)
def test_envelope_fields_are_strict(field, value, reason):
    values = {
        "node": NODE,
        "epoch": EPOCH,
        "nonce": NONCE,
        "seq": SEQ,
        "kind": "CONFIG",
        "payload_sha256": PAYLOAD_HASH,
        "signature": "0" * 64,
    }
    values[field] = value
    with pytest.raises(runtime.ControlRuntimeError, match=reason):
        runtime.ControlEnvelope(**values)


def test_context_purpose_nonce_sequence_and_raw_payload_are_checked():
    envelope = signed()
    for context, reason in (
        ({"expected_node": "other-node"}, "NODE_MISMATCH"),
        ({"expected_epoch": 8}, "EPOCH_MISMATCH"),
        ({"current_nonce": "other-nonce"}, "NONCE_MISMATCH"),
        ({"min_seq": SEQ + 1}, "SEQ_REPLAY"),
        ({"expected_kind": "APP_RELEASE"}, "KIND_MISMATCH"),
    ):
        with pytest.raises(runtime.ControlRuntimeError, match=reason):
            verified(envelope, **context)
    with pytest.raises(runtime.ControlRuntimeError, match="PAYLOAD_HASH_MISMATCH"):
        verified(envelope, payload=PAYLOAD + b" ")


def test_snapshot_validator_accepts_host_compiled_payload_and_rejects_unknown_fields():
    from huahai_iot.sensor_configuration import CapabilityProfile, GatewayConfiguration, compile_configuration

    configuration = GatewayConfiguration.model_validate(
        {
            "node_id": NODE,
            "buses": [{"bus_id": "rs485-1"}],
            "devices": [
                {
                    "asset_id": "soil-1",
                    "point_id": "plot-1",
                    "bus_id": "rs485-1",
                    "modbus_address": 1,
                    "template": {
                        "template_id": "soil-template",
                        "version": 1,
                        "source_ref": "fixture",
                        "blocks": [{"block_id": "soil", "function": 3, "start": 0, "count": 2}],
                        "outputs": [
                            {
                                "channel_key": "temperature",
                                "metric_code": 41301,
                                "unit": "℃",
                                "block_id": "soil",
                                "register_offset": 0,
                                "data_type": "u16",
                                "byte_order": "AB",
                                "scale": 0.1,
                            },
                        ],
                    },
                    "channels": [{"channel_id": "channel-1", "channel_key": "temperature"}],
                }
            ],
        }
    )
    compiled = compile_configuration(configuration, 1, CapabilityProfile())
    snapshot = runtime.strict_snapshot_validate(compiled.payload, expected_node=NODE)
    assert snapshot["schema"] == "HH-CONFIG-v1"
    assert snapshot["node_id"] == NODE

    manifest = runtime.sign_control_envelope(
        KEY, NODE, EPOCH, NONCE, SEQ, "CONFIG", payload=compiled.payload
    )
    verified_manifest, verified_snapshot = runtime.verify_snapshot_envelope(
        manifest,
        compiled.payload,
        KEY,
        NODE,
        EPOCH,
        NONCE,
        SEQ,
    )
    assert verified_manifest is manifest
    assert verified_snapshot == snapshot
    assert "epoch" not in verified_snapshot

    value = json.loads(compiled.payload)
    value["devices"][0]["template"]["outputs"][0]["expression"] = "raw + 1"
    with pytest.raises(runtime.ControlRuntimeError, match="INVALID_SNAPSHOT_OUTPUT"):
        runtime.strict_snapshot_validate(
            json.dumps(value, separators=(",", ":")).encode(), expected_node=NODE
        )


def test_snapshot_validator_rejects_duplicate_json_keys_and_boolean_counts():
    duplicate = b'{"schema":"HH-CONFIG-v1","schema":"HH-CONFIG-v1"}'
    with pytest.raises(runtime.ControlRuntimeError, match="DUPLICATE_SNAPSHOT_KEY"):
        runtime.strict_snapshot_validate(duplicate)

    minimal = {
        "schema": "HH-CONFIG-v1",
        "revision": 1,
        "node_id": NODE,
        "buses": [{"bus_id": "rs485-1"}],
        "devices": [],
    }
    minimal["buses"] = True
    with pytest.raises(runtime.ControlRuntimeError, match="INVALID_SNAPSHOT_BUS_COUNT"):
        runtime.strict_snapshot_validate(json.dumps(minimal).encode())


def test_runtime_source_has_no_hmac_or_dataclass_imports():
    tree = ast.parse((ROOT / "firmware/ed1_v2/control_runtime.py").read_text())
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert "hmac" not in imported
    assert "dataclasses" not in imported


def test_camera_ptz_desired_parsed():
    from huahai_iot.camera_ptz_control import PtzRequest, signed_message

    request = PtzRequest(
        request_id="7d4f2a1e-3b6c-4d8e-9f01-23456789abcd", camera_no=1, preset_no=3,
        action="GOTO", direction=None, step=None, expires_at_ms=1800000060000,
    )
    raw = signed_message(request=request, node=NODE, epoch=EPOCH, nonce=NONCE, seq=SEQ, key=KEY)
    desired = runtime.parse_desired_message(raw, expected_node=NODE)
    assert set(desired) == {"camera_ptz", "payload"}
    assert desired["payload"] == request.payload()
    envelope = desired["camera_ptz"]
    assert envelope.kind == "CAMERA_PTZ"
    verified(envelope, expected_kind="CAMERA_PTZ", payload=desired["payload"])
    # kind 和 schema 对不上一律拒
    body = json.loads(raw)
    for schema in ("HH-DIAGNOSTIC-DESIRED-v1", "HH-ADDRESS-DESIRED-v1"):
        with pytest.raises(runtime.ControlRuntimeError):
            runtime.parse_desired_message(json.dumps({**body, "schema": schema}).encode(), expected_node=NODE)
    read = signed(kind="DIAGNOSTIC_READ", payload=request.payload()).to_mapping()
    with pytest.raises(runtime.ControlRuntimeError):
        runtime.parse_desired_message(json.dumps({**body, "envelope": read}).encode(), expected_node=NODE)
