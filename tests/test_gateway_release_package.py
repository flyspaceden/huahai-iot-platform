"""Public release trees reject credential backups and unreferenced assets."""

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location(
    "gateway_release", ROOT / "scripts/build_gateway_onboarding_release.py"
)
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


@pytest.mark.parametrize("name", ["device_config.py.bak", ".env.local", "credentials.json"])
def test_frontend_rejects_unreferenced_private_files(tmp_path, name):
    (tmp_path / "index.html").write_text('<script src="/assets/index-ABCDEFGH.js"></script>')
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets/index-ABCDEFGH.js").write_text('import("./chunk-IJKLMNOP.js")')
    (tmp_path / "assets/chunk-IJKLMNOP.js").write_text("export const fixture=true")
    assert release.frontend_paths(tmp_path) == {
        "index.html",
        "assets/index-ABCDEFGH.js",
        "assets/chunk-IJKLMNOP.js",
    }
    (tmp_path / name).write_text("private fixture")
    with pytest.raises(ValueError, match="UNREFERENCED_FRONTEND"):
        release.frontend_paths(tmp_path)


def test_device_rejects_credentials_backup_and_altered_application(tmp_path):
    for name in release.DEVICE_PATHS:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture")
    manifest = {
        "files": [
            {"path": name, "size": 7, "sha256": hashlib.sha256(b"fixture").hexdigest()}
            for name in release.PACKAGE_FILES
        ]
    }
    raw = json.dumps(manifest).encode()
    (tmp_path / "manifest.json").write_bytes(raw)
    (tmp_path / "manifest.sha256").write_text(hashlib.sha256(raw).hexdigest())
    assert release.device_paths(tmp_path) == release.DEVICE_PATHS
    backup = tmp_path / "root/device_config.py.bak"
    backup.write_text("private fixture")
    with pytest.raises(ValueError, match="UNKNOWN_DEVICE_FILE"):
        release.device_paths(tmp_path)
    backup.unlink()
    (tmp_path / "apps/candidate/application.py").write_text("altered")
    with pytest.raises(ValueError, match="DEVICE_FILE_HASH"):
        release.device_paths(tmp_path)


def test_candidate_never_overwrites_the_registered_ed1_template():
    assert "firmware/ed1_v2/config.example.py" not in release.PUBLIC_FILES
    assert "firmware/ed1_v2/config.v2.example.py" in release.PUBLIC_FILES
