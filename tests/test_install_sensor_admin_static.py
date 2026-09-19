"""Local-only tests for the reviewed admin static installer."""

import fcntl
import hashlib
import importlib.util
import io
import os
import stat
import tarfile
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "install_sensor_admin_static.py"
_SPEC = importlib.util.spec_from_file_location("sensor_admin_static_installer", str(_SCRIPT))
installer = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(installer)


FILES = {
    "index.html": (b'<!doctype html><meta name="huahai-admin-mode" content="api">'),
    "assets/index-Cofct0Ys.css": b"body{color:#173B33}",
    "assets/index-DNlNQRn6.js": b"console.log('api');",
}


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _archive(tmp_path, monkeypatch, include_dirs=True):
    archive_path = tmp_path / "sensor-admin.tar.gz"
    with tarfile.open(str(archive_path), "w:gz") as archive:
        if include_dirs:
            for name in ("./", "./assets/"):
                info = tarfile.TarInfo(name)
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                archive.addfile(info)
        for name, value in FILES.items():
            info = tarfile.TarInfo("./" + name)
            info.size = len(value)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(value))
    raw_archive = archive_path.read_bytes()
    monkeypatch.setattr(installer, "ARCHIVE_SHA256", _sha(raw_archive))
    monkeypatch.setattr(
        installer,
        "EXPECTED_FILE_SHA256",
        {name: _sha(value) for name, value in FILES.items()},
    )
    monkeypatch.setattr(installer, "EXPECTED_FILE_SIZES", {name: len(value) for name, value in FILES.items()})
    return archive_path


def _target(tmp_path):
    root = tmp_path / "api"
    assets = root / "assets"
    assets.mkdir(parents=True)
    old = b"previous reviewed index"
    (root / "index.html").write_bytes(old)
    return root, old


def _install_args(tmp_path, monkeypatch):
    archive = _archive(tmp_path, monkeypatch)
    root, old = _target(tmp_path)
    backup = tmp_path / "backups" / "release-1"
    backup.parent.mkdir()
    return archive, root, old, backup, tmp_path / "release.lock"


def test_dry_run_validates_fixed_archive_without_writes(tmp_path, monkeypatch):
    archive, root, old, backup, lock = _install_args(tmp_path, monkeypatch)
    result = installer.install(
        root,
        archive,
        backup,
        apply=False,
        expected_old_index_sha256=_sha(old),
        lock_path=lock,
    )

    assert result["status"] == "DRY_RUN_OK"
    assert not backup.exists()
    assert (root / "index.html").read_bytes() == old
    assert not (root / "assets" / "index-Cofct0Ys.css").exists()


def test_apply_backs_up_index_switches_last_and_preserves_foreign_assets(tmp_path, monkeypatch):
    archive, root, old, backup, lock = _install_args(tmp_path, monkeypatch)
    foreign = root / "assets" / "cached-client.js"
    foreign.write_bytes(b"keep this cached asset")

    result = installer.install(
        root,
        archive,
        backup,
        apply=True,
        expected_old_index_sha256=_sha(old),
        lock_path=lock,
    )

    assert result["status"] == "APPLIED"
    assert (root / "index.html").read_bytes() == FILES["index.html"]
    assert (root / "assets" / "index-Cofct0Ys.css").read_bytes() == FILES["assets/index-Cofct0Ys.css"]
    assert (root / "assets" / "index-DNlNQRn6.js").read_bytes() == FILES["assets/index-DNlNQRn6.js"]
    assert foreign.read_bytes() == b"keep this cached asset"
    assert (backup / "index.html").read_bytes() == old
    assert stat.S_IMODE(os.lstat(str(backup)).st_mode) == 0o700
    assert not list(root.glob(installer.TEMP_PREFIX + "*"))


def test_different_existing_hashed_asset_is_fail_closed(tmp_path, monkeypatch):
    archive, root, old, backup, lock = _install_args(tmp_path, monkeypatch)
    collision = root / "assets" / "index-Cofct0Ys.css"
    collision.write_bytes(b"different bytes")

    with pytest.raises(installer.InstallError) as error:
        installer.install(
            root,
            archive,
            backup,
            apply=True,
            expected_old_index_sha256=_sha(old),
            lock_path=lock,
        )

    assert error.value.code == "ASSET_COLLISION_SHA256"
    assert (root / "index.html").read_bytes() == old
    assert not backup.exists()
    assert collision.read_bytes() == b"different bytes"


def test_symlinked_target_parent_is_rejected(tmp_path, monkeypatch):
    archive = _archive(tmp_path, monkeypatch)
    real = tmp_path / "real" / "api"
    real.mkdir(parents=True)
    old = b"previous reviewed index"
    (real / "index.html").write_bytes(old)
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "real", target_is_directory=True)

    with pytest.raises(installer.InstallError) as error:
        installer.install(
            link / "api",
            archive,
            tmp_path / "backup",
            apply=False,
            expected_old_index_sha256=_sha(old),
            lock_path=tmp_path / "release.lock",
        )

    assert error.value.code == "SYMLINK_PATH"


