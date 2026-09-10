"""Local candidate: bounded receiver update, never certificate delivery or startup.

Run with distro Python -I -B. Console staging and independent approval precede
this script. A failed rollback preserves conflicting files and reports attention.
"""

import argparse
import fcntl
import hashlib
import io
import json
import os
import re
import stat
import tarfile
from pathlib import Path

PACKAGE = Path("/root/huahai-mqtt-stage-b-256798b")
TARGET = Path("/opt/huahai-mqtt-certificate")
CONFIG = Path("/etc/huahai-mqtt/certificate-receiver.json")
ARCHIVE_SOURCE = Path("/root/huahai-mqtt-recovery-740db80/mosquitto-amd64.tar")
BACKUPS = Path("/data/backups/huahai-mqtt-stage-b-receiver")
LOCK = Path("/run/huahai-mqtt-certificate-receiver.lock")
PAYLOAD_SHA = "e2e9ee4037fcda2bab007ec34969236685086a89c60cf9e853f666093d923f89"
MANIFEST_SHA = "bb6428d72d291a1563b42033aa2a857d1024697fe8f6fcdb75524cb861c39cb4"
ARCHIVE_SHA = "4e9e25b56477eacd5538c312233d923577b7035b6b3513c0d04ed84615579a43"
OLD = {
    "mqtt_certificate_ssh_entry.sh": "3d57e36aaae61febbb520c682c57eca66172c5f825e5806480a35c3e52f83378",
    "mqtt_certificate_receive_wrapper.sh": "0db8d9d9413185b9120d230a4558fdf2a7b72cde65555f1431218d2dfb236393",
    "receive_mqtt_certificate.py": "cae32f01dc77f669f865ccd18bfd9d448f23c8a8676094478af9ca79b6cd3d39",
    "mqtt_certificate_rotation.py": "30ca11a7c0e5177517851565a78f1c848f8b8f28c4b2f9c9e25b65460f71bda2",
    "mqtt_certificate_broker.py": "3fd8a3b290299b101f991fc9c7fe6caa60d1bc9e55e242c3c94c15e76cc5fa3a",
    "validate_mqtt_certificate.py": "39b4901889880a326596cf8339139c6dd891e8da6339134463427eddebaffc81",
}
NEW = dict(OLD)
NEW["mqtt_certificate_broker.py"] = "10c3865ce221fe5396e2a1800746e70793da37849dc040c9380db816d95eff3d"
NEW["mqtt_image_identity.py"] = "c1fa73e6d93efe33b4d870aa36571f20f09d5251ace41f4e0e1a13df64fd5b26"
CONFIG_BYTES = b'{"broker_uid":1883,"broker_gid":1883}\n'


class Refused(Exception):
    pass


def sha(data):
    return hashlib.sha256(data).hexdigest()


