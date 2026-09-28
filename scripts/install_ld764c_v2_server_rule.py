"""Install only the reviewed LD764C V2 proof validator, with a full old-file backup."""

import argparse
import fcntl
import hashlib
import json
import os
import stat
import sys
from pathlib import Path


TARGET = Path("/opt/huahai-iot-platform/src/huahai_iot/sensor_address_maintenance.py")
SOURCE = Path("/data/releases/huahai-ld764c-v2-20260928/sensor_address_maintenance.py")
BACKUP = Path("/data/backups/huahai-ld764c-v2-20260928/sensor_address_maintenance.py")
LOCK = Path("/run/huahai-aquaculture-release.lock")
OLD_SHA256 = "aaefefd580bb9971d582eb82dd4767c523a5e34bd7e75d3091cbc1ecdcfb1a12"
NEW_SHA256 = "0b763e8ec9627e372e08ef66b386772517295b1cac2ec6d8ef78cab9f349a650"


class ReleaseError(Exception):
    pass


def _read(path, expected):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ReleaseError("FILE_NOT_REGULAR")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ReleaseError("FILE_SHA256_MISMATCH")
    return raw, info


def _sync_directory(path):
    descriptor = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def install(apply=False):
    source, _ = _read(SOURCE, NEW_SHA256)
    compile(source, str(SOURCE), "exec")
    old, info = _read(TARGET, OLD_SHA256)
    if BACKUP.exists() or BACKUP.is_symlink():
        raise ReleaseError("BACKUP_ALREADY_EXISTS")
    if not BACKUP.parent.is_dir() or BACKUP.parent.is_symlink():
        raise ReleaseError("BACKUP_DIRECTORY_INVALID")
    if not apply:
        return {"status": "DRY_RUN_OK", "old_sha256": OLD_SHA256,
                "new_sha256": NEW_SHA256}
    if os.geteuid() != 0:
        raise ReleaseError("ROOT_REQUIRED")
    lock = os.open(str(LOCK), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(lock).st_mode) or os.fstat(lock).st_nlink != 1:
            raise ReleaseError("LOCK_INVALID")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _read(TARGET, OLD_SHA256)
        descriptor = os.open(str(BACKUP), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(old)
            stream.flush()
            os.fsync(stream.fileno())
        _read(BACKUP, OLD_SHA256)
        _sync_directory(BACKUP.parent)
        temp = TARGET.with_name(TARGET.name + ".ld764c-v2.tmp")
        descriptor = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(source)
            stream.flush()
            os.fsync(stream.fileno())
        os.chown(str(temp), info.st_uid, info.st_gid)
        os.chmod(str(temp), stat.S_IMODE(info.st_mode))
        _read(TARGET, OLD_SHA256)
        os.replace(str(temp), str(TARGET))
        _sync_directory(TARGET.parent)
        _read(TARGET, NEW_SHA256)
        return {"status": "APPLIED", "old_sha256": OLD_SHA256,
                "new_sha256": NEW_SHA256}
    finally:
        os.close(lock)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = install(args.apply)
    except ReleaseError as exc:
        result = {"status": "BLOCKED", "reason": str(exc)}
    except Exception:
        result = {"status": "BLOCKED", "reason": "UNEXPECTED_FAILURE"}
    sys.stdout.write(json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n")
    return 0 if result["status"] != "BLOCKED" else 1


if __name__ == "__main__":
    sys.exit(main())
