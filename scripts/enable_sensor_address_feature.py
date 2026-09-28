"""Enable reviewed sensor-address routes in both existing service env files.

No credential, role, port, or MQTT ACL is changed. Requires exact predecessor
hashes, enabled diagnostic reporting, and a fresh recoverable backup for each
file. The default action is read-only preflight.
"""

import argparse
import hashlib
import json
import os
import stat
import sys
from pathlib import Path


FILES = (
    (Path("/etc/huahai-sensor-config/control.env"), "917a98894be93a9d55902ba8bf7206dd764758f9a41a9844a0bd969a3d19df19"),
    (Path("/etc/huahai-sensor-config/feature.env"), "d25241604020212d2eb7e9e78a59d649c3931998b453ce565e7cc4bd87bd661a"),
)
SUFFIX = ".before-address-20260928"
FLAG = b"HUAI_SENSOR_ADDRESS_ENABLED=true\n"


class ReleaseError(Exception):
    pass


def digest(value):
    return hashlib.sha256(value).hexdigest()


def _read(path, expected):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600:
        raise ReleaseError("ENV_FILE_INVALID")
    raw = path.read_bytes()
    if digest(raw) != expected:
        raise ReleaseError("ENV_PREDECESSOR_CHANGED")
    if raw.count(b"HUAI_SENSOR_DIAGNOSTIC_ENABLED=true\n") != 1:
        raise ReleaseError("DIAGNOSTIC_FLAG_NOT_ENABLED")
    if b"HUAI_SENSOR_ADDRESS_ENABLED=" in raw:
        raise ReleaseError("ADDRESS_FLAG_ALREADY_PRESENT")
    return raw


def _exclusive(path, raw, mode):
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        raise


def run(apply=False):
    plans = []
    for path, expected in FILES:
        raw = _read(path, expected)
        backup = Path(str(path) + SUFFIX)
        if backup.exists() or backup.is_symlink():
            raise ReleaseError("BACKUP_ALREADY_EXISTS")
        updated = raw + (b"" if raw.endswith(b"\n") else b"\n") + FLAG
        plans.append((path, backup, raw, updated))
    if not apply:
        return {"status": "DRY_RUN_OK", "new_hashes": [digest(item[3]) for item in plans]}
    if os.geteuid() != 0:
        raise ReleaseError("ROOT_REQUIRED")
    for path, backup, raw, _ in plans:
        _exclusive(backup, raw, 0o600)
        if digest(backup.read_bytes()) != digest(raw):
            raise ReleaseError("BACKUP_VERIFY_FAILED")
    for path, _, raw, updated in plans:
        if digest(path.read_bytes()) != digest(raw):
            raise ReleaseError("ENV_CHANGED_DURING_APPLY")
        temp = Path(str(path) + ".address-release.tmp")
        _exclusive(temp, updated, 0o600)
        os.replace(str(temp), str(path))
        if digest(path.read_bytes()) != digest(updated):
            raise ReleaseError("ENV_POSTCHECK_FAILED")
    return {"status": "APPLIED", "new_hashes": [digest(item[3]) for item in plans]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = run(args.apply)
    except ReleaseError as exc:
        result = {"status": "BLOCKED", "reason": str(exc)}
    except Exception:
        result = {"status": "BLOCKED", "reason": "UNEXPECTED_FAILURE"}
    sys.stdout.write(json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n")
    return 0 if result["status"] != "BLOCKED" else 1


if __name__ == "__main__":
    sys.exit(main())
