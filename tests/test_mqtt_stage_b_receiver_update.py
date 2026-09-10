import importlib.util
import io
import json
import os
import stat
import subprocess
import tarfile
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "receiver_update", Path(__file__).parents[1] / "scripts/mqtt_stage_b_receiver_update.py"
)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


@pytest.fixture
def scene(tmp_path, monkeypatch):
    for constant, rel in [
        ("PACKAGE", "package"),
        ("TARGET", "target"),
        ("CONFIG", "etc/receiver.json"),
        ("BACKUPS", "backups/receiver"),
        ("LOCK", "run/lock"),
        ("ARCHIVE_SOURCE", "source/image.tar"),
    ]:
        monkeypatch.setattr(m, constant, tmp_path / rel)
    for directory in [
        m.PACKAGE,
        m.TARGET,
        m.CONFIG.parent,
        m.BACKUPS.parent,
        m.LOCK.parent,
        m.ARCHIVE_SOURCE.parent,
    ]:
        directory.mkdir(parents=True, exist_ok=True)
    old = {n: ("old-" + n).encode() for n in m.OLD}
    new = {n: ("new-" + n).encode() for n in m.NEW}
    for n, v in old.items():
        (m.TARGET / n).write_bytes(v)
        (m.TARGET / n).chmod(0o755 if n.endswith(".sh") else 0o644)
    monkeypatch.setattr(m, "OLD", {n: m.sha(v) for n, v in old.items()})
    monkeypatch.setattr(m, "NEW", {n: m.sha(v) for n, v in new.items()})
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for n, v in new.items():
            member = tarfile.TarInfo(n)
            member.size = len(v)
            member.mode = 0o755 if n.endswith(".sh") else 0o644
            tar.addfile(member, io.BytesIO(v))
    raw = buf.getvalue()
    manifest = json.dumps(m.NEW).encode()
    (m.PACKAGE / "receiver.tar.gz").write_bytes(raw)
    (m.PACKAGE / "manifest.json").write_bytes(manifest)
    monkeypatch.setattr(m, "PAYLOAD_SHA", m.sha(raw))
    monkeypatch.setattr(m, "MANIFEST_SHA", m.sha(manifest))
    m.ARCHIVE_SOURCE.write_bytes(b"image")
    monkeypatch.setattr(m, "ARCHIVE_SHA", m.sha(b"image"))

    # Real filesystem adapter under unprivileged pytest; only owner policy is
    # substituted. Production root checks are separately exercised below.
    def local_trusted(path, directory=False):
        s = Path(path).lstat()
        if stat.S_ISLNK(s.st_mode) or s.st_mode & 0o022:
            raise m.Refused("UNTRUSTED_PATH")
        if directory:
            if not stat.S_ISDIR(s.st_mode):
                raise m.Refused("DIRECTORY_REQUIRED")
        elif not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
            raise m.Refused("REGULAR_FILE_REQUIRED")
        return s

    monkeypatch.setattr(m, "trusted", local_trusted)
    real_proof = m.proof
    monkeypatch.setattr(m, "proof", lambda value: dict(real_proof(value), uid=0, gid=0))
    monkeypatch.setattr(m, "root_owned", lambda s: s.st_uid == os.getuid() and s.st_gid == os.getgid())
    return m.Update("20260909T010203Z-abcdef12"), old, new


def tree(root):
    return {
        str(p.relative_to(root)): (p.lstat().st_mode, p.read_bytes() if p.is_file() else None)
        for p in root.rglob("*")
    }


def test_check_no_writes(scene, tmp_path):
    updater, _, _ = scene
    before = tree(tmp_path)
    updater.check()
    assert tree(tmp_path) == before
    assert not m.LOCK.exists() and not m.BACKUPS.exists()


def test_apply_real_files(scene):
    updater, old, new = scene
    assert updater.apply_locked()["status"] == "RECEIVER_UPDATED"
    for name, data in new.items():
        assert (m.TARGET / name).read_bytes() == data
    assert json.loads(m.CONFIG.read_bytes()) == {"broker_uid": 1883, "broker_gid": 1883}
    assert stat.S_IMODE(m.CONFIG.stat().st_mode) == 0o600
    assert (m.TARGET / "artifacts/mosquitto-amd64.tar").read_bytes() == b"image"
    assert m.ARCHIVE_SOURCE.read_bytes() == b"image"
    with pytest.raises(m.Refused):
        updater.apply_locked()


