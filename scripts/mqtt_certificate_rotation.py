"""Local certificate rotation engine. Transport and privileged reload are injected.

No remote shell, cloud credentials, container selection, or public-port changes.
The caller must supply a fixed trusted reload operation and a hostname/CA-validating
TLS fingerprint probe. Mount the stable root directory, never individual files.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import ssl
import stat
import tempfile
import time
from contextlib import contextmanager, suppress
from pathlib import Path

from validate_mqtt_certificate import _read, validate_certificate


class RotationError(RuntimeError):
    pass


class FailClosedRotationError(RotationError):
    """Listener cannot be proved restored; caller must stop the fixed Broker."""


class CertificateRotation:
    def __init__(
        self, root, trust_bundle, hostname, reload_broker, probe, *, broker_uid=None, broker_gid=None
    ):
        self.root = Path(root)
        self.trust = Path(trust_bundle)
        self.hostname, self.reload, self.probe = hostname, reload_broker, probe
        self.uid = os.geteuid() if broker_uid is None else broker_uid
        self.gid = os.getegid() if broker_gid is None else broker_gid
        self.root.mkdir(mode=0o750, parents=True, exist_ok=True)
        self._directory(self.root)
        self.generations = self.root / "generations"
        self.generations.mkdir(mode=0o750, exist_ok=True)
        self._directory(self.generations)

    def _directory(self, path):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o027:
            raise RotationError("UNSAFE_CERTIFICATE_DIRECTORY")
        # mkdir(mode=0750) is filtered by the receiver's umask 0077. Give only
        # the explicitly authorized Broker group read/traverse after rejecting
        # unsafe ownership/modes; never normalize an unsafe directory first.
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            opened = os.fstat(fd)
            if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                raise RotationError("UNSAFE_CERTIFICATE_DIRECTORY")
            os.fchown(fd, -1, self.gid)
            os.fchmod(fd, 0o750)
            os.fsync(fd)
        finally:
            os.close(fd)

    def _sync(self, path):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _write(self, path, value):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())

    def _state(self, value):
        fd, name = tempfile.mkstemp(prefix=".state-", dir=self.root)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(value, stream, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.root / "state.json")
            self._sync(self.root)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def _load_state(self):
        path = self.root / "state.json"
        if not path.exists() and not path.is_symlink():
            return None
        value = json.loads(_read(path, private=True))
        phases = {"PENDING", "VERIFIED", "ROLLED_BACK", "BLOCKED_FIRST_INSTALL", "BLOCKED_ROLLBACK_FAILED"}
        if (
            not isinstance(value, dict)
            or set(value) != {"phase", "target", "previous"}
            or not isinstance(value["phase"], str)
            or value["phase"] not in phases
            or not isinstance(value["target"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", value["target"])
            or (
                value["previous"] is not None
                and (
                    not isinstance(value["previous"], str)
                    or not re.fullmatch(r"[a-f0-9]{64}", value["previous"])
                )
            )
        ):
            raise RotationError("INVALID_CERTIFICATE_STATE")
        return value

    @contextmanager
    def _locked(self):
        fd = os.open(self.root / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
                raise RotationError("UNSAFE_CERTIFICATE_LOCK")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RotationError("CERTIFICATE_UPDATE_BUSY") from exc
            yield
        finally:
            os.close(fd)

    def _generation(self, name):
        if not isinstance(name, str) or not re.fullmatch(r"[a-f0-9]{64}", name):
            raise RotationError("INVALID_GENERATION")
        path = self.generations / name
        self._directory(path)
        return path

    def _current(self):
        path = self.root / "current"
        if not path.exists() and not path.is_symlink():
            return None
        if not path.is_symlink():
            raise RotationError("CURRENT_MUST_BE_RELATIVE_LINK")
        target = os.readlink(path)
        if not re.fullmatch(r"generations/[a-f0-9]{64}", target):
            raise RotationError("UNSAFE_CURRENT_TARGET")
        self._generation(target.split("/")[1])
        return target.split("/")[1]

    def _switch(self, name):
        if name is None:
            if (self.root / "current").is_symlink():
                (self.root / "current").unlink()
        else:
            self._generation(name)
            fd, temporary = tempfile.mkstemp(prefix=".current-", dir=self.root)
            os.close(fd)
            os.unlink(temporary)
            try:
                os.symlink("generations/" + name, temporary)
                os.replace(temporary, self.root / "current")
            finally:
                if os.path.islink(temporary):
                    os.unlink(temporary)
        self._sync(self.root)

    def _metadata(self, generation):
        return json.loads(_read(self._generation(generation) / "metadata.json", private=True))

    def _check_generation(self, generation):
        path = self._generation(generation)
        if hashlib.sha256(_read(path / "fullchain.pem")).hexdigest() != generation:
            raise RotationError("GENERATION_CONTENT_MISMATCH")
        metadata = validate_certificate(
            path / "fullchain.pem", path / "privkey.pem", self.trust, self.hostname
        )
        if metadata != self._metadata(generation):
            raise RotationError("GENERATION_METADATA_MISMATCH")
        return metadata

    def _verified_reload(self, generation):
        expected = self._metadata(generation)["fingerprint_sha256"].replace(":", "").lower()
        self.reload()
        deadline = time.monotonic() + 8
        while True:
            try:
                actual = self.probe().replace(":", "").lower()
                if actual == expected:
                    return
            except Exception:
                pass  # Each probe must create a new CA/SNI-validating connection.
            if time.monotonic() >= deadline:
                raise RotationError("SERVED_CERTIFICATE_MISMATCH")
            time.sleep(0.1)

    def _apply(self, state):
        target, previous = state["target"], state["previous"]
        try:
            self._check_generation(target)
            self._switch(target)
            self._verified_reload(target)
            self._state(dict(state, phase="VERIFIED"))
            return {"status": "VERIFIED", "generation": target}
        except Exception:
            try:
                self._switch(previous)
                if previous is not None:
                    self._verified_reload(previous)
                    self._state(dict(state, phase="ROLLED_BACK"))
                else:
                    # No previously verified listener exists; callers must keep
                    # ingress closed. A successful HUP is not proof of shutdown.
                    self._state(dict(state, phase="BLOCKED_FIRST_INSTALL"))
            except Exception:
                # Safety signal must survive a full/broken state disk.
                with suppress(Exception):
                    self._state(dict(state, phase="BLOCKED_ROLLBACK_FAILED"))
                raise FailClosedRotationError("CERTIFICATE_ROLLBACK_FAILED") from None
            if previous is None:
                raise FailClosedRotationError("CERTIFICATE_FIRST_INSTALL_FAILED") from None
            raise RotationError("CERTIFICATE_UPDATE_FAILED") from None

    def recover(self, *, pending_only=False):
        with self._locked():
            state = self._load_state()
            if state and state["phase"] == "PENDING":
                return self._apply(state)
            if state and state["phase"].startswith("BLOCKED"):
                raise RotationError("OPERATOR_RECOVERY_REQUIRED")
            if state and not pending_only:
                expected = state["target"] if state["phase"] == "VERIFIED" else state["previous"]
                if self._current() != expected:
                    raise RotationError("CERTIFICATE_STATE_DRIFT")
                metadata = self._check_generation(expected)
                try:
                    matches = (
                        self.probe().replace(":", "").lower()
                        == metadata["fingerprint_sha256"].replace(":", "").lower()
                    )
                except Exception:
                    matches = False
                if not matches:
                    pending = {"phase": "PENDING", "target": expected, "previous": expected}
                    self._state(pending)
                    return self._apply(pending)
            return {"status": "IDLE"}

    def install(self, certificate, private_key):
        with self._locked():
            state = self._load_state()
            if state and state["phase"] == "PENDING":
                raise RotationError("RECOVER_PENDING_UPDATE_FIRST")
            if state and state["phase"].startswith("BLOCKED"):
                raise RotationError("OPERATOR_RECOVERY_REQUIRED")
            previous = self._current()
            temporary = Path(tempfile.mkdtemp(prefix=".staging-", dir=self.root))
            try:
                # Validate the snapshot that will be published, not a path that
                # could change between validation and copying.
                chain = _read(Path(certificate))
                key = _read(Path(private_key), private=True)
                self._write(temporary / "fullchain.pem", chain)
                self._write(temporary / "privkey.pem", key)
                metadata = validate_certificate(
                    temporary / "fullchain.pem", temporary / "privkey.pem", self.trust, self.hostname
                )
                target = hashlib.sha256(chain).hexdigest()
                if previous and previous != target:
                    old = self._metadata(previous)
                    if ssl.cert_time_to_seconds(metadata["not_after"]) < ssl.cert_time_to_seconds(
                        old["not_after"]
                    ):
                        raise RotationError("CERTIFICATE_DOWNGRADE_REJECTED")
                if not (self.generations / target).exists():
                    self._write(temporary / "metadata.json", json.dumps(metadata).encode())
                    for name in ("fullchain.pem", "privkey.pem"):
                        os.chown(temporary / name, self.uid, self.gid)
                        (temporary / name).chmod(0o400)
                    temporary.chmod(0o750)
                    os.chown(temporary, -1, self.gid)
                    self._sync(temporary)
                    os.rename(temporary, self.generations / target)
                    self._sync(self.generations)
                else:
                    if self._check_generation(target) != metadata:
                        raise RotationError("GENERATION_METADATA_MISMATCH")
                if previous == target and state and state.get("phase") == "VERIFIED":
                    try:
                        actual = self.probe().replace(":", "").lower()
                        expected = metadata["fingerprint_sha256"].replace(":", "").lower()
                        if actual == expected:
                            return {"status": "VERIFIED", "generation": target}
                    except Exception:
                        pass
                state = {"phase": "PENDING", "target": target, "previous": previous}
                self._state(state)
                return self._apply(state)
            finally:
                if temporary.exists():
                    shutil.rmtree(temporary)
