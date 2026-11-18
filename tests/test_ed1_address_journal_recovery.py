"""The one-time Thonny helper stages only a verified inactive-slot package."""

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "firmware/ed1_v2"))
from app_slots import AppSlots  # noqa: E402
from config_store import ConfigStore  # noqa: E402

def test_recovery_keeps_address_journal_and_active_app_while_staging_v106(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "recover_ed1_address_journal", ROOT / "scripts/recover_ed1_address_journal.py"
    )
    recovery = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(recovery)
    root = tmp_path / "ed1"
    # Recovery 1.0.6 is immutable: rebuild its recorded source, not a new candidate under the old version.
    frozen = tmp_path / "source-v106"
    paths = subprocess.check_output(["git", "ls-tree", "-r", "--name-only", "d7fc201", "firmware"], cwd=ROOT, text=True).splitlines()
    for path in paths:
        target = frozen / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(subprocess.check_output(["git", "show", "d7fc201:" + path], cwd=ROOT))
    builder_path = frozen / "scripts/build_ed1_v2_bundle.py"
    builder_path.parent.mkdir()
    builder_path.write_bytes(subprocess.check_output(["git", "show", "d7fc201:scripts/build_ed1_v2_bundle.py"], cwd=ROOT))
    builder_spec = importlib.util.spec_from_file_location("frozen_ed1_v106_builder", builder_path)
    builder = importlib.util.module_from_spec(builder_spec)
    builder_spec.loader.exec_module(builder)
    old = builder.build_bundle(tmp_path / "old", version="1.0.5", source_root=frozen)
    new = builder.build_bundle(tmp_path / "new", version="1.0.6", source_root=frozen)
    assert new["manifest_sha256"] == recovery.PACKAGE_SHA256

    class Transport:
        def fetch(self, name, grant=None):
            return (old["app_dir"] / name).read_bytes()

    manager = AppSlots(
        str(root), Transport(), hardware="ED1-V1", vendor_firmware="1.0.9",
        config_schema="HH-CONFIG-v1", launcher_version="1.0.0",
    )
    manager.install(old["manifest"], manifest_raw=old["manifest_raw"])
    manager.trial_boot()
    manager.mark_healthy()
    store = ConfigStore(str(root / "state/control-sequence"))
    journal = json.dumps({
        "schema": "HH-CONTROL-SEQUENCE-v1", "kind": "ADDRESS_CHANGE",
        "epoch": 1, "seq": 43, "payload_sha256": "a" * 64, "version": None,
    }, sort_keys=True, separators=(",", ":")).encode()
    store.commit(journal, 1, 43)
    source = root / "recovery-106"
    source.mkdir()
    shutil.copyfile(new["output_dir"] / "manifest.json", source / "manifest.json")
    for name in recovery.FILES:
        shutil.copyfile(new["app_dir"] / name, source / name)

    recovery.ROOT = str(root)
    recovery.SOURCE = str(source)
    config = SimpleNamespace(
        validate=lambda: None, APP_ROOT=str(root), NODE_ID="ed1-yangjiang-01",
        HARDWARE="ED1-V1", VENDOR_FIRMWARE="1.0.9",
        CONFIG_SCHEMA="HH-CONFIG-v1", LAUNCHER_VERSION="1.0.0",
    )
    staged = recovery.stage(config=config, manager_type=AppSlots, store_type=ConfigStore)
    assert staged["status"] == "TRIAL_READY"
    assert staged["pending_version"] == "1.0.6"
    assert staged["active_version"] == "1.0.5"
    assert store.load()["payload"] == journal
    assert manager.verify_slot(staged["active_slot"])["version"] == "1.0.5"
    assert manager.verify_slot(staged["pending_slot"])["version"] == "1.0.6"
