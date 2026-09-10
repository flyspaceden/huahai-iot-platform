"""Opt-in disposable Docker proof of first current/ certificate cutover.

TLS-only TEST_ONLY fixture: no production certificates, accounts, dynsec or
cloud changes. The first install uses the real reload and TLS probe callbacks.
"""

import importlib
import json
import os
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import pytest
from test_mqtt_certificate_rotation_broker import IMAGE, command, make_certificates

pytestmark = pytest.mark.skipif(
    os.environ.get("HUAI_MQTT_BROKER_TEST") != "1", reason="requires HUAI_MQTT_BROKER_TEST=1"
)


def wait_tls(operations, expected):
    deadline = time.monotonic() + 10
    while True:
        try:
            assert operations.probe() == expected
            return
        except (OSError, AssertionError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.1)


@pytest.mark.parametrize(
    "bad_hostname", [False, True], ids=["first-install-real-tls", "failed-tls-restore-old"]
)
def test_first_install_starts_created_broker_and_preserves_old(tmp_path, monkeypatch, bad_hostname):
    if not shutil.which("docker") or not shutil.which("openssl"):
        pytest.skip("requires Docker/OpenSSL 3")
    if not re.match(r"^OpenSSL 3\.", command("openssl", "version")):
        pytest.skip("requires OpenSSL 3 on PATH")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    rotation = importlib.import_module("mqtt_certificate_rotation")
    broker = importlib.import_module("mqtt_certificate_broker")
    image = os.environ.get("HUAI_MQTT_TEST_IMAGE", IMAGE)
    assert image in {IMAGE, broker.AMD64_IMAGE_ID, broker.MANIFEST_IMAGE_ID}
    if image == broker.MANIFEST_IMAGE_ID:
        archive = Path(__file__).resolve().parents[1] / "release/mqtt-dependencies/mosquitto-amd64.tar"
        assert archive.is_file()
        monkeypatch.setattr(broker, "ARCHIVE", archive)
    # Never pull: this opt-in test requires an already available fixed image.
    command("docker", "image", "inspect", image)
    inputs = tmp_path / "inputs"
    ca, fingerprints = make_certificates(inputs)
    uid, gid = os.getuid() or 1883, os.getgid() or 1883
    old_root, new_root = tmp_path / "old-certs", tmp_path / "new-certs"
    old_root.mkdir()
    local = old_root / "local"
    local.mkdir()
    for source, target in [("old/fullchain.pem", "server.crt"), ("old/private.key", "server.key")]:
        shutil.copyfile(inputs / source, local / target)
        os.chown(local / target, uid, gid)
        (local / target).chmod(0o400)

    def config(cert, key):
        return (
            "listener 8883\nallow_anonymous false\nrequire_certificate false\n"
            f"certfile /mosquitto/certs/{cert}\nkeyfile /mosquitto/certs/{key}\n"
            "tls_version tlsv1.2\nlog_dest stdout\n"
        )

    (old_root / "mosquitto.conf").write_text(config("local/server.crt", "local/server.key"))
    # Constructor creates trusted generation dirs but neither publishes a cert
    # nor invokes any synthetic bootstrap callback.
    suffix = uuid4().hex[:12]
    old_name, new_name = f"huahai-mqtt-first-old-{suffix}", f"huahai-mqtt-first-new-{suffix}"
    created = []
    volume_ids = set()

    def create(name, root, port):
        cid = command(
            "docker",
            "create",
            "--pull",
            "never",
            "--name",
            name,
            *(["--platform", "linux/amd64"] if image != IMAGE else []),
            "--user",
            f"{uid}:{gid}",
            "--label",
            "com.huahai.service=mqtt-broker",
            "--publish",
            f"127.0.0.1:{port}:8883",
            "--memory",
            "128m",
            "--cpus",
            "0.5",
            "--pids-limit",
            "64",
            "--security-opt",
            "no-new-privileges:true",
            "--mount",
            f"type=bind,src={root},dst=/mosquitto/certs,readonly",
            image,
            "mosquitto",
            "-c",
            "/mosquitto/certs/mosquitto.conf",
        ).strip()
        created.append(cid)
        record = json.loads(command("docker", "inspect", cid))[0]
        volume_ids.update(m["Name"] for m in record["Mounts"] if m["Type"] == "volume")
        return cid

    try:
        # Pin a random loopback port explicitly: Docker's empty HostPort may
        # allocate a different port when the preserved old container restarts.
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            selected_port = reservation.getsockname()[1]
        old_id = create(old_name, old_root, str(selected_port))
        command("docker", "start", old_id)
        portinfo = json.loads(
            command("docker", "inspect", "--format", "{{json .NetworkSettings.Ports}}", old_id)
        )
        assert portinfo["8883/tcp"][0]["HostIp"] == "127.0.0.1"
        port = int(portinfo["8883/tcp"][0]["HostPort"])
        old_ops = broker.BrokerTLSOperations(old_name, old_root, ca, "localhost", "127.0.0.1", port, uid, gid)
        wait_tls(old_ops, fingerprints["old"])
        old_ops.stop()
        new_ops = broker.BrokerTLSOperations(
            new_name,
            new_root,
            ca,
            "wrong.invalid" if bad_hostname else "localhost",
            "127.0.0.1",
            port,
            uid,
            gid,
        )
        previous_umask = os.umask(0o077)
        try:
            engine = rotation.CertificateRotation(
                new_root, ca, "localhost", new_ops.reload, new_ops.probe, broker_uid=uid, broker_gid=gid
            )
        finally:
            os.umask(previous_umask)
        assert new_root.stat().st_mode & 0o777 == 0o750
        assert engine.generations.stat().st_mode & 0o777 == 0o750
        if uid != 1883:
            # macOS cannot chown fixture keys to UID1883 without root. Prove
            # group-only traversal with a distinct actual Linux UID instead;
            # the complete TLS Broker below retains the fixture key owner UID.
            command(
                "docker", "run", "--rm", "--pull", "never", "--network", "none",
                "--user", f"1883:{gid}", "--entrypoint", "/bin/sh",
                "--mount", f"type=bind,src={new_root},dst=/mosquitto/certs,readonly",
                image, "-c", 'test "$(id -u)" = 1883 && test -x /mosquitto/certs '
                '&& test -x /mosquitto/certs/generations',
            )
        (new_root / "mosquitto.conf").write_text(config("current/fullchain.pem", "current/privkey.pem"))
        new_id = create(new_name, new_root, str(port))
        before = json.loads(command("docker", "inspect", new_id))[0]
        assert before["State"]["Status"] == "created" and not (new_root / "current").exists()
        assert before["HostConfig"]["PortBindings"] == {
            "8883/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(port)}]
        }
        if not bad_hostname:
            result = engine.install(inputs / "new/fullchain.pem", inputs / "new/private.key")
            assert result["status"] == "VERIFIED"
            assert new_ops.probe() == fingerprints["new"]
            assert json.loads(command("docker", "inspect", old_id))[0]["State"]["Status"] == "exited"
        else:
            with pytest.raises(rotation.FailClosedRotationError, match="CERTIFICATE_FIRST_INSTALL_FAILED"):
                engine.install(inputs / "new/fullchain.pem", inputs / "new/private.key")
            state = json.loads((new_root / "state.json").read_text())
            assert state["phase"] == "BLOCKED_FIRST_INSTALL"
            started = json.loads(command("docker", "inspect", new_id))[0]
            assert started["State"]["Running"] and not started["State"]["StartedAt"].startswith("0001-")
            # A correct-hostname real handshake proves this new listener served
            # the new cert; only the deliberately wrong expected name failed.
            good_ops = broker.BrokerTLSOperations(
                new_name, new_root, ca, "localhost", "127.0.0.1", port, uid, gid
            )
            assert good_ops.probe() == fingerprints["new"]
            new_ops.stop()
            assert not json.loads(command("docker", "inspect", new_id))[0]["State"]["Running"]
            command("docker", "start", old_id)
            wait_tls(old_ops, fingerprints["old"])
    finally:
        # Exact test-created IDs only; remove their anonymous volumes too.
        for cid in reversed(created):
            command("docker", "rm", "--force", "--volumes", cid)
            result = subprocess.run(["docker", "inspect", cid], capture_output=True, timeout=15)
            assert result.returncode != 0
        for volume in volume_ids:
            result = subprocess.run(["docker", "volume", "inspect", volume], capture_output=True, timeout=15)
            assert result.returncode != 0
