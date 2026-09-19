"""Install the reviewed Huahai public-screen static release.

The helper owns only the three reviewed changed files in the fixed ``screen``
root.  It preserves the two already-current shared files and every unrelated
file.  It never edits Nginx, the password gate, the backend, DNS, or TLS.
Python 3.6 and the standard library are sufficient.
"""

import argparse
import contextlib
import errno
import fcntl
import hashlib
import io
import json
import os
import stat
import sys
import tarfile
import uuid
from pathlib import Path

DEFAULT_TARGET_ROOT = Path("/www/wwwroot/huahainongke.com/screen")
DEFAULT_ARCHIVE = Path("/var/tmp/huahai-sensor-bc1779a-20260919/sensor-screen-d20f534.tar.gz")
DEFAULT_BACKUP = Path("/var/tmp/huahai-sensor-bc1779a-20260919/screen-backup")
RELEASE_LOCK = Path("/run/huahai-aquaculture-release.lock")

ARCHIVE_SHA256 = "225a68960c88222cf4682947e155e61b331e7867671cb7c6850238c079164715"

EXPECTED_FILES = (
    "app.js",
    "huahai-dashboard-client.js",
    "aquaculture-shared.js",
    "aquaculture-alert-entry.js",
    "index.html",
)
CHANGED_FILES = ("app.js", "huahai-dashboard-client.js", "index.html")
SWITCH_ORDER = ("huahai-dashboard-client.js", "app.js", "index.html")

EXPECTED_BEFORE_SHA256 = {
    "app.js": "323f9bc7cef18433b413109d833bbf3d1a4933cc16ed6f689f9083afe36ef886",
    "huahai-dashboard-client.js": "0eef4b6eef5bd2256cc37f125bf91a2eac384ed5ef1e6a1a1c19cf589d1819bb",
    "aquaculture-shared.js": "1c06cd7d157c376bbe73aa91417dff9b1f470e571b72eb0d4ad814ee2684a850",
    "aquaculture-alert-entry.js": "8aab38dbb4308f7dd50615069a0c42e282c5abd410d94296a0d8e21c2ae0ec79",
    "index.html": "8205df3c0bc5f5c305ccc495c90a2132d08d0c89c87470f77dd904f6e47dc643",
}
EXPECTED_AFTER_SHA256 = {
    "app.js": "d91c63117e7b7505c9facdf1c3ce1dc96c1fc4be1d6360407b47b8bdc0d17fc5",
    "huahai-dashboard-client.js": "7c222f6002431db11f53b58f8b31d5a4ced1a007ed79a6275d4ae5f266dc632a",
    "aquaculture-shared.js": "1c06cd7d157c376bbe73aa91417dff9b1f470e571b72eb0d4ad814ee2684a850",
    "aquaculture-alert-entry.js": "8aab38dbb4308f7dd50615069a0c42e282c5abd410d94296a0d8e21c2ae0ec79",
    "index.html": "f164e8430e5aad1476ad598e6f3b75d165b12a0455d1436f51ea5c8c63d3004c",
}
EXPECTED_FILE_SIZES = {
    "app.js": 78045,
    "huahai-dashboard-client.js": 12391,
    "aquaculture-shared.js": 11622,
    "aquaculture-alert-entry.js": 373,
    "index.html": 16917,
}

MAX_ARCHIVE_BYTES = 16 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = len(EXPECTED_FILES)
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 4 * 1024 * 1024
TEMP_PREFIX = ".huahai-sensor-screen-static."


class InstallError(RuntimeError):
    """A non-sensitive operator-facing failure code."""

    def __init__(self, code):
        self.code = str(code)
        super().__init__(self.code)


class RollbackError(InstallError):
    pass


def _fail(code):
    raise InstallError(code)


def _absolute(path, code, allow_relative=False):
    value = Path(path)
    if not value.is_absolute() and not allow_relative:
        _fail(code)
    return Path(os.path.abspath(str(value)))


def _lstat(path, code):
    try:
        return os.lstat(str(path))
    except OSError as exc:
        raise InstallError(code) from exc


def _assert_no_symlink_parents(path, include_leaf=True, missing_leaf=False):
    target = Path(path)
    current = target if include_leaf else target.parent
    chain = []
    while True:
        chain.append(current)
        if current == current.parent:
            break
        current = current.parent
    for item in reversed(chain):
        try:
            info = os.lstat(str(item))
        except FileNotFoundError:
            if missing_leaf and item == target:
                continue
            _fail("PATH_MISSING")
        except OSError as exc:
            raise InstallError("PATH_UNREADABLE") from exc
        if stat.S_ISLNK(info.st_mode):
            _fail("SYMLINK_PATH")
        if item != target and not stat.S_ISDIR(info.st_mode):
            _fail("PATH_PARENT_NOT_DIRECTORY")


