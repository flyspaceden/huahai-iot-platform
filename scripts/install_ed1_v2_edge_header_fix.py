"""Deduplicate nosniff only on ED1 authenticated downloads at the website edge.

Run on the website ECS as root with --dry-run, then --apply. The origin keeps
its own nosniff header for private callers; the edge hides that upstream copy
and sends its server-level nosniff header to the ED1 client.
"""

import fcntl
import hashlib
import os
import stat
import subprocess
import sys
from pathlib import Path

TARGET = Path("/www/server/panel/vhost/nginx/iot-admin.huahainongke.com.conf")
BACKUP_DIR = Path("/var/backups/huahai-v2-header-dedup-20260924")
LOCK = Path("/run/huahai-v2-header-dedup.lock")
NGINX = "/www/server/nginx/sbin/nginx"
EXPECTED_SHA256 = "d7b937ec389a2520ab0881382fa21cc0b2305ed0d315839ab7d3a5cc920ec307"
CONTROL_MARKER = 'location ~ "^/api/iot/control/v1/devices/'
UPSTREAM = "        proxy_pass http://172.17.228.115:18081;"
DIRECTIVE = "        proxy_hide_header X-Content-Type-Options;\n"


def digest(value):
    return hashlib.sha256(value).hexdigest()


def patched(raw):
    text = raw.decode("utf-8")
    if text.count(CONTROL_MARKER) != 1:
        raise ValueError("CONTROL_LOCATION_NOT_UNIQUE")
    start = text.index(CONTROL_MARKER)
    end = text.find("\n    }", start)
    if end < 0:
        raise ValueError("CONTROL_LOCATION_UNCLOSED")
    control = text[start:end]
    if control.count(UPSTREAM) != 1 or "proxy_hide_header" in control:
        raise ValueError("CONTROL_LOCATION_CHANGED")
    if text[:start].count('add_header X-Content-Type-Options "nosniff" always;') != 1:
        raise ValueError("EDGE_NOSNIFF_MISSING")
    if "access_log off;" not in control or "chunked_transfer_encoding off;" not in control:
        raise ValueError("DOWNLOAD_BOUNDARY_CHANGED")
    replacement = control.replace(UPSTREAM, DIRECTIVE + UPSTREAM, 1)
    result = text[:start] + replacement + text[end:]
    if result.replace(DIRECTIVE, "", 1) != text:
        raise ValueError("UNEXPECTED_PATCH_DELTA")
    return result.encode("utf-8")


def validated_target():
    info = TARGET.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("TARGET_NOT_REGULAR")
    raw = TARGET.read_bytes()
    if digest(raw) != EXPECTED_SHA256:
        raise ValueError("LIVE_SHA_CHANGED")
    candidate = patched(raw)
    return raw, candidate, info


def write_new(path, data, info):
    descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, stat.S_IMODE(info.st_mode))
    try:
        os.fchown(descriptor, info.st_uid, info.st_gid)
        with os.fdopen(descriptor, "wb") as stream:
            descriptor = -1
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def check_nginx():
    return subprocess.call([NGINX, "-t"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0


def reload_nginx():
    return subprocess.call([NGINX, "-s", "reload"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0


def main(argv):
    if argv not in (("--dry-run",), ("--apply",)):
        raise ValueError("USE_DRY_RUN_OR_APPLY")
    if os.geteuid() != 0:
        raise ValueError("ROOT_REQUIRED")
    if argv == ("--dry-run",):
        _, candidate, _ = validated_target()
        if not check_nginx():
            raise ValueError("NGINX_PRECHECK_FAILED")
        print("DRY_RUN_READY", digest(candidate))
        return 0
    lock_fd = os.open(str(LOCK), os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        original, candidate, info = validated_target()
        next_path = TARGET.with_name(TARGET.name + ".v2-header-next")
        rollback_path = TARGET.with_name(TARGET.name + ".v2-header-rollback")
        if not check_nginx() or BACKUP_DIR.exists() or next_path.exists() or rollback_path.exists():
            raise ValueError("PRECHECK_FAILED_OR_BACKUP_EXISTS")
        os.mkdir(str(BACKUP_DIR), 0o700)
        backup = BACKUP_DIR / TARGET.name
        write_new(backup, original, info)
        write_new(next_path, candidate, info)
        os.replace(str(next_path), str(TARGET))
        if not check_nginx() or not reload_nginx():
            write_new(rollback_path, original, info)
            os.replace(str(rollback_path), str(TARGET))
            if not check_nginx() or not reload_nginx():
                raise RuntimeError("ROLLBACK_FAILED_OPERATOR_ACTION_REQUIRED")
            raise RuntimeError("PATCH_REJECTED_ROLLED_BACK")
        if digest(TARGET.read_bytes()) != digest(candidate):
            raise RuntimeError("POST_APPLY_HASH_MISMATCH")
        print("EDGE_HEADER_DEDUP_APPLIED", digest(candidate), "BACKUP", str(backup))
        return 0
    finally:
        os.close(lock_fd)


if __name__ == "__main__":
    raise SystemExit(main(tuple(sys.argv[1:])))
