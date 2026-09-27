"""Build a bounded address-maintenance overlay from verified online hashes.

The baseline JSON is read-only evidence captured from the live installation.
Its four existing-file hashes must be supplied explicitly; this builder never
guesses them from Git. The installer compares them again immediately before
each reversible deployment.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
from pathlib import Path

from install_sensor_runtime_release import ADDRESS_PATHS

ROOT = Path(__file__).resolve().parents[1]
NEW_FILES = frozenset({
    "src/huahai_iot/sensor_address_maintenance.py",
    "src/huahai_iot/sensor_address_service.py",
    "src/huahai_iot_admin/sensor_address_api.py",
    "src/huahai_iot_admin/sensor_address_repository.py",
})


def build(output: Path, baseline: dict[str, str | None], source_root: Path = ROOT) -> dict:
    if type(baseline) is not dict or set(baseline) != ADDRESS_PATHS:
        raise ValueError("ADDRESS_BASELINE_PATHS_INVALID")
    for name, digest in baseline.items():
        if (name in NEW_FILES and digest is not None) or (
            name not in NEW_FILES and (type(digest) is not str or not re.fullmatch(r"[0-9a-f]{64}", digest))
        ):
            raise ValueError("ADDRESS_BASELINE_HASH_INVALID")
    if output.exists() and any(output.iterdir()):
        raise ValueError("OUTPUT_DIRECTORY_NOT_EMPTY")
    stage = output / "src"
    records = {}
    for name in sorted(ADDRESS_PATHS):
        source = source_root / name
        if not source.is_file() or source.is_symlink():
            raise ValueError("ADDRESS_SOURCE_MISSING")
        raw = source.read_bytes()
        compile(raw, name, "exec")
        target = stage / name.removeprefix("src/")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        records[name] = {
            "candidate_sha256": hashlib.sha256(raw).hexdigest(),
            "expected_before": baseline[name],
        }
    manifest = json.dumps({"files": records}, sort_keys=True, separators=(",", ":")).encode()
    (output / "manifest.json").write_bytes(manifest)
    return {"files": len(records), "manifest_sha256": hashlib.sha256(manifest).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--verified-baseline", required=True, type=Path)
    args = parser.parse_args()
    baseline = json.loads(args.verified_baseline.read_text())
    print(json.dumps(build(args.output, baseline), sort_keys=True))


if __name__ == "__main__":
    main()
