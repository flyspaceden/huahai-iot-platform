"""Only temporary fixture bytes are read; never access real certificate keys."""

import ast
import base64
import importlib
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def sender(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    module = importlib.import_module("send_mqtt_certificate")
    # Resolve pytest's /var path on macOS; test lineage itself must be canonical.
    tmp_path = tmp_path.resolve()
    archive, live = tmp_path / "archive", tmp_path / "live"
    archive.mkdir()
    live.mkdir()
    for stem, value in (("fullchain", b"FAKE-CERTIFICATE"), ("privkey", b"PRIVATE-TEST-SECRET")):
        target = archive / (stem + "1.pem")
        target.write_bytes(value)
        target.chmod(0o600)
        (live / (stem + ".pem")).symlink_to(target)
    config = tmp_path / "ssh.conf"
    config.write_text("Host huahai-mqtt-certificate-receiver\n")
    config.chmod(0o600)
    trust = tmp_path / "trusted.pem"
    trust.write_text("TRUSTED-TEST-CA")
    monkeypatch.setattr(module, "OWNER_UID", os.getuid())
    monkeypatch.setattr(module, "LIVE_DIR", live)
    monkeypatch.setattr(module, "ARCHIVE_DIR", archive)
    monkeypatch.setattr(module, "SSH_CONFIG", config)
    monkeypatch.setattr(module, "LOCK_FILE", tmp_path / "sync.lock")
    calls = []

    def validate(cert, key):
        assert cert == b"FAKE-CERTIFICATE"
        assert key == b"PRIVATE-TEST-SECRET"
        return "ab" * 32

    def ssh(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"status": "VERIFIED", "fingerprint_sha256": "ab" * 32}).encode(),
            stderr=b"",
        )

    monkeypatch.setattr(module, "_validate_key_pair", validate)
    monkeypatch.setattr(module.subprocess, "run", ssh)
    return module, trust, calls


def test_fixed_ssh_and_snapshot_protocol(sender):
    module, trust, calls = sender
    result = module.send_certificate()
    assert result["status"] == "VERIFIED"
    args, options = calls[0]
    assert args == [
        "ssh",
        "-F",
        str(module.SSH_CONFIG),
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "huahai-mqtt-certificate-receiver",
    ]
    assert options["timeout"] == 150
    assert options["stdout"] == subprocess.PIPE and options["stderr"] == subprocess.PIPE
    assert "shell" not in options
    payload = json.loads(options["input"])
    assert set(payload) == {"version", "hostname", "certificate", "private_key"}
    assert payload["version"] == 1 and payload["hostname"] == module.HOSTNAME
    assert base64.b64decode(payload["private_key"]) == b"PRIVATE-TEST-SECRET"
    assert base64.b64decode(payload["certificate"]) == b"FAKE-CERTIFICATE"
    assert "PRIVATE-TEST-SECRET" not in str(args)


@pytest.mark.parametrize(
    "reply",
    [
        b"not JSON PRIVATE-TEST-SECRET",
        b"[]",
        b'{"status":"VERIFIED"}',
        b'{"status":"ERROR","fingerprint_sha256":"aa"}',
        b'{"status":"ERROR","status":"VERIFIED","fingerprint_sha256":"aa"}',
        json.dumps({"status": "VERIFIED", "fingerprint_sha256": "cd" * 32}).encode(),
        json.dumps({"status": "VERIFIED", "fingerprint_sha256": "ab" * 32, "extra": 1}).encode(),
    ],
)
def test_bad_reply_never_echoed(sender, monkeypatch, capsys, reply):
    module, trust, _ = sender
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=0, stdout=reply, stderr=b"PRIVATE-TEST-SECRET"),
    )
    assert module.main([]) == 1
    output = capsys.readouterr()
    assert "PRIVATE-TEST-SECRET" not in output.out + output.err
    assert set(json.loads(output.out)) == {"error"}


