import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
SPEC = importlib.util.spec_from_file_location(
    "diagnostic_overlay", ROOT / "scripts/build_sensor_diagnostic_overlay.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_exact_runtime_overlay_has_no_unreviewed_paths(tmp_path):
    output = tmp_path / "candidate"
    result = MODULE.build(output)
    assert result["files"] == 9
    assert {item.relative_to(output / "src").as_posix() for item in (output / "src").rglob("*.py")} == {
        name.removeprefix("src/") for name in MODULE.EXPECTED_BEFORE
    }
    with pytest.raises(ValueError, match="OUTPUT_DIRECTORY_NOT_EMPTY"):
        MODULE.build(output)
