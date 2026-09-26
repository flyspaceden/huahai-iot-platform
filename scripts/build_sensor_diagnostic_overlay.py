"""Build an exact, hash-pinned nine-file diagnostic runtime overlay."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path

from install_sensor_runtime_release import DIAGNOSTIC_PATHS

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_BEFORE = {
    "src/huahai_iot/config_control.py": "b86ce3a228870460d7229df3e81274ca0c000a48a9a59b844e8be774e22958cc",
    "src/huahai_iot/config_control_service.py": (
        "e3ae326039a5b3fc0230c36011090016037ac9f4a71aecbaacbadbe70f5f3bf1"
    ),
    "src/huahai_iot/config_dispatch.py": "57f346b22974424307d12f1f39731185ebed37cc136b462462818d6a41748e54",
    "src/huahai_iot/sensor_diagnostic.py": None,
    "src/huahai_iot/sensor_diagnostic_service.py": None,
    "src/huahai_iot_admin/api.py": "2b8019d2ee986b5977da7a250ccbd0e7c852f49b958b528a41e0c09ff423dcf2",
    "src/huahai_iot_admin/production.py": "01116ddcbe87bacdfee5273a38d2895a2c9f125611164713c5638e076048235b",
    "src/huahai_iot_admin/sensor_diagnostic_api.py": None,
    "src/huahai_iot_admin/sensor_diagnostic_repository.py": None,
}


def build(output: Path, source_root: Path = ROOT) -> dict:
    if set(EXPECTED_BEFORE) != DIAGNOSTIC_PATHS:
        raise ValueError("DIAGNOSTIC_PATH_SET_CHANGED")
    if output.exists() and any(output.iterdir()):
        raise ValueError("OUTPUT_DIRECTORY_NOT_EMPTY")
    stage = output / "src"
    records = {}
    for name in sorted(DIAGNOSTIC_PATHS):
        source = source_root / name
        if not source.is_file() or source.is_symlink():
            raise ValueError("DIAGNOSTIC_SOURCE_MISSING")
        raw = source.read_bytes()
        compile(raw, name, "exec")
        target = stage / name.removeprefix("src/")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        records[name] = {
            "candidate_sha256": hashlib.sha256(raw).hexdigest(),
            "expected_before": EXPECTED_BEFORE[name],
        }
    manifest = json.dumps({"files": records}, sort_keys=True, separators=(",", ":")).encode()
    (output / "manifest.json").write_bytes(manifest)
    return {"files": len(records), "manifest_sha256": hashlib.sha256(manifest).hexdigest()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.output), sort_keys=True))


if __name__ == "__main__":
    main()