def _assert_directory(path, missing_ok=False):
    try:
        info = os.lstat(str(path))
    except FileNotFoundError:
        if missing_ok:
            return False
        _fail("DIRECTORY_MISSING")
    except OSError as exc:
        raise InstallError("DIRECTORY_UNREADABLE") from exc
    if stat.S_ISLNK(info.st_mode):
        _fail("SYMLINK_PATH")
    if not stat.S_ISDIR(info.st_mode):
        _fail("PATH_NOT_DIRECTORY")
    return True


def _regular_file_info(path, code):
    info = _lstat(path, code)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        _fail(code)
    if info.st_nlink != 1:
        _fail("HARDLINK_FILE")
    return info


def _read_fd(fd, maximum):
    chunks = []
    total = 0
    while True:
        chunk = os.read(fd, 1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > maximum:
            _fail("FILE_TOO_LARGE")
        chunks.append(chunk)
    return b"".join(chunks)


def _read_regular(path, maximum=MAX_FILE_BYTES):
    _assert_no_symlink_parents(path)
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_NOATIME"):
        flags |= os.O_NOATIME
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        raise InstallError("FILE_UNREADABLE") from exc
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            _fail("FILE_INVALID")
        if before.st_size > maximum:
            _fail("FILE_TOO_LARGE")
        value = _read_fd(fd, maximum)
        after = os.fstat(fd)
        if (before.st_dev, before.st_ino, before.st_size) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
        ):
            _fail("FILE_CHANGED")
        return value
    finally:
        os.close(fd)


def _hash_regular(path):
    _assert_no_symlink_parents(path)
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_NOATIME"):
        flags |= os.O_NOATIME
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        raise InstallError("FILE_UNREADABLE") from exc
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            _fail("FILE_INVALID")
        digest = hashlib.sha256()
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
        after = os.fstat(fd)
        if (before.st_dev, before.st_ino, before.st_size) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
        ):
            _fail("FILE_CHANGED")
        return digest.hexdigest()
    finally:
        os.close(fd)


def _sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def _metadata(info):
    return {
        "mode": stat.S_IMODE(info.st_mode),
        "uid": info.st_uid,
        "gid": info.st_gid,
        "atime_ns": getattr(info, "st_atime_ns", int(info.st_atime * 1000000000)),
        "mtime_ns": getattr(info, "st_mtime_ns", int(info.st_mtime * 1000000000)),
    }


def _metadata_equal(info, expected):
    current = _metadata(info)
    return all(current[key] == expected[key] for key in ("mode", "uid", "gid"))


def _preserve_metadata(path, expected, restore_times=False):
    try:
        os.chmod(str(path), expected["mode"])
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            os.chown(str(path), expected["uid"], expected["gid"])
        if restore_times:
            os.utime(
                str(path),
                ns=(expected["atime_ns"], expected["mtime_ns"]),
            )
    except OSError as exc:
        raise InstallError("FILE_METADATA_FAILED") from exc


def _canonical_member_name(raw_name):
    if not isinstance(raw_name, str) or not raw_name or "\\" in raw_name or "\x00" in raw_name:
        _fail("ARCHIVE_PATH_INVALID")
    if raw_name.startswith("/"):
        _fail("ARCHIVE_PATH_INVALID")
    value = raw_name[:-1] if raw_name.endswith("/") else raw_name
    if value == ".":
        return "."
    if value.startswith("./"):
        value = value[2:]
    parts = value.split("/")
    if not value or any(part in ("", ".", "..") for part in parts):
        _fail("ARCHIVE_PATH_INVALID")
    return value


