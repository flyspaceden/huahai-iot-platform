"""Build the fixed bc1779a release manifest from reviewed Git objects, not working files."""

import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CANDIDATE = "bc1779a"
BASELINE = "aa418d9"
AQUACULTURE_PATHS = {
    "src/huahai_iot/aquaculture_real_engine.py",
    "src/huahai_iot_admin/aquaculture_real.py",
    "src/huahai_iot_admin/api.py",
    "src/huahai_iot_admin/postgres_repository.py",
}


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args], stderr=subprocess.DEVNULL)


def digest(ref, name):
    try:
        raw = git("cat-file", "blob", ref + ":" + name)
    except subprocess.CalledProcessError:
        return None
    return hashlib.sha256(raw).hexdigest()


def build():
    paths = git("diff", "--name-only", "-z", BASELINE, CANDIDATE, "--", "src").decode().split("\0")
    paths = sorted(path for path in paths if path)
    if len(paths) != 38 or any(not path.startswith("src/huahai_iot") for path in paths):
        raise ValueError("UNEXPECTED_RELEASE_PATHS")
    records = {}
    for name in paths:
        candidate = digest(CANDIDATE, name)
        if candidate is None:
            raise ValueError("CANDIDATE_DELETE_NOT_ALLOWED")
        before_ref = "a4cfb09" if name in AQUACULTURE_PATHS else BASELINE
        records[name] = {"candidate_sha256": candidate, "expected_before": digest(before_ref, name)}
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    raw = (json.dumps(build(), sort_keys=True, indent=2) + "\n").encode()
    fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    print("MANIFEST_SHA256", hashlib.sha256(raw).hexdigest())
    print("FILES", 38)


if __name__ == "__main__":
    main()
