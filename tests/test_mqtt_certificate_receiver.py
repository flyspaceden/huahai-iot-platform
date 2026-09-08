import base64
import io
import json
import os
import sys
from pathlib import Path

import pytest
from test_mqtt_certificate_validation import issuer as issuer  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import receive_mqtt_certificate as receiver  # noqa: E402
from mqtt_certificate_rotation import FailClosedRotationError  # noqa: E402


def packet(certificate=b"cert", key=b"key"):
    return {
        "version": 1,
        "hostname": receiver.HOSTNAME,
        "certificate": base64.b64encode(certificate).decode(),
        "private_key": base64.b64encode(key).decode(),
    }


@pytest.mark.parametrize(
    "change",
    [
        {"hostname": "evil.test"},
        {"version": True},
        {"version": 2},
        {"path": "/root"},
        {"command": "sh"},
        {"private_key": "!!"},
        {"certificate": None},
    ],
)
def test_input_cannot_select_remote_paths_or_commands(change):
    with pytest.raises((ValueError, TypeError)):
        receiver.decode_packet(json.dumps(packet() | change).encode())


def test_duplicate_and_oversize_rejected():
    with pytest.raises(ValueError, match="DUPLICATE"):
        receiver.decode_packet(b'{"version":1,"version":1}')
    with pytest.raises(ValueError, match="TOO_LARGE"):
        receiver.decode_packet(b"x" * (receiver.MAX_PACKET + 1))


def setup_receiver(monkeypatch, tmp_path, ca):
    monkeypatch.setattr(receiver, "STAGING", tmp_path / "receiver-staging")
    monkeypatch.setattr(receiver, "ROOT", tmp_path / "certificates")
    monkeypatch.setattr(receiver, "TRUST", ca)


def test_validated_packet_installs_without_private_reply(issuer, tmp_path, monkeypatch):
    cert, key, ca = issuer(hostname=receiver.HOSTNAME)
    setup_receiver(monkeypatch, tmp_path, ca)

    class Operations:
        def __init__(self, *_):
            pass

        def reload(self):
            pass

        def probe(self):
            return json.loads((receiver.ROOT / "current/metadata.json").read_text())["fingerprint_sha256"]

    monkeypatch.setattr(receiver, "BrokerTLSOperations", Operations)
    result = receiver.receive(
        json.dumps(packet(cert.read_bytes(), key.read_bytes())).encode(),
        {"broker_uid": os.getuid(), "broker_gid": os.getgid()},
    )
    assert set(result) == {"status", "fingerprint_sha256"} and result["status"] == "VERIFIED"
    assert not list(receiver.STAGING.iterdir())


@pytest.mark.parametrize("state_broken", [False, True])
def test_failclosed_does_not_depend_on_successful_state_write(issuer, tmp_path, monkeypatch, state_broken):
    cert, key, ca = issuer(hostname=receiver.HOSTNAME)
    setup_receiver(monkeypatch, tmp_path, ca)
    stopped = []

    class Operations:
        def __init__(self, *_):
            pass

        def reload(self):
            pass

        def probe(self):
            pass

        def stop(self):
            stopped.append(True)

    class Rotation:
        def __init__(self, *_, **__):
            pass

        def recover(self, **kwargs):
            assert kwargs == {"pending_only": True}

        def install(self, *_):
            raise FailClosedRotationError("CERTIFICATE_ROLLBACK_FAILED")

        def _load_state(self):
            if state_broken:
                raise OSError("unreadable state disk")
            return {"phase": "PENDING"}  # BLOCKED was never persisted.

    monkeypatch.setattr(receiver, "BrokerTLSOperations", Operations)
    monkeypatch.setattr(receiver, "CertificateRotation", Rotation)
    with pytest.raises(FailClosedRotationError):
        receiver.receive(
            json.dumps(packet(cert.read_bytes(), key.read_bytes())).encode(),
            {"broker_uid": os.getuid(), "broker_gid": os.getgid()},
        )
    assert stopped == [True]


def test_main_never_prints_exception_or_payload(monkeypatch, capsys):
    monkeypatch.setattr(receiver.os, "geteuid", lambda: 0)
    monkeypatch.setattr(sys, "argv", ["receive_mqtt_certificate.py"])
    monkeypatch.setattr(sys, "stdin", type("Stream", (), {"buffer": io.BytesIO(b"private-data")})())
    monkeypatch.setattr(receiver, "load_config", lambda: {})

    def broken(*_):
        raise RuntimeError("private-data must not escape")

    monkeypatch.setattr(receiver, "receive", broken)
    assert receiver.main() == 1
    output = capsys.readouterr()
    assert "private-data" not in output.out + output.err
    assert json.loads(output.out)["status"] == "FAILED"
