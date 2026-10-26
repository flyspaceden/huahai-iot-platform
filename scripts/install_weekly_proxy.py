"""Reversible timeout-only change for the existing authorized trend GET route."""

import fcntl
import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

INCOMING = Path("@INCOMING@")
BACKUP = Path("@BACKUP@")
TARGET = Path("@TARGET@")
MANIFEST_SHA = "@MANIFEST_SHA@"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def atomic(raw):
    meta = TARGET.stat()
    temporary = TARGET.with_name("." + TARGET.name + ".weekly-new")
    try:
        with temporary.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.chown(temporary, meta.st_uid, meta.st_gid)
        os.chmod(temporary, stat.S_IMODE(meta.st_mode))
        os.replace(temporary, TARGET)
    finally:
        if temporary.exists():
            temporary.unlink()


assert os.geteuid() == 0
assert len(sys.argv) == 2 and sys.argv[1] in ("--check", "--apply", "--rollback")
os.umask(0o077)
lock = open("/run/huahai-aquaculture-release.lock", "a+")  # noqa: SIM115 -- held until process exit
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
for path in (INCOMING, INCOMING / "manifest.json", INCOMING / "candidate.conf", TARGET):
    for part in (path, *path.parents):
        assert not part.is_symlink()
        if part.exists():
            meta = part.stat()
            assert meta.st_uid == 0 and not meta.st_mode & 0o022
manifest_raw = (INCOMING / "manifest.json").read_bytes()
assert sha(manifest_raw) == MANIFEST_SHA
manifest = json.loads(manifest_raw)
candidate = (INCOMING / "candidate.conf").read_bytes()
assert sha(candidate) == manifest["after"]
old = TARGET.read_bytes()
assert sha(old) == (manifest["after"] if sys.argv[1] == "--rollback" else manifest["before"]), "Proxy drift"
subprocess.run(["nginx", "-t"], check=True, capture_output=True)
if sys.argv[1] == "--check":
    print(json.dumps({"status": "DRY_RUN_READY", "target": str(TARGET)}))
    sys.exit(0)
if sys.argv[1] == "--apply":
    assert not BACKUP.exists() and not BACKUP.is_symlink()
    BACKUP.mkdir(parents=True, mode=0o700)
    (BACKUP / "before.conf").write_bytes(old)
    (BACKUP / "manifest.json").write_bytes(manifest_raw)
    (BACKUP / "installer.py").write_bytes(Path(__file__).read_bytes())
    desired = candidate
else:
    assert not BACKUP.is_symlink() and not (BACKUP / "before.conf").is_symlink()
    desired = (BACKUP / "before.conf").read_bytes()
    assert sha(desired) == manifest["before"]
try:
    atomic(desired)
    subprocess.run(["nginx", "-t"], check=True, capture_output=True)
    subprocess.run(["nginx", "-s", "reload"], check=True, capture_output=True)
    assert sha(TARGET.read_bytes()) == sha(desired)
except BaseException:
    atomic(old)
    subprocess.run(["nginx", "-t"], check=True, capture_output=True)
    subprocess.run(["nginx", "-s", "reload"], check=True, capture_output=True)
    raise
receipt = {
    "status": "ROLLED_BACK" if sys.argv[1] == "--rollback" else "APPLIED",
    "target": str(TARGET),
    "sha256": sha(desired),
}
(BACKUP / ("rollback-receipt.json" if sys.argv[1] == "--rollback" else "receipt.json")).write_text(
    json.dumps(receipt)
)
print(json.dumps(receipt))
