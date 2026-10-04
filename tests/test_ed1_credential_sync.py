import ast
import hashlib
import importlib.util
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]

def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / filename)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result

repair = module('credential_sync', 'ed1_v2_sync_mqtt_credential.py')
builder = module('credential_sync_builder', 'build_ed1_credential_sync.py')
OLD = 'B' * 43
NEW = 'C' * 43

@pytest.fixture
def device(tmp_path, monkeypatch):
    monkeypatch.setattr(repair, 'DEVICE_ROOT', str(tmp_path))
    monkeypatch.setattr(repair, 'OLD_PASSWORD_SHA256', repair.sha256(OLD.encode()))
    monkeypatch.setattr(repair, 'CURRENT_PASSWORD_SHA256', repair.sha256(NEW.encode()))
    monkeypatch.setattr(repair, 'REPLACEMENT_MQTT_PASSWORD', NEW)
    monkeypatch.setattr(repair, 'EXPECTED_USERNAME_SHA256', repair.sha256(b'target-user'))
    monkeypatch.setattr(repair, 'EXPECTED_CLIENT_ID_SHA256', repair.sha256(b'target-client'))
    monkeypatch.delitem(sys.modules, 'application', raising=False)
    state = tmp_path / 'ed1/state/config'
    state.mkdir(parents=True)
    (state / 'journal.json').write_bytes(b'unchanged journal')
    (tmp_path / 'ed1/state/queue.json').write_bytes(b'unchanged queue')
    (tmp_path / 'main.py').write_bytes((ROOT / 'firmware/ed1_v2/main.py').read_bytes())
    (tmp_path / 'boot.py').write_bytes(b'unchanged boot')
    (tmp_path / 'factory.py').write_bytes(b'unchanged manufacturer program')
    source = ("NODE_ID = '" + repair.EXPECTED_NODE + "'\r\n"
              "MQTT_PASSWORD = '" + OLD + "'\r\n"
              "WIFI_PASSWORD = '" + OLD + "'\r\n"
              "CONTROL_KEY_HEX = 'unchanged-key'\r\n")
    (tmp_path / 'device_config.py').write_bytes(source.encode())
    config = SimpleNamespace(validate=lambda:None, NODE_ID=repair.EXPECTED_NODE,
        HARDWARE='ED1-V2', VENDOR_FIRMWARE='2.1.6', APP_ROOT=str(tmp_path / 'ed1'),
        UPLOAD_ENABLED=True, MQTT_USERNAME='target-user', MQTT_CLIENT_ID='target-client', MQTT_PASSWORD=OLD)
    return tmp_path, config

def test_changes_only_password_assignment_and_preserves_state_and_verified_backup(device):
    root, config = device
    before = repair.snapshot()
    original = (root / 'device_config.py').read_bytes()
    assert repair.execute(config, check_machine=False) == 'CURRENT_CREDENTIAL_INSTALLED'
    expected = original.replace(("MQTT_PASSWORD = '" + OLD + "'").encode(), ("MQTT_PASSWORD = '" + NEW + "'").encode())
    assert (root / 'device_config.py').read_bytes() == expected
    assert repair.snapshot() == before
    assert (root / 'ed1' / repair.BACKUP_NAME / 'device_config.py.original').read_bytes() == original
    assert not (root / 'ed1' / repair.BACKUP_NAME / 'device_config.new.tmp').exists()
    config.MQTT_PASSWORD = NEW
    assert repair.execute(config, check_machine=False) == 'ALREADY_CURRENT'
    assert (root / 'device_config.py').read_bytes() == expected

@pytest.mark.parametrize('field,value,reason', [
    ('NODE_ID', 'different-node', 'TARGET_PROFILE_MISMATCH'),
    ('MQTT_PASSWORD', 'unknown-current-credential', 'DEVICE_CREDENTIAL_CHANGED'),
    ('MQTT_USERNAME', 'other-user', 'MQTT_IDENTITY_MISMATCH'),
    ('MQTT_CLIENT_ID', 'other-client', 'MQTT_IDENTITY_MISMATCH'),
    ('UPLOAD_ENABLED', False, 'TARGET_PROFILE_MISMATCH'),
])
def test_unknown_target_or_credential_is_rejected_without_writes(device, field, value, reason):
    root, config = device
    before = {str(f): f.read_bytes() for f in root.rglob('*') if f.is_file()}
    setattr(config, field, value)
    with pytest.raises(repair.MaintenanceStopped) as error:
        repair.execute(config, check_machine=False)
    assert error.value.reason_code == reason
    assert {str(f): f.read_bytes() for f in root.rglob('*') if f.is_file()} == before
    assert not (root / 'ed1' / repair.BACKUP_NAME).exists()

