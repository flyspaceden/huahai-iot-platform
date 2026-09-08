import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from mqtt_resume09_linux import LinuxAdapter
import mqtt_resume09 as r
import mqtt_step1_install as m


class DiskJournal:
    def __init__(self, directory):
        self.directory = directory

    def create(self):
        self.directory.mkdir(mode=0o700, exist_ok=False)

    def write_new(self, name, value):
        with (self.directory / name).open('xb') as out:
            out.write(json.dumps(value).encode())


def make_adapter(tmp_path):
    old = tmp_path / r.SOURCE_BATCH
    old.mkdir()
    stage, bootstrap = old / 'stage', old / 'bootstrap-secrets'
    stage.mkdir()
    bootstrap.mkdir()
    originals = {'backup-state.json': b'{"original":"backup"}',
                 'ownership.json': b'{"original":"ownership"}',
                 'private-credentials-export.json': b'{"test-only":"fixture"}'}
    for name, data in originals.items():
        (old / name).write_bytes(data)
    adapter = object.__new__(LinuxAdapter)
    def write(path, raw, mode=0o600):
        with path.open('xb') as out:
            out.write(raw)
    adapter.m = SimpleNamespace(BACKUP_ROOT=tmp_path, Journal=DiskJournal, write_file=write)
    adapter.r = r
    adapter.source = old
    adapter.source_stage, adapter.source_bootstrap = stage, bootstrap
    adapter.host = SimpleNamespace(args=SimpleNamespace(batch=r.SOURCE_BATCH))
    adapter.read_source = lambda name: (old / name).read_bytes()
    def save():
        adapter.host.journal.write_new('ownership.json', adapter.host._ownership)
    adapter.host.save_ownership = save
    return adapter, originals


def test_new_journal_preserves_source_paths_and_records(tmp_path):
    adapter, originals = make_adapter(tmp_path)
    attempt = '20260909T010000Z-deadbeef'
    ownership = {'batch': r.SOURCE_BATCH, 'users': {'fixture': {'uid': 995}}, 'container_id': r.CONTAINER}
    adapter.adopt(attempt, {}, ownership, {'proof': 'test'})
    assert adapter.host.args.batch == r.SOURCE_BATCH
    assert adapter.host.stage == adapter.source / 'stage'
    assert adapter.host.bootstrap == adapter.source / 'bootstrap-secrets'
    assert adapter.host.journal.directory == tmp_path / attempt
    assert json.loads((tmp_path / attempt / 'ownership.json').read_bytes()) == ownership
    for name, raw in originals.items():
        assert (adapter.source / name).read_bytes() == raw
    assert (tmp_path / attempt / 'backup-state.json').read_bytes() == originals['backup-state.json']
    assert (tmp_path / attempt / 'private-credentials-export.json').read_bytes() == originals['private-credentials-export.json']


def test_new_attempt_cannot_overwrite_existing_journal(tmp_path):
    adapter, _ = make_adapter(tmp_path)
    attempt = '20260909T010000Z-deadbeef'
    (tmp_path / attempt).mkdir()
    with pytest.raises(FileExistsError):
        adapter.adopt(attempt, {}, {}, {})


def test_adoption_failure_cannot_start_container(tmp_path):
    adapter, originals = make_adapter(tmp_path)
    adapter.host.save_ownership = Mock(side_effect=OSError('fixture disk failure'))
    adapter.start_exact = Mock()
    with pytest.raises(OSError):
        adapter.adopt('20260909T010000Z-deadbeef', {}, {'batch': r.SOURCE_BATCH}, {})
    adapter.start_exact.assert_not_called()
    for name, raw in originals.items():
        assert (adapter.source / name).read_bytes() == raw


def test_missing_source_stage_fails_without_creating_directory(tmp_path):
    adapter = object.__new__(LinuxAdapter)
    adapter.m = m
    adapter.source_stage = tmp_path / 'missing'
    adapter.host = SimpleNamespace(validate_artifacts=Mock(), stage_payload=Mock())
    with pytest.raises(m.InstallError, match='SOURCE_STAGE_MISSING'):
        adapter.validate_artifacts()
    adapter.host.stage_payload.assert_not_called()
    assert not adapter.source_stage.exists()


def test_corrupt_backup_cannot_prevent_safety_stop():
    adapter = object.__new__(LinuxAdapter)
    adapter.r = r
    events = []
    adapter.host = SimpleNamespace(stop_new_ingress_and_control=lambda batch: events.append('stop-new'),
                                   stop_existing_worker=lambda: events.append('stop-worker'))
    def broken(record):
        events.append('check-backup')
        raise ValueError('broken backup')
    adapter.verify_backup = broken
    with pytest.raises(ValueError):
        adapter.rollback({})
    assert events == ['stop-new', 'stop-worker', 'check-backup']
