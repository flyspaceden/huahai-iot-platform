"""A deployment overlay cannot invent the live baseline it will overwrite."""

import hashlib
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location(
    "address_overlay", ROOT / "scripts/build_sensor_address_overlay.py"
)
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


def test_overlay_requires_exact_existing_hashes_and_missing_new_files(tmp_path):
    baseline = {
        name: None if name in builder.NEW_FILES else hashlib.sha256(name.encode()).hexdigest()
        for name in builder.ADDRESS_PATHS
    }
    result = builder.build(tmp_path / "candidate", baseline)
    assert result["files"] == 8
    assert {p.relative_to(tmp_path / "candidate/src").as_posix()
            for p in (tmp_path / "candidate/src").rglob("*.py")} == {
                name.removeprefix("src/") for name in builder.ADDRESS_PATHS
            }
    with pytest.raises(ValueError, match="OUTPUT_DIRECTORY_NOT_EMPTY"):
        builder.build(tmp_path / "candidate", baseline)
    with pytest.raises(ValueError, match="ADDRESS_BASELINE_PATHS_INVALID"):
        builder.build(tmp_path / "wrong", {"other.py": "0" * 64})
    with pytest.raises(ValueError, match="ADDRESS_BASELINE_HASH_INVALID"):
        builder.build(tmp_path / "wrong", {**baseline, "src/huahai_iot/config_control.py": None})
