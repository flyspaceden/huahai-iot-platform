"""Real certificate validation plus injected reload/probe/crash failures."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_mqtt_certificate_validation import HOST
from test_mqtt_certificate_validation import issuer as issuer  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from mqtt_certificate_rotation import (  # noqa: E402
    CertificateRotation,
    FailClosedRotationError,
    RotationError,
)


class Listener:
    def __init__(self, root):
        self.root, self.served, self.failures, self.crash = root, None, 0, False

    def reload(self):
        if self.crash:
            self.crash = False
            raise SystemExit("injected process interruption")
        if self.failures:
            self.failures -= 1
            raise RuntimeError("injected reload failure")
        result = subprocess.run(
            [
                "openssl",
                "x509",
                "-in",
                str(self.root / "current/fullchain.pem"),
                "-noout",
                "-fingerprint",
                "-sha256",
            ],
            check=True,
            capture_output=True,
        )
        self.served = result.stdout.decode().strip().split("=", 1)[1]

    def probe(self):
        return self.served


def engine(tmp_path, ca):
    root = tmp_path / "rotation"
    listener = Listener(root)
    return CertificateRotation(root, ca, HOST, listener.reload, listener.probe), listener


def state(rotation):
    return json.loads((rotation.root / "state.json").read_text())


def test_receiver_umask_preserves_authorized_group_traverse(issuer, tmp_path):
    cert, key, ca = issuer(days=30)
    previous = os.umask(0o077)
    try:
        rotation, _ = engine(tmp_path, ca)
        rotation.install(cert, key)
    finally:
        os.umask(previous)
    for directory in (rotation.root, rotation.generations, (rotation.root / 'current').resolve()):
        assert directory.stat().st_mode & 0o777 == 0o750
        assert directory.stat().st_gid == os.getegid()
    assert (rotation.root / 'current/privkey.pem').stat().st_mode & 0o777 == 0o400


@pytest.mark.parametrize('mode', [0o770, 0o777, 0o755])
def test_unsafe_directory_not_repaired(tmp_path, mode):
    root = tmp_path / 'unsafe'
    root.mkdir()
    root.chmod(mode)
    with pytest.raises(RotationError, match='UNSAFE_CERTIFICATE_DIRECTORY'):
        CertificateRotation(root, tmp_path / 'ca', HOST, lambda: None, lambda: None)
    assert root.stat().st_mode & 0o777 == mode


def test_verified_rotation_idempotency_and_downgrade(issuer, tmp_path):
    cert, key, ca = issuer(days=30)
    rotation, listener = engine(tmp_path, ca)
    first = rotation.install(cert, key)
    assert first["status"] == "VERIFIED"
    assert rotation.install(cert, key) == first
    assert len(list(rotation.generations.iterdir())) == 1
    new_cert, new_key, _ = issuer(days=60)
    second = rotation.install(new_cert, new_key)
    assert second["generation"] != first["generation"]
    assert state(rotation)["phase"] == "VERIFIED"
    assert (rotation.root / "current/privkey.pem").stat().st_mode & 0o777 == 0o400
    with pytest.raises(RotationError, match="DOWNGRADE"):
        rotation.install(cert, key)
    assert rotation._current() == second["generation"]
    assert listener.served == rotation._metadata(second["generation"])["fingerprint_sha256"]


def test_reload_failure_rolls_back_and_is_not_reported_success(issuer, tmp_path):
    cert, key, ca = issuer()
    rotation, listener = engine(tmp_path, ca)
    first = rotation.install(cert, key)
    new_cert, new_key, _ = issuer(days=60)
    listener.failures = 1
    with pytest.raises(RotationError, match="UPDATE_FAILED"):
        rotation.install(new_cert, new_key)
    assert state(rotation)["phase"] == "ROLLED_BACK"
    assert rotation._current() == first["generation"]
    assert listener.served == rotation._metadata(first["generation"])["fingerprint_sha256"]
    assert rotation.install(new_cert, new_key)["status"] == "VERIFIED"


def test_process_crash_keeps_pending_and_requires_recovery(issuer, tmp_path):
    cert, key, ca = issuer()
    rotation, listener = engine(tmp_path, ca)
    listener.crash = True
    with pytest.raises(SystemExit):
        rotation.install(cert, key)
    assert state(rotation)["phase"] == "PENDING"
    with pytest.raises(RotationError, match="RECOVER_PENDING"):
        rotation.install(cert, key)
    assert rotation.recover()["status"] == "VERIFIED"
    assert rotation.recover()["status"] == "IDLE"


def test_hourly_identical_delivery_probes_without_unnecessary_reload(issuer, tmp_path):
    cert, key, ca = issuer()
    rotation, listener = engine(tmp_path, ca)
    first = rotation.install(cert, key)
    listener.failures = 1
    assert rotation.install(cert, key) == first
    assert listener.failures == 1


@pytest.mark.parametrize("first_install", [True, False])
def test_no_baseline_or_failed_rollback_blocks_further_changes(issuer, tmp_path, first_install):
    cert, key, ca = issuer()
    rotation, listener = engine(tmp_path, ca)
    if not first_install:
        rotation.install(cert, key)
        cert, key, _ = issuer(days=60)
    listener.failures = 2
    with pytest.raises(RotationError):
        rotation.install(cert, key)
    assert state(rotation)["phase"] == (
        "BLOCKED_FIRST_INSTALL" if first_install else "BLOCKED_ROLLBACK_FAILED"
    )
    with pytest.raises(RotationError, match="OPERATOR_RECOVERY_REQUIRED"):
        rotation.recover()


def test_invalid_certificate_never_published_and_lock_is_exclusive(issuer, tmp_path):
    cert, key, ca = issuer(hostname="wrong.example.test")
    rotation, _ = engine(tmp_path, ca)
    with pytest.raises(ValueError):
        rotation.install(cert, key)
    assert rotation._current() is None
    assert not list(rotation.generations.iterdir())
    assert not list(rotation.root.glob(".staging-*"))
    with rotation._locked(), pytest.raises(RotationError, match="BUSY"):
        rotation.install(cert, key)


def test_untrusted_current_link_rejected(issuer, tmp_path):
    _, _, ca = issuer()
    rotation, _ = engine(tmp_path, ca)
    os.symlink("../outside", rotation.root / "current")
    with pytest.raises(RotationError, match="UNSAFE_CURRENT_TARGET"):
        rotation._current()


@pytest.mark.parametrize(
    "bad", [[], {"phase": "VERIFIED"}, {"phase": "UNKNOWN", "target": "a" * 64, "previous": None}]
)
def test_state_schema_rejected_before_recovery(issuer, tmp_path, bad):
    _, _, ca = issuer()
    rotation, _ = engine(tmp_path, ca)
    path = rotation.root / "state.json"
    path.write_text(json.dumps(bad))
    path.chmod(0o600)
    with pytest.raises(RotationError, match="INVALID_CERTIFICATE_STATE"):
        rotation.recover()


def test_stable_recovery_checks_actual_listener_and_reloads_drift(issuer, tmp_path):
    cert, key, ca = issuer()
    rotation, listener = engine(tmp_path, ca)
    rotation.install(cert, key)
    listener.served = "0" * 64
    assert rotation.recover()["status"] == "VERIFIED"
    assert rotation.recover()["status"] == "IDLE"


@pytest.mark.parametrize("damage", ["contents", "key-permissions"])
def test_existing_generation_is_revalidated_before_switch(issuer, tmp_path, damage):
    cert, key, ca = issuer()
    rotation, listener = engine(tmp_path, ca)
    first = rotation.install(cert, key)
    old_state = state(rotation)
    if damage == "contents":
        path = rotation.root / "current/fullchain.pem"
        path.chmod(0o600)
        path.write_bytes(path.read_bytes() + b"corrupt")
    else:
        (rotation.root / "current/privkey.pem").chmod(0o644)
    listener.failures = 1  # Must not be consumed by any reload.
    with pytest.raises((ValueError, RotationError)):
        rotation.install(cert, key)
    assert listener.failures == 1
    assert state(rotation) == old_state
    assert rotation._current() == first["generation"]


def test_reload_waits_for_new_handshake_fingerprint(issuer, tmp_path):
    cert, key, ca = issuer()
    rotation, listener = engine(tmp_path, ca)
    rotation.install(cert, key)
    old = listener.served
    calls = []

    def delayed_probe():
        calls.append(1)
        return old if len(calls) < 3 else listener.probe()

    rotation.probe = delayed_probe
    cert, key, _ = issuer(days=60)
    assert rotation.install(cert, key)["status"] == "VERIFIED"
    assert len(calls) == 3


def test_failed_rollback_signals_stop_even_when_state_disk_fails(issuer, tmp_path):
    cert, key, ca = issuer()
    rotation, listener = engine(tmp_path, ca)
    rotation.install(cert, key)
    cert, key, _ = issuer(days=60)
    original = rotation._state

    def broken_state(value):
        if value["phase"].startswith("BLOCKED"):
            raise OSError("state disk full")
        original(value)

    rotation._state = broken_state
    listener.failures = 2
    with pytest.raises(FailClosedRotationError, match="ROLLBACK_FAILED"):
        rotation.install(cert, key)
    assert state(rotation)["phase"] == "PENDING"
