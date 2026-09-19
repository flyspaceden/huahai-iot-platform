"""Install the reviewed Huahai IoT admin API-mode static archive.

This helper deliberately owns only the static admin root.  It does not edit
Nginx, systemd, the backend, DNS, certificates, or any other website asset.
The default mode is a read-only dry-run; ``--apply`` is required to write.

The script is intentionally compatible with the Python 3.6 runtime available
on the website server.  It has no third-party dependencies.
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
import time
import uuid
from pathlib import Path, PurePosixPath

DEFAULT_TARGET_ROOT = Path("/var/www/huahai-iot-admin/dist/api")
DEFAULT_ARCHIVE = Path("/data/releases/sensor-admin-bc1779a.tar.gz")
DEFAULT_BACKUP_PARENT = Path("/var/backups/huahai-iot-admin-static")
RELEASE_LOCK = Path("/run/huahai-aquaculture-release.lock")

ARCHIVE_SHA256 = "3c2ce31eb4b8e2002245957c441a09516abddbd5cd92037a5ca71e35fc7bc0ed"
EXPECTED_OLD_INDEX_SHA256 = "5d602dc52ce2447802e07573492c19a3fdc596dceaa1507a8ae1de5497ec8ec3"

EXPECTED_FILES = (
    "index.html",
    "assets/index-Cofct0Ys.css",
    "assets/index-DNlNQRn6.js",
)
EXPECTED_FILE_SHA256 = {
    "index.html": "4596a53feef9f273254facc755fcb17f135b8693d4e5ad99cad15a896e7bbb09",
    "assets/index-Cofct0Ys.css": "b7ddeba277bf147eabd6cd07de9d114e048cd8cc11cb7bd42d758f8caff492c8",
    "assets/index-DNlNQRn6.js": "3ad7fdd896176f707010195fc243309623c172379896e1acaca0d82f2218cffc",
}
EXPECTED_FILE_SIZES = {
    "index.html": 529,
    "assets/index-Cofct0Ys.css": 25222,
    "assets/index-DNlNQRn6.js": 461923,
}

MAX_ARCHIVE_BYTES = 16 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 16
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 4 * 1024 * 1024
TEMP_PREFIX = ".huahai-sensor-admin-static."


class InstallError(RuntimeError):
    """A deliberately non-sensitive, operator-facing failure."""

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
    # normpath is lexical and does not follow symlinks.  The caller then
    # checks every existing parent with lstat().
    return Path(os.path.abspath(str(value)))


def _lstat(path, code):
    try:
        return os.lstat(str(path))
    except OSError as exc:
        raise InstallError(code) from exc


def _assert_no_symlink_parents(path, include_leaf=True, missing_leaf=False):
    """Reject symlinks in every lexical parent of *path*.

    This is intentionally lstat-based.  ``Path.resolve`` would turn an
    untrusted symlink into a trusted-looking path before the check.
    """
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
            raise InstallError("PATH_MISSING") from None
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


def _regular_file_info(path, code="FILE_INVALID", owner=None):
    info = _lstat(path, code)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        _fail(code)
    if info.st_nlink != 1:
        _fail("HARDLINK_FILE")
    if owner is not None and info.st_uid != owner:
        _fail("FILE_OWNER_INVALID")
    return info


def _read_fd(fd, maximum=None):
    chunks = []
    total = 0
    while True:
        chunk = os.read(fd, 1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if maximum is not None and total > maximum:
            _fail("FILE_TOO_LARGE")
        chunks.append(chunk)
    return b"".join(chunks)


def _read_regular(path, maximum=None):
    """Read one regular file through an O_NOFOLLOW descriptor."""
    _assert_no_symlink_parents(path)
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        raise InstallError("FILE_UNREADABLE") from exc
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            _fail("FILE_INVALID")
        if maximum is not None and before.st_size > maximum:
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


def _sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def _sha256_file(path):
    raw = _read_regular(path)
    return _sha256(raw)


def _canonical_member_name(raw_name):
    if not isinstance(raw_name, str):
        _fail("ARCHIVE_PATH_INVALID")
    if not raw_name or "\\" in raw_name or "\x00" in raw_name:
        _fail("ARCHIVE_PATH_INVALID")
    if raw_name.startswith("/"):
        _fail("ARCHIVE_PATH_INVALID")
    trailing = raw_name.endswith("/")
    value = raw_name[:-1] if trailing else raw_name
    if value == ".":
        return "."
    if value.startswith("./"):
        value = value[2:]
    if value == "":
        return "."
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        _fail("ARCHIVE_PATH_INVALID")
    return value


def _load_archive(
    archive_path, expected_archive_sha256=None, expected_files=None, expected_hashes=None, expected_sizes=None
):
    """Read and fully validate the fixed three-file release archive."""
    if expected_archive_sha256 is None:
        expected_archive_sha256 = ARCHIVE_SHA256
    if expected_files is None:
        expected_files = EXPECTED_FILES
    if expected_hashes is None:
        expected_hashes = EXPECTED_FILE_SHA256
    if expected_sizes is None:
        expected_sizes = EXPECTED_FILE_SIZES
    archive_path = _absolute(archive_path, "ARCHIVE_PATH_NOT_ABSOLUTE", allow_relative=True)
    _assert_no_symlink_parents(archive_path)
    info = _regular_file_info(archive_path, "ARCHIVE_NOT_REGULAR")
    if info.st_size > MAX_ARCHIVE_BYTES:
        _fail("ARCHIVE_TOO_LARGE")
    raw_archive = _read_regular(archive_path, MAX_ARCHIVE_BYTES)
    archive_sha256 = _sha256(raw_archive)
    if archive_sha256 != expected_archive_sha256:
        _fail("ARCHIVE_SHA256_MISMATCH")

    expected_set = set(expected_files)
    if expected_set != set(expected_hashes) or expected_set != set(expected_sizes):
        _fail("EXPECTED_FILE_CONFIG_INVALID")
    files = {}
    seen = set()
    directories = set()
    try:
        archive = tarfile.open(fileobj=io.BytesIO(raw_archive), mode="r:gz")  # noqa: SIM115
    except (OSError, tarfile.TarError) as exc:
        raise InstallError("ARCHIVE_UNREADABLE") from exc
    with archive:
        members = archive.getmembers()
        if len(members) > MAX_ARCHIVE_MEMBERS:
            _fail("ARCHIVE_TOO_MANY_MEMBERS")
        for member in members:
            canonical = _canonical_member_name(member.name)
            if canonical in seen:
                _fail("ARCHIVE_DUPLICATE_PATH")
            seen.add(canonical)
            if member.isdir():
                if canonical not in (".", "assets") or member.size != 0:
                    _fail("ARCHIVE_DIRECTORY_NOT_ALLOWED")
                directories.add(canonical)
                continue
            if canonical not in expected_set:
                _fail("ARCHIVE_PATH_NOT_ALLOWED")
            if not member.isfile():
                _fail("ARCHIVE_ENTRY_NOT_REGULAR")
            if member.size > MAX_FILE_BYTES or member.size != expected_sizes[canonical]:
                _fail("ARCHIVE_FILE_SIZE_INVALID")
            extracted = archive.extractfile(member)
            if extracted is None:
                _fail("ARCHIVE_FILE_UNREADABLE")
            value = extracted.read(MAX_FILE_BYTES + 1)
            if len(value) != member.size:
                _fail("ARCHIVE_FILE_SIZE_INVALID")
            if _sha256(value) != expected_hashes[canonical]:
                _fail("ARCHIVE_FILE_SHA256_MISMATCH")
            files[canonical] = value
    if set(files) != expected_set:
        _fail("ARCHIVE_FILE_SET_MISMATCH")
    if len(raw_archive) > MAX_ARCHIVE_BYTES or sum(len(value) for value in files.values()) > MAX_TOTAL_BYTES:
        _fail("ARCHIVE_TOTAL_TOO_LARGE")
    return {
        "archive_sha256": archive_sha256,
        "files": files,
        "directories": directories,
    }


def _scan_assets(assets_dir):
    """Hash every existing asset without following any symlink."""
    result = {}
    if not _assert_directory(assets_dir, missing_ok=True):
        return result

    def walk(directory, relative):
        try:
            entries = list(os.scandir(str(directory)))
        except OSError as exc:
            raise InstallError("ASSET_SCAN_FAILED") from exc
        for entry in sorted(entries, key=lambda item: item.name):
            child = Path(entry.path)
            info = _lstat(child, "ASSET_SCAN_FAILED")
            if stat.S_ISLNK(info.st_mode):
                _fail("ASSET_SYMLINK")
            child_relative = relative + entry.name
            if stat.S_ISDIR(info.st_mode):
                walk(child, child_relative + "/")
            elif stat.S_ISREG(info.st_mode):
                result[child_relative] = _sha256_file(child)
            else:
                _fail("ASSET_ENTRY_NOT_REGULAR")

    walk(Path(assets_dir), "")
    return result


def _validate_target(target_root, expected_old_index_sha256):
    target_root = _absolute(target_root, "TARGET_PATH_NOT_ABSOLUTE")
    _assert_no_symlink_parents(target_root)
    _assert_directory(target_root)
    index = target_root / "index.html"
    _assert_no_symlink_parents(index)
    index_info = _regular_file_info(index, "INDEX_NOT_REGULAR")
    old_index = _read_regular(index, MAX_FILE_BYTES)
    old_hash = _sha256(old_index)
    if old_hash != expected_old_index_sha256:
        _fail("OLD_INDEX_SHA256_MISMATCH")
    assets = target_root / "assets"
    _assert_no_symlink_parents(assets, missing_leaf=True)
    _assert_directory(assets, missing_ok=True)
    existing_assets = _scan_assets(assets)
    return {
        "target_root": target_root,
        "index": index,
        "index_info": index_info,
        "assets": assets,
        "old_index": old_index,
        "old_index_sha256": old_hash,
        "existing_assets": existing_assets,
    }


def _validate_backup_path(backup_dir):
    backup_dir = _absolute(backup_dir, "BACKUP_PATH_NOT_ABSOLUTE")
    _assert_no_symlink_parents(backup_dir, include_leaf=False)
    try:
        os.lstat(str(backup_dir))
    except FileNotFoundError:
        return backup_dir
    except OSError as exc:
        raise InstallError("BACKUP_PATH_UNREADABLE") from exc
    _fail("BACKUP_ALREADY_EXISTS")


def _default_backup_path():
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    return DEFAULT_BACKUP_PARENT / ("release-" + stamp + "-" + ARCHIVE_SHA256[:12])


def _make_plan(target_root, archive, backup_dir, expected_old_index_sha256):
    archive_plan = _load_archive(archive)
    target_plan = _validate_target(target_root, expected_old_index_sha256)
    backup_dir = _validate_backup_path(backup_dir)
    candidate_assets = {
        name[7:]: raw for name, raw in archive_plan["files"].items() if name.startswith("assets/")
    }
    for relative, value in candidate_assets.items():
        existing = target_plan["existing_assets"].get(relative)
        if existing is not None and existing != _sha256(value):
            _fail("ASSET_COLLISION_SHA256")
    index_value = archive_plan["files"]["index.html"]
    if b'<meta name="huahai-admin-mode" content="api"' not in index_value:
        _fail("INDEX_API_MODE_MISSING")
    if b'huahai-admin-mode" content="demo"' in index_value:
        _fail("INDEX_DEMO_MODE_FORBIDDEN")
    return {
        "archive_sha256": archive_plan["archive_sha256"],
        "files": archive_plan["files"],
        "target": target_plan,
        "backup_dir": backup_dir,
    }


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
    """Hold the shared release lock across preflight and any apply writes."""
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
        if (
            stat.S_ISLNK(info.st_mode)
            or not stat.S_ISDIR(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o700
        ):
            _fail("BACKUP_NOT_PRIVATE")
        _fsync_directory(parent)
    except Exception:
        # The directory is our own newly-created recovery point.  Do not
        # recursively delete it on error; preserve evidence for an operator.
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
            count = os.write(fd, value[offset:])
            if not count:
                _fail("FILE_WRITE_FAILED")
            offset += count
        os.fsync(fd)
    except Exception:
        raise
    finally:
        os.close(fd)
    try:
        os.chmod(str(path), mode)
    except OSError as exc:
        raise InstallError("FILE_MODE_FAILED") from exc
    info = _regular_file_info(path, "FILE_CREATE_FAILED")
    return (info.st_dev, info.st_ino)


def _temp_path(directory, label):
    token = uuid.uuid4().hex
    name = TEMP_PREFIX + token + "." + label + ".tmp"
    return Path(directory) / name


def _write_temp(directory, label, value, temps):
    path = _temp_path(directory, label)
    inode = _write_exclusive(path, value, 0o644)
    temps.append((path, inode))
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


def _backup_index(plan):
    backup_dir = plan["backup_dir"]
    _mkdir_private(backup_dir)
    backup_index = backup_dir / "index.html"
    _write_exclusive(backup_index, plan["target"]["old_index"], 0o600)
    if _sha256_file(backup_index) != plan["target"]["old_index_sha256"]:
        _fail("BACKUP_SHA256_MISMATCH")
    _fsync_directory(backup_dir)


def _target_asset_path(plan, relative):
    path = plan["target"]["assets"] / PurePosixPath(relative)
    # All current assets are one level deep; retain this guard if the fixed
    # allowlist is extended in a later reviewed release.
    if path.parent != plan["target"]["assets"]:
        _fail("ASSET_PATH_NOT_ALLOWED")
    _assert_no_symlink_parents(path, missing_leaf=True)
    return path


def _install_assets(plan, temps):
    assets_dir = plan["target"]["assets"]
    if not _assert_directory(assets_dir, missing_ok=True):
        try:
            os.mkdir(str(assets_dir), 0o755)
        except OSError as exc:
            raise InstallError("ASSET_DIRECTORY_CREATE_FAILED") from exc
        _assert_directory(assets_dir)
        _fsync_directory(plan["target"]["target_root"])
    for name in EXPECTED_FILES:
        if not name.startswith("assets/"):
            continue
        relative = name[7:]
        target = _target_asset_path(plan, relative)
        candidate = plan["files"][name]
        try:
            info = os.lstat(str(target))
        except FileNotFoundError:
            info = None
        except OSError as exc:
            raise InstallError("ASSET_TARGET_UNREADABLE") from exc
        if info is not None:
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                _fail("ASSET_TARGET_NOT_REGULAR")
            if _sha256_file(target) != _sha256(candidate):
                _fail("ASSET_COLLISION_SHA256")
            continue

        temp = _write_temp(assets_dir, Path(relative).name, candidate, temps)
        # link(2) gives an atomic, no-overwrite installation of a new asset;
        # unlike rename(2), it cannot replace a foreign file that appeared
        # after preflight.  The temporary hardlink is then our own cleanup.
        try:
            os.link(str(temp), str(target))
        except FileExistsError:
            _fail("ASSET_COLLISION_RACE")
        except OSError as exc:
            raise InstallError("ASSET_INSTALL_FAILED") from exc
        try:
            os.unlink(str(temp))
        except OSError as exc:
            raise InstallError("ASSET_TEMP_CLEANUP_FAILED") from exc
        if _sha256_file(target) != _sha256(candidate):
            _fail("ASSET_POSTCHECK_FAILED")
        _fsync_directory(assets_dir)


def _switch_index(plan, temps):
    index = plan["target"]["index"]
    if _sha256_file(index) != plan["target"]["old_index_sha256"]:
        _fail("INDEX_CHANGED")
    temp = _write_temp(plan["target"]["target_root"], "index", plan["files"]["index.html"], temps)
    _preserve_file_metadata(temp, plan["target"]["index_info"])
    try:
        os.replace(str(temp), str(index))
    except OSError as exc:
        raise InstallError("INDEX_SWITCH_FAILED") from exc


def _preserve_file_metadata(path, info):
    try:
        os.chmod(str(path), stat.S_IMODE(info.st_mode))
        # A non-root test process cannot safely chown; production runs as
        # root and preserves the existing index owner/group as well.
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            os.chown(str(path), info.st_uid, info.st_gid)
    except OSError as exc:
        raise InstallError("FILE_METADATA_FAILED") from exc


def _postcheck(plan):
    target = plan["target"]
    _assert_no_symlink_parents(target["target_root"])
    _assert_directory(target["target_root"])
    _regular_file_info(target["index"], "INDEX_POSTCHECK_FAILED")
    if _sha256_file(target["index"]) != _sha256(plan["files"]["index.html"]):
        _fail("INDEX_POSTCHECK_FAILED")
    for name in EXPECTED_FILES:
        if not name.startswith("assets/"):
            continue
        path = _target_asset_path(plan, name[7:])
        _regular_file_info(path, "ASSET_POSTCHECK_FAILED")
        if _sha256_file(path) != _sha256(plan["files"][name]):
            _fail("ASSET_POSTCHECK_FAILED")
    current_assets = _scan_assets(target["assets"])
    for relative, digest in target["existing_assets"].items():
        if current_assets.get(relative) != digest:
            _fail("EXISTING_ASSET_CHANGED")


def _rollback_index(plan, temps):
    backup_index = plan["backup_dir"] / "index.html"
    old = _read_regular(backup_index, MAX_FILE_BYTES)
    if _sha256(old) != plan["target"]["old_index_sha256"]:
        raise RollbackError("ROLLBACK_BACKUP_SHA256_MISMATCH")
    index = plan["target"]["index"]
    try:
        current = _sha256_file(index)
    except InstallError as exc:
        raise RollbackError("ROLLBACK_INDEX_UNREADABLE") from exc
    if current != _sha256(plan["files"]["index.html"]):
        raise RollbackError("ROLLBACK_INDEX_NOT_CANDIDATE")
    temp = _write_temp(plan["target"]["target_root"], "rollback-index", old, temps)
    try:
        _preserve_file_metadata(temp, plan["target"]["index_info"])
    except InstallError as exc:
        raise RollbackError("ROLLBACK_INDEX_METADATA_FAILED") from exc
    try:
        os.replace(str(temp), str(index))
        _fsync_directory(plan["target"]["target_root"])
    except OSError as exc:
        raise RollbackError("ROLLBACK_INDEX_SWITCH_FAILED") from exc
    if _sha256_file(index) != plan["target"]["old_index_sha256"]:
        raise RollbackError("ROLLBACK_INDEX_POSTCHECK_FAILED")


def _result(status, plan):
    return {
        "status": status,
        "archive_sha256": plan["archive_sha256"],
        "old_index_sha256": plan["target"]["old_index_sha256"],
        "new_index_sha256": _sha256(plan["files"]["index.html"]),
        "asset_sha256": [
            _sha256(plan["files"][name]) for name in EXPECTED_FILES if name.startswith("assets/")
        ],
    }


def install(
    target_root=DEFAULT_TARGET_ROOT,
    archive=DEFAULT_ARCHIVE,
    backup_dir=None,
    apply=False,
    expected_old_index_sha256=EXPECTED_OLD_INDEX_SHA256,
    lock_path=RELEASE_LOCK,
):
    """Validate, dry-run, or apply the reviewed static release.

    ``expected_old_index_sha256`` is an injectable argument for isolated
    tests.  The command-line entry point always uses the fixed reviewed
    precondition above.
    """
    if backup_dir is None:
        backup_dir = _default_backup_path()
    with _release_lock(lock_path):
        plan = _make_plan(target_root, archive, backup_dir, expected_old_index_sha256)
        if not apply:
            return _result("DRY_RUN_OK", plan)

        temps = []
        switched = False
        rollback_attempted = False
        postcheck_failed = False
        try:
            _backup_index(plan)
            _install_assets(plan, temps)
            _switch_index(plan, temps)
            # _switch_index returns immediately after os.replace(), so this
            # marker is set before the potentially failing directory fsync.
            switched = True
            _fsync_directory(plan["target"]["target_root"])
            try:
                _postcheck(plan)
            except Exception:
                postcheck_failed = True
                raise
            return _result("APPLIED", plan)
        except Exception as exc:
            if switched and not rollback_attempted:
                rollback_attempted = True
                try:
                    _rollback_index(plan, temps)
                except Exception as rollback_exc:
                    raise RollbackError("ROLLBACK_FAILED") from rollback_exc
            if isinstance(exc, RollbackError):
                raise
            if postcheck_failed:
                raise InstallError("POSTCHECK_FAILED_INDEX_ROLLED_BACK") from exc
            raise
        finally:
            _cleanup_owned_temps(temps)


def _emit(value):
    # JSON contains only fixed hashes/status/reason codes.  In particular,
    # never echo argv paths, environment values, or exception text.
    sys.stdout.write(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=DEFAULT_TARGET_ROOT,
        help="static API-mode root (default: fixed website root)",
    )
    parser.add_argument(
        "--archive",
        type=Path,
        default=DEFAULT_ARCHIVE,
        help="reviewed archive (default: staged release path)",
    )
    parser.add_argument(
        "--backup",
        type=Path,
        default=None,
        help="new private backup directory (default: generated under the backup parent)",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="validate only (the default)")
    mode.add_argument("--apply", action="store_true", help="apply after all checks pass")
    args = parser.parse_args(argv)
    try:
        result = install(args.root, args.archive, args.backup, apply=bool(args.apply))
    except InstallError as exc:
        _emit({"status": "BLOCKED", "reason": exc.code})
        return 1
    except Exception:
        # Keep unexpected failures fail-closed and secret-free.  The local
        # test suite exercises expected exception paths explicitly.
        _emit({"status": "BLOCKED", "reason": "UNEXPECTED_FAILURE"})
        return 1
    _emit(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
