"""Restricted local Broker callbacks for certificate rotation (no cloud transport)."""

import hashlib
import json
import os
import re
import socket
import ssl
import stat
import subprocess
import time
import types
from pathlib import Path

from mqtt_certificate_rotation import RotationError

IMAGE = "eclipse-mosquitto:2.0.22@sha256:212f89e1eaeb2c322d6441b64396e3346026674db8fa9c27beac293405c32b3c"
ARM64_IMAGE_ID = "sha256:5fef2509a20f85341b1e5c4dd7864e1a4a15fba155b88afa025cbcd5b5611ce9"
AMD64_IMAGE_ID = "sha256:93a0bdfcbd9b7a86b36127cb81f54e1afd2019f12f39033458df405a027c03e3"
MANIFEST_IMAGE_ID = "sha256:fea15f5ae5618af61bdc660d0b498b51012ee11c55272bcf47a52494d7730273"
ARCHIVE = Path("/opt/huahai-mqtt-certificate/artifacts/mosquitto-amd64.tar")
IDENTITY_SHA = "c1fa73e6d93efe33b4d870aa36571f20f09d5251ace41f4e0e1a13df64fd5b26"
MOUNT = "/mosquitto/certs"


def _trusted_regular(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise RotationError("BROKER_UNTRUSTED_ARTIFACT")
    for item in [*reversed(path.parents), path]:
        info = item.lstat()
        if stat.S_ISLNK(info.st_mode) or (os.geteuid() == 0 and info.st_uid != 0) or info.st_mode & 0o022:
            raise RotationError("BROKER_UNTRUSTED_ARTIFACT")
        if item != path and not stat.S_ISDIR(info.st_mode):
            raise RotationError("BROKER_UNTRUSTED_ARTIFACT")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise RotationError("BROKER_UNTRUSTED_ARTIFACT")


def _identity_module():
    # Execute only independently pinned bytes, not a sys.path or sys.modules match.
    path = Path(__file__).absolute().with_name("mqtt_image_identity.py")
    _trusted_regular(path)
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != IDENTITY_SHA:
        raise RotationError("BROKER_IDENTITY_MODULE_MISMATCH")
    module = types.ModuleType("verified_mqtt_image_identity")
    exec(compile(raw, str(path), "exec"), module.__dict__)
    return module


class BrokerTLSOperations:
    def __init__(self, container, root, trust_bundle, hostname, host, port, broker_uid, broker_gid):
        if not re.fullmatch(r"huahai-mqtt-[a-z0-9-]+", container):
            raise RotationError("UNEXPECTED_BROKER_NAME")
        if type(broker_uid) is not int or broker_uid <= 0 or type(broker_gid) is not int or broker_gid < 0:
            raise RotationError("NON_ROOT_BROKER_REQUIRED")
        self.container, self.root = container, Path(root).absolute()
        if ".." in self.root.parts or any(p.is_symlink() for p in [self.root, *self.root.parents]):
            raise RotationError("UNSAFE_CERTIFICATE_ROOT")
        self.trust, self.hostname, self.host, self.port = trust_bundle, hostname, host, port
        self.user = f"{broker_uid}:{broker_gid}"
        self._pinned = None

    def _docker(self, *args):
        try:
            result = subprocess.run(["docker", *args], capture_output=True, check=False, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            raise RotationError("BROKER_OPERATION_UNAVAILABLE") from None
        if result.returncode:
            raise RotationError("BROKER_OPERATION_FAILED")
        return result.stdout.decode().strip()

    def _inspect(self, stopping=False):
        # Do not retrieve container environment variables, which may contain secrets.
        template = (
            '{"id":{{json .Id}},"image":{{json .Config.Image}},"image_id":{{json .Image}},'
            '"labels":{{json .Config.Labels}},'
            '"user":{{json .Config.User}},"mounts":{{json .Mounts}},'
            '"running":{{json .State.Running}}}'
        )
        data = json.loads(
            self._docker("inspect", "--format", template, self._pinned[0] if self._pinned else self.container)
        )
        mounts = [item for item in data["mounts"] if item["Destination"] == MOUNT]
        identity = (data.get("id"), data.get("image_id"), data.get("image"))
        legacy = (data["image"] == IMAGE and data.get("image_id") in {ARM64_IMAGE_ID, AMD64_IMAGE_ID}) or (
            data["image"] == AMD64_IMAGE_ID and data.get("image_id") == AMD64_IMAGE_ID
        )
        manifest = data["image"] == MANIFEST_IMAGE_ID and data.get("image_id") == MANIFEST_IMAGE_ID
        if (
            not (legacy or manifest)
            or not isinstance(data.get("id"), str)
            or not re.fullmatch("[a-f0-9]{64}", data["id"])
            or (self._pinned is not None and identity != self._pinned)
            or (data["labels"] or {}).get("com.huahai.service") != "mqtt-broker"
            or data["user"] != self.user
            or len(mounts) != 1
            or mounts[0].get("Type") != "bind"
            or mounts[0]["Source"] != str(self.root)
            or any(p.is_symlink() for p in [self.root, *self.root.parents])
            or mounts[0]["RW"]
        ):
            raise RotationError("BROKER_IDENTITY_OR_MOUNT_MISMATCH")
        if manifest and not (stopping and self._pinned is not None):
            try:
                module = _identity_module()
                _trusted_regular(ARCHIVE)
                module.validate_archive(ARCHIVE)
                image_template = (
                    '{"Id":{{json .Id}},"Architecture":{{json .Architecture}},"Os":{{json .Os}},'
                    '"RootFS":{{json .RootFS}},"Descriptor":{{json .Descriptor}}}'
                )
                image = json.loads(
                    self._docker("image", "inspect", "--format", image_template, MANIFEST_IMAGE_ID)
                )
                module.validate_identity([image], MANIFEST_IMAGE_ID)
            except (ValueError, OSError, TypeError, KeyError):
                raise RotationError("BROKER_IMAGE_CONTENT_MISMATCH") from None
        self._pinned = identity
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
            self._docker("start", data["id"])
            return
        deadline = time.monotonic() + 8
        while True:
            try:
                # Directory enumeration addresses Docker Desktop mount cache lag;
                # the following content checks are the actual visibility barrier.
                self._docker("exec", data["id"], "ls", "-l", MOUNT)
                visible = self._docker("exec", data["id"], "readlink", MOUNT + "/current")
                digest = self._docker("exec", data["id"], "sha256sum", MOUNT + "/current/fullchain.pem")
                self._docker("exec", data["id"], "test", "-r", MOUNT + "/current/privkey.pem")
                if visible == target and digest.split()[0] == expected:
                    break
            except RotationError:
                pass
            if time.monotonic() >= deadline:
                raise RotationError("BROKER_CERTIFICATE_NOT_VISIBLE")
            time.sleep(0.1)
        self._inspect()  # Recheck fixed identity before sending a signal.
        self._docker("kill", "--signal", "HUP", data["id"])

    def probe(self):
        context = ssl.create_default_context(cafile=str(self.trust))
        with (
            socket.create_connection((self.host, self.port), timeout=3) as raw,
            context.wrap_socket(raw, server_hostname=self.hostname) as tls,
        ):
            return hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest()

    def stop(self):
        """Fail closed only for this identity-checked Broker, never other services."""
        data = self._inspect(stopping=True)
        self._docker("stop", "--time", "10", data["id"])
