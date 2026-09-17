import hashlib
import importlib.util
from pathlib import Path

import pytest


def module(name):
    path = Path(__file__).resolve().parents[1] / "scripts" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def test_actual_bundle_exports_private_verified_artifact_without_registration(tmp_path):
    builder = module("build_ed1_v2_bundle")
    exporter = module("prepare_sensor_app_artifact")
    bundle = builder.build_bundle(tmp_path / "bundle")
    evidence = tmp_path / "review.md"
    evidence.write_text("TEST FIXTURE ONLY. No hardware acceptance.\n")
    result = exporter.prepare(bundle["output_dir"], evidence, tmp_path / "artifact")
    assert result["status"] == "PREPARED_NOT_REGISTERED"
    assert result["package_sha256"] == bundle["manifest_sha256"]
    assert result["test_evidence_sha256"] == hashlib.sha256(evidence.read_bytes()).hexdigest()
    assert (tmp_path / "artifact").stat().st_mode & 0o077 == 0
    with pytest.raises(ValueError, match="NEW_OUTPUT"):
        exporter.prepare(bundle["output_dir"], evidence, tmp_path / "artifact")
    source = bundle["app_dir"] / "application.py"
    source.write_bytes(source.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="HASH_MISMATCH"):
        exporter.prepare(bundle["output_dir"], evidence, tmp_path / "changed")
    assert not (tmp_path / "changed").exists()
