"""Periodic IoT-side fingerprint/expiry check, independent of new deliveries."""

import fcntl
import json
import os
import stat
import sys
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, "/opt/huahai-mqtt-certificate")
from mqtt_certificate_broker import BrokerTLSOperations  # noqa: E402
from mqtt_certificate_rotation import CertificateRotation, FailClosedRotationError  # noqa: E402
from receive_mqtt_certificate import HOSTNAME, ROOT, TRUST, load_config  # noqa: E402

LOCK_FILE = Path("/run/huahai-mqtt-certificate-receiver.lock")


class CheckDeferred(RuntimeError):
    pass


@contextmanager
def global_lock():
    fd = os.open(LOCK_FILE, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ValueError("UNSAFE_CHECK_LOCK")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CheckDeferred() from None
        yield
    finally:
        os.close(fd)


def check():
    config = load_config()
    ops = BrokerTLSOperations(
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
        ops.reload,
        ops.probe,
        broker_uid=config["broker_uid"],
        broker_gid=config["broker_gid"],
    )
    try:
        try:
            state = rotation._load_state()
        except Exception:
            raise FailClosedRotationError("CERTIFICATE_STATE_UNREADABLE") from None
        if state is None or state.get("phase", "").startswith("BLOCKED"):
            raise FailClosedRotationError("CERTIFICATE_NOT_VERIFIED")
        rotation.recover()
        return {"status": "VERIFIED", "fingerprint_sha256": ops.probe()}
    except FailClosedRotationError:
        ops.stop()
        raise
    except Exception:
        # Near-expiry (but still trusted) warns without needless interruption.
        # Invalid/expired or unprovable actual TLS must fail closed.
        try:
            ops.probe()
        except Exception:
            ops.stop()
        raise


def main():
    try:
        if os.geteuid() != 0:
            raise ValueError("ROOT_REQUIRED")
        with global_lock():
            print(json.dumps(check()))
        return 0
    except CheckDeferred:
        print(json.dumps({"status": "DEFERRED", "reason": "CERTIFICATE_UPDATE_IN_PROGRESS"}))
        return 0
    except Exception:
        print(json.dumps({"status": "FAILED", "reason": "CERTIFICATE_HEALTH_CHECK_FAILED"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
