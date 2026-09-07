"""Real OpenSSL certificate preflight tests; no network or live credentials."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/validate_mqtt_certificate.py"
spec = importlib.util.spec_from_file_location("mqtt_certificate_preflight", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
validate_certificate = module.validate_certificate
CertificateValidationError = module.CertificateValidationError
HOST = "mqtt.example.test"


def openssl(*args):
    subprocess.run(["openssl", *map(str, args)], check=True, capture_output=True, timeout=20)


@pytest.fixture
def issuer(tmp_path):
    if not shutil.which("openssl"):
        pytest.skip("requires local OpenSSL 3")
    version = subprocess.run(["openssl", "version"], check=True, capture_output=True, timeout=20).stdout
    if not re.match(rb"^OpenSSL 3\.[0-9]+\.[0-9]+(?:\s|[-+])", version):
        pytest.skip("requires OpenSSL 3; current PATH selects an unsupported version")
    ca_key, ca = tmp_path / "ca.key", tmp_path / "ca.pem"
    openssl(
        "req",
        "-x509",
        "-newkey",
        "ec",
        "-pkeyopt",
        "ec_paramgen_curve:prime256v1",
        "-nodes",
        "-keyout",
        ca_key,
        "-out",
        ca,
        "-days",
        "365",
        "-subj",
        "/CN=LocalTestCA",
        "-addext",
        "basicConstraints=critical,CA:TRUE",
        "-addext",
        "keyUsage=critical,keyCertSign,cRLSign",
    )
    (tmp_path / "index").write_text("")
    (tmp_path / "serial").write_text("01\n")
    (tmp_path / "newcerts").mkdir()
    counter = 0

    def issue(*, hostname=HOST, san=True, wildcard=False, days=30, purpose="serverAuth", expired=False):
        nonlocal counter
        counter += 1
        key, csr, cert = (tmp_path / f"leaf-{counter}.{ext}" for ext in ("key", "csr", "pem"))
        openssl(
            "req",
            "-new",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-keyout",
            key,
            "-out",
            csr,
            "-subj",
            f"/CN={hostname}",
        )
        key.chmod(0o600)
        config = tmp_path / f"ca-{counter}.conf"
        config.write_text(
            f"[ca]\ndefault_ca=local\n[local]\ndatabase={tmp_path / 'index'}\n"
            f"new_certs_dir={tmp_path / 'newcerts'}\nserial={tmp_path / 'serial'}\n"
            f"private_key={ca_key}\ncertificate={ca}\ndefault_md=sha256\n"
            "policy=policy\nx509_extensions=server\nunique_subject=no\n"
            "[policy]\ncommonName=supplied\n[server]\nbasicConstraints=critical,CA:FALSE\n"
            f"keyUsage=critical,digitalSignature\nextendedKeyUsage={purpose}\n"
            + (f"subjectAltName=DNS:{'*.example.test' if wildcard else hostname}\n" if san else "")
        )
        now = datetime.now(UTC)
        start = now - timedelta(days=30 if expired else 1)
        end = now + timedelta(days=-1 if expired else days)
        openssl(
            "ca",
            "-batch",
            "-notext",
            "-config",
            config,
            "-in",
            csr,
            "-out",
            cert,
            "-startdate",
            start.strftime("%Y%m%d%H%M%SZ"),
            "-enddate",
            end.strftime("%Y%m%d%H%M%SZ"),
        )
        return cert, key, ca

    return issue


def test_valid_certificate_and_cli_only_public_metadata(issuer, capsys):
    cert, key, ca = issuer()
    original = (cert.read_bytes(), key.read_bytes(), ca.read_bytes())
    result = validate_certificate(cert, key, ca, HOST)
    assert len(result["fingerprint_sha256"].split(":")) == 32
    assert result["not_after"]
    assert (
        module.main(
            [
                "--certificate",
                str(cert),
                "--private-key",
                str(key),
                "--trust-bundle",
                str(ca),
                "--hostname",
                HOST,
            ]
        )
        == 0
    )
    output = json.loads(capsys.readouterr().out)
    assert set(output) == {"fingerprint_sha256", "not_after"}
    assert original == (cert.read_bytes(), key.read_bytes(), ca.read_bytes())
    key.chmod(0o400)
    assert validate_certificate(cert, key, ca, HOST) == result


@pytest.mark.parametrize("changes", [{"hostname": "other.example.test"}, {"san": False}, {"wildcard": True}])
def test_exact_san_required_without_cn_fallback(issuer, changes):
    cert, key, ca = issuer(**changes)
    with pytest.raises(CertificateValidationError, match="EXACT_DNS_SAN_REQUIRED"):
        validate_certificate(cert, key, ca, HOST)


def test_wrong_private_key(issuer):
    cert, _, ca = issuer()
    _, wrong, _ = issuer(hostname="other.example.test")
    with pytest.raises(CertificateValidationError, match="PRIVATE_KEY_MISMATCH"):
        validate_certificate(cert, wrong, ca, HOST)


def test_wrong_trust_anchor(issuer, tmp_path):
    cert, key, _ = issuer()
    wrong_ca = tmp_path / "wrong-ca.pem"
    openssl(
        "req",
        "-x509",
        "-newkey",
        "ec",
        "-pkeyopt",
        "ec_paramgen_curve:prime256v1",
        "-nodes",
        "-keyout",
        tmp_path / "wrong-ca.key",
        "-out",
        wrong_ca,
        "-days",
        "365",
        "-subj",
        "/CN=WrongCA",
        "-addext",
        "basicConstraints=critical,CA:TRUE",
    )
    with pytest.raises(CertificateValidationError, match="CHAIN_INVALID"):
        validate_certificate(cert, key, wrong_ca, HOST)


@pytest.mark.parametrize("changes", [{"days": 2}, {"expired": True}])
def test_expired_and_expiring_certificate(issuer, changes):
    cert, key, ca = issuer(**changes)
    with pytest.raises(CertificateValidationError, match="EXPIRES_WITHIN_SEVEN_DAYS"):
        validate_certificate(cert, key, ca, HOST)


def test_wrong_extended_key_usage(issuer):
    cert, key, ca = issuer(purpose="clientAuth")
    with pytest.raises(CertificateValidationError, match="CHAIN_INVALID"):
        validate_certificate(cert, key, ca, HOST)


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o700])
def test_private_key_permissions(issuer, mode):
    cert, key, ca = issuer()
    key.chmod(mode)
    with pytest.raises(CertificateValidationError, match="PERMISSIONS_REQUIRE"):
        validate_certificate(cert, key, ca, HOST)


def test_symlink_and_fifo_rejected(issuer, tmp_path):
    cert, key, ca = issuer()
    link = tmp_path / "link.key"
    link.symlink_to(key)
    with pytest.raises(CertificateValidationError, match="PRIVATE_KEY_UNSAFE"):
        validate_certificate(cert, link, ca, HOST)
    fifo = tmp_path / "fifo.key"
    os.mkfifo(fifo, 0o600)
    with pytest.raises(CertificateValidationError, match="NOT_REGULAR"):
        validate_certificate(cert, fifo, ca, HOST)


def test_failed_cli_does_not_leak_key_material(issuer, capsys):
    cert, key, ca = issuer()
    key.write_text("PRIVATE-SECRET-MUST-NOT-APPEAR")
    assert (
        module.main(
            [
                "--certificate",
                str(cert),
                "--private-key",
                str(key),
                "--trust-bundle",
                str(ca),
                "--hostname",
                HOST,
            ]
        )
        == 1
    )
    captured = capsys.readouterr()
    assert "PRIVATE-SECRET-MUST-NOT-APPEAR" not in captured.out + captured.err
    assert str(key) not in captured.out + captured.err


def test_file_size_and_validity_floor(issuer):
    cert, key, ca = issuer()
    with pytest.raises(CertificateValidationError, match="MINIMUM_VALIDITY"):
        validate_certificate(cert, key, ca, HOST, min_valid_days=1)
    key.write_bytes(b"x" * (64 * 1024 + 1))
    with pytest.raises(CertificateValidationError, match="INPUT_TOO_LARGE"):
        validate_certificate(cert, key, ca, HOST)


def test_fullchain_with_intermediate_required(issuer, tmp_path):
    cert, key, ca = issuer()
    intermediate_key, intermediate_csr, intermediate = (
        tmp_path / f"intermediate.{suffix}" for suffix in ("key", "csr", "pem")
    )
    openssl(
        "req",
        "-new",
        "-newkey",
        "ec",
        "-pkeyopt",
        "ec_paramgen_curve:prime256v1",
        "-nodes",
        "-keyout",
        intermediate_key,
        "-out",
        intermediate_csr,
        "-subj",
        "/CN=Intermediate",
    )
    extensions = tmp_path / "intermediate.ext"
    extensions.write_text(
        "basicConstraints=critical,CA:TRUE,pathlen:0\nkeyUsage=critical,keyCertSign,cRLSign\n"
    )
    openssl(
        "x509",
        "-req",
        "-in",
        intermediate_csr,
        "-CA",
        ca,
        "-CAkey",
        tmp_path / "ca.key",
        "-CAcreateserial",
        "-out",
        intermediate,
        "-days",
        "30",
        "-extfile",
        extensions,
    )
    extensions.write_text(
        f"basicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:{HOST}\n"
    )
    openssl(
        "x509",
        "-req",
        "-in",
        cert.with_suffix(".csr"),
        "-CA",
        intermediate,
        "-CAkey",
        intermediate_key,
        "-CAcreateserial",
        "-out",
        cert,
        "-days",
        "30",
        "-extfile",
        extensions,
    )
    with pytest.raises(CertificateValidationError, match="CHAIN_INVALID"):
        validate_certificate(cert, key, ca, HOST)
    cert.write_bytes(cert.read_bytes() + intermediate.read_bytes())
    assert validate_certificate(cert, key, ca, HOST)["fingerprint_sha256"]


@pytest.mark.parametrize("version", [b"OpenSSL 1.1.1q  5 Jul 2022", b"LibreSSL 3.3.6", b"unexpected"])
def test_unsupported_openssl_fails_before_reading_inputs(monkeypatch, tmp_path, version):
    calls = []

    def fake_openssl(*args, data=None):
        calls.append(args)
        assert data is None
        return version

    monkeypatch.setattr(module, "_openssl", fake_openssl)
    with pytest.raises(CertificateValidationError, match="^OPENSSL_3_REQUIRED$"):
        validate_certificate(tmp_path / "absent-cert", tmp_path / "absent-key", tmp_path / "absent-ca", HOST)
    assert calls == [("version",)]