def _load_archive(archive_path):
    archive_path = _absolute(archive_path, "ARCHIVE_PATH_NOT_ABSOLUTE", allow_relative=True)
    _assert_no_symlink_parents(archive_path)
    info = _regular_file_info(archive_path, "ARCHIVE_NOT_REGULAR")
    if info.st_size > MAX_ARCHIVE_BYTES:
        _fail("ARCHIVE_TOO_LARGE")
    raw_archive = _read_regular(archive_path, MAX_ARCHIVE_BYTES)
    archive_sha256 = _sha256(raw_archive)
    if archive_sha256 != ARCHIVE_SHA256:
        _fail("ARCHIVE_SHA256_MISMATCH")

    files = {}
    seen = set()
    try:
        archive = tarfile.open(fileobj=io.BytesIO(raw_archive), mode="r:gz")  # noqa: SIM115
    except (OSError, tarfile.TarError) as exc:
        raise InstallError("ARCHIVE_UNREADABLE") from exc
    with archive:
        members = archive.getmembers()
        if len(members) != MAX_ARCHIVE_MEMBERS:
            _fail("ARCHIVE_MEMBER_COUNT")
        for member in members:
            canonical = _canonical_member_name(member.name)
            if member.name.endswith("/"):
                _fail("ARCHIVE_PATH_INVALID")
            if canonical in seen:
                _fail("ARCHIVE_DUPLICATE_PATH")
            seen.add(canonical)
            if canonical not in EXPECTED_FILES:
                _fail("ARCHIVE_PATH_NOT_ALLOWED")
            if not member.isfile():
                _fail("ARCHIVE_ENTRY_NOT_REGULAR")
            if member.size != EXPECTED_FILE_SIZES[canonical] or member.size > MAX_FILE_BYTES:
                _fail("ARCHIVE_FILE_SIZE_INVALID")
            extracted = archive.extractfile(member)
            if extracted is None:
                _fail("ARCHIVE_FILE_UNREADABLE")
            value = extracted.read(MAX_FILE_BYTES + 1)
            if len(value) != member.size:
                _fail("ARCHIVE_FILE_SIZE_INVALID")
            if _sha256(value) != EXPECTED_AFTER_SHA256[canonical]:
                _fail("ARCHIVE_FILE_SHA256_MISMATCH")
            files[canonical] = value
    if set(files) != set(EXPECTED_FILES):
        _fail("ARCHIVE_FILE_SET_MISMATCH")
    if sum(len(value) for value in files.values()) > MAX_TOTAL_BYTES:
        _fail("ARCHIVE_TOTAL_TOO_LARGE")
    return {"archive_sha256": archive_sha256, "files": files}


def _scan_tree(root):
    result = {}

    def walk(directory, relative):
        try:
            entries = list(os.scandir(str(directory)))
        except OSError as exc:
            raise InstallError("TARGET_SCAN_FAILED") from exc
        for entry in sorted(entries, key=lambda item: item.name):
            child = Path(entry.path)
            info = _lstat(child, "TARGET_SCAN_FAILED")
            if stat.S_ISLNK(info.st_mode):
                _fail("TARGET_SYMLINK")
            child_relative = relative + entry.name
            if stat.S_ISDIR(info.st_mode):
                walk(child, child_relative + "/")
            elif stat.S_ISREG(info.st_mode):
                result[child_relative] = {
                    "sha256": _hash_regular(child),
                    "metadata": _metadata(info),
                }
            else:
                _fail("TARGET_ENTRY_NOT_REGULAR")

    walk(Path(root), "")
    return result


def _validate_target(target_root):
    target_root = _absolute(target_root, "TARGET_PATH_NOT_ABSOLUTE")
    _assert_no_symlink_parents(target_root)
    _assert_directory(target_root)
    tree = _scan_tree(target_root)
    files = {}
    for name in EXPECTED_FILES:
        path = target_root / name
        _assert_no_symlink_parents(path)
        info = _regular_file_info(path, "TARGET_FILE_NOT_REGULAR")
        value = _read_regular(path)
        digest = _sha256(value)
        if digest != EXPECTED_BEFORE_SHA256[name]:
            _fail("TARGET_BEFORE_SHA256_MISMATCH")
        files[name] = {
            "path": path,
            "old": value,
            "old_sha256": digest,
            "metadata": _metadata(info),
        }
    return {"root": target_root, "tree": tree, "files": files}


def _validate_backup(backup_dir):
    backup_dir = _absolute(backup_dir, "BACKUP_PATH_NOT_ABSOLUTE")
    _assert_no_symlink_parents(backup_dir, include_leaf=False)
    try:
        os.lstat(str(backup_dir))
    except FileNotFoundError:
        return backup_dir
    except OSError as exc:
        raise InstallError("BACKUP_PATH_UNREADABLE") from exc
    _fail("BACKUP_ALREADY_EXISTS")


def _open_directory(path):
    flags = os.O_RDONLY
    if hasattr(os, "O_DIRECTORY"):
        flags |= os.O_DIRECTORY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        return os.open(str(path), flags)
    except OSError as exc:
        raise InstallError("DIRECTORY_UNREADABLE") from exc


