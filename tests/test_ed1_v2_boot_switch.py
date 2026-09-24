import hashlib
import importlib.util
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "firmware/ed1_v2/boot_switch.py"
SPEC = importlib.util.spec_from_file_location("ed1_v2_boot_switch", SOURCE)
SWITCH = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(SWITCH)
ROLLBACK_SPEC = importlib.util.spec_from_file_location(
    "ed1_v2_boot_rollback", SOURCE.with_name("boot_rollback.py")
)
ROLLBACK = importlib.util.module_from_spec(ROLLBACK_SPEC)
assert ROLLBACK_SPEC.loader is not None
ROLLBACK_SPEC.loader.exec_module(ROLLBACK)


def _digest(value):
    return hashlib.sha256(value).hexdigest()


def _fixture(tmp_path, monkeypatch):
    (tmp_path / "root").mkdir()
    (tmp_path / "ed1").mkdir()
    values = {
        "old_main": b"original V1 main",
        "new_main": b"reviewed V2 main",
        "old_app": b"original app slots",
        "new_app": b"compatible app slots",
        "old_store": b"original config store",
        "new_store": b"compatible config store",
    }
    for label, constant in (
        ("old_main", "OLD_MAIN"),
        ("new_main", "V2_MAIN"),
        ("old_app", "OLD_APP_SLOTS"),
        ("new_app", "NEW_APP_SLOTS"),
        ("old_store", "OLD_CONFIG_STORE"),
        ("new_store", "NEW_CONFIG_STORE"),
    ):
        monkeypatch.setattr(SWITCH, constant, _digest(values[label]))
    for label, constant in (
        ("old_main", "V1_MAIN"),
        ("new_main", "V2_MAIN"),
        ("old_app", "OLD_APP_SLOTS"),
        ("new_app", "NEW_APP_SLOTS"),
        ("old_store", "OLD_CONFIG_STORE"),
        ("new_store", "NEW_CONFIG_STORE"),
    ):
        monkeypatch.setattr(ROLLBACK, constant, _digest(values[label]))
    files = {
        "main.py": "old_main",
        "root/main.py": "new_main",
        "app_slots.py": "old_app",
        "root/app_slots.py": "old_app",
        "config_store.py": "old_store",
        "root/config_store.py": "old_store",
        "ed1/app_slots_v101.py": "new_app",
        "ed1/config_store_v101.py": "new_store",
        "device_config.py": "old_main",
        "telemetry-queue.json": "old_main",
    }
    for name, key in files.items():
        (tmp_path / name).write_bytes(values[key])
    return values


def test_switch_preserves_original_and_installs_only_reviewed_files(tmp_path, monkeypatch):
    values = _fixture(tmp_path, monkeypatch)
    SWITCH.switch_files(str(tmp_path))
    assert (tmp_path / "main.py").read_bytes() == values["new_main"]
    for name in ("app_slots.py", "root/app_slots.py"):
        assert (tmp_path / name).read_bytes() == values["new_app"]
    for name in ("config_store.py", "root/config_store.py"):
        assert (tmp_path / name).read_bytes() == values["new_store"]
    backup = tmp_path / "ed1" / SWITCH.BACKUP_NAME
    assert (backup / "main.py").read_bytes() == values["old_main"]
    assert (backup / "app_slots.py").read_bytes() == values["old_app"]
    assert (backup / "config_store.py").read_bytes() == values["old_store"]
    assert (tmp_path / "telemetry-queue.json").read_bytes() == values["old_main"]
    assert (tmp_path / "device_config.py").read_bytes() == values["old_main"]
    ROLLBACK.rollback_files(str(tmp_path))
    assert (tmp_path / "main.py").read_bytes() == values["old_main"]
    for name in ("app_slots.py", "root/app_slots.py"):
        assert (tmp_path / name).read_bytes() == values["old_app"]
    for name in ("config_store.py", "root/config_store.py"):
        assert (tmp_path / name).read_bytes() == values["old_store"]
    assert (backup / "main.py").read_bytes() == values["old_main"]


def test_bad_staged_hash_or_missing_replace_capability_leaves_main_unchanged(tmp_path, monkeypatch):
    values = _fixture(tmp_path, monkeypatch)
    (tmp_path / "ed1/app_slots_v101.py").write_bytes(b"wrong")
    with pytest.raises(ValueError, match="STAGED_ROOT_LIBS_INVALID"):
        SWITCH.switch_files(str(tmp_path))
    assert (tmp_path / "main.py").read_bytes() == values["old_main"]
    (tmp_path / "ed1/app_slots_v101.py").write_bytes(values["new_app"])
    def no_rename(_root):
        raise ValueError("NO_RENAME")

    monkeypatch.setattr(SWITCH, "check_replace_capability", no_rename)
    with pytest.raises(ValueError, match="NO_RENAME"):
        SWITCH.switch_files(str(tmp_path))
    assert (tmp_path / "main.py").read_bytes() == values["old_main"]
    assert not (tmp_path / "ed1" / SWITCH.BACKUP_NAME).exists()


def test_partial_dependency_install_can_resume_without_replacing_v1_early(tmp_path, monkeypatch):
    values = _fixture(tmp_path, monkeypatch)
    original = SWITCH.replace_checked
    calls = [0]

    def fail_after_first(*args):
        original(*args)
        calls[0] += 1
        if calls[0] == 1:
            raise OSError("simulated power interruption")

    monkeypatch.setattr(SWITCH, "replace_checked", fail_after_first)
    with pytest.raises(OSError, match="simulated power interruption"):
        SWITCH.switch_files(str(tmp_path))
    assert (tmp_path / "main.py").read_bytes() == values["old_main"]
    monkeypatch.setattr(SWITCH, "replace_checked", original)
    SWITCH.switch_files(str(tmp_path))
    assert (tmp_path / "main.py").read_bytes() == values["new_main"]


def test_rollback_recovers_missing_root_main_from_verified_backup(tmp_path, monkeypatch):
    values = _fixture(tmp_path, monkeypatch)
    SWITCH.switch_files(str(tmp_path))
    (tmp_path / "main.py").unlink()
    ROLLBACK.rollback_files(str(tmp_path))
    assert (tmp_path / "main.py").read_bytes() == values["old_main"]
