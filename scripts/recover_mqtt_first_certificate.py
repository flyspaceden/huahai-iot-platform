"""One fixed first-certificate incident; no resend, container creation or migration.

New attempt journals never alter old switch markers. Interruption requires
inspection; do not repeat execute or fabricate certificate VERIFIED state.
"""

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
import types
from pathlib import Path

STAGE = Path("/root/huahai-mqtt-stage-b-256798b")
SWITCH_SHA = "7b74eb0ad5a0385370f679275e14690a3d4ebb3709692b135e3cd537281c8bfe"
SOURCE = "20260910T023933Z-dba85d4a"
NEW_ID = "bdd0453f1e8a12f3db4e5b475cb3907cb0df0931a8e01d348895817d399c1c30"
TARGET = "b92a1a2ac95ebefa1ac3f32e94e21aaef94f03fdcf8b12eb5eea72aa7e5f336b"
OLD_ROTATION = "30ca11a7c0e5177517851565a78f1c848f8b8f28c4b2f9c9e25b65460f71bda2"
FIXED_ROTATION = "effa36efcb8b1d3981755ddd9088b7281d1661eea9ccbf625726a6d5df65ea5f"
JOURNALS = Path("/data/backups/huahai-mqtt-first-certificate-recovery")


def load_switch():
    path = STAGE / "mqtt_stage_b_switch.py"
    for p in [*reversed(path.parents), path]:
        s = p.lstat()
        if s.st_uid != 0 or s.st_mode & 0o022 or stat.S_ISLNK(s.st_mode):
            raise RuntimeError("UNTRUSTED_SWITCH")
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_size > 100000:
        raise RuntimeError("UNTRUSTED_SWITCH")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SWITCH_SHA:
        raise RuntimeError("SWITCH_HASH")
    module = types.ModuleType("fixed_stage_b_switch")
    module.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), module.__dict__)
    return module