def _fsync_directory(path):
    fd = _open_directory(path)
    try:
        os.fsync(fd)
    except OSError as exc:
        raise InstallError("DIRECTORY_FSYNC_FAILED") from exc
    finally:
        os.close(fd)


@contextlib.contextmanager
def _release_lock(lock_path):
    if lock_path is None:
        yield
        return
    lock_path = _absolute(lock_path, "LOCK_PATH_NOT_ABSOLUTE")
    _assert_no_symlink_parents(lock_path, include_leaf=False)
    flags = os.O_RDWR | os.O_CREAT
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(str(lock_path), flags, 0o600)
    except OSError as exc:
        raise InstallError("LOCK_OPEN_FAILED") from exc
    locked = False
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            _fail("LOCK_NOT_REGULAR")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                raise InstallError("LOCK_BUSY") from exc
            raise InstallError("LOCK_ACQUIRE_FAILED") from exc
        locked = True
        yield
    finally:
        if locked:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
        else:
            os.close(fd)


def _mkdir_private(path):
    parent = Path(path).parent
    _assert_no_symlink_parents(path, include_leaf=False)
    try:
        os.mkdir(str(path), 0o700)
    except FileExistsError:
        _fail("BACKUP_ALREADY_EXISTS")
    except OSError as exc:
        raise InstallError("BACKUP_CREATE_FAILED") from exc
    try:
        os.chmod(str(path), 0o700)
        info = _lstat(path, "BACKUP_CREATE_FAILED")
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            _fail("BACKUP_NOT_PRIVATE")
        if stat.S_IMODE(info.st_mode) != 0o700:
            _fail("BACKUP_NOT_PRIVATE")
        _fsync_directory(parent)
    except Exception:
        # Preserve a newly-created recovery point for operator inspection.
        raise


def _write_exclusive(path, value, mode=0o600):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(str(path), flags, mode)
    except OSError as exc:
        raise InstallError("FILE_CREATE_FAILED") from exc
    try:
        offset = 0
        while offset < len(value):
            written = os.write(fd, value[offset:])
            if not written:
                _fail("FILE_WRITE_FAILED")
            offset += written
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.chmod(str(path), mode)
    except OSError as exc:
        raise InstallError("FILE_MODE_FAILED") from exc
    info = _regular_file_info(path, "FILE_CREATE_FAILED")
    return (info.st_dev, info.st_ino)


def _temp_path(directory, label):
    return Path(directory) / (TEMP_PREFIX + uuid.uuid4().hex + "." + label + ".tmp")


def _write_temp(directory, label, value, metadata, temps, restore_times=False):
    path = _temp_path(directory, label)
    inode = _write_exclusive(path, value, 0o644)
    temps.append((path, inode))
    _preserve_metadata(path, metadata, restore_times=restore_times)
    return path


def _cleanup_owned_temps(temps):
    for path, inode in temps:
        try:
            info = os.lstat(str(path))
        except OSError:
            continue
        if (info.st_dev, info.st_ino) != inode:
            continue
        with contextlib.suppress(OSError):
            os.unlink(str(path))


def _backup_changed(plan):
    backup_dir = plan["backup_dir"]
    _mkdir_private(backup_dir)
    for name in CHANGED_FILES:
        _write_exclusive(backup_dir / name, plan["target"]["files"][name]["old"], 0o600)
        if _hash_regular(backup_dir / name) != plan["target"]["files"][name]["old_sha256"]:
            _fail("BACKUP_SHA256_MISMATCH")
    metadata = {
        name: {
            "sha256": plan["target"]["files"][name]["old_sha256"],
            "metadata": plan["target"]["files"][name]["metadata"],
        }
        for name in CHANGED_FILES
    }
    _write_exclusive(
        backup_dir / "metadata.json", json.dumps(metadata, sort_keys=True).encode("utf-8"), 0o600
    )
    _fsync_directory(backup_dir)


def _replace_candidate(plan, name, temps):
    record = plan["target"]["files"][name]
    if _hash_regular(record["path"]) != record["old_sha256"]:
        _fail("TARGET_CHANGED")
    temp = _write_temp(
        plan["target"]["root"],
        Path(name).name,
        plan["archive"][name],
        record["metadata"],
        temps,
    )
    try:
        os.replace(str(temp), str(record["path"]))
    except OSError as exc:
        raise InstallError("ATOMIC_SWITCH_FAILED") from exc