def test_postcheck_failure_restores_old_index_without_removing_new_assets(tmp_path, monkeypatch):
    archive, root, old, backup, lock = _install_args(tmp_path, monkeypatch)

    def fail_postcheck(_plan):
        raise installer.InstallError("TEST_POSTCHECK_FAILURE")

    monkeypatch.setattr(installer, "_postcheck", fail_postcheck)
    with pytest.raises(installer.InstallError) as error:
        installer.install(
            root,
            archive,
            backup,
            apply=True,
            expected_old_index_sha256=_sha(old),
            lock_path=lock,
        )

    assert error.value.code == "POSTCHECK_FAILED_INDEX_ROLLED_BACK"
    assert (root / "index.html").read_bytes() == old
    assert (root / "assets" / "index-Cofct0Ys.css").read_bytes() == FILES["assets/index-Cofct0Ys.css"]
    assert (backup / "index.html").read_bytes() == old


def test_fsync_failure_after_index_switch_rolls_index_back(tmp_path, monkeypatch):
    archive, root, old, backup, lock = _install_args(tmp_path, monkeypatch)
    original_fsync = installer._fsync_directory
    state = {"failed": False}

    def fail_once_after_index_switch(path):
        if Path(path) == root and not state["failed"]:
            state["failed"] = True
            raise installer.InstallError("TEST_FSYNC_AFTER_INDEX_SWITCH")
        return original_fsync(path)

    monkeypatch.setattr(installer, "_fsync_directory", fail_once_after_index_switch)
    with pytest.raises(installer.InstallError) as error:
        installer.install(
            root,
            archive,
            backup,
            apply=True,
            expected_old_index_sha256=_sha(old),
            lock_path=lock,
        )

    assert error.value.code == "TEST_FSYNC_AFTER_INDEX_SWITCH"
    assert state["failed"]
    assert (root / "index.html").read_bytes() == old


def test_shared_release_lock_fails_closed_when_busy(tmp_path, monkeypatch):
    archive, root, old, backup, lock = _install_args(tmp_path, monkeypatch)
    fd = os.open(str(lock), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(installer.InstallError) as error:
            installer.install(
                root,
                archive,
                backup,
                apply=False,
                expected_old_index_sha256=_sha(old),
                lock_path=lock,
            )
        assert error.value.code == "LOCK_BUSY"
        assert not backup.exists()
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


@pytest.mark.parametrize(
    "member_name,member_type,expected_code",
    [
        ("../index.html", tarfile.REGTYPE, "ARCHIVE_PATH_INVALID"),
        ("assets/index-Cofct0Ys.css", tarfile.SYMTYPE, "ARCHIVE_ENTRY_NOT_REGULAR"),
    ],
)
def test_archive_path_and_entry_type_allowlist_is_fail_closed(
    tmp_path, monkeypatch, member_name, member_type, expected_code
):
    archive_path = tmp_path / "malformed.tar.gz"
    with tarfile.open(str(archive_path), "w:gz") as archive:
        info = tarfile.TarInfo(member_name)
        info.type = member_type
        info.linkname = "outside"
        if member_type == tarfile.REGTYPE:
            info.size = 1
            archive.addfile(info, io.BytesIO(b"x"))
        else:
            archive.addfile(info)
    monkeypatch.setattr(installer, "ARCHIVE_SHA256", _sha(archive_path.read_bytes()))

    with pytest.raises(installer.InstallError) as error:
        installer._load_archive(archive_path)
    assert error.value.code == expected_code


def test_archive_fixed_size_check_rejects_short_reviewed_file(tmp_path, monkeypatch):
    archive_path = tmp_path / "short.tar.gz"
    with tarfile.open(str(archive_path), "w:gz") as archive:
        info = tarfile.TarInfo("index.html")
        info.size = 1
        archive.addfile(info, io.BytesIO(b"x"))
    monkeypatch.setattr(installer, "ARCHIVE_SHA256", _sha(archive_path.read_bytes()))

    with pytest.raises(installer.InstallError) as error:
        installer._load_archive(archive_path)
    assert error.value.code == "ARCHIVE_FILE_SIZE_INVALID"


def test_foreign_temp_file_is_not_removed_by_owned_cleanup(tmp_path):
    foreign = tmp_path / (installer.TEMP_PREFIX + "foreign.tmp")
    foreign.write_bytes(b"foreign")
    installer._cleanup_owned_temps([])
    assert foreign.read_bytes() == b"foreign"
