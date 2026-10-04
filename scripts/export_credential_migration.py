"""Export an approved migration package to a private operator-controlled file.

No Broker changes, credential rotation, device writes, or secret console output.
Requires the existing provisioner database identity and both private vaults.
"""

import argparse
import hashlib
import json
import os
import re
import stat
from dataclasses import asdict
from pathlib import Path
from uuid import UUID

from huahai_iot.credential_migration import CredentialMigration
from huahai_iot.gateway_onboarding_service import control_key, private_json
from huahai_iot.mqtt_identity import Credential
from huahai_iot.runtime import postgres_connection_factory


class OperatorCredentialVault:
    """Read-only ownership bridge; root may read separate service-owned vaults."""

    def __init__(self, directory):
        self.directory = Path(directory)
        info = self.directory.lstat()
        if (
            not self.directory.is_absolute()
            or not stat.S_ISDIR(info.st_mode)
            or info.st_mode & 0o077
            or self.directory.resolve() != self.directory
            or (info.st_uid != os.geteuid() and os.geteuid() != 0)
        ):
            raise ValueError("PRIVATE_CREDENTIAL_DIRECTORY_REQUIRED")
        self.owner = info.st_uid

    def get_or_create(self, desired):
        data = asdict(desired)
        if desired.source_policy == "TEST_ONLY":
            data.pop("source_policy")
        binding = hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()
        path = self.directory / (str(desired.approval_id) + ".json")
        if path.lstat().st_uid != self.owner:
            raise ValueError("PRIVATE_CREDENTIAL_OWNER_MISMATCH")
        value = private_json(path)
        if value.get("binding") != binding or not re.fullmatch(
            r"[A-Za-z0-9_-]{43}", value.get("credential", "")
        ):
            raise ValueError("FROZEN_CREDENTIAL_BINDING_REQUIRED")
        return Credential(value["credential"])


class OperatorControlKeys:
    def __init__(self, directory):
        self.directory = directory

    def get_control_key(self, node):
        return bytes.fromhex(control_key(self.directory, node, create=False))


def export(migration, request, keys, output, *, supersedes_request_id=None):
    target = Path(output)
    if not target.is_absolute() or target.exists() or target.is_symlink():
        raise ValueError("PRIVATE_NEW_ABSOLUTE_PATH_REQUIRED")
    parent = target.parent
    info = parent.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
        or parent.resolve() != parent
    ):
        raise ValueError("PRIVATE_OWNED_DIRECTORY_REQUIRED")
    with migration.connect() as c:
        row = migration.get(c, request)
        if not row:
            raise ValueError("MIGRATION_NOT_FOUND")
    package = migration.package(
        request, keys.get_control_key(row["node_id"]), supersedes_request_id=supersedes_request_id
    )
    raw = json.dumps(package).encode()
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        directory_fd = os.open(parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return {"status": "PRIVATE_PACKAGE_EXPORTED", "request_id": str(request)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("dsn", "password-file", "credential-directory", "control-key-directory", "output"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--request-id", required=True, type=UUID)
    p.add_argument("--supersedes-request-id", type=UUID)
    a = p.parse_args()
    try:
        service = CredentialMigration(
            postgres_connection_factory(a.dsn, a.password_file),
            None,
            OperatorCredentialVault(a.credential_directory),
        )
        result = export(
            service,
            a.request_id,
            OperatorControlKeys(a.control_key_directory),
            a.output,
            supersedes_request_id=a.supersedes_request_id,
        )
        print(json.dumps(result))
        return 0
    except Exception:
        print('{"status":"PRIVATE_EXPORT_UNAVAILABLE"}')
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