def test_physical_uid_is_checked_before_writes(device, monkeypatch):
    root, config = device
    monkeypatch.setitem(sys.modules, 'machine', SimpleNamespace(unique_id=lambda:b'different-physical-device'))
    monkeypatch.setattr(repair.os, 'uname', lambda:SimpleNamespace(machine='HaaS506-ED1 module V2.1.6 with ESP32S3'))
    monkeypatch.setattr(repair, 'EXPECTED_UID_SHA256', '0' * 64)
    with pytest.raises(repair.MaintenanceStopped) as error:
        repair.execute(config)
    assert error.value.reason_code == 'PHYSICAL_DEVICE_MISMATCH'
    assert not (root / 'ed1' / repair.BACKUP_NAME).exists()

@pytest.mark.parametrize('source', [
    ("MQTT_PASSWORD = '" + OLD + "'\n") * 2,
    "MQTT_PASSWORD = get_password()\n",
    "NO_PASSWORD = 'other-value'\n",
])
def test_nonliteral_duplicate_or_missing_assignment_is_rejected(source):
    with pytest.raises(repair.MaintenanceStopped):
        repair.replace_assignment(source.encode(), OLD, NEW)

def test_failed_rename_keeps_original_config_and_verified_staging(device, monkeypatch):
    root, config = device
    original = (root / 'device_config.py').read_bytes()
    def refuse(*args):
        raise OSError(17)
    monkeypatch.setattr(repair.os, 'rename', refuse)
    with pytest.raises(OSError):
        repair.execute(config, check_machine=False)
    assert (root / 'device_config.py').read_bytes() == original
    staged = root / 'ed1' / repair.BACKUP_NAME / 'device_config.new.tmp'
    assert NEW.encode() in staged.read_bytes()
    assert (staged.parent / 'device_config.py.original').read_bytes() == original

def test_concurrent_queue_change_is_preserved_and_config_commit_stops(device, monkeypatch):
    root, config = device
    original = (root / 'device_config.py').read_bytes()
    write = repair.write_once
    def concurrent(filename, data):
        write(filename, data)
        if filename.endswith('device_config.new.tmp'):
            (root / 'ed1/state/queue.json').write_bytes(b'new external queue data')
    monkeypatch.setattr(repair, 'write_once', concurrent)
    with pytest.raises(repair.MaintenanceStopped) as error:
        repair.execute(config, check_machine=False)
    assert error.value.reason_code == 'PRECOMMIT_STATE_CHANGED'
    assert (root / 'device_config.py').read_bytes() == original
    assert (root / 'ed1/state/queue.json').read_bytes() == b'new external queue data'

def test_postcommit_external_queue_change_is_preserved_without_credential_rollback(device, monkeypatch):
    root, config = device
    rename = repair.os.rename
    def concurrent(source, target):
        rename(source, target)
        (root / 'ed1/state/queue.json').write_bytes(b'external postcommit data')
    monkeypatch.setattr(repair.os, 'rename', concurrent)
    with pytest.raises(repair.MaintenanceStopped) as error:
        repair.execute(config, check_machine=False)
    assert error.value.reason_code == 'UPDATED_PROTECTED_STATE_CHANGED_KEEP_NEW_CONFIG'
    assert NEW.encode() in (root / 'device_config.py').read_bytes()
    assert (root / 'ed1/state/queue.json').read_bytes() == b'external postcommit data'

def test_staged_retry_is_safe_and_unknown_backup_is_never_overwritten(device):
    root, config = device
    original = (root / 'device_config.py').read_bytes()
    directory = root / 'ed1' / repair.BACKUP_NAME
    directory.mkdir()
    (directory / 'device_config.py.original').write_bytes(original)
    (directory / 'device_config.new.tmp').write_bytes(repair.replace_assignment(original, OLD, NEW))
    assert repair.execute(config, check_machine=False) == 'CURRENT_CREDENTIAL_INSTALLED'
    (root / 'device_config.py').write_bytes(original)
    (directory / 'device_config.py.original').write_bytes(b'unknown private backup')
    with pytest.raises(repair.MaintenanceStopped) as error:
        repair.execute(config, check_machine=False)
    assert error.value.reason_code == 'EXISTING_MAINTENANCE_FILE_CHANGED'
    assert (directory / 'device_config.py.original').read_bytes() == b'unknown private backup'
    assert (root / 'device_config.py').read_bytes() == original

