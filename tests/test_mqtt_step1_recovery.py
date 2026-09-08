import copy
import hashlib
import json
from pathlib import Path
import py_compile
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
import zipfile
import os
import subprocess

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import mqtt_step1_recovery as r
import mqtt_step1_install as m

OLD = '20260908T182446Z-b3ae823a'
NEW = '20260908T230000Z-1234abcd'


def fixture():
    records = {'backup-state.json': {'batch': OLD, 'freeze_sha': 'a' * 64,
        'status': 'BACKUP_VERIFIED', 'baseline': {'paho': '', 'db': 0}},
        'apply-started.json': {'batch': OLD},
        '00-started.json': {'step': 'install_offline_wheel'},
        '00-verified.json': {'step': 'install_offline_wheel'},
        '01-started.json': {'step': 'load_and_verify_image'},
        'apply-failed.json': {'status': 'ROLLED_BACK_CODE_ONLY', 'database': 'PRESERVED',
                            'broker_data': 'PRESERVED', 'credentials': 'ROOT_ONLY_PRESERVED'}}
    raw = {name: json.dumps(value).encode() for name, value in records.items()}
    hashes = {name: r.digest(value) for name, value in raw.items()}
    manifest = {'old_batch': OLD, 'old_freeze_sha256': 'a' * 64,
                'old_backup_sha256': hashes['backup-state.json'], 'journal_sha256': hashes}
    return manifest, raw


def test_exact_early_failure_is_accepted():
    manifest, raw = fixture()
    assert r.validate_source(manifest, NEW, raw.__getitem__, raw)['batch'] == OLD


@pytest.mark.parametrize('name', ['02-started.json', '01-verified.json', '09-verified.json',
                                 'intent-user-example.json', 'apply-verified.json', 'ownership.json', 'unknown.json'])
def test_later_mutations_rejected(name):
    manifest, raw = fixture()
    with pytest.raises(ValueError):
        r.validate_source(manifest, NEW, raw.__getitem__, [*raw, name])


@pytest.mark.parametrize('field,value', [('old_batch', '../escape'), ('old_batch', NEW),
    ('old_backup_sha256', '0' * 64), ('old_freeze_sha256', '0' * 64)])
def test_wrong_context_rejected(field, value):
    manifest, raw = fixture()
    manifest[field] = value
    with pytest.raises(ValueError):
        r.validate_source(manifest, NEW, raw.__getitem__, raw)


def test_journal_byte_drift_rejected():
    manifest, raw = fixture()
    raw['00-verified.json'] += b' '
    with pytest.raises(ValueError, match='RECOVERY_JOURNAL_DRIFT'):
        r.validate_source(manifest, NEW, raw.__getitem__, raw)


def test_only_paho_delta_allowed():
    old = {'paho': '', 'users': [], 'db': 0, 'ports_free': True}
    current = copy.deepcopy(old)
    current['paho'] = '2.1.0'
    r.validate_snapshot(current, old)
    for key, value in [('users', ['unexpected']), ('db', 1), ('ports_free', False), ('paho', '2.0.0')]:
        bad = dict(current, **{key: value})
        with pytest.raises(ValueError):
            r.validate_snapshot(bad, old)


def wheel_tree(tmp_path):
    wheel = tmp_path / 'paho.whl'
    site = tmp_path / 'site'
    site.mkdir()
    files = {'paho/__init__.py': b'x = 1\n', 'paho_mqtt-2.1.0.dist-info/METADATA': b'Version: 2.1.0\n'}
    with zipfile.ZipFile(wheel, 'w') as archive:
        for name, value in files.items():
            archive.writestr(name, value)
            target = site / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(value)
    return wheel, site


def test_wheel_and_generated_cache_validated(tmp_path):
    wheel, site = wheel_tree(tmp_path)
    py_compile.compile(str(site / 'paho/__init__.py'), doraise=True)
    assert r.verify_paho_files(wheel, site, Path.read_bytes, lambda path: None)['verified_wheel_files'] == 2


