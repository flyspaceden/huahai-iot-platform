"""Restricted local Broker callbacks for certificate rotation (no cloud transport)."""

import hashlib
import json
import os
import re
import socket
import ssl
import subprocess
import time
from pathlib import Path

from mqtt_certificate_rotation import RotationError

IMAGE = "eclipse-mosquitto:2.0.22@sha256:212f89e1eaeb2c322d6441b64396e3346026674db8fa9c27beac293405c32b3c"
ARM64_IMAGE_ID = "sha256:5fef2509a20f85341b1e5c4dd7864e1a4a15fba155b88afa025cbcd5b5611ce9"
AMD64_IMAGE_ID = "sha256:93a0bdfcbd9b7a86b36127cb81f54e1afd2019f12f39033458df405a027c03e3"
MOUNT = "/mosquitto/certs"


class BrokerTLSOperations:
    def __init__(self, container, root, trust_bundle, hostname, host, port, broker_uid, broker_gid):
        if not re.fullmatch(r"huahai-mqtt-[a-z0-9-]+", container):
            raise RotationError("UNEXPECTED_BROKER_NAME")
        if type(broker_uid) is not int or broker_uid <= 0 or type(broker_gid) is not int or broker_gid < 0:
            raise RotationError("NON_ROOT_BROKER_REQUIRED")
        self.container, self.root = container, Path(root).resolve()
        self.trust, self.hostname, self.host, self.port = trust_bundle, hostname, host, port
        self.user = f"{broker_uid}:{broker_gid}"

    def _docker(self, *args):
        try:
            result = subprocess.run(["docker", *args], capture_output=True, check=False, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            raise RotationError("BROKER_OPERATION_UNAVAILABLE") from None
        if result.returncode:
            raise RotationError("BROKER_OPERATION_FAILED")
        return result.stdout.decode().strip()

    def _inspect(self):
        # Do not retrieve container environment variables, which may contain secrets.
        template = (
            '{"image":{{json .Config.Image}},"image_id":{{json .Image}},"labels":{{json .Config.Labels}},'
            '"user":{{json .Config.User}},"mounts":{{json .Mounts}},'
            '"running":{{json .State.Running}}}'
        )
        data = json.loads(self._docker("inspect", "--format", template, self.container))
        mounts = [item for item in data["mounts"] if item["Destination"] == MOUNT]
        if (
            data["image"] not in {IMAGE, AMD64_IMAGE_ID}
            or data.get("image_id") not in {ARM64_IMAGE_ID, AMD64_IMAGE_ID}
            or (data["image"] == AMD64_IMAGE_ID and data.get("image_id") != AMD64_IMAGE_ID)
            or (data["labels"] or {}).get("com.huahai.service") != "mqtt-broker"
            or data["user"] != self.user
            or len(mounts) != 1
            or Path(mounts[0]["Source"]).resolve() != self.root
            or mounts[0]["RW"]
        ):
            raise RotationError("BROKER_IDENTITY_OR_MOUNT_MISMATCH")
        return data

    def reload(self):
        data = self._inspect()
        target = os.readlink(self.root / "current")
        if not re.fullmatch(r"generations/[a-f0-9]{64}", target):
            raise RotationError("UNSAFE_CERTIFICATE_LINK")
        expected = hashlib.sha256((self.root / "current/fullchain.pem").read_bytes()).hexdigest()
        if not data["running"]:
            # Only start an already-created, identity-checked container. No image
            # pull, container creation, or port publication is performed here.
            self._docker("start", self.container)
            return
        deadline = time.monotonic() + 8
        while True:
            try:
                # Directory enumeration addresses Docker Desktop mount cache lag;
                # the following content checks are the actual visibility barrier.
                self._docker("exec", self.container, "ls", "-l", MOUNT)
                visible = self._docker("exec", self.container, "readlink", MOUNT + "/current")
                digest = self._docker("exec", self.container, "sha256sum", MOUNT + "/current/fullchain.pem")
                self._docker("exec", self.container, "test", "-r", MOUNT + "/current/privkey.pem")
                if visible == target and digest.split()[0] == expected:
                    break
            except RotationError:
                pass
            if time.monotonic() >= deadline:
                raise RotationError("BROKER_CERTIFICATE_NOT_VISIBLE")
            time.sleep(0.1)
        self._inspect()  # Recheck fixed identity before sending a signal.
        self._docker("kill", "--signal", "HUP", self.container)

    def probe(self):
        context = ssl.create_default_context(cafile=str(self.trust))
        with (
            socket.create_connection((self.host, self.port), timeout=3) as raw,
            context.wrap_socket(raw, server_hostname=self.hostname) as tls,
        ):
            return hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest()

    def stop(self):
        """Fail closed only for this identity-checked Broker, never other services."""
        self._inspect()
        self._docker("stop", "--time", "10", self.container)
