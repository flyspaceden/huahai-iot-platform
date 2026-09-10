"""Opt-in real Mosquitto tests of production certificate rotation and rollback."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import shutil
import ssl
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest

IMAGE = "eclipse-mosquitto:2.0.22@sha256:212f89e1eaeb2c322d6441b64396e3346026674db8fa9c27beac293405c32b3c"
pytestmark = pytest.mark.skipif(
    os.environ.get("HUAI_MQTT_BROKER_TEST") != "1", reason="requires HUAI_MQTT_BROKER_TEST=1"
)


def command(*args: str, timeout: int = 120) -> str:
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    if result.returncode:
        raise RuntimeError(f"{args[0]} failed with exit code {result.returncode}")
    return result.stdout


def make_certificates(directory: Path) -> tuple[Path, dict[str, str]]:
    directory.mkdir(mode=0o700)
    ca, ca_key = directory / "ca.pem", directory / "ca.key"
    command(
        "openssl",
        "req",
        "-x509",
        "-newkey",
        "ec",
        "-pkeyopt",
        "ec_paramgen_curve:prime256v1",
        "-nodes",
        "-keyout",
        str(ca_key),
        "-out",
        str(ca),
        "-days",
        "90",
        "-subj",
        "/CN=RotationTestCA",
        "-addext",
        "basicConstraints=critical,CA:TRUE",
        "-addext",
        "keyUsage=critical,keyCertSign,cRLSign",
    )
    ca_key.chmod(0o600)
    extensions = directory / "leaf.ext"
    extensions.write_text(
        "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
        "extendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost\n"
    )
    fingerprints = {}
    for generation, days in (("old", 30), ("new", 31)):
        destination = directory / generation
        destination.mkdir()
        key, csr, cert = (destination / name for name in ("private.key", "request.csr", "fullchain.pem"))
        command(
            "openssl",
            "req",
            "-new",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(csr),
            "-subj",
            "/CN=localhost",
        )
        key.chmod(0o600)
        command(
            "openssl",
            "x509",
            "-req",
            "-in",
            str(csr),
            "-CA",
            str(ca),
            "-CAkey",
            str(ca_key),
            "-CAcreateserial",
            "-out",
            str(cert),
            "-days",
            str(days),
            "-extfile",
            str(extensions),
        )
        fingerprints[generation] = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
    return ca, fingerprints


@pytest.mark.parametrize("reject_new_probe", [False, True], ids=["install-new", "failed-probe-rollback"])
def test_production_rotation_with_real_broker(tmp_path, monkeypatch, reject_new_probe):
    if not shutil.which("docker") or not shutil.which("openssl"):
        pytest.skip("requires Docker and OpenSSL 3")
    if not re.match(r"^OpenSSL 3\.", command("openssl", "version")):
        pytest.skip("requires OpenSSL 3; current PATH selects an unsupported version")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    rotation = importlib.import_module("mqtt_certificate_rotation")
    broker = importlib.import_module("mqtt_certificate_broker")
    assert broker.IMAGE == IMAGE
    runtime_image = os.environ.get("HUAI_MQTT_TEST_IMAGE", IMAGE)
    assert runtime_image in {IMAGE, broker.AMD64_IMAGE_ID, broker.MANIFEST_IMAGE_ID}
    if runtime_image == broker.MANIFEST_IMAGE_ID:
        # Local opt-in only. Production archive location is not caller-controlled.
        archive = Path(__file__).resolve().parents[1] / "release/mqtt-dependencies/mosquitto-amd64.tar"
        if not archive.is_file():
            pytest.skip("requires frozen offline AMD64 archive")
        monkeypatch.setattr(broker, "ARCHIVE", archive)
    inputs, root = tmp_path / "inputs", tmp_path / "broker-certificates"
    ca, fingerprints = make_certificates(inputs)
    uid, gid = os.getuid() or 1883, os.getgid() or 1883
    # Prepare initial files using the actual engine before container start. Only
    # this bootstrap probe is synthetic; actual TLS is verified before renewal.
    bootstrap = rotation.CertificateRotation(
        root, ca, "localhost", lambda: None, lambda: fingerprints["old"], broker_uid=uid, broker_gid=gid
    )
    first = bootstrap.install(inputs / "old/fullchain.pem", inputs / "old/private.key")
    config = root / "mosquitto.conf"
    config.write_text(
        "listener 8883 0.0.0.0\nallow_anonymous false\n"
        "certfile /mosquitto/certs/current/fullchain.pem\n"
        "keyfile /mosquitto/certs/current/privkey.pem\nlog_dest stdout\n"
    )
    name = "huahai-mqtt-cert-rotation-" + uuid4().hex[:12]
    started = False
    try:
        command(
            "docker",
            "run",
            "--detach",
            *(
                ["--platform", "linux/amd64"]
                if runtime_image in {broker.AMD64_IMAGE_ID, broker.MANIFEST_IMAGE_ID}
                else []
            ),
            "--name",
            name,
            "--user",
            f"{uid}:{gid}",
            "--label",
            "com.huahai.service=mqtt-broker",
            "--publish",
            "127.0.0.1::8883",
            "--mount",
            f"type=bind,src={root},dst=/mosquitto/certs,readonly",
            runtime_image,
            "mosquitto",
            "-c",
            "/mosquitto/certs/mosquitto.conf",
        )
        started = True
        ports = json.loads(command("docker", "inspect", "--format", "{{json .NetworkSettings.Ports}}", name))
        assert ports["8883/tcp"][0]["HostIp"] == "127.0.0.1"
        port = int(ports["8883/tcp"][0]["HostPort"])
        operations = broker.BrokerTLSOperations(name, root, ca, "localhost", "127.0.0.1", port, uid, gid)
        observed = set()

        def probe():
            value = operations.probe()
            observed.add(value)
            # Fail this renewal's acceptance phase, not just one retriable probe.
            # Rollback still checks a real CA/SNI-validating connection to old TLS.
            return "0" * 64 if reject_new_probe and value == fingerprints["new"] else value

        engine = rotation.CertificateRotation(
            root, ca, "localhost", operations.reload, probe, broker_uid=uid, broker_gid=gid
        )
        engine.recover()
        assert operations.probe() == fingerprints["old"]
        if reject_new_probe:
            with pytest.raises(rotation.RotationError, match="CERTIFICATE_UPDATE_FAILED"):
                engine.install(inputs / "new/fullchain.pem", inputs / "new/private.key")
            assert json.loads((root / "state.json").read_text())["phase"] == "ROLLED_BACK"
            assert os.readlink(root / "current") == "generations/" + first["generation"]
            assert operations.probe() == fingerprints["old"]
        else:
            result = engine.install(inputs / "new/fullchain.pem", inputs / "new/private.key")
            assert result["status"] == "VERIFIED" and result["generation"] != first["generation"]
            assert operations.probe() == fingerprints["new"]
        assert fingerprints["new"] in observed
    finally:
        try:
            if started:
                subprocess.run(["docker", "logs", name], capture_output=True, timeout=20, check=False)
        finally:
            subprocess.run(["docker", "rm", "--force", name], capture_output=True, timeout=20, check=False)