def _rollback_changed(plan, switched, temps):
    for name in reversed(switched):
        record = plan["target"]["files"][name]
        current = _hash_regular(record["path"])
        if current == record["old_sha256"]:
            continue
        if current != _sha256(plan["archive"][name]):
            raise RollbackError("ROLLBACK_TARGET_NOT_CANDIDATE")
        backup = plan["backup_dir"] / name
        old = _read_regular(backup)
        if _sha256(old) != record["old_sha256"]:
            raise RollbackError("ROLLBACK_BACKUP_HASH_MISMATCH")
        temp = _write_temp(
            plan["target"]["root"],
            "rollback-" + Path(name).name,
            old,
            record["metadata"],
            temps,
            restore_times=True,
        )
        try:
            os.replace(str(temp), str(record["path"]))
        except OSError as exc:
            raise RollbackError("ROLLBACK_SWITCH_FAILED") from exc
    _fsync_directory(plan["target"]["root"])
    for name in switched:
        record = plan["target"]["files"][name]
        if _hash_regular(record["path"]) != record["old_sha256"]:
            raise RollbackError("ROLLBACK_POSTCHECK_FAILED")
        rollback_info = _regular_file_info(record["path"], "ROLLBACK_FILE_INVALID")
        if not _metadata_equal(rollback_info, record["metadata"]):
            raise RollbackError("ROLLBACK_METADATA_FAILED")


def _postcheck(plan):
    target = plan["target"]
    _assert_no_symlink_parents(target["root"])
    _assert_directory(target["root"])
    current_tree = _scan_tree(target["root"])
    for name in EXPECTED_FILES:
        record = target["files"][name]
        info = _regular_file_info(record["path"], "POSTCHECK_FILE_INVALID")
        if _hash_regular(record["path"]) != _sha256(plan["archive"][name]):
            _fail("POSTCHECK_HASH_FAILED")
        if not _metadata_equal(info, record["metadata"]):
            _fail("POSTCHECK_METADATA_FAILED")
    for name, before in target["tree"].items():
        if name in CHANGED_FILES:
            continue
        after = current_tree.get(name)
        if after is None or after["sha256"] != before["sha256"]:
            _fail("FOREIGN_FILE_CHANGED")
        if not all(
            after["metadata"][key] == before["metadata"][key] for key in ("mode", "uid", "gid", "mtime_ns")
        ):
            _fail("FOREIGN_METADATA_CHANGED")


def _result(status, plan):
    return {
        "status": status,
        "archive_sha256": plan["archive_sha256"],
        "before_sha256": {name: plan["target"]["files"][name]["old_sha256"] for name in CHANGED_FILES},
        "after_sha256": {name: _sha256(plan["archive"][name]) for name in EXPECTED_FILES},
    }


def install(
    target_root=DEFAULT_TARGET_ROOT,
    archive=DEFAULT_ARCHIVE,
    backup_dir=DEFAULT_BACKUP,
    apply=False,
    lock_path=RELEASE_LOCK,
):
    with _release_lock(lock_path):
        target = _validate_target(target_root)
        backup = _validate_backup(backup_dir)
        archive_plan = _load_archive(archive)
        plan = {
            "target": target,
            "backup_dir": backup,
            "archive_sha256": archive_plan["archive_sha256"],
            "archive": archive_plan["files"],
        }
        if not apply:
            return _result("DRY_RUN_OK", plan)

        temps = []
        switched = []
        postcheck_failed = False
        try:
            _backup_changed(plan)
            for name in SWITCH_ORDER:
                _replace_candidate(plan, name, temps)
                # _replace_candidate returns after os.replace(), so the
                # switched marker is set before any following fsync failure.
                switched.append(name)
                _fsync_directory(target["root"])
            try:
                _postcheck(plan)
            except Exception:
                postcheck_failed = True
                raise
            return _result("APPLIED", plan)
        except Exception as exc:
            if switched:
                try:
                    _rollback_changed(plan, switched, temps)
                except Exception as rollback_exc:
                    raise RollbackError("ROLLBACK_FAILED") from rollback_exc
            if postcheck_failed:
                raise InstallError("POSTCHECK_FAILED_ROLLED_BACK") from exc
            raise
        finally:
            _cleanup_owned_temps(temps)


def _emit(value):
    sys.stdout.write(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_TARGET_ROOT)
    parser.add_argument("--archive", type=Path, default=DEFAULT_ARCHIVE)
    parser.add_argument("--backup", type=Path, default=DEFAULT_BACKUP)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = install(args.root, args.archive, args.backup, apply=bool(args.apply))
    except InstallError as exc:
        _emit({"status": "BLOCKED", "reason": exc.code})
        return 1
    except Exception:
        _emit({"status": "BLOCKED", "reason": "UNEXPECTED_FAILURE"})
        return 1
    _emit(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
