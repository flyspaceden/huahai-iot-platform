"""Add only four reviewed MQTT management routes, preserving other routes."""
import argparse
import fcntl
import hashlib
import os
from pathlib import Path
import shutil
import subprocess

MARKER = 'map "$request_method:$uri" $huahai_admin_route_allowed {'
ROUTES = (
    '    "~^GET:/api/iot/admin/v1/mqtt/stations/[A-Za-z0-9_.:-]{1,128}$" 1;',
    '    "~^POST:/api/iot/admin/v1/mqtt/requests$" 1;',
    '    "~^POST:/api/iot/admin/v1/mqtt/requests/[A-Za-z0-9_.:-]{1,128}/review$" 1;',
    '    "~^POST:/api/iot/admin/v1/mqtt/requests/[A-Za-z0-9_.:-]{1,128}/cancel$" 1;',
)


def patch(text):
    if text.count(MARKER) != 1 or 'default 0;' not in text:
        raise ValueError('route map baseline mismatch')
    if '/mqtt/' in text:
        if all(line in text for line in ROUTES): return text
        raise ValueError('existing MQTT rules require review')
    return text.replace(MARKER, MARKER + '\n' + '\n'.join(ROUTES), 1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('target', type=Path)
    parser.add_argument('backup', type=Path)
    parser.add_argument('--nginx', required=True)
    args = parser.parse_args()
    assert os.geteuid() == 0 and not args.target.is_symlink()
    lock = os.open('/run/huahai-aquaculture-release.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    old = args.target.read_text()
    new = patch(old)
    if old == new:
        print('MQTT_ROUTES_ALREADY_PRESENT')
        return
    assert not args.backup.exists()
    args.backup.mkdir(mode=0o700)
    saved = args.backup / 'route-map-before.conf'
    shutil.copy2(args.target, saved)
    info = args.target.stat()
    tmp = args.target.with_name(args.target.name + '.mqtt-new')
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as out:
        out.write(new); out.flush(); os.fsync(out.fileno())
    os.chmod(tmp, info.st_mode & 0o777)
    os.chown(tmp, info.st_uid, info.st_gid)
    os.replace(tmp, args.target)
    try:
        subprocess.run([args.nginx, '-t'], check=True, capture_output=True, timeout=15)
        subprocess.run([args.nginx, '-s', 'reload'], check=True, capture_output=True, timeout=15)
    except Exception:
        shutil.copy2(saved, args.target)
        subprocess.run([args.nginx, '-t'], check=True, capture_output=True, timeout=15)
        subprocess.run([args.nginx, '-s', 'reload'], check=True, capture_output=True, timeout=15)
        raise
    print('MQTT_ROUTES_ADDED', hashlib.sha256(new.encode()).hexdigest())


if __name__ == '__main__': main()