def strict_json(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise Refused("DUPLICATE_JSON")
            result[key] = value
        return result

    return json.loads(raw, object_pairs_hook=unique)


def valid_config(raw):
    value = strict_json(raw)
    return (
        isinstance(value, dict)
        and set(value) == {"broker_uid", "broker_gid"}
        and all(type(v) is int and v == 1883 for v in value.values())
    )


def proof(value):
    s = value["stat"]
    return {
        "dev": s.st_dev,
        "inode": s.st_ino,
        "mode": stat.S_IMODE(s.st_mode),
        "uid": s.st_uid,
        "gid": s.st_gid,
        "size": s.st_size,
        "mtime_ns": s.st_mtime_ns,
        "sha256": sha(value["data"]),
    }


def root_owned(s):
    return s.st_uid == 0 and s.st_gid == 0


def stable(s):
    # Reading may update atime. Content/ownership/inode/mtime/ctime may not drift.
    return tuple(
        getattr(s, k)
        for k in (
            "st_dev",
            "st_ino",
            "st_mode",
            "st_uid",
            "st_gid",
            "st_nlink",
            "st_size",
            "st_mtime_ns",
            "st_ctime_ns",
        )
    )


def trusted(path, directory=False):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise Refused("UNSAFE_PATH")
    for part in [*reversed(path.parents), path]:
        s = part.lstat()
        if not root_owned(s) or s.st_mode & 0o022 or stat.S_ISLNK(s.st_mode):
            raise Refused("UNTRUSTED_PATH")
        if part != path and not stat.S_ISDIR(s.st_mode):
            raise Refused("UNTRUSTED_PARENT")
    if directory:
        if not stat.S_ISDIR(s.st_mode):
            raise Refused("DIRECTORY_REQUIRED")
    elif not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
        raise Refused("REGULAR_FILE_REQUIRED")
    return s


def snapshot(path, limit=32 * 1024 * 1024):
    s = trusted(path)
    if s.st_size > limit:
        raise Refused("FILE_TOO_LARGE")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if stable(os.fstat(stream.fileno())) != stable(s):
            raise Refused("FILE_CHANGED")
        data = stream.read(limit + 1)
        if len(data) > limit or stable(os.fstat(stream.fileno())) != stable(s):
            raise Refused("FILE_CHANGED")
    return {"stat": s, "data": data}


def same(path, expected):
    if expected is None:
        if os.path.lexists(path):
            raise Refused("UNEXPECTED_PATH")
    else:
        actual = snapshot(path)
        if actual["data"] != expected["data"] or stable(actual["stat"]) != stable(expected["stat"]):
            raise Refused("CONCURRENT_MODIFICATION")


def unpack(raw, manifest_raw):
    if sha(raw) != PAYLOAD_SHA or sha(manifest_raw) != MANIFEST_SHA:
        raise Refused("PACKAGE_HASH_MISMATCH")

    def unique(pairs):
        value = {}
        for k, v in pairs:
            if k in value:
                raise Refused("DUPLICATE_MANIFEST")
            value[k] = v
        return value

    if json.loads(manifest_raw, object_pairs_hook=unique) != NEW:
        raise Refused("MANIFEST_MISMATCH")
    values = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        for member in archive:
            if (
                member.name not in NEW
                or member.name in values
                or not member.isfile()
                or member.size > 1024 * 1024
                or member.pax_headers
            ):
                raise Refused("INVALID_MEMBER")
            if (
                member.uid != 0
                or member.gid != 0
                or member.mode != (0o755 if member.name.endswith(".sh") else 0o644)
            ):
                raise Refused("MEMBER_METADATA")
            content = archive.extractfile(member).read(1024 * 1024 + 1)
            if sha(content) != NEW[member.name]:
                raise Refused("MEMBER_HASH")
            values[member.name] = content
    if set(values) != set(NEW):
        raise Refused("MISSING_MEMBER")
    return values


def syncdir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def exclusive(path, data, mode):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fchmod(stream.fileno(), mode)
        os.fsync(stream.fileno())
    syncdir(Path(path).parent)


class Update:
    def __init__(self, attempt):
        if not re.fullmatch(r"\d{8}T\d{6}Z-[a-f0-9]{8}", attempt):
            raise Refused("INVALID_ATTEMPT")
        self.attempt = attempt
        self.journal = BACKUPS / attempt

    def check(self):
        trusted(PACKAGE, directory=True)
        trusted(TARGET, directory=True)
        trusted(CONFIG.parent, directory=True)
        trusted(BACKUPS.parent, directory=True)
        if os.path.lexists(BACKUPS) and trusted(BACKUPS, directory=True).st_mode & 0o077:
            raise Refused("BACKUP_NOT_PRIVATE")
        if os.path.lexists(self.journal):
            raise Refused("ATTEMPT_EXISTS")
        if os.path.lexists(LOCK):
            s = trusted(LOCK)
            if stat.S_IMODE(s.st_mode) != 0o600:
                raise Refused("LOCK_MODE")
        else:
            trusted(LOCK.parent, directory=True)
        sources = unpack(
            snapshot(PACKAGE / "receiver.tar.gz", 1024 * 1024)["data"],
            snapshot(PACKAGE / "manifest.json", 16384)["data"],
        )
        archive = snapshot(ARCHIVE_SOURCE)
        if sha(archive["data"]) != ARCHIVE_SHA:
            raise Refused("ARCHIVE_HASH")
        before = {}
        for name, digest in OLD.items():
            current = snapshot(TARGET / name, 1024 * 1024)
            if sha(current["data"]) != digest or stat.S_IMODE(current["stat"].st_mode) != (
                0o755 if name.endswith(".sh") else 0o644
            ):
                raise Refused("OLD_SOURCE_MISMATCH")
            before[TARGET / name] = current
        identity = TARGET / "mqtt_image_identity.py"
        same(identity, None)
        before[identity] = None
        artifacts = TARGET / "artifacts"
        if os.path.lexists(artifacts):
            trusted(artifacts, directory=True)
        dest = artifacts / "mosquitto-amd64.tar"
        if os.path.lexists(dest):
            current = snapshot(dest)
            if sha(current["data"]) != ARCHIVE_SHA or stat.S_IMODE(current["stat"].st_mode) != 0o644:
                raise Refused("EXISTING_ARCHIVE_MISMATCH")
            before[dest] = current
        else:
            before[dest] = None
        if os.path.lexists(CONFIG):
            current = snapshot(CONFIG, 4096)
            if stat.S_IMODE(current["stat"].st_mode) != 0o600 or not valid_config(current["data"]):
                raise Refused("CONFIG_MISMATCH")
            before[CONFIG] = current
        else:
            before[CONFIG] = None
        writes = {dest: (archive["data"], 0o644)}
        writes.update(
            {TARGET / n: (sources[n], 0o755 if n.endswith(".sh") else 0o644) for n in sorted(sources)}
        )
        writes[CONFIG] = (before[CONFIG]["data"] if before[CONFIG] else CONFIG_BYTES, 0o600)
        return before, writes, archive

    def journal_write(self, name, value):
        exclusive(self.journal / name, json.dumps(value, sort_keys=True).encode(), 0o600)

    def install_one(self, path, data, mode, expected, record=None):
        trusted(path.parent, directory=True)
        temporary = path.parent / (".receiver-update-" + self.attempt + "-" + path.name)
        exclusive(temporary, data, mode)
        temporary_owned = temporary.lstat()
        try:
            same(path, expected)
            # Record ownership intent before rename so post-rename I/O failure
            # cannot leave an untracked mutation. Rollback accepts only this inode.
            if record is not None:
                record(snapshot(temporary))
            if expected is None:
                os.link(temporary, path, follow_symlinks=False)
                temporary.unlink()
            else:
                os.replace(temporary, path)
            syncdir(path.parent)
        finally:
            if os.path.lexists(temporary):
                current = snapshot(temporary)
                if (
                    current["stat"].st_ino != temporary_owned.st_ino
                    or current["stat"].st_dev != temporary_owned.st_dev
                    or current["data"] != data
                ):
                    raise Refused("TEMPORARY_REPLACED")
                temporary.unlink()
                syncdir(temporary.parent)
        return snapshot(path)

    def apply_locked(self):
        before, writes, archive = self.check()
        created = []
        applied = []
        for directory in (BACKUPS, self.journal):
            if not os.path.lexists(directory):
                directory.mkdir(mode=0o700)
                syncdir(directory.parent)
            elif directory == self.journal:
                raise Refused("ATTEMPT_EXISTS")
        self.journal_write(
            "started.json", {"attempt": self.attempt, "nonce": os.urandom(16).hex(), "payload": PAYLOAD_SHA}
        )
        metadata = {}
        for index, (path, original) in enumerate(before.items()):
            if original is not None:
                exclusive(self.journal / ("before-" + str(index)), original["data"], 0o600)
                s = original["stat"]
                metadata[str(path)] = {
                    "backup": "before-" + str(index),
                    **proof(original),
                    "atime_ns": s.st_atime_ns,
                }
            else:
                metadata[str(path)] = None
        self.journal_write("backup.json", metadata)
        try:
            same(ARCHIVE_SOURCE, archive)
            directory = TARGET / "artifacts"
            if not os.path.lexists(directory):
                directory.mkdir(mode=0o755)
                directory.chmod(0o755)
                syncdir(directory.parent)
                created.append((directory, directory.lstat().st_ino))
            for path, (data, mode) in writes.items():

                def record(value, path=path):
                    self.journal_write(
                        "intent-" + str(len(applied)) + ".json",
                        {
                            "path": str(path),
                            "temporary": str(
                                path.parent / (".receiver-update-" + self.attempt + "-" + path.name)
                            ),
                            "post": proof(value),
                        },
                    )
                    applied.append((path, value))

                post = self.install_one(path, data, mode, before[path], record)
                applied[-1] = (path, post)
            for path, post in applied:
                same(path, post)
            same(ARCHIVE_SOURCE, archive)
            self.journal_write("completed.json", {"status": "RECEIVER_UPDATED", "services_started": False})
            return {"status": "RECEIVER_UPDATED", "services_started": False}
        except Exception:
            incomplete = False
            for path, post in reversed(applied):
                try:
                    old = before[path]
                    try:
                        same(path, old)
                        continue  # The attempted rename did not happen.
                    except Refused:
                        pass
                    # A successful rename changes ctime; inode/content/mode are
                    # the postimage proof if failure occurred before snapshot.
                    actual = snapshot(path)
                    fields = (
                        "st_dev",
                        "st_ino",
                        "st_mode",
                        "st_uid",
                        "st_gid",
                        "st_nlink",
                        "st_size",
                        "st_mtime_ns",
                    )
                    if actual["data"] != post["data"] or any(
                        getattr(actual["stat"], f) != getattr(post["stat"], f) for f in fields
                    ):
                        raise Refused("POSTIMAGE_CHANGED")
                    if old is None:
                        path.unlink()
                        syncdir(path.parent)
                    else:
                        self.install_one(path, old["data"], stat.S_IMODE(old["stat"].st_mode), actual)
                        os.utime(
                            path, ns=(old["stat"].st_atime_ns, old["stat"].st_mtime_ns), follow_symlinks=False
                        )
                        syncdir(path.parent)
                except Exception:
                    incomplete = True
            for directory, inode in reversed(created):
                try:
                    if directory.lstat().st_ino != inode:
                        raise Refused("DIRECTORY_CHANGED")
                    directory.rmdir()
                    syncdir(directory.parent)
                except Exception:
                    incomplete = True
            for path, old in before.items():
                try:
                    if old is None:
                        same(path, None)
                    else:
                        actual = snapshot(path)
                        if actual["data"] != old["data"] or stat.S_IMODE(
                            actual["stat"].st_mode
                        ) != stat.S_IMODE(old["stat"].st_mode):
                            raise Refused("ROLLBACK_TARGET_DRIFT")
                except Exception:
                    incomplete = True
            self.journal_write(
                "failed.json", {"status": "ROLLBACK_INCOMPLETE" if incomplete else "ROLLED_BACK"}
            )
            raise Refused("ROLLBACK_INCOMPLETE" if incomplete else "ROLLED_BACK") from None

    def interrupted_plan(self):
        """Read only, using fixed target whitelist and durable pre-rename proofs."""
        if (
            trusted(BACKUPS, directory=True).st_mode & 0o077
            or trusted(self.journal, directory=True).st_mode & 0o077
        ):
            raise Refused("JOURNAL_NOT_PRIVATE")
        if os.path.lexists(self.journal / "completed.json"):
            raise Refused("ALREADY_COMPLETED")
        started = strict_json(snapshot(self.journal / "started.json", 4096)["data"])
        if (
            set(started) != {"attempt", "nonce", "payload"}
            or started["attempt"] != self.attempt
            or started["payload"] != PAYLOAD_SHA
            or not re.fullmatch("[a-f0-9]{32}", started["nonce"])
        ):
            raise Refused("JOURNAL_SOURCE_MISMATCH")
        metadata = strict_json(snapshot(self.journal / "backup.json", 16384)["data"])
        paths = [
            *(TARGET / n for n in OLD),
            TARGET / "mqtt_image_identity.py",
            TARGET / "artifacts/mosquitto-amd64.tar",
            CONFIG,
        ]
        if set(metadata) != {str(p) for p in paths}:
            raise Refused("BACKUP_PATH_MISMATCH")
        originals = {}
        for index, path in enumerate(paths):
            old = metadata[str(path)]
            if old is None:
                if path.name in OLD:
                    raise Refused("MISSING_OLD_BACKUP")
                originals[path] = None
                continue
            if set(old) != {
                "backup",
                "dev",
                "inode",
                "mode",
                "uid",
                "gid",
                "size",
                "mtime_ns",
                "sha256",
                "atime_ns",
            } or old["backup"] != "before-" + str(index):
                raise Refused("BACKUP_METADATA")
            if any(
                type(old[k]) is not int or old[k] < 0
                for k in ("dev", "inode", "mode", "uid", "gid", "size", "mtime_ns", "atime_ns")
            ):
                raise Refused("BACKUP_METADATA")
            raw = snapshot(self.journal / old["backup"])["data"]
            expected = OLD.get(path.name, ARCHIVE_SHA if path.name == "mosquitto-amd64.tar" else sha(raw))
            if (
                sha(raw) != old["sha256"]
                or sha(raw) != expected
                or old["uid"] != 0
                or old["gid"] != 0
                or old["mode"]
                != (0o600 if path == CONFIG else (0o755 if path.name.endswith(".sh") else 0o644))
            ):
                raise Refused("BACKUP_HASH_OR_MODE")
            if path == CONFIG and not valid_config(raw):
                raise Refused("BACKUP_CONFIG")
            if path.name == "mqtt_image_identity.py":
                raise Refused("UNEXPECTED_OLD_IDENTITY")
            originals[path] = (old, raw)
        intents = []
        files = sorted(self.journal.glob("intent-*.json"), key=lambda p: p.name)
        if len(files) > len(paths) or {p.name for p in files} != {
            "intent-" + str(i) + ".json" for i in range(len(files))
        }:
            raise Refused("INTENT_SEQUENCE")
        seen = set()
        write_order = [TARGET / "artifacts/mosquitto-amd64.tar", *(TARGET / n for n in sorted(NEW)), CONFIG]
        for sequence, item in enumerate(files):
            intent = strict_json(snapshot(item, 4096)["data"])
            if set(intent) != {"path", "temporary", "post"}:
                raise Refused("INTENT_SCHEMA")
            path = Path(intent["path"])
            if path not in paths or path in seen or path != write_order[sequence]:
                raise Refused("INTENT_PATH")
            seen.add(path)
            temporary = path.parent / (".receiver-update-" + self.attempt + "-" + path.name)
            if intent["temporary"] != str(temporary):
                raise Refused("TEMPORARY_PATH")
            post = intent["post"]
            expected = NEW.get(
                path.name,
                ARCHIVE_SHA
                if path.name == "mosquitto-amd64.tar"
                else (metadata[str(CONFIG)]["sha256"] if metadata[str(CONFIG)] else sha(CONFIG_BYTES)),
            )
            if (
                set(post) != {"dev", "inode", "mode", "uid", "gid", "size", "mtime_ns", "sha256"}
                or post["sha256"] != expected
                or post["uid"] != 0
                or post["gid"] != 0
                or post["mode"]
                != (0o600 if path == CONFIG else (0o755 if path.name.endswith(".sh") else 0o644))
            ):
                raise Refused("POSTIMAGE_PROOF")
            if any(
                type(post[k]) is not int or post[k] < 0
                for k in ("dev", "inode", "mode", "uid", "gid", "size", "mtime_ns")
            ):
                raise Refused("POSTIMAGE_PROOF")
            target = self.match_post(path, post, temporary)
            state = (
                "changed"
                if target
                else "unchanged"
                if self.matches_original(path, originals[path])
                else "drift"
            )
            temp_state = (
                "absent"
                if not os.path.lexists(temporary)
                else "owned"
                if self.match_post(temporary, post, path)
                else "drift"
            )
            intents.append((path, temporary, post, originals[path], state, temp_state))
        if any(not self.matches_original(path, originals[path]) for path in paths if path not in seen):
            raise Refused("UNTOUCHED_TARGET_DRIFT")
        return intents

    def match_post(self, path, expected, other):
        if not os.path.lexists(path):
            return False
        # A crash between link and unlink leaves exactly two owned names. No
        # unrelated hardlinks may be accepted or removed.
        st = path.lstat()
        if st.st_nlink == 2:
            if not os.path.lexists(other):
                return False
            other_stat = other.lstat()
            if (
                (st.st_dev, st.st_ino) != (other_stat.st_dev, other_stat.st_ino)
                or other_stat.st_nlink != 2
                or stat.S_ISLNK(st.st_mode)
            ):
                return False
            trusted(path.parent, directory=True)
            if not root_owned(st) or not stat.S_ISREG(st.st_mode) or st.st_size > 32 * 1024 * 1024:
                return False
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as f:
                if stable(os.fstat(f.fileno())) != stable(st):
                    return False
                raw = f.read(32 * 1024 * 1024 + 1)
                if stable(os.fstat(f.fileno())) != stable(st):
                    return False
            return proof({"stat": st, "data": raw}) == expected
        try:
            return proof(snapshot(path)) == expected
        except (Refused, OSError):
            return False

    def matches_original(self, path, original):
        if original is None:
            return not os.path.lexists(path)
        try:
            value = snapshot(path)
            return proof(value) == {k: v for k, v in original[0].items() if k not in {"backup", "atime_ns"}}
        except (Refused, OSError):
            return False

    def inspect_interrupted(self):
        plan = self.interrupted_plan()
        return {
            "status": "INTERRUPTED_INSPECTED",
            "changed": sum(x[4] == "changed" for x in plan),
            "unchanged": sum(x[4] == "unchanged" for x in plan),
            "drift": sum(x[4] == "drift" or x[5] == "drift" for x in plan),
            "services_started": False,
        }

    def recover_locked(self):
        plan = self.interrupted_plan()
        if any(x[4] == "drift" or x[5] == "drift" for x in plan):
            raise Refused("RECOVERY_DRIFT")
        if os.path.lexists(self.journal / "recovery-started.json"):
            raise Refused("RECOVERY_ALREADY_ATTEMPTED")
        self.journal_write("recovery-started.json", {"nonce": os.urandom(16).hex()})
        try:
            for path, temp, post, original, state, temp_state in reversed(plan):
                if temp_state == "owned":
                    if not self.match_post(temp, post, path):
                        raise Refused("RECOVERY_TEMP_DRIFT")
                    temp.unlink()
                    syncdir(temp.parent)
                if state == "changed":
                    if not self.match_post(path, post, temp):
                        raise Refused("RECOVERY_TARGET_DRIFT")
                    current = snapshot(path)
                    if original is None:
                        path.unlink()
                        syncdir(path.parent)
                    else:
                        self.install_one(path, original[1], original[0]["mode"], current)
                        os.utime(
                            path, ns=(original[0]["atime_ns"], original[0]["mtime_ns"]), follow_symlinks=False
                        )
                        syncdir(path.parent)
                elif not self.matches_original(path, original):
                    raise Refused("RECOVERY_ORIGINAL_DRIFT")
            # Newly restored files have new inodes, but every original byte and
            # permission must be proven again before claiming completed recovery.
            metadata = strict_json(snapshot(self.journal / "backup.json", 16384)["data"])
            paths = [
                *(TARGET / n for n in OLD),
                TARGET / "mqtt_image_identity.py",
                TARGET / "artifacts/mosquitto-amd64.tar",
                CONFIG,
            ]
            if set(metadata) != {str(p) for p in paths}:
                raise Refused("BACKUP_PATH_MISMATCH")
            for path in paths:
                old = metadata[str(path)]
                if old is None:
                    same(path, None)
                else:
                    actual = snapshot(path)
                    if (
                        sha(actual["data"]) != old["sha256"]
                        or stat.S_IMODE(actual["stat"].st_mode) != old["mode"]
                    ):
                        raise Refused("RECOVERY_FINAL_DRIFT")
            self.journal_write("recovered.json", {"status": "INTERRUPTED_RECOVERED"})
            return {"status": "INTERRUPTED_RECOVERED", "services_started": False}
        except Exception:
            self.journal_write("recovery-failed.json", {"status": "RECOVERY_INCOMPLETE"})
            raise Refused("RECOVERY_INCOMPLETE") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("check", "apply", "inspect-interrupted", "recover"))
    parser.add_argument("--attempt", required=True)
    args = parser.parse_args()
    try:
        if os.geteuid() != 0:
            raise Refused("ROOT_REQUIRED")
        trusted(Path(__file__).absolute())
        os.umask(0o077)
        updater = Update(args.attempt)
        if args.phase == "check":
            updater.check()
            result = {"status": "RECEIVER_UPDATE_CHECKED", "services_started": False}
        elif args.phase == "inspect-interrupted":
            result = updater.inspect_interrupted()
        else:
            trusted(LOCK.parent, directory=True)
            fd = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            try:
                s = trusted(LOCK)
                if stat.S_IMODE(s.st_mode) != 0o600 or os.fstat(fd) != s:
                    raise Refused("LOCK_MISMATCH")
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = updater.apply_locked() if args.phase == "apply" else updater.recover_locked()
            finally:
                os.close(fd)
        print(json.dumps(result))
        return 0
    except Exception as error:
        code = (
            str(error)
            if isinstance(error, Refused) and re.fullmatch("[A-Z_]+", str(error))
            else "UPDATE_FAILED"
        )
        print(json.dumps({"status": "FAILED", "code": code}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
