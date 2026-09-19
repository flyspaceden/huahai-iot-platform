"""Local-only tests for the reviewed screen static installer."""

import fcntl
import hashlib
import importlib.util
import io
import os
import stat
import tarfile
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "install_sensor_screen_static.py"
_SPEC = importlib.util.spec_from_file_location("sensor_screen_static_installer", str(_SCRIPT))
installer = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(installer)


FILES = {
    "app.js": b"new app",
    "huahai-dashboard-client.js": b"new client",
    "aquaculture-shared.js": b"current shared",
    "aquaculture-alert-entry.js": b"current alert",
    "index.html": b"new index",
}
OLD = {
    "app.js": b"old app",
    "huahai-dashboard-client.js": b"old client",
    "aquaculture-shared.js": b"current shared",
    "aquaculture-alert-entry.js": b"current alert",
    "index.html": b"old index",
}


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _archive(tmp_path, monkeypatch):
    archive_path = tmp_path / "sensor-screen.tar.gz"
    with tarfile.open(str(archive_path), "w:gz") as archive:
        for name in installer.EXPECTED_FILES:
            value = FILES[name]
            info = tarfile.TarInfo(name)
            info.size = len(value)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(value))
    raw = archive_path.read_bytes()
    monkeypatch.setattr(installer, "ARCHIVE_SHA256", _sha(raw))
    monkeypatch.setattr(installer, "EXPECTED_BEFORE_SHA256", {name: _sha(OLD[name]) for name in OLD})
    monkeypatch.setattr(installer, "EXPECTED_AFTER_SHA256", {name: _sha(FILES[name]) for name in FILES})
    monkeypatch.setattr(installer, "EXPECTED_FILE_SIZES", {name: len(FILES[name]) for name in FILES})
    return archive_path


def _target(tmp_path):
    root = tmp_path / "screen"
    root.mkdir()
    for name, value in OLD.items():
        (root / name).write_bytes(value)
    (root / "aquaculture-shared.js").chmod(0o640)
    foreign = root / "foreign-cache.bin"
    foreign.write_bytes(b"keep this file")
    return root


def _install_args(tmp_path, monkeypatch):
    archive = _archive(tmp_path, monkeypatch)
    root = _target(tmp_path)
    backup = tmp_path / "backups" / "screen-backup"
    backup.parent.mkdir()
    return archive, root, backup, tmp_path / "release.lock"


def test_dry_run_validates_five_files_without_writes(tmp_path, monkeypatch):
    archive, root, backup, lock = _install_args(tmp_path, monkeypatch)
    result = installer.install(root, archive, backup, lock_path=lock)

    assert result["status"] == "DRY_RUN_OK"
    assert not backup.exists()
    assert (root / "app.js").read_bytes() == OLD["app.js"]
    assert (root / "index.html").read_bytes() == OLD["index.html"]


def test_apply_changes_only_three_files_and_preserves_foreign_files_and_metadata(tmp_path, monkeypatch):
    archive, root, backup, lock = _install_args(tmp_path, monkeypatch)
    shared = root / "aquaculture-shared.js"
    shared_inode = os.lstat(str(shared)).st_ino
    shared_mode = stat.S_IMODE(os.lstat(str(shared)).st_mode)
    app_mode = 0o600
    index_mode = 0o640
    (root / "app.js").chmod(app_mode)
    (root / "index.html").chmod(index_mode)
    os.utime(str(root / "app.js"), (1, 1))
    os.utime(str(root / "index.html"), (2, 2))
    app_mtime_before = os.lstat(str(root / "app.js")).st_mtime_ns
    index_mtime_before = os.lstat(str(root / "index.html")).st_mtime_ns
    foreign = root / "foreign-cache.bin"

    result = installer.install(root, archive, backup, apply=True, lock_path=lock)

    assert result["status"] == "APPLIED"
    for name in installer.EXPECTED_FILES:
        assert (root / name).read_bytes() == FILES[name]
    assert os.lstat(str(shared)).st_ino == shared_inode
    assert stat.S_IMODE(os.lstat(str(shared)).st_mode) == shared_mode
    assert stat.S_IMODE(os.lstat(str(root / "app.js")).st_mode) == app_mode
    assert stat.S_IMODE(os.lstat(str(root / "index.html")).st_mode) == index_mode
    assert os.lstat(str(root / "app.js")).st_mtime_ns != app_mtime_before
    assert os.lstat(str(root / "index.html")).st_mtime_ns != index_mtime_before
    assert foreign.read_bytes() == b"keep this file"
    for name in installer.CHANGED_FILES:
        assert (backup / name).read_bytes() == OLD[name]
    assert stat.S_IMODE(os.lstat(str(backup)).st_mode) == 0o700
    assert not list(root.glob(installer.TEMP_PREFIX + "*"))


def test_target_before_hash_mismatch_is_fail_closed(tmp_path, monkeypatch):
    archive, root, backup, lock = _install_args(tmp_path, monkeypatch)
    (root / "app.js").write_bytes(b"unexpected current app")

    with pytest.raises(installer.InstallError) as error:
        installer.install(root, archive, backup, lock_path=lock)

    assert error.value.code == "TARGET_BEFORE_SHA256_MISMATCH"
    assert not backup.exists()
    assert (root / "index.html").read_bytes() == OLD["index.html"]