@pytest.mark.parametrize("timeout", [True, False])
def test_transport_errors_are_fixed_reason(sender, monkeypatch, capsys, timeout):
    module, trust, _ = sender

    def fail(*args, **kwargs):
        if timeout:
            raise subprocess.TimeoutExpired("ssh", 150, output=b"PRIVATE-TEST-SECRET")
        return SimpleNamespace(returncode=255, stdout=b"PRIVATE-TEST-SECRET", stderr=b"PRIVATE-TEST-SECRET")

    monkeypatch.setattr(module.subprocess, "run", fail)
    assert module.main([]) == 1
    output = capsys.readouterr()
    assert "PRIVATE-TEST-SECRET" not in output.out + output.err
    assert "TRANSPORT" in output.out


def test_source_outside_fixed_lineage_rejected(sender, tmp_path):
    module, trust, calls = sender
    outside = tmp_path / "outside.pem"
    outside.write_text("must not read")
    (module.LIVE_DIR / "privkey.pem").unlink()
    (module.LIVE_DIR / "privkey.pem").symlink_to(outside)
    with pytest.raises(module.CertificateSyncError, match="OUTSIDE_LINEAGE"):
        module.send_certificate()
    assert not calls


@pytest.mark.parametrize("target", ["key", "config", "lock"])
def test_unsafe_modes_rejected(sender, target):
    module, trust, calls = sender
    path = {
        "key": module.ARCHIVE_DIR / "privkey1.pem",
        "config": module.SSH_CONFIG,
        "lock": module.LOCK_FILE,
    }[target]
    if not path.exists():
        path.write_text("")
    path.chmod(0o666)
    with pytest.raises(module.CertificateSyncError, match="UNSAFE_FILE_PERMISSIONS"):
        module.send_certificate()
    assert not calls


def test_lock_contention_blocks_second_sender(sender):
    module, trust, calls = sender
    with module._locked(), pytest.raises(module.CertificateSyncError, match="SYNC_BUSY"):
        module.send_certificate()
    assert not calls
    assert module.send_certificate()["status"] == "VERIFIED"


def test_config_symlink_rejected(sender):
    module, trust, calls = sender
    original = module.SSH_CONFIG.with_suffix(".saved")
    module.SSH_CONFIG.rename(original)
    module.SSH_CONFIG.symlink_to(original)
    with pytest.raises(module.CertificateSyncError, match="UNSAFE_SSH_CONFIGURATION"):
        module.send_certificate()
    assert not calls


def test_local_key_check_failure_does_not_send(sender, monkeypatch):
    module, trust, calls = sender

    def fail(*args):
        raise module.CertificateSyncError("LOCAL_CERTIFICATE_KEY_MISMATCH")

    monkeypatch.setattr(module, "_validate_key_pair", fail)
    with pytest.raises(module.CertificateSyncError, match="^LOCAL_CERTIFICATE_KEY_MISMATCH$"):
        module.send_certificate()
    assert not calls


def test_sender_is_python36_syntax_and_standalone():
    path = Path(__file__).resolve().parents[1] / "scripts/send_mqtt_certificate.py"
    source = path.read_text()
    ast.parse(source, feature_version=(3, 6))
    assert "capture_output" not in source and "removesuffix" not in source
    assert "validate_mqtt_certificate" not in source


def test_actual_temporary_key_pair_check(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    module = importlib.import_module("send_mqtt_certificate")
    for name in ("one", "two"):
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:prime256v1",
                "-nodes",
                "-keyout",
                str(tmp_path / (name + ".key")),
                "-out",
                str(tmp_path / (name + ".pem")),
                "-days",
                "1",
                "-subj",
                "/CN=temporary-local-only",
            ],
            capture_output=True,
            check=True,
            timeout=20,
        )
    certificate = (tmp_path / "one.pem").read_bytes()
    correct = (tmp_path / "one.key").read_bytes()
    wrong = (tmp_path / "two.key").read_bytes()
    assert len(module._validate_key_pair(certificate, correct)) == 64
    with pytest.raises(module.CertificateSyncError, match="LOCAL_CERTIFICATE_KEY_MISMATCH"):
        module._validate_key_pair(certificate, wrong)
