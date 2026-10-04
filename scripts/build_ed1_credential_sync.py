"""Create a private field script from current approved vault JSON on stdin.

Never print the secret or write it inside a repository/public web directory.
The exporter must freeze/check the current approved identity before delivery.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / 'scripts/ed1_v2_sync_mqtt_credential.py'
GATEWAY = '365aab14-1781-4dfe-9a8a-ea06abe81923'
NODE = 'pending-node-0a2ba766c9fb4a97f72cf1af'
CURRENT_SHA256 = 'c4eb80bb215923ec4cf3a4128c401dbaa42a887edf40f4b873f047f19b6b13d3'
FILENAME = '永兴V2-同步当前MQTT凭据-私有.py'

def build(payload, output):
    if (payload.get('gateway_id') != GATEWAY or payload.get('node_id') != NODE
            or payload.get('credential_version') != 2 or payload.get('status') != 'ACTIVE'
            or payload.get('sync_status') != 'SYNCED' or payload.get('approval_status') != 'APPLIED'):
        raise ValueError('CURRENT_APPROVED_IDENTITY_REQUIRED')
    expires = datetime.fromisoformat(payload['expires_at'])
    if expires.tzinfo is None or expires <= datetime.now(timezone.utc):
        raise ValueError('CURRENT_IDENTITY_EXPIRED')
    secret = payload.get('credential')
    if not isinstance(secret, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', secret) or hashlib.sha256(secret.encode()).hexdigest() != CURRENT_SHA256:
        raise ValueError('CURRENT_CREDENTIAL_MISMATCH')
    values = {'UID_SHA256': payload.get('hardware_uid_sha256'),
              'USERNAME_SHA256': payload.get('username_sha256'),
              'CLIENT_ID_SHA256': payload.get('client_id_sha256'),
              'CURRENT_PASSWORD': secret}
    for name, value in values.items():
        if name != 'CURRENT_PASSWORD' and (not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value)):
            raise ValueError('PRIVATE_TARGET_HASH_INVALID')
    source = TEMPLATE.read_text()
    for name, value in values.items():
        marker = '__INJECT_' + name + '__'
        if source.count(marker) != 1:
            raise ValueError('PUBLIC_TEMPLATE_INVALID')
        source = source.replace(marker, value)
    # Enforce the frozen approved digest in the device copy as well.
    source = re.sub(r"(?m)^CURRENT_PASSWORD_SHA256 = '[0-9a-f]{64}'$", "CURRENT_PASSWORD_SHA256 = " + repr(CURRENT_SHA256), source)
    compile(source, FILENAME, 'exec')
    output = Path(output)
    parent = output.parent.resolve()
    if parent == ROOT or ROOT in parent.parents or any((directory / '.git').exists() for directory in (parent, *parent.parents)):
        raise ValueError('PRIVATE_OUTPUT_MUST_BE_OUTSIDE_REPOSITORY')
    output.mkdir(mode=0o700, parents=False, exist_ok=True)
    item = output.lstat()
    if not stat.S_ISDIR(item.st_mode) or item.st_uid != os.geteuid() or item.st_mode & 0o077:
        raise ValueError('PRIVATE_OUTPUT_DIRECTORY_INVALID')
    filename = output / FILENAME
    fd = os.open(filename, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(source.encode())
        stream.flush()
        os.fsync(stream.fileno())
    print('PRIVATE_SCRIPT_READY', filename)
    print('APPROVED_CREDENTIAL_VERSION', payload['credential_version'])
    print('CURRENT_CREDENTIAL_SHA256', CURRENT_SHA256)
    print('DO_NOT_PUBLISH_OR_SEND_SCRIPT_CONTENT')
    return filename

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output-directory', required=True)
    args = parser.parse_args()
    raw = sys.stdin.buffer.read(8193)
    if len(raw) > 8192:
        raise ValueError('PRIVATE_INPUT_TOO_LARGE')
    build(json.loads(raw), args.output_directory)

if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print('PRIVATE_BUILD_STOPPED', type(error).__name__)
        sys.exit(1)
