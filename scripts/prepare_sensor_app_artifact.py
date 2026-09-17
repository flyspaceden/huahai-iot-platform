"""Export a reviewed manual bundle for operator registration; no network writes.

The evidence file is supplied by the reviewer, not manufactured by this tool.
Its digest is recorded; this does not assert hardware acceptance or authorize
deployment. Version/file hashes are validated by the same release loader used
by the server's operator CLI.
"""

import argparse
import hashlib
import json
from pathlib import Path

from huahai_iot.app_release import load_reviewed_release, validate_package_manifest


def prepare(bundle, evidence, destination):
    bundle, evidence, destination = Path(bundle), Path(evidence), Path(destination)
    if bundle.is_symlink() or not bundle.is_dir() or evidence.is_symlink() or not evidence.is_file():
        raise ValueError("REGULAR_BUNDLE_AND_REVIEW_EVIDENCE_REQUIRED")
    if destination.exists() or destination.is_symlink():
        raise ValueError("NEW_OUTPUT_DIRECTORY_REQUIRED")
    raw = (bundle / "manifest.json").read_bytes()
    manifest = validate_package_manifest(json.loads(raw))
    reviewed = evidence.read_bytes()
    if not 1 <= len(reviewed) <= 1024 * 1024:
        raise ValueError("BOUNDED_REVIEW_EVIDENCE_REQUIRED")
    files = {}
    for entry in manifest["files"]:
        path = bundle / "apps/candidate" / entry["path"]
        if (
            path.is_symlink()
            or not path.is_file()
            or path.resolve().parent != (bundle / "apps/candidate").resolve()
        ):
            raise ValueError("BUNDLE_FILE_NOT_REGULAR")
        data = path.read_bytes()
        if len(data) != entry["size"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise ValueError("BUNDLE_FILE_HASH_MISMATCH")
        files[entry["path"]] = data
    destination.mkdir(mode=0o700)
    (destination / "files").mkdir(mode=0o700)
    contents = {
        "manifest.json": raw,
        "test-evidence.sha256": (hashlib.sha256(reviewed).hexdigest() + "\n").encode(),
    }
    contents.update({"files/" + name: data for name, data in files.items()})
    for name, data in contents.items():
        path = destination / name
        with path.open("xb") as stream:
            stream.write(data)
        path.chmod(0o600)
    result = load_reviewed_release(destination)
    return {
        "status": "PREPARED_NOT_REGISTERED",
        "version": result.version,
        "package_sha256": result.package_sha256,
        "test_evidence_sha256": result.test_evidence_sha256,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True)
    parser.add_argument("--review-evidence", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(prepare(args.bundle, args.review_evidence, args.output)))
        return 0
    except Exception:
        print(json.dumps({"status": "FAILED", "reason": "REVIEW_ARTIFACT_VALIDATION_FAILED"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