@pytest.mark.parametrize("bad", ["old", "archive", "manifest", "identity", "config", "symlink", "hardlink"])
def test_drift_refused_before_journal(scene, bad):
    updater, old, new = scene
    first = m.TARGET / next(iter(old))
    if bad == "old":
        first.write_bytes(b"foreign")
    elif bad == "archive":
        m.ARCHIVE_SOURCE.write_bytes(b"foreign")
    elif bad == "manifest":
        (m.PACKAGE / "manifest.json").write_bytes(b"{}")
    elif bad == "identity":
        (m.TARGET / "mqtt_image_identity.py").write_bytes(b"foreign")
    elif bad == "config":
        m.CONFIG.write_bytes(b"{}")
        m.CONFIG.chmod(0o600)
    elif bad == "symlink":
        first.unlink()
        first.symlink_to(m.ARCHIVE_SOURCE)
    else:
        os.link(first, first.with_suffix(".hardlink"))
    with pytest.raises(m.Refused):
        updater.apply_locked()
    assert not updater.journal.exists()


def test_failure_restores_bytes_modes_and_preserves_backup(scene, monkeypatch):
    updater, old, new = scene
    original = updater.install_one
    calls = []

    def fail(path, *args, **kwargs):
        calls.append(path)
        if len(calls) == 4:
            raise OSError("injected")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(updater, "install_one", fail)
    with pytest.raises(m.Refused, match="ROLLED_BACK"):
        updater.apply_locked()
    for n, v in old.items():
        assert (m.TARGET / n).read_bytes() == v
        assert stat.S_IMODE((m.TARGET / n).stat().st_mode) == (0o755 if n.endswith(".sh") else 0o644)
    assert not m.CONFIG.exists() and not (m.TARGET / "mqtt_image_identity.py").exists()
    assert not (m.TARGET / "artifacts").exists()
    assert (updater.journal / "backup.json").exists()


def test_concurrent_edit_never_overwritten_during_rollback(scene, monkeypatch):
    updater, old, new = scene
    original = updater.install_one
    changed = m.TARGET / next(iter(old))
    calls = []

    def fail(path, *args, **kwargs):
        calls.append(path)
        if len(calls) == 4:
            changed.write_bytes(b"concurrent")
            raise OSError("injected")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(updater, "install_one", fail)
    with pytest.raises(m.Refused, match="ROLLBACK_INCOMPLETE"):
        updater.apply_locked()
    assert changed.read_bytes() == b"concurrent"


def test_backup_failure_no_target_changes(scene, monkeypatch):
    updater, old, _ = scene

    def fail(*args):
        raise OSError("disk")

    monkeypatch.setattr(updater, "journal_write", fail)
    with pytest.raises(OSError):
        updater.apply_locked()
    for n, v in old.items():
        assert (m.TARGET / n).read_bytes() == v


@pytest.mark.parametrize("attempt", ["../oops", "main", "20260909T010203Z-XX", ""])
def test_attempt_denied(attempt):
    with pytest.raises(m.Refused):
        m.Update(attempt)


def test_actual_committed_package_and_old_hashes(tmp_path):
    root = Path(__file__).parents[1]
    builder_spec = importlib.util.spec_from_file_location(
        "build_receiver", root / "scripts/build_mqtt_certificate_payload.py"
    )
    builder = importlib.util.module_from_spec(builder_spec)
    builder_spec.loader.exec_module(builder)
    destination = tmp_path / "built"
    builder.build("256798b", destination)
    members = m.unpack(
        (destination / "receiver.tar.gz").read_bytes(), (destination / "manifest.json").read_bytes()
    )
    assert set(members) == set(m.NEW)
    for name, digest in m.OLD.items():
        assert m.sha(subprocess.check_output(["git", "show", "62df9a0:scripts/" + name], cwd=root)) == digest


@pytest.mark.parametrize(
    "raw",
    [b'{"broker_uid":1883.0,"broker_gid":1883}', b'{"broker_uid":1883,"broker_uid":1883,"broker_gid":1883}'],
)
def test_config_float_or_duplicate_denied(scene, raw):
    updater, _, _ = scene
    m.CONFIG.write_bytes(raw)
    m.CONFIG.chmod(0o600)
    with pytest.raises(m.Refused):
        updater.check()


def test_old_mode_denied(scene):
    updater, old, _ = scene
    (m.TARGET / next(iter(old))).chmod(0o700)
    with pytest.raises(m.Refused):
        updater.check()


def test_existing_archive_mode_must_be_recoverable(scene):
    updater, _, _ = scene
    directory = m.TARGET / "artifacts"
    directory.mkdir()
    path = directory / "mosquitto-amd64.tar"
    path.write_bytes(m.ARCHIVE_SOURCE.read_bytes())
    path.chmod(0o600)
    with pytest.raises(m.Refused, match="EXISTING_ARCHIVE_MISMATCH"):
        updater.check()


