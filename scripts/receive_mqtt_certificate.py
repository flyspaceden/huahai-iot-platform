"""Fixed-operation SSH receiver. No remote paths, commands or trust roots accepted."""

from __future__ import annotations

import base64
import json
import os
import stat
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, "/opt/huahai-mqtt-certificate")  # Root-owned installation; supports python -I.
from mqtt_certificate_broker import BrokerTLSOperations  # noqa: E402
from mqtt_certificate_rotation import CertificateRotation, FailClosedRotationError  # noqa: E402
from validate_mqtt_certificate import validate_certificate  # noqa: E402

HOSTNAME = "iot-admin.huahainongke.com"
CONFIG = Path("/etc/huahai-mqtt/certificate-receiver.json")
ROOT = Path("/data/huahai-mqtt/certificates")
TRUST = Path("/etc/ssl/certs/ca-certificates.crt")
STAGING = Path("/var/lib/huahai-mqtt-certificate-receiver")
MAX_PACKET = 450_000


def no_duplicates(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("DUPLICATE_FIELD")
        value[key] = item
    return value


def decode_packet(raw):
    if len(raw) > MAX_PACKET:
        raise ValueError("PACKET_TOO_LARGE")
    value = json.loads(raw, object_pairs_hook=no_duplicates)
    if (
        not isinstance(value, dict)
        or set(value) != {"version", "hostname", "certificate", "private_key"}
        or type(value["version"]) is not int
        or value["version"] != 1
        or value["hostname"] != HOSTNAME
    ):
        raise ValueError("INVALID_PACKET")
    decoded = []
    for name, limit in (("certificate", 256 * 1024), ("private_key", 64 * 1024)):
        if not isinstance(value[name], str):
            raise ValueError("INVALID_CONTENT")
        item = base64.b64decode(value[name], validate=True)
        if not item or len(item) > limit:
            raise ValueError("INVALID_CONTENT_SIZE")
        decoded.append(item)
    return tuple(decoded)


def load_config():
    fd = os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_size > 4096
        ):
            raise ValueError("UNSAFE_LOCAL_CONFIGURATION")
        value = json.loads(stream.read(4097), object_pairs_hook=no_duplicates)
    if set(value) != {"broker_uid", "broker_gid"} or any(
        type(v) is not int or v <= 0 for v in value.values()
    ):
        raise ValueError("INVALID_LOCAL_CONFIGURATION")
    return value


def receive(raw, config):
    certificate, key = decode_packet(raw)
    STAGING.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = STAGING.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError("UNSAFE_RECEIVER_STAGING")
    # Only fixed temporary filenames exist; remote payload cannot pick a path.
    with tempfile.TemporaryDirectory(prefix="delivery-", dir=STAGING) as directory:
        cert_path, key_path = Path(directory) / "fullchain.pem", Path(directory) / "privkey.pem"
        for path, contents in ((cert_path, certificate), (key_path, key)):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(contents)
                stream.flush()
                os.fsync(stream.fileno())
        metadata = validate_certificate(cert_path, key_path, TRUST, HOSTNAME)
        operations = BrokerTLSOperations(
            "huahai-mqtt-broker",
            ROOT,
            TRUST,
            HOSTNAME,
            "172.17.228.115",
            8883,
            config["broker_uid"],
            config["broker_gid"],
        )
        rotation = CertificateRotation(
            ROOT,
            TRUST,
            HOSTNAME,
            operations.reload,
            operations.probe,
            broker_uid=config["broker_uid"],
            broker_gid=config["broker_gid"],
        )
        # Pending reconciliation is explicit; blocked states never silently reset.
        try:
            # Do not let an old/near-expiry stable certificate prevent installing
            # the newly validated renewal. Pending transitions still reconcile.
            rotation.recover(pending_only=True)
            result = rotation.install(cert_path, key_path)
        except Exception as exc:
            unsafe = isinstance(exc, FailClosedRotationError)
            try:
                state = rotation._load_state()
                unsafe = unsafe or bool(state and state.get("phase", "").startswith("BLOCKED"))
            except Exception:
                unsafe = True
            if unsafe:
                operations.stop()
            raise
        if result["status"] != "VERIFIED":
            raise ValueError("UNVERIFIED_UPDATE")
        return {"status": "VERIFIED", "fingerprint_sha256": metadata["fingerprint_sha256"]}


def main():
    try:
        if len(sys.argv) != 1 or os.geteuid() != 0 or os.getenv("SSH_ORIGINAL_COMMAND", ""):
            raise ValueError("FIXED_OPERATION_REQUIRED")
        config = load_config()
        result = receive(sys.stdin.buffer.read(MAX_PACKET + 1), config)
        print(json.dumps(result))
        return 0
    except Exception:
        # No exception repr, payload, filename or child stderr enters SSH output.
        print(json.dumps({"status": "FAILED", "reason": "CERTIFICATE_DELIVERY_FAILED"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
