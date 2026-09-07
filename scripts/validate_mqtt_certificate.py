#!/usr/bin/env python3
"""Read-only MQTT TLS certificate preflight. Never installs or activates files."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import tempfile
import time
from pathlib import Path

MIN_VALIDITY_SECONDS = 7 * 24 * 60 * 60
_PEM = re.compile(rb"-----BEGIN CERTIFICATE-----\s+.*?-----END CERTIFICATE-----", re.DOTALL)
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")


class CertificateValidationError(ValueError):
    """Deliberately non-secret failure reason suitable for deployment logs."""


def _openssl(*args: str, data: bytes | None = None) -> bytes:
    try:
        result = subprocess.run(
            ["openssl", *args],
            input=data,
            capture_output=True,
            check=False,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CertificateValidationError("OPENSSL_UNAVAILABLE_OR_TIMEOUT") from exc
    if result.returncode:
        # Never propagate stderr: it may contain key material, passphrases or file paths.
        raise CertificateValidationError("OPENSSL_VALIDATION_FAILED")
    return result.stdout


def _require_openssl3() -> None:
    # OpenSSL 1.x and LibreSSL lack -no-CAstore. Never silently remove explicit
    # trust-store isolation or mistake unsupported-option failures for a check.
    version = _openssl("version")
    if not re.match(rb"^OpenSSL 3\.[0-9]+\.[0-9]+(?:\s|[-+])", version):
        raise CertificateValidationError("OPENSSL_3_REQUIRED")


def _read(path: Path, *, private: bool = False) -> bytes:
    descriptor = None
    try:
        flags = os.O_RDONLY | os.O_NONBLOCK | (os.O_NOFOLLOW if private else 0)
        descriptor = os.open(path, flags)
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise CertificateValidationError("INPUT_NOT_REGULAR_FILE")
        if private and stat.S_IMODE(info.st_mode) not in (0o400, 0o600):
            raise CertificateValidationError("PRIVATE_KEY_PERMISSIONS_REQUIRE_0400_OR_0600")
        limit = 64 * 1024 if private else 256 * 1024
        if info.st_size > limit:
            raise CertificateValidationError("INPUT_TOO_LARGE")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = None
            contents = stream.read(limit + 1)
        if len(contents) > limit:
            raise CertificateValidationError("INPUT_TOO_LARGE")
        return contents
    except OSError as exc:
        raise CertificateValidationError(
            "PRIVATE_KEY_UNSAFE_OR_UNREADABLE" if private else "CERTIFICATE_INPUT_UNREADABLE"
        ) from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)


def validate_certificate(
    certificate: Path, private_key: Path, trust_bundle: Path, hostname: str, min_valid_days: int = 7
) -> dict[str, str]:
    """Validate explicit SAN, current/future chain validity, key identity and key mode."""
    _require_openssl3()
    hostname = hostname.lower()
    if isinstance(min_valid_days, bool) or not isinstance(min_valid_days, int) or min_valid_days < 7:
        raise CertificateValidationError("MINIMUM_VALIDITY_MUST_BE_AT_LEAST_SEVEN_DAYS")
    validity_seconds = min_valid_days * 24 * 60 * 60
    if len(hostname) > 253 or not all(_DNS_LABEL.fullmatch(label) for label in hostname.split(".")):
        raise CertificateValidationError("INVALID_DNS_HOSTNAME")
    chain = _read(Path(certificate))
    certificates = _PEM.findall(chain)
    if not certificates or _PEM.sub(b"", chain).strip():
        raise CertificateValidationError("INVALID_PEM_FULLCHAIN")
    trust = _read(Path(trust_bundle))
    key = _read(Path(private_key), private=True)
    leaf = certificates[0]
    san = _openssl("x509", "-noout", "-ext", "subjectAltName", data=leaf).decode("ascii")
    dns_names = [entry.lower() for entry in re.findall(r"\bDNS:([^,\s]+)", san)]
    if hostname not in dns_names:
        # Explicit DNS SAN only. No CN fallback and no wildcard expansion.
        raise CertificateValidationError("EXACT_DNS_SAN_REQUIRED")
    try:
        _openssl("x509", "-noout", "-checkend", str(validity_seconds), data=leaf)
    except CertificateValidationError as exc:
        raise CertificateValidationError("CERTIFICATE_EXPIRES_WITHIN_SEVEN_DAYS") from exc
    with tempfile.TemporaryDirectory(prefix="huahai-mqtt-cert-check-") as temporary:
        directory = Path(temporary)
        leaf_path, trust_path = directory / "leaf.pem", directory / "trust.pem"
        leaf_path.write_bytes(leaf)
        trust_path.write_bytes(trust)
        options = [
            "verify",
            "-CAfile",
            str(trust_path),
            "-no-CApath",
            "-no-CAstore",
            "-purpose",
            "sslserver",
            "-verify_hostname",
            hostname,
        ]
        if len(certificates) > 1:
            intermediate = directory / "intermediates.pem"
            intermediate.write_bytes(b"\n".join(certificates[1:]))
            options += ["-untrusted", str(intermediate)]
        try:
            _openssl(*options, str(leaf_path))
            _openssl(*options, "-attime", str(int(time.time()) + validity_seconds), str(leaf_path))
        except CertificateValidationError as exc:
            raise CertificateValidationError("SERVER_CERTIFICATE_CHAIN_INVALID") from exc
    public = _openssl("x509", "-pubkey", "-noout", data=leaf)
    leaf_public = _openssl("pkey", "-pubin", "-outform", "DER", data=public)
    try:
        key_public = _openssl("pkey", "-pubout", "-outform", "DER", "-passin", "pass:", data=key)
    except CertificateValidationError as exc:
        raise CertificateValidationError("PRIVATE_KEY_INVALID_OR_ENCRYPTED") from exc
    if leaf_public != key_public:
        raise CertificateValidationError("CERTIFICATE_PRIVATE_KEY_MISMATCH")
    fingerprint = _openssl("x509", "-noout", "-fingerprint", "-sha256", data=leaf).decode().strip()
    expiry = _openssl("x509", "-noout", "-enddate", data=leaf).decode().strip()
    return {"fingerprint_sha256": fingerprint.split("=", 1)[1], "not_after": expiry.split("=", 1)[1]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--certificate", type=Path, required=True)
    parser.add_argument("--private-key", type=Path, required=True)
    parser.add_argument("--trust-bundle", type=Path, required=True)
    parser.add_argument("--hostname", required=True)
    args = parser.parse_args(argv)
    try:
        result = validate_certificate(args.certificate, args.private_key, args.trust_bundle, args.hostname)
    except (CertificateValidationError, UnicodeError) as exc:
        print(
            json.dumps(
                {
                    "error": str(exc)
                    if isinstance(exc, CertificateValidationError)
                    else "INVALID_CERTIFICATE_ENCODING"
                }
            )
        )
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
