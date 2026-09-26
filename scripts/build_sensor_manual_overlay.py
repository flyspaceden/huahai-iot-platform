"""Build a hash-pinned, admin-only manual-onboarding source overlay.

The pre-image hashes were read from the live IoT host on 2026-09-26.  Any
production drift blocks installation rather than overwriting other work.
"""

import argparse
import hashlib
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_BEFORE = {
    "src/huahai_iot_admin/local_vendor_mapper.py": None,
    "src/huahai_iot_admin/local_template_mapper.py": (
        "4ea9bb6fa6927080cc01c53aecc67e51e07a3501fed8a7c4d6d6d7add3884ef9"
    ),
    "src/huahai_iot_admin/local_manual_fields.py": (
        "e769ebde704acf502e786f682140b854ca8aad6d13a162cb8b2897da6b0ff1e3"
    ),
    "src/huahai_iot_admin/sensor_document_repository.py": (
        "b74848cdb7b2e58e3390570786877d53be556d80dcbc90b1a72b46c371b5e256"
    ),
    "src/huahai_iot_admin/sensor_document_api.py": (
        "b4f0fadf174ffd047d64c2af3641f799b43902279b7586a8f362edaea1ab9c2b"
    ),
}


def build(output: Path, source_root: Path = ROOT) -> dict:
    if output.exists() or output.is_symlink():
        raise ValueError("OUTPUT_EXISTS")
    records = {}
    for name, before in sorted(EXPECTED_BEFORE.items()):
        source = source_root / name
        if not source.is_file() or source.is_symlink():
            raise ValueError("SOURCE_MISSING_OR_UNSAFE")
        raw = source.read_bytes()
        if len(raw) > 512 * 1024:
            raise ValueError("SOURCE_TOO_LARGE")
        compile(raw, name, "exec")
        target = output / "src" / name.removeprefix("src/")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        records[name] = {
            "candidate_sha256": hashlib.sha256(raw).hexdigest(),
            "expected_before": before,
        }
    manifest = json.dumps({"files": records}, sort_keys=True, separators=(",", ":")).encode()
    (output / "manifest.json").write_bytes(manifest)
    return {"files": len(records), "manifest_sha256": hashlib.sha256(manifest).hexdigest()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.output), sort_keys=True))
