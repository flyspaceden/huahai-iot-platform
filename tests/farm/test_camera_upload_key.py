import importlib.util
import stat
from pathlib import Path

import pytest

from huahai_iot_farm.camera_signing import derive_upload_key

SPEC = importlib.util.spec_from_file_location(
    "camera_upload_key", Path(__file__).resolve().parents[2] / "scripts/camera_upload_key.py"
)


def test_install_upload_key_derives_and_never_overwrites(tmp_path):
    module = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(module)
    control, camera = tmp_path / "control", tmp_path / "camera"
    control.mkdir(mode=0o700)
    camera.mkdir(mode=0o700)
    control_key = bytes(range(32))
    source = control / "test-node-01.key"
    source.write_text(control_key.hex())
    source.chmod(0o600)

    path = module.install_upload_key(control, camera, "test-node-01")
    assert path == camera / "test-node-01.key"
    assert path.read_text() == derive_upload_key(control_key).hex()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert module.install_upload_key(control, camera, "test-node-01") == path

    path.write_text("0" * 64)
    with pytest.raises(ValueError, match="UPLOAD_KEY_CONFLICT"):
        module.install_upload_key(control, camera, "test-node-01")
    assert path.read_text() == "0" * 64
    assert [item.name for item in camera.iterdir()] == ["test-node-01.key"]