@pytest.mark.parametrize('kind', ['source', 'extra', 'symlink', 'cache', 'fifo', 'directory'])
def test_paho_tampering_rejected(tmp_path, kind):
    wheel, site = wheel_tree(tmp_path)
    source = site / 'paho/__init__.py'
    if kind == 'source':
        source.write_bytes(b'x = 2\n')
    elif kind == 'extra':
        (site / 'paho/extra.py').write_bytes(b'x = 1')
    elif kind == 'symlink':
        (site / 'paho/link').symlink_to(source)
    elif kind == 'fifo':
        os.mkfifo(site / 'paho/pipe')
    elif kind == 'directory':
        (site / 'paho/unreviewed').mkdir()
    else:
        source.write_bytes(b'x = 2\n')
        py_compile.compile(str(source), doraise=True)
        source.write_bytes(b'x = 1\n')
    with pytest.raises(ValueError):
        r.verify_paho_files(wheel, site, Path.read_bytes, lambda path: None)


def test_package_directories_are_trust_checked(tmp_path):
    wheel, site = wheel_tree(tmp_path)
    with pytest.raises(ValueError, match='untrusted'):
        r.verify_paho_files(wheel, site, Path.read_bytes, Mock(side_effect=ValueError('untrusted')))


def test_recovery_does_not_load_or_install_dependencies():
    host = object.__new__(m.LinuxHost)
    host.args = SimpleNamespace(image='fixed.tar', recovery_manifest='reviewed.json')
    host.validate_artifacts = Mock()
    host.verify_existing_paho = Mock()
    host.resolve_loaded_image = Mock(return_value=m.image_identity.MANIFEST_ID)
    owned = {}
    host.ownership = lambda: owned
    host.save_ownership = Mock()
    with patch.object(m, 'run', side_effect=AssertionError('must not mutate dependency')), \
            patch.object(m.image_identity, 'validate_archive'):
        host.install_offline_wheel()
        host.load_and_verify_image()
    host.verify_existing_paho.assert_called_once()
    assert owned['runtime_image_id'] == m.image_identity.MANIFEST_ID


@pytest.mark.parametrize('broken_backup', [False, True])
def test_recovery_checks_old_backup_directory_before_dependencies(tmp_path, broken_backup):
    host = object.__new__(m.LinuxHost)
    host.args = SimpleNamespace(batch=NEW, recovery_manifest=tmp_path / 'source.json')
    (tmp_path / OLD).mkdir()
    host.args.recovery_manifest.write_text(json.dumps({'old_batch': OLD}))
    host.recovery_binding = Mock(return_value='a' * 64)
    host.verify_existing_paho = Mock()
    host.resolve_loaded_image = Mock()
    backup = {'baseline': {'paho': ''}, 'backup': {'marker': 'old-backup'}}
    with patch.object(m, 'BACKUP_ROOT', tmp_path), patch.object(r, 'validate_source', return_value=backup), \
            patch.object(m.LinuxHost, 'verify_backup', autospec=True) as verify:
        if broken_backup:
            verify.side_effect = m.InstallError('BACKUP_DRIFT')
            with pytest.raises(m.InstallError, match='BACKUP_DRIFT'):
                host.validate_recovery_state({'paho': '2.1.0'})
            host.verify_existing_paho.assert_not_called()
        else:
            host.validate_recovery_state({'paho': '2.1.0'})
            host.validate_recovery_state({'paho': '2.1.0'})
        assert verify.call_args.args[0].journal.directory == tmp_path / OLD
        assert verify.call_args.args[1] == backup['backup']


def test_actual_offline_pip_install_matches_wheel(tmp_path):
    wheel = Path(__file__).resolve().parents[1] / 'release/mqtt-dependencies/wheelhouse/paho_mqtt-2.1.0-py3-none-any.whl'
    if not wheel.exists():
        pytest.skip('offline release wheel not present')
    env = tmp_path / 'venv'
    subprocess.run([sys.executable, '-m', 'venv', str(env)], check=True, capture_output=True)
    python = env / 'bin/python'
    lock = Path(__file__).resolve().parents[1] / 'deploy/mqtt-requirements.lock'
    subprocess.run([str(python), '-m', 'pip', 'install', '--no-index', '--no-deps',
                    '--require-hashes', '--find-links', str(wheel.parent), '-r', str(lock)],
                   check=True, capture_output=True)
    site = subprocess.check_output([str(python), '-c', 'import sysconfig; print(sysconfig.get_path("purelib"))'], text=True).strip()
    r.verify_paho_files(wheel, site, Path.read_bytes, lambda path: None)
