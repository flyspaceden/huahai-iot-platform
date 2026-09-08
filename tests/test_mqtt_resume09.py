"""Pure coordinator tests; NOT evidence for the separately reviewed Linux adapter."""
import copy
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import mqtt_resume09 as r

ATTEMPT = '20260909T010000Z-01234567'


class Fake:
    def __init__(self, records):
        self.records = records
        self.events = []
        self.state = {'snapshot': 'partial08'}
        self.integrity = {'all_checks': True}
        self.container = {'Id': r.CONTAINER, 'Created': r.CREATED,
                          'State': {'Status': 'created', 'Running': False, 'Pid': 0,
                                    'StartedAt': '0001-01-01T00:00:00Z'},
                          'Mounts': [{'Destination': '/mosquitto/log', 'Name': r.VOLUME}]}
        self.fail_adopt = self.fail_perform = self.fail_rollback = False
        self.writes = {}

    def read_source(self, name): return self.records[name]
    def source_names(self): return self.records.keys()
    def validate_artifacts(self): self.events.append('artifacts')
    def verify_backup(self, record): self.events.append('backup')
    def snapshot(self): return self.state
    def verify_integrity(self, ownership): return self.integrity
    def inspect_container(self): return self.container
    def verify_broker(self, *, running): self.events.append(('verify', running))
    def adopt(self, attempt, record, ownership, proof):
        self.events.append('adopt')
        if self.fail_adopt: raise OSError('disk full')
        self.adopted = ownership
    def write(self, name, value):
        assert name not in self.writes
        self.writes[name] = value
    def start_exact(self, cid): self.events.append(('start', cid))
    def perform(self, step, batch):
        self.events.append(('perform', step, batch))
        if self.fail_perform: raise RuntimeError('sensitive raw error')
    def rollback(self, record):
        self.events.append('rollback')
        if self.fail_rollback: raise RuntimeError('secret')
        return {'status': 'ROLLED_BACK_CODE_ONLY'}


@pytest.fixture
def candidate(monkeypatch):
    records = {name: {} for name in r.REQUIRED_JOURNALS}
    records['backup-state.json'] = {'batch': r.SOURCE_BATCH, 'freeze_sha': r.SOURCE_FREEZE,
                                   'recovery_binding': r.SOURCE_RECOVERY, 'status': 'BACKUP_VERIFIED'}
    records['apply-started.json'] = {'batch': r.SOURCE_BATCH}
    records['ownership.json'] = {'batch': r.SOURCE_BATCH, 'container_id': None,
                                'users': {'kept': 1}, 'pg_roles': {'kept': 2}}
    records['intent-container.json'] = {'name': 'huahai-mqtt-broker', 'batch': r.SOURCE_BATCH,
                                        'image_id': r.IMAGE, 'stage': 'step1-loopback'}
    for i in range(9):
        for phase in ('started', 'verified'):
            records[f'{i:02d}-{phase}.json'] = {'step': r.STEPS[i]}
    records['09-started.json'] = {'step': r.STEPS[9]}
    records['failure-stage.json'] = {'step': r.STEPS[9], 'code': 'BROKER_MOUNT_MISMATCH'}
    records = {k: r.canonical(v) for k, v in records.items()}
    monkeypatch.setattr(r, 'SOURCE_BACKUP', r.digest(records['backup-state.json']))
    host = Fake(records)
    manifest = {'source_batch': r.SOURCE_BATCH, 'source_freeze_sha256': r.SOURCE_FREEZE,
                'source_backup_sha256': r.SOURCE_BACKUP, 'source_recovery_sha256': r.SOURCE_RECOVERY,
                'dependencies': {n: 'a' * 64 for n in r.DEPENDENCIES},
                'journal_sha256': {n: r.digest(v) for n, v in records.items()},
                'snapshot_sha256': r.digest(r.canonical(host.state)),
                'integrity_sha256': r.digest(r.canonical(host.integrity))}
    raw = r.canonical(manifest)
    return host, raw, r.digest(raw)


