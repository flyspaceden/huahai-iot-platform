import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'firmware/ed1_v2'))
from config_store import ConfigStore

@pytest.fixture
def recovery(tmp_path):
    spec = importlib.util.spec_from_file_location('factory_boot_switch', ROOT / 'scripts/ed1_v2_factory_boot_switch.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.DEVICE_ROOT = str(tmp_path)
    (tmp_path / 'ed1/state').mkdir(parents=True)
    (tmp_path / 'main.py').write_bytes((ROOT / 'firmware/ed1_v2/main.py').read_bytes())
    (tmp_path / 'boot.py').write_bytes(b'# known vendor boot\n')
    module.BOOT_SHA256 = hashlib.sha256((tmp_path / 'boot.py').read_bytes()).hexdigest()
    (tmp_path / 'device_config.py').write_bytes(b'private-credentials-preserved')
    (tmp_path / 'app_slots.py').write_bytes(b'root app slots')
    (tmp_path / 'config_store.py').write_bytes(b'root state store')
    (tmp_path / 'factory.py').write_bytes(b'known inspected factory source\n')
    module.FACTORY_SHA256 = hashlib.sha256((tmp_path / 'factory.py').read_bytes()).hexdigest()
    store = ConfigStore(str(tmp_path / 'ed1/state/records'))
    store.commit(json.dumps({'status':'HEALTHY','active_slot':'A','active_version':'1.1.0','pending_slot':None}).encode(), 0, 1)
    (tmp_path / 'ed1/state/telemetry-queue.json').write_bytes(b'pending-sample-kept')
    config = SimpleNamespace(validate=lambda: None, NODE_ID=module.EXPECTED_NODE,
        HARDWARE='ED1-V2', VENDOR_FIRMWARE='2.1.6', APP_ROOT=str(tmp_path / 'ed1'), UPLOAD_ENABLED=True)
    return module, config, tmp_path

def invoke(module, config, action='switch'):
    return module.execute(action, config, ConfigStore, check_machine=False)

def test_switch_is_reversible_idempotent_and_keeps_private_files_and_queue(recovery):
    module, config, root = recovery
    before = module.protected_snapshot()
    original = (root / 'factory.py').read_bytes()
    status, backup = invoke(module, config)
    assert status == 'FACTORY_ENTRY_BACKED_UP'
    assert not (root / 'factory.py').exists()
    assert Path(backup).read_bytes() == original
    assert module.protected_snapshot() == before
    assert invoke(module, config)[0] == 'ALREADY_SWITCHED'
    assert invoke(module, config, 'restore')[0] == 'FACTORY_RESTORED_BACKUP_PRESERVED'
    assert (root / 'factory.py').read_bytes() == original
    assert Path(backup).read_bytes() == original
    assert module.protected_snapshot() == before
    assert invoke(module, config, 'restore')[0] == 'ALREADY_RESTORED'

@pytest.mark.parametrize('field,value', [('NODE_ID','wrong-node'),('HARDWARE','ED1-V1'),('VENDOR_FIRMWARE','unknown'),('UPLOAD_ENABLED',False)])
def test_other_device_or_disabled_profile_is_not_changed(recovery, field, value):
    module, config, root = recovery
    setattr(config, field, value)
    with pytest.raises(ValueError, match='TARGET_DEVICE_PROFILE_MISMATCH'):
        invoke(module, config)
    assert (root / 'factory.py').exists()
    assert not (root / 'ed1' / module.BACKUP_NAME).exists()

def test_unknown_factory_or_changed_startup_are_not_touched(recovery):
    module, config, root = recovery
    (root / 'factory.py').write_bytes(b'unknown manufacturer script')
    with pytest.raises(ValueError, match='FACTORY_SOURCE_NOT_INSPECTED'):
        invoke(module, config)
    assert not (root / 'ed1' / module.BACKUP_NAME).exists()
    (root / 'main.py').write_bytes(b'user modified main')
    with pytest.raises(ValueError, match='STARTUP_FILES_CHANGED'):
        invoke(module, config)

def test_backup_path_symlink_is_rejected(recovery):
    module, config, root = recovery
    (root / 'ed1' / module.BACKUP_NAME).symlink_to(root / 'ed1/state', target_is_directory=True)
    with pytest.raises(ValueError, match='SYMLINK_PATH_REJECTED'):
        invoke(module, config)
    assert (root / 'factory.py').exists()

def test_concurrent_queue_change_restores_factory_but_preserves_new_queue(recovery, monkeypatch):
    module, config, root = recovery
    rename = module.os.rename
    def interrupted(source, target):
        rename(source, target)
        if source == str(root / 'factory.py'):
            (root / 'ed1/state/telemetry-queue.json').write_bytes(b'new-external-data')
    monkeypatch.setattr(module.os, 'rename', interrupted)
    with pytest.raises(ValueError, match='PROTECTED_STATE_CHANGED'):
        invoke(module, config)
    assert (root / 'factory.py').exists()
    assert (root / 'ed1/state/telemetry-queue.json').read_bytes() == b'new-external-data'

def test_existing_backup_and_unknown_restore_destination_are_never_overwritten(recovery):
    module, config, root = recovery
    _, backup = invoke(module, config)
    (root / 'factory.py').write_bytes(b'another factory')
    with pytest.raises(ValueError, match='EXISTING_FACTORY_NOT_OVERWRITTEN'):
        invoke(module, config, 'restore')
    assert (root / 'factory.py').read_bytes() == b'another factory'
    assert Path(backup).exists()

def test_empty_directory_from_a_precommit_stop_can_be_reused(recovery):
    module, config, root = recovery
    (root / 'ed1' / module.BACKUP_NAME).mkdir()
    assert invoke(module, config)[0] == 'FACTORY_ENTRY_BACKED_UP'

def test_active_trial_blocks_startup_switch(recovery):
    module, config, root = recovery
    ConfigStore(str(root / 'ed1/state/records')).commit(json.dumps({'status':'TRIAL_READY','active_slot':'A','active_version':'1.1.0','pending_slot':'B'}).encode(),0,2)
    with pytest.raises(ValueError, match='APPLICATION_SLOT_STATE_CHANGED'):
        invoke(module, config)
    assert (root / 'factory.py').exists()
    assert not (root / 'ed1' / module.BACKUP_NAME).exists()