class Recovery:
    def __init__(self, attempt, sw):
        sw.need(bool(re.fullmatch(r"\d{8}T\d{6}Z-[a-f0-9]{8}", attempt)) and attempt != SOURCE, "ATTEMPT")
        self.sw = sw
        self.fs, self.transport = sw.dependencies()
        self.source = sw.Switch(SOURCE, self.fs, self.transport)
        self.attempt = attempt
        self.journal = JOURNALS / attempt

    def check(self):
        s = self.sw
        f = self.fs
        s.need(not os.path.lexists(self.journal), "RECOVERY_ALREADY_ATTEMPTED")
        f.trusted(JOURNALS.parent, directory=True)
        if os.path.lexists(JOURNALS):
            s.need(not f.trusted(JOURNALS, directory=True).st_mode & 0o077, "RECOVERY_ROOT_MODE")
        s.need(
            self.source.read("rolled-back.json") == {"status": "PRIVATE_SWITCH_ROLLED_BACK"},
            "SOURCE_NOT_ROLLED_BACK",
        )
        _, values = self.source.read_backup()
        for path, (raw, _, proof) in values.items():
            current = f.snapshot(path)
            s.need(current["data"] == raw and f.proof(current) == proof, "ORIGINAL_TRANSPORT_DRIFT")
        old = s.container(s.OLD_ID)
        new = s.container(NEW_ID)
        s.validate_container(old, new=False, attempt=SOURCE, expected_id=s.OLD_ID, running=True)
        s.validate_container(new, new=True, attempt=SOURCE, expected_id=NEW_ID, running=False)
        s.need(old["Name"] == "/" + s.NAME and new["Name"] == "/" + self.source.failedname, "CONTAINER_NAMES")
        s.need(s.container(self.source.oldname, optional=True) is None, "OLD_BACKUP_NAME_OCCUPIED")
        state = f.strict_json(s.secure_bytes(s.CERTS / "state.json"))
        s.need(
            state == {"phase": "BLOCKED_FIRST_INSTALL", "target": TARGET, "previous": None}
            and not os.path.lexists(s.CERTS / "current"),
            "NOT_FIXED_BLOCKED_STATE",
        )
        rotation = f.snapshot(s.RECEIVER / "mqtt_certificate_rotation.py")
        s.need(s.digest(rotation["data"]) in (OLD_ROTATION, FIXED_ROTATION), "ROTATION_SOURCE_DRIFT")
        for name, sha in f.NEW.items():
            if name != "mqtt_certificate_rotation.py":
                s.secure_bytes(s.RECEIVER / name, sha)
        fixed = s.secure_bytes(STAGE / "mqtt_certificate_rotation.py", FIXED_ROTATION)
        units = self.source.units()
        s.need(units[s.SERVICES[0]] and all(units[t] for t in s.TIMERS), "OLD_MQTT_NOT_ACTIVE")
        self.source.healthy()
        return rotation, fixed

    def engine(self):
        s = self.sw
        # Execute only verified module bytes, register their exact dependency
        # names so root's ambient Python import paths cannot supply code.
        modules = {}
        for name, sha in [
            ("validate_mqtt_certificate", self.fs.NEW["validate_mqtt_certificate.py"]),
            ("mqtt_certificate_rotation", FIXED_ROTATION),
            ("mqtt_certificate_broker", self.fs.NEW["mqtt_certificate_broker.py"]),
        ]:
            path = s.RECEIVER / (name + ".py")
            raw = s.secure_bytes(path, sha)
            value = types.ModuleType(name)
            value.__file__ = str(path)
            exec(compile(raw, str(path), "exec"), value.__dict__)
            sys.modules[name] = value
            modules[name] = value
        operations = modules["mqtt_certificate_broker"].BrokerTLSOperations(
            s.NAME,
            s.CERTS,
            "/etc/ssl/certs/ca-certificates.crt",
            "iot-admin.huahainongke.com",
            "172.17.228.115",
            8883,
            1883,
            1883,
        )
        return modules["mqtt_certificate_rotation"].CertificateRotation(
            s.CERTS,
            "/etc/ssl/certs/ca-certificates.crt",
            "iot-admin.huahainongke.com",
            operations.reload,
            operations.probe,
            broker_uid=1883,
            broker_gid=1883,
        )

    def execute(self):
        rotation, fixed = self.check()
        s = self.sw
        f = self.fs
        if not JOURNALS.exists():
            JOURNALS.mkdir(mode=0o700)
            f.syncdir(JOURNALS.parent)
        self.journal.mkdir(mode=0o700)
        f.syncdir(JOURNALS)
        runtime = s.Switch(SOURCE, f, self.transport)
        runtime.journal = self.journal
        hashes = {}
        for name in ("prepare-started.json", "backup.json", "before-0", "before-1", "before-2", "before-3"):
            raw = f.snapshot(self.source.journal / name)["data"]
            hashes[name] = s.digest(raw)
            f.exclusive(self.journal / name, raw, 0o600)
        runtime.read_backup()
        runtime.write(
            "resumed-from.json",
            {
                "source": SOURCE,
                "attempt": self.attempt,
                "source_hashes": hashes,
                "new_id": NEW_ID,
                "target": TARGET,
                "nonce": os.urandom(16).hex(),
            },
        )
        f.exclusive(self.journal / "rotation-before.py", rotation["data"], 0o600)
        runtime.write("rotation-intent.json", {"before": f.proof(rotation), "after": FIXED_ROTATION})
        if s.digest(rotation["data"]) != FIXED_ROTATION:
            f.Update(self.attempt).install_one(
                s.RECEIVER / "mqtt_certificate_rotation.py",
                fixed,
                stat.S_IMODE(rotation["stat"].st_mode),
                rotation,
            )
        s.secure_bytes(s.RECEIVER / "mqtt_certificate_rotation.py", FIXED_ROTATION)
        try:
            runtime.write("stop-intent.json", {"old_id": s.OLD_ID, "new_id": NEW_ID})
            runtime.stop_mqtt()
            s.validate_container(s.container(s.OLD_ID), new=False, attempt=SOURCE, expected_id=s.OLD_ID)
            s.run(["docker", "stop", "--time", "15", s.OLD_ID])
            s.run(["docker", "rename", s.OLD_ID, runtime.oldname])
            runtime.write("reuse-intent.json", {"id": NEW_ID, "name": s.NAME})
            runtime.write("new-container.json", {"id": NEW_ID})
            s.validate_container(
                s.container(NEW_ID), new=True, attempt=SOURCE, expected_id=NEW_ID, running=False
            )
            s.run(["docker", "rename", NEW_ID, s.NAME])
            runtime.write(
                "create-intent.json", {"attempt": SOURCE, "image": s.IMAGE, "reused_not_created": True}
            )
            runtime.write("prepared.json", {"status": "PRIVATE_BROKER_PREPARED", "id": NEW_ID})
            engine = self.engine()
            with engine._locked():
                blocked = engine._load_state()
                s.need(
                    blocked == {"phase": "BLOCKED_FIRST_INSTALL", "target": TARGET, "previous": None},
                    "CERTIFICATE_STATE_CHANGED",
                )
                metadata = engine._check_generation(TARGET)  # actual chain/key/SAN/expiry validation
                runtime.write(
                    "certificate-transition-intent.json",
                    {"target": TARGET, "fingerprint": metadata["fingerprint_sha256"]},
                )
                pending = dict(blocked, phase="PENDING")
                engine._state(pending)
                s.need(
                    engine._apply(pending) == {"status": "VERIFIED", "generation": TARGET},
                    "ACTUAL_CERTIFICATE_NOT_VERIFIED",
                )
            result = runtime.finish()
            runtime.write(
                "recovery-completed.json", {"status": "FIRST_CERTIFICATE_RECOVERED", "target": TARGET}
            )
            return result
        except Exception:
            # A rename may succeed even if its command result was lost. Resolve
            # only the fixed known ID; never retry rename or create blindly.
            new = s.container(NEW_ID)
            s.validate_container(new, new=True, attempt=SOURCE, expected_id=NEW_ID)
            if new["Name"] == "/" + s.NAME and not (self.journal / "create-intent.json").exists():
                runtime.write(
                    "create-intent.json", {"attempt": SOURCE, "image": s.IMAGE, "reused_not_created": True}
                )
            runtime.rollback()
            raise s.Refused("FIRST_CERTIFICATE_FAILED_ROLLED_BACK") from None


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("phase", choices=("check", "execute"))
    p.add_argument("--attempt", required=True)
    a = p.parse_args()
    try:
        if os.geteuid() != 0:
            raise RuntimeError("ROOT_REQUIRED")
        os.umask(0o077)
        s = load_switch()
        s.secure_bytes(Path(__file__).absolute())
        event = Recovery(a.attempt, s)
        event.fs.trusted(s.LOCK.parent, directory=True)
        fd = os.open(s.LOCK, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = event.fs.trusted(s.LOCK)
            s.need(stat.S_IMODE(info.st_mode) == 0o600 and os.fstat(fd) == info, "LOCK_MISMATCH")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if a.phase == "check":
                event.check()
                result = {"status": "FIRST_CERTIFICATE_RECOVERY_CHECKED", "services_started": False}
            else:
                result = event.execute()
        finally:
            os.close(fd)
        print(json.dumps(result))
        return 0
    except Exception:
        print('{"status":"FIRST_CERTIFICATE_RECOVERY_REQUIRES_ATTENTION"}')
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