def test_inspect_is_readonly(candidate):
    host, raw, checksum = candidate
    r.inspect(host, raw, checksum, ATTEMPT)
    assert host.events == ['artifacts', 'backup', ('verify', False)]
    assert host.writes == {}


def test_resume_only_start_then_10_plus_preserves_source(candidate):
    host, raw, checksum = candidate
    original = copy.deepcopy(host.records)
    result = r.resume(host, raw, checksum, ATTEMPT)
    assert result['device_verified'] is False
    events = host.events
    assert events.index('adopt') < events.index(('start', r.CONTAINER))
    assert [e for e in events if isinstance(e, tuple) and e[0] == 'perform'] == [
        ('perform', step, r.SOURCE_BATCH) for step in r.STEPS[10:]]
    assert host.records == original
    assert host.adopted['users'] == {'kept': 1}
    assert host.adopted['pg_roles'] == {'kept': 2}
    assert host.adopted['container_id'] == r.CONTAINER
    assert host.adopted['log_volume'] == r.VOLUME


@pytest.mark.parametrize('mutation', ['snapshot', 'integrity', 'container', 'volume', 'started', 'journal', 'later'])
def test_drift_rejected_before_adoption(candidate, mutation):
    host, raw, checksum = candidate
    if mutation == 'snapshot': host.state['changed'] = True
    elif mutation == 'integrity': host.integrity['changed'] = True
    elif mutation == 'container': host.container['Id'] = 'b' * 64
    elif mutation == 'volume': host.container['Mounts'][0]['Name'] = 'b' * 64
    elif mutation == 'started': host.container['State']['Pid'] = 1
    elif mutation == 'journal': host.records['00-verified.json'] = b'{}'
    else: host.records['10-started.json'] = b'{}'
    with pytest.raises(r.ResumeError): r.resume(host, raw, checksum, ATTEMPT)
    assert 'adopt' not in host.events


def test_wrong_manifest_hash(candidate):
    host, raw, _ = candidate
    with pytest.raises(r.ResumeError, match='MANIFEST_SHA'): r.resume(host, raw, '0' * 64, ATTEMPT)
    assert host.events == []


def test_same_attempt_rejected(candidate):
    host, raw, checksum = candidate
    with pytest.raises(r.ResumeError, match='ATTEMPT_ID'): r.resume(host, raw, checksum, r.SOURCE_BATCH)


def test_adoption_failure_never_starts_or_rolls_unowned(candidate):
    host, raw, checksum = candidate
    host.fail_adopt = True
    with pytest.raises(OSError): r.resume(host, raw, checksum, ATTEMPT)
    assert ('start', r.CONTAINER) not in host.events
    assert 'rollback' not in host.events


@pytest.mark.parametrize('rollback_failure', [False, True])
def test_step_failure_fixed_diagnostic_and_original_rollback(candidate, rollback_failure):
    host, raw, checksum = candidate
    host.fail_perform = True
    host.fail_rollback = rollback_failure
    with pytest.raises(r.ResumeError) as error: r.resume(host, raw, checksum, ATTEMPT)
    assert 'secret' not in str(error.value)
    assert host.events[-1] == 'rollback'
    assert host.writes['failure-stage.json'] == {'step': r.STEPS[10], 'code': 'RESUME09_STEP_FAILED'}
    assert 'apply-verified.json' not in host.writes


def test_duplicate_manifest_keys_rejected(candidate):
    _, raw, _ = candidate
    raw = b'{"source_batch":"ignored",' + raw[1:]
    with pytest.raises(r.ResumeError, match='DUPLICATE'): r.manifest(raw, r.digest(raw))


def test_dependency_cache_or_wrong_hash_rejected_before_import(candidate, monkeypatch, tmp_path):
    _, raw, checksum = candidate
    monkeypatch.setattr(r.sys, 'platform', 'linux')
    monkeypatch.setattr(r.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(r, 'trusted_bytes', lambda p: raw if str(p) == 'manifest' else b'wrong')
    with pytest.raises(r.ResumeError, match='DEPENDENCY_'): r.load_installer('manifest', checksum)
