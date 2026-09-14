"""Build an allowlisted server candidate from committed Git blobs, without secrets."""

import argparse
import gzip
import hashlib
import io
import json
import subprocess
import tarfile
from pathlib import Path

MEMBERS = (
    "src/huahai_iot/mqtt_admission.py",
    "src/huahai_iot/mqtt_identity.py",
    "src/huahai_iot/mqtt_ingest.py",
    "src/huahai_iot/mqtt_provision_worker.py",
    "src/huahai_iot/mqtt_storage.py",
    "scripts/apply_mqtt_migrations.py",
    "scripts/upgrade_mqtt_device_schema.py",
    "docs/MQTT_DEVICE_EXECUTION_ACCEPTANCE.md",
)


def build(root, revision, destination):
    root, destination = Path(root), Path(destination)

    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args])

    commit = git("rev-parse", "--verify", revision + "^{commit}").decode().strip()
    sql = git("ls-tree", "-r", "--name-only", commit, "sql/postgresql/mqtt").decode().splitlines()
    if len(sql) != 9 or any(not name.endswith(".sql") for name in sql):
        raise ValueError("Expected exactly nine reviewed MQTT SQL files")
    files = {name: git("show", commit + ":" + name) for name in (*MEMBERS, *sql)}
    sql_manifest = {Path(name).name: hashlib.sha256(files[name]).hexdigest() for name in sql}
    files["sql-manifest.json"] = json.dumps(sql_manifest, sort_keys=True, indent=2).encode()
    manifest = {
        "commit": commit,
        "candidate_only": True,
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    }
    files["manifest.json"] = json.dumps(manifest, sort_keys=True, indent=2).encode()
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, data in sorted(files.items()):
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            entry.mode = 0o600
            entry.mtime = 0
            archive.addfile(entry, io.BytesIO(data))
    encoded = gzip.compress(buffer.getvalue(), mtime=0)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("xb") as stream:
        stream.write(encoded)
    return {
        "commit": commit,
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "members": len(files),
        "bytes": len(encoded),
        "path": str(destination),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".")
    parser.add_argument("--revision", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.root, args.revision, args.output)))
