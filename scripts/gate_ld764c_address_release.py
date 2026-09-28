"""Temporarily gate address writes during the LD764C V2 coordinated release.

All other collection/diagnostic services remain enabled. The reviewed true
environment is backed up before disabling; enabling restores those exact
bytes only if the disabled file still matches that backup plus one flag flip.
"""

import argparse
import hashlib
import json
import os
import stat
import sys
from pathlib import Path


FILES = (
    (Path("/etc/huahai-sensor-config/control.env"),
     "ec7c621785b10d08c6952b4bfbdee7da9013fca2f883a2233595771a6db1bfb3"),
    (Path("/etc/huahai-sensor-config/feature.env"),
     "80b7c741bc9e3c50b40715eb38c0d98d888c268a118e7e0a5b0b977c2f887c31"),
)
BACKUP_SUFFIX = ".before-ld764c-v2-20260928"
TRUE_FLAG = b"HUAI_SENSOR_ADDRESS_ENABLED=true\n"
FALSE_FLAG = b"HUAI_SENSOR_ADDRESS_ENABLED=false\n"


class GateError(Exception):
    pass


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _read_regular(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600:
        raise GateError("ENV_FILE_INVALID")
    return path.read_bytes()


def _write_exclusive(path, raw):
    descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _replace(path, raw):
    temp = Path(str(path) + ".ld764c-v2.tmp")
    _write_exclusive(temp, raw)
    os.replace(str(temp), str(path))
    if digest(_read_regular(path)) != digest(raw):
        raise GateError("ENV_POSTCHECK_FAILED")


def gate(mode, apply=False):
    if mode not in ("disable", "enable"):
        raise GateError("INVALID_MODE")
    plans = []
    for path, original_hash in FILES:
        backup = Path(str(path) + BACKUP_SUFFIX)
        current = _read_regular(path)
        if mode == "disable":
            if digest(current) != original_hash or current.count(TRUE_FLAG) != 1:
                raise GateError("ENV_PREDECESSOR_CHANGED")
            if backup.exists() or backup.is_symlink():
                raise GateError("BACKUP_ALREADY_EXISTS")
            updated = current.replace(TRUE_FLAG, FALSE_FLAG)
        else:
            saved = _read_regular(backup)
            if digest(saved) != original_hash or saved.count(TRUE_FLAG) != 1:
                raise GateError("BACKUP_INVALID")
            updated = saved
            if current != saved.replace(TRUE_FLAG, FALSE_FLAG):
                raise GateError("DISABLED_ENV_CHANGED")
        plans.append((path, backup, current, updated))
    if not apply:
        return {"status": "DRY_RUN_OK", "mode": mode,
                "new_hashes": [digest(item[3]) for item in plans]}
    if os.geteuid() != 0:
        raise GateError("ROOT_REQUIRED")
    if mode == "disable":
        for _, backup, current, _ in plans:
            _write_exclusive(backup, current)
            if digest(_read_regular(backup)) != digest(current):
                raise GateError("BACKUP_VERIFY_FAILED")
    for path, _, current, updated in plans:
        if _read_regular(path) != current:
            raise GateError("ENV_CHANGED_DURING_APPLY")
        _replace(path, updated)
    return {"status": "APPLIED", "mode": mode,
            "new_hashes": [digest(item[3]) for item in plans]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("disable", "enable"))
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = gate(args.mode, args.apply)
    except GateError as exc:
        result = {"status": "BLOCKED", "reason": str(exc)}
    except Exception:
        result = {"status": "BLOCKED", "reason": "UNEXPECTED_FAILURE"}
    sys.stdout.write(json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n")
    return 0 if result["status"] != "BLOCKED" else 1


if __name__ == "__main__":
    sys.exit(main())