@pytest.mark.parametrize("crash", ["before_rename", "after_rename", "after_link"])
def test_durable_interruption_inspect_and_recover(scene, monkeypatch, crash):
    updater, old, new = scene
    original = updater.install_one

    def interrupted(path, data, mode, expected, record=None):
        # Select archive for link interruption, broker old-file for rename.
        chosen = path.name == (
            "mosquitto-amd64.tar" if crash == "after_link" else "mqtt_certificate_broker.py"
        )
        if not chosen:
            return original(path, data, mode, expected, record)
        temp = path.parent / (".receiver-update-" + updater.attempt + "-" + path.name)
        m.exclusive(temp, data, mode)
        record(m.snapshot(temp))
        if crash == "after_rename":
            os.replace(temp, path)
        if crash == "after_link":
            os.link(temp, path)
        raise KeyboardInterrupt("simulated process termination")

    monkeypatch.setattr(updater, "install_one", interrupted)
    with pytest.raises(KeyboardInterrupt):
        updater.apply_locked()
    monkeypatch.setattr(updater, "install_one", original)
    if crash == "after_link":
        assert (m.TARGET / "artifacts/mosquitto-amd64.tar").stat().st_nlink == 2
    before = tree(m.TARGET.parent)
    result = updater.inspect_interrupted()
    assert result["drift"] == 0 and tree(m.TARGET.parent) == before
    assert updater.recover_locked()["status"] == "INTERRUPTED_RECOVERED"
    for name, data in old.items():
        assert (m.TARGET / name).read_bytes() == data
    assert not (m.TARGET / "artifacts/mosquitto-amd64.tar").exists()
    with pytest.raises(m.Refused):
        updater.recover_locked()


def test_completed_cannot_recover(scene):
    updater, _, _ = scene
    updater.apply_locked()
    with pytest.raises(m.Refused, match="ALREADY_COMPLETED"):
        updater.recover_locked()


def test_recover_rejects_tampered_backup(scene, monkeypatch):
    updater, _, _ = scene
    original = updater.install_one

    def stop(path, data, mode, expected, record=None):
        original(path, data, mode, expected, record)
        raise KeyboardInterrupt()

    monkeypatch.setattr(updater, "install_one", stop)
    with pytest.raises(KeyboardInterrupt):
        updater.apply_locked()
    (updater.journal / "before-0").write_bytes(b"corrupt")
    with pytest.raises(m.Refused, match="BACKUP_HASH"):
        updater.recover_locked()


def test_main_lock_contention_never_applies(scene, monkeypatch, capsys):
    updater, _, _ = scene
    monkeypatch.setattr(m.os, "geteuid", lambda: 0)
    monkeypatch.setattr("sys.argv", ["updater", "apply", "--attempt", updater.attempt])
    monkeypatch.setattr(m.fcntl, "flock", lambda *a: (_ for _ in ()).throw(BlockingIOError()))
    assert m.main() == 1
    assert not updater.journal.exists()


def test_main_unsafe_lock_parent_denied(scene, monkeypatch):
    updater, _, _ = scene
    m.LOCK.parent.chmod(0o777)
    monkeypatch.setattr(m.os, "geteuid", lambda: 0)
    monkeypatch.setattr("sys.argv", ["updater", "apply", "--attempt", updater.attempt])
    assert m.main() == 1
    assert not updater.journal.exists() and not m.LOCK.exists()


@pytest.mark.parametrize("tamper", ["path", "post_sha", "backup_path", "untouched"])
def test_interrupted_journal_cannot_redirect_restore(scene, monkeypatch, tamper):
    updater, old, _ = scene
    original = updater.install_one

    def stop(path, data, mode, expected, record=None):
        original(path, data, mode, expected, record)
        raise KeyboardInterrupt()

    monkeypatch.setattr(updater, "install_one", stop)
    with pytest.raises(KeyboardInterrupt):
        updater.apply_locked()
    if tamper == "untouched":
        (m.TARGET / next(iter(old))).write_bytes(b"concurrent")
    elif tamper == "backup_path":
        file = updater.journal / "backup.json"
        value = json.loads(file.read_bytes())
        value[str(m.TARGET / next(iter(old)))]["backup"] = "../../other"
        file.write_text(json.dumps(value))
    else:
        file = updater.journal / "intent-0.json"
        value = json.loads(file.read_bytes())
        if tamper == "path":
            value["path"] = "/etc/passwd"
        else:
            value["post"]["sha256"] = "0" * 64
        file.write_text(json.dumps(value))
    with pytest.raises(m.Refused):
        updater.recover_locked()
    assert not (updater.journal / "recovery-started.json").exists()


@pytest.mark.parametrize("bad", ["symlink", "parent_mode", "hardlink", "owner"])
def test_production_trusted_path_guards(tmp_path, monkeypatch, bad):
    # Exercise real trusted implementation; normalize only owner identity for
    # temporary local fixtures, never production code paths.
    monkeypatch.setattr(m, "root_owned", lambda s: bad != "owner")
    parent = tmp_path / "parent"
    parent.mkdir()
    file = parent / "file"
    file.write_bytes(b"x")
    if bad == "symlink":
        file.unlink()
        file.symlink_to("/etc/passwd")
    elif bad == "parent_mode":
        parent.chmod(0o777)
    elif bad == "hardlink":
        os.link(file, parent / "other")
    with pytest.raises(m.Refused):
        m.trusted(file)