def test_corrupt_backup_is_never_installed_during_rollback(tmp_path, monkeypatch):
    archive, root, backup, lock = _install_args(tmp_path, monkeypatch)

    def corrupt_and_fail(plan):
        (backup / "index.html").write_bytes(b"corrupted recovery data")
        raise installer.InstallError("INJECTED_POSTCHECK_FAILURE")

    monkeypatch.setattr(installer, "_postcheck", corrupt_and_fail)
    with pytest.raises(installer.RollbackError, match="ROLLBACK_FAILED"):
        installer.install(root, archive, backup, apply=True, lock_path=lock)
    assert (root / "index.html").read_bytes() == FILES["index.html"]


def test_postcheck_failure_restores_all_switched_files(tmp_path, monkeypatch):
    archive, root, backup, lock = _install_args(tmp_path, monkeypatch)
    old_mtimes = {}
    for index, name in enumerate(installer.CHANGED_FILES, 1):
        os.utime(str(root / name), (index, index))
        old_mtimes[name] = os.lstat(str(root / name)).st_mtime_ns

    def fail_postcheck(_plan):
        raise installer.InstallError("TEST_POSTCHECK_FAILURE")

    monkeypatch.setattr(installer, "_postcheck", fail_postcheck)
    with pytest.raises(installer.InstallError) as error:
        installer.install(root, archive, backup, apply=True, lock_path=lock)

    assert error.value.code == "POSTCHECK_FAILED_ROLLED_BACK"
    for name in installer.EXPECTED_FILES:
        assert (root / name).read_bytes() == OLD[name]
    for name in installer.CHANGED_FILES:
        assert os.lstat(str(root / name)).st_mtime_ns == old_mtimes[name]
    assert (root / "foreign-cache.bin").read_bytes() == b"keep this file"


def test_fsync_failure_after_index_switch_restores_all_switched_files(tmp_path, monkeypatch):
    archive, root, backup, lock = _install_args(tmp_path, monkeypatch)
    original_fsync = installer._fsync_directory
    state = {"root_calls": 0, "failed": False}

    def fail_after_index_switch(path):
        if Path(path) == root:
            state["root_calls"] += 1
            if state["root_calls"] == 3:
                state["failed"] = True
                raise installer.InstallError("TEST_FSYNC_AFTER_INDEX_SWITCH")
        return original_fsync(path)

    monkeypatch.setattr(installer, "_fsync_directory", fail_after_index_switch)
    with pytest.raises(installer.InstallError) as error:
        installer.install(root, archive, backup, apply=True, lock_path=lock)

    assert error.value.code == "TEST_FSYNC_AFTER_INDEX_SWITCH"
    assert state["failed"]
    for name in installer.EXPECTED_FILES:
        assert (root / name).read_bytes() == OLD[name]


def test_shared_release_lock_fails_closed_when_busy(tmp_path, monkeypatch):
    archive, root, backup, lock = _install_args(tmp_path, monkeypatch)
    fd = os.open(str(lock), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(installer.InstallError) as error:
            installer.install(root, archive, backup, lock_path=lock)
        assert error.value.code == "LOCK_BUSY"
        assert not backup.exists()
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def test_symlinked_target_parent_is_rejected(tmp_path, monkeypatch):
    archive, root, backup, lock = _install_args(tmp_path, monkeypatch)
    real_parent = tmp_path / "real"
    real_parent.mkdir()
    moved_root = real_parent / "screen"
    root.rename(moved_root)
    link = tmp_path / "link"
    link.symlink_to(real_parent, target_is_directory=True)

    with pytest.raises(installer.InstallError) as error:
        installer.install(link / "screen", archive, backup, lock_path=lock)

    assert error.value.code == "SYMLINK_PATH"


@pytest.mark.parametrize(
    "member_name,member_type,expected_code",
    [
        ("../app.js", tarfile.REGTYPE, "ARCHIVE_PATH_INVALID"),
        ("app.js", tarfile.SYMTYPE, "ARCHIVE_ENTRY_NOT_REGULAR"),
    ],
)
def test_archive_path_and_type_allowlist_is_fail_closed(
    tmp_path, monkeypatch, member_name, member_type, expected_code
):
    archive_path = tmp_path / "bad-screen.tar.gz"
    names = list(installer.EXPECTED_FILES)
    names[0] = member_name
    with tarfile.open(str(archive_path), "w:gz") as archive:
        for name in names:
            info = tarfile.TarInfo(name)
            info.type = member_type if name == member_name else tarfile.REGTYPE
            if info.type == tarfile.SYMTYPE:
                info.linkname = "outside"
                archive.addfile(info)
            else:
                value = b"x"
                info.size = len(value)
                archive.addfile(info, io.BytesIO(value))
    monkeypatch.setattr(installer, "ARCHIVE_SHA256", _sha(archive_path.read_bytes()))

    with pytest.raises(installer.InstallError) as error:
        installer._load_archive(archive_path)
    assert error.value.code == expected_code


def test_archive_fixed_size_check_is_fail_closed(tmp_path, monkeypatch):
    archive_path = tmp_path / "short-screen.tar.gz"
    with tarfile.open(str(archive_path), "w:gz") as archive:
        for name in installer.EXPECTED_FILES:
            info = tarfile.TarInfo(name)
            value = b"x"
            info.size = len(value)
            archive.addfile(info, io.BytesIO(value))
    monkeypatch.setattr(installer, "ARCHIVE_SHA256", _sha(archive_path.read_bytes()))

    with pytest.raises(installer.InstallError) as error:
        installer._load_archive(archive_path)
    assert error.value.code == "ARCHIVE_FILE_SIZE_INVALID"


def test_foreign_temp_file_is_not_removed(tmp_path):
    foreign = tmp_path / (installer.TEMP_PREFIX + "foreign.tmp")
    foreign.write_bytes(b"foreign")
    installer._cleanup_owned_temps([])
    assert foreign.read_bytes() == b"foreign"
