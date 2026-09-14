import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "candidate_installer", ROOT / "scripts/install_mqtt_device_candidate.py"
)
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


def test_exact_package_manifest():
    artifact = ROOT / "release/mqtt-device-4b4b54c.tar.gz"
    if not artifact.exists():
        pytest.skip("requires frozen deployment artifact")
    data = installer.unpack(artifact.read_bytes())
    assert len(data) == 19
    assert "src/huahai_iot/mqtt_admission.py" in data


def test_changed_package_is_rejected():
    with pytest.raises(ValueError, match="PACKAGE_HASH_MISMATCH"):
        installer.unpack(b"not the approved package")


def test_non_linux_target_cannot_run(monkeypatch):
    monkeypatch.setattr(installer.sys, "platform", "darwin")
    with pytest.raises(RuntimeError, match="APPROVED_LINUX_ROOT_REQUIRED"):
        installer.main()