def test_symlink_config_is_rejected(device):
    root, config = device
    filename = root / 'device_config.py'
    original = filename.read_bytes()
    external = root / 'private-existing-source'
    filename.rename(external)
    filename.symlink_to(external)
    with pytest.raises(repair.MaintenanceStopped) as error:
        repair.execute(config, check_machine=False)
    assert error.value.reason_code == 'SYMLINK_REJECTED'
    assert external.read_bytes() == original

def test_public_template_fails_without_private_injection(device, monkeypatch):
    root, config = device
    monkeypatch.setattr(repair, 'REPLACEMENT_MQTT_PASSWORD', '__INJECT_CURRENT_PASSWORD__')
    with pytest.raises(repair.MaintenanceStopped) as error:
        repair.execute(config, check_machine=False)
    assert error.value.reason_code == 'PRIVATE_PAYLOAD_NOT_VALID'
    assert not (root / 'ed1' / repair.BACKUP_NAME).exists()

def test_application_already_loaded_is_not_modified(device, monkeypatch):
    root, config = device
    monkeypatch.setitem(sys.modules, 'application', SimpleNamespace())
    with pytest.raises(repair.MaintenanceStopped) as error:
        repair.execute(config, check_machine=False)
    assert error.value.reason_code == 'APPLICATION_ALREADY_RUNNING'
    assert not (root / 'ed1' / repair.BACKUP_NAME).exists()

def test_script_has_no_network_uart_reset_or_delete_operations():
    tree = ast.parse((ROOT / 'scripts/ed1_v2_sync_mqtt_credential.py').read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not {alias.name for alias in node.names} & {'network', 'socket', 'ssl', 'application', 'main'}
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            assert node.func.attr not in ('remove', 'unlink', 'reset', 'connect', 'UART', 'isalnum')

@pytest.fixture
def payload(monkeypatch):
    monkeypatch.setattr(builder, 'CURRENT_SHA256', hashlib.sha256(NEW.encode()).hexdigest())
    return {'gateway_id':builder.GATEWAY, 'node_id':builder.NODE,
        'credential_version':2, 'status':'ACTIVE', 'sync_status':'SYNCED', 'approval_status':'APPLIED',
        'expires_at':'2035-01-01T00:00:00+00:00', 'credential':NEW,
        'hardware_uid_sha256':'1' * 64, 'username_sha256':'2' * 64, 'client_id_sha256':'3' * 64}

def test_generated_private_script_is_outside_repo_and_never_prints_secret(tmp_path, payload, capsys):
    filename = builder.build(payload, tmp_path / 'private')
    source = filename.read_text()
    assert repr(NEW) in source and '__INJECT_' not in source
    assert 'CURRENT_PASSWORD_SHA256 = ' + repr(builder.CURRENT_SHA256) in source
    assert os.stat(filename).st_mode & 0o777 == 0o600
    assert os.stat(filename.parent).st_mode & 0o777 == 0o700
    assert NEW not in capsys.readouterr().out
    with pytest.raises(FileExistsError):
        builder.build(payload, filename.parent)

@pytest.mark.parametrize('field,value', [('credential_version',1), ('status','REVOKED'),
    ('credential','unknown-password'), ('expires_at','2000-01-01T00:00:00+00:00'), ('hardware_uid_sha256','invalid')])
def test_builder_rejects_invalid_private_payload_before_creating_output(tmp_path, payload, field, value):
    payload[field] = value
    with pytest.raises(ValueError):
        builder.build(payload, tmp_path / 'private')
    assert not (tmp_path / 'private').exists()

def test_builder_rejects_repository_destination(payload):
    with pytest.raises(ValueError, match='OUTSIDE_REPOSITORY'):
        builder.build(payload, ROOT / 'output' / 'private-should-never-exist')

def test_builder_rejects_another_repository_nested_directory(tmp_path, payload):
    repository = tmp_path / 'another-project'
    parent = repository / 'artifacts'
    parent.mkdir(parents=True)
    (repository / '.git').mkdir()
    with pytest.raises(ValueError, match='OUTSIDE_REPOSITORY'):
        builder.build(payload, parent / 'private')
    assert not (parent / 'private').exists()
