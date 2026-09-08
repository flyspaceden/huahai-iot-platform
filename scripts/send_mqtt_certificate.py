#!/usr/bin/env python3
# ruff: noqa: UP022
"""Python 3.6 compatible fixed-host certificate sender.

Checks local lineage, permissions and key match only. Complete SAN, chain and
validity validation is performed by the receiver before its VERIFIED reply.
"""

import argparse
import base64
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
from contextlib import contextmanager
from pathlib import Path

HOSTNAME = "iot-admin.huahainongke.com"
LIVE_DIR = Path("/etc/letsencrypt/live") / HOSTNAME
ARCHIVE_DIR = Path("/etc/letsencrypt/archive") / HOSTNAME
SSH_CONFIG = Path("/etc/huahai-mqtt/cert-sync-ssh.conf")
SSH_ALIAS = "huahai-mqtt-certificate-receiver"
LOCK_FILE = Path("/run/huahai-mqtt-certificate-sync.lock")
OWNER_UID = 0


class CertificateSyncError(RuntimeError):
    """Fixed non-secret error codes only."""


def _owned_regular(info, *, private=False):
    if not stat.S_ISREG(info.st_mode) or info.st_uid != OWNER_UID or info.st_nlink != 1:
        raise CertificateSyncError("UNSAFE_FILE_OWNERSHIP_OR_TYPE")
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o022 or (private and mode not in (0o400, 0o600)):
        raise CertificateSyncError("UNSAFE_FILE_PERMISSIONS")


def _read_source(name: str, limit: int, *, private=False) -> bytes:
    try:
        archive = ARCHIVE_DIR.resolve(strict=True)
        if archive != ARCHIVE_DIR.absolute():
            raise CertificateSyncError("CERTIFICATE_SOURCE_OUTSIDE_LINEAGE")
        source = (LIVE_DIR / name).resolve(strict=True)
        stem = name[:-4]
        if source.parent != archive or not re.fullmatch(stem + r"[0-9]+\.pem", source.name):
            raise CertificateSyncError("CERTIFICATE_SOURCE_OUTSIDE_LINEAGE")
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            _owned_regular(os.fstat(stream.fileno()), private=private)
            value = stream.read(limit + 1)
        if len(value) > limit:
            raise CertificateSyncError("CERTIFICATE_SOURCE_TOO_LARGE")
        return value
    except OSError:
        raise CertificateSyncError("CERTIFICATE_SOURCE_UNREADABLE") from None


@contextmanager
def _locked():
    try:
        fd = os.open(LOCK_FILE, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except OSError:
        raise CertificateSyncError("CERTIFICATE_SYNC_LOCK_UNAVAILABLE") from None
    try:
        _owned_regular(os.fstat(fd), private=True)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CertificateSyncError("CERTIFICATE_SYNC_BUSY") from None
        yield
    finally:
        os.close(fd)


def _fingerprint(value):
    if not isinstance(value, str):
        raise CertificateSyncError("INVALID_RECEIVER_REPLY")
    compact = value.replace(":", "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", compact):
        raise CertificateSyncError("INVALID_RECEIVER_REPLY")
    return compact


def _openssl(args, value):
    try:
        result = subprocess.run(
            ["openssl"] + args,
            input=value,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise CertificateSyncError("LOCAL_KEY_CHECK_UNAVAILABLE") from None
    if result.returncode:
        raise CertificateSyncError("LOCAL_KEY_CHECK_FAILED")
    return result.stdout


def _validate_key_pair(certificate, private_key):
    public_pem = _openssl(["x509", "-pubkey", "-noout"], certificate)
    public_der = _openssl(["pkey", "-pubin", "-outform", "DER"], public_pem)
    key_der = _openssl(["pkey", "-pubout", "-outform", "DER", "-passin", "pass:"], private_key)
    if not public_der or public_der != key_der:
        raise CertificateSyncError("LOCAL_CERTIFICATE_KEY_MISMATCH")
    leaf = _openssl(["x509", "-outform", "DER"], certificate)
    if not leaf:
        raise CertificateSyncError("LOCAL_KEY_CHECK_FAILED")
    return hashlib.sha256(leaf).hexdigest()


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise CertificateSyncError("INVALID_RECEIVER_REPLY")
        value[key] = item
    return value


def send_certificate():
    with _locked():
        try:
            if SSH_CONFIG.is_symlink():
                raise CertificateSyncError("UNSAFE_SSH_CONFIGURATION")
            _owned_regular(SSH_CONFIG.stat())
        except OSError:
            raise CertificateSyncError("UNSAFE_SSH_CONFIGURATION") from None
        certificate = _read_source("fullchain.pem", 256 * 1024)
        private_key = _read_source("privkey.pem", 64 * 1024, private=True)
        # Check the exact byte snapshot transmitted; no temporary private-key
        # files and no key contents in argv. This is not full chain validation.
        fingerprint = _validate_key_pair(certificate, private_key)
        payload = json.dumps(
            {
                "version": 1,
                "hostname": HOSTNAME,
                "certificate": base64.b64encode(certificate).decode("ascii"),
                "private_key": base64.b64encode(private_key).decode("ascii"),
            }
        ).encode("utf-8")
        try:
            result = subprocess.run(
                [
                    "ssh",
                    "-F",
                    str(SSH_CONFIG),
                    "-T",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "StrictHostKeyChecking=yes",
                    SSH_ALIAS,
                ],
                input=payload,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=150,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise CertificateSyncError("CERTIFICATE_TRANSPORT_UNAVAILABLE") from None
        if result.returncode:
            raise CertificateSyncError("CERTIFICATE_TRANSPORT_FAILED")
        try:
            if len(result.stdout) > 4096:
                raise CertificateSyncError("INVALID_RECEIVER_REPLY")
            reply = json.loads(result.stdout, object_pairs_hook=_unique_object)
            if not isinstance(reply, dict) or set(reply) != {"status", "fingerprint_sha256"}:
                raise CertificateSyncError("INVALID_RECEIVER_REPLY")
            if reply["status"] != "VERIFIED":
                raise CertificateSyncError("RECEIVER_NOT_VERIFIED")
            if _fingerprint(reply["fingerprint_sha256"]) != fingerprint:
                raise CertificateSyncError("RECEIVER_FINGERPRINT_MISMATCH")
        except (ValueError, UnicodeError):
            raise CertificateSyncError("INVALID_RECEIVER_REPLY") from None
        return {"status": "VERIFIED", "fingerprint_sha256": fingerprint}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    try:
        result = send_certificate()
    except CertificateSyncError as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    except OSError:
        print(json.dumps({"error": "LOCAL_CERTIFICATE_SYNC_IO_FAILED"}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
