"""LOCAL coordinator contract for the one reviewed, never-started stage09 failure.

Intentionally no CLI: a privileged Linux adapter and independently collected
manifest still require review. No old apply, discovery, secret generation, or
automatic acceptance of an incomplete phase10 is provided here.
"""
from __future__ import annotations

import copy
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import stat
import sys
from typing import Protocol

SOURCE_BATCH = '20260908T200713Z-84607fa9'
SOURCE_FREEZE = '870cfff2c15e1e500f50cd6141f845b125167bc1b070e2af9d49a151ef92a181'
SOURCE_BACKUP = '4db813192733f5be0bebd32a26582f2212d5d08e3ece3818532f2131406e03f6'
SOURCE_RECOVERY = '9b36a2c82a23ae52862aac09d8cfc68d807c24930d1670b7a56fbe949d2a65c0'
CONTAINER = '6e559155a21db0b25605f81166af1322bf1b12ac9f4760fc55b063fc66651e93'
VOLUME = '5e1836cc08318f48e3a451525b7fdac7f53c0ce8d2810631493860c3ae007bc6'
CREATED = '2026-09-08T22:17:20.830235139Z'
IMAGE = 'sha256:fea15f5ae5618af61bdc660d0b498b51012ee11c55272bcf47a52494d7730273'
DEPENDENCIES = {'mqtt_step1_install.py', 'mqtt_step1_gate.py',
                'mqtt_step1_recovery.py', 'mqtt_image_identity.py'}
STEPS = ('install_offline_wheel', 'load_and_verify_image', 'create_batch_owned_os_users',
         'generate_local_test_ca_and_credentials', 'install_twelve_code_files',
         'apply_six_migrations_transactionally', 'create_restricted_pg_logins',
         'install_fixed_broker_files', 'initialize_dynsec_via_stdin',
         'start_and_verify_loopback_broker', 'bootstrap_three_broker_identities',
         'copy_verified_service_secrets', 'write_test_only_service_environments',
         'install_five_service_units', 'add_existing_worker_mqtt_flag',
         'restart_existing_worker', 'restart_admin_backend', 'start_ingest_and_control_workers',
         'verify_configuration_and_connections')
REQUIRED_JOURNALS = {'backup-state.json', 'ownership.json', 'apply-started.json',
                     'failure-stage.json', '09-started.json', 'intent-container.json',
                     'private-credentials-export.json',
                     'intent-user-huahai-mqtt-ingest.json',
                     'intent-user-huahai-mqtt-provisioner.json'} | {
    f'{i:02d}-{phase}.json' for i in range(9) for phase in ('started', 'verified')}


class ResumeError(RuntimeError):
    pass


def require(value, code):
    if not value:
        raise ResumeError(code)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def checksum(value):
    return isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value) is not None


def parse(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, 'DUPLICATE_JSON_KEY')
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ResumeError('NONFINITE_JSON')))


def manifest(raw, expected_sha):
    require(checksum(expected_sha) and digest(raw) == expected_sha, 'MANIFEST_SHA_MISMATCH')
    value = parse(raw)
    require(set(value) == {'source_batch', 'source_freeze_sha256', 'source_backup_sha256',
                          'source_recovery_sha256', 'dependencies', 'journal_sha256',
                          'snapshot_sha256', 'integrity_sha256'}, 'MANIFEST_FIELDS')
    require((value['source_batch'], value['source_freeze_sha256'], value['source_backup_sha256'],
             value['source_recovery_sha256']) ==
            (SOURCE_BATCH, SOURCE_FREEZE, SOURCE_BACKUP, SOURCE_RECOVERY), 'SOURCE_CONTEXT')
    require(set(value['dependencies']) == DEPENDENCIES and
            all(checksum(v) for v in value['dependencies'].values()), 'DEPENDENCY_SET')
    require(set(value['journal_sha256']) == REQUIRED_JOURNALS and
            all(checksum(v) for v in value['journal_sha256'].values()), 'JOURNAL_SET')
    require(value['journal_sha256']['backup-state.json'] == SOURCE_BACKUP, 'BACKUP_BINDING')
    require(checksum(value['snapshot_sha256']) and checksum(value['integrity_sha256']), 'STATE_SHA_REQUIRED')
    return value


def trusted_bytes(path):
    """Root-only executable trust, applied before any sibling module import."""
    path = Path(path).absolute()
    for item in (*reversed(path.parents), path):
        info = item.lstat()
        require(info.st_uid == 0 and not info.st_mode & 0o022 and
                not stat.S_ISLNK(info.st_mode), 'UNTRUSTED_PATH')
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 if item == path
                else stat.S_ISDIR(info.st_mode), 'UNTRUSTED_FILE_TYPE')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and
                info.st_nlink == 1 and not info.st_mode & 0o022 and info.st_size < 2**20,
                'UNTRUSTED_OPEN_FILE')
        return stream.read(2**20)


def load_installer(manifest_path, approved_manifest_sha):
    """Must be called by the future root Linux adapter, before creating a host.

    Reject preloaded siblings rather than trusting Python's module cache. No
    user-provided module path or adapter import is accepted.
    """
    require(sys.platform == 'linux' and os.geteuid() == 0, 'LINUX_ROOT_REQUIRED')
    trusted_bytes(__file__)
    value = manifest(trusted_bytes(manifest_path), approved_manifest_sha)
    directory = Path(__file__).absolute().parent
    for name, expected in value['dependencies'].items():
        require(name[:-3] not in sys.modules, 'DEPENDENCY_ALREADY_IMPORTED')
        require(digest(trusted_bytes(directory / name)) == expected, 'DEPENDENCY_HASH_MISMATCH')
    sys.path.insert(0, str(directory))
    try:
        module = importlib.import_module('mqtt_step1_install')
    finally:
        sys.path.pop(0)
    require(tuple(module.STEPS) == STEPS, 'STEP_CONTRACT_DRIFT')
    return module, value


class Adapter(Protocol):
    """All reads below must reject symlinks, special files, and untrusted parents.

    The adapter must hold the original install lock for inspect/resume. Its
    source_names returns TOP-LEVEL JSON names; read_source uses root-private
    regular files. No method may mutate the source journal/stage/bootstrap.
    verify_integrity must verify independently collected metadata+hash inventory
    of source bootstrap secrets/export, CA/server key and dynsec, deployed twelve
    source files, all staged payload files and broker configs; reject extra paths,
    new service units/env or copied service secrets. Return the reviewed canonical
    inventory without secret bytes. Also verify OS UID/GID/GECOS/groups and PG
    OID/comment/role boundaries against ownership, exact six applied migration
    hashes, stopped MQTT units/timers, CA key match/chain and pending==0.

    verify_backup MUST temporarily point a SEPARATE old_host.journal at the
    source journal; original backup paths are deliberately not rewritten.
    adopt creates attempt journal, copies backup-state and credentials export
    privately, then durable ownership + adoption evidence; host.args.batch stays
    SOURCE_BATCH, stage/bootstrap stay SOURCE paths, host.journal becomes attempt.
    rollback uses original Driver._rollback(record), not a new partial baseline.
    """
    def read_source(self, name): ...
    def source_names(self): ...
    def validate_artifacts(self): ...
    def verify_backup(self, record): ...
    def snapshot(self): ...
    def verify_integrity(self, ownership): ...
    def inspect_container(self): ...
    def verify_broker(self, *, running): ...
    def adopt(self, attempt, record, ownership, proof): ...
    def write(self, name, value): ...
    def start_exact(self, container_id): ...
    def perform(self, step, batch): ...
    def rollback(self, record): ...


def inspect(adapter: Adapter, raw_manifest, expected_sha, attempt):
    value = manifest(raw_manifest, expected_sha)
    require(isinstance(attempt, str) and re.fullmatch(r'\d{8}T\d{6}Z-[a-f0-9]{8}', attempt)
            and attempt != SOURCE_BATCH, 'ATTEMPT_ID_REQUIRED')
    adapter.validate_artifacts()
    require(set(adapter.source_names()) == REQUIRED_JOURNALS, 'UNREVIEWED_SOURCE_JOURNAL')
    records = {}
    for name, expected in value['journal_sha256'].items():
        raw = adapter.read_source(name)
        require(digest(raw) == expected, 'SOURCE_JOURNAL_DRIFT')
        records[name] = parse(raw)
    record = records['backup-state.json']
    require(record.get('batch') == SOURCE_BATCH and record.get('freeze_sha') == SOURCE_FREEZE
            and record.get('recovery_binding') == SOURCE_RECOVERY
            and record.get('status') == 'BACKUP_VERIFIED', 'BACKUP_CONTEXT')
    require(records['apply-started.json'] == {'batch': SOURCE_BATCH}, 'APPLY_CONTEXT')
    for index in range(9):
        for phase in ('started', 'verified'):
            require(records[f'{index:02d}-{phase}.json'] == {'step': STEPS[index]}, 'PHASE_CONTEXT')
    require(records['09-started.json'] == {'step': STEPS[9]} and
            records['failure-stage.json'] == {'step': STEPS[9], 'code': 'BROKER_MOUNT_MISMATCH'},
            'FAILURE_CONTEXT')
    ownership = records['ownership.json']
    require(ownership.get('batch') == SOURCE_BATCH and ownership.get('container_id') is None,
            'OWNERSHIP_CONTEXT')
    require(records['intent-container.json'] == {'name': 'huahai-mqtt-broker',
            'batch': SOURCE_BATCH, 'image_id': IMAGE, 'stage': 'step1-loopback'}, 'CONTAINER_INTENT')
    adapter.verify_backup(record)
    require(digest(canonical(adapter.snapshot())) == value['snapshot_sha256'], 'SNAPSHOT_DRIFT')
    require(digest(canonical(adapter.verify_integrity(ownership))) == value['integrity_sha256'],
            'INTEGRITY_DRIFT')
    info = adapter.inspect_container()
    require(info.get('Id') == CONTAINER and info.get('Created') == CREATED, 'CONTAINER_IDENTITY')
    state = info.get('State', {})
    require(state.get('Status') == 'created' and state.get('Running') is False and
            state.get('Pid') == 0 and state.get('StartedAt') == '0001-01-01T00:00:00Z',
            'CONTAINER_ALREADY_STARTED')
    logs = [m for m in info.get('Mounts', []) if m.get('Destination') == '/mosquitto/log']
    require(len(logs) == 1 and logs[0].get('Name') == VOLUME, 'LOG_VOLUME_IDENTITY')
    adapter.verify_broker(running=False)  # patched complete image/mount/volume/options contract
    return value, record, ownership


def resume(adapter: Adapter, raw_manifest, expected_sha, attempt):
    """Explicit mutation entry. Caller must retain exclusive lock throughout."""
    value, record, ownership = inspect(adapter, raw_manifest, expected_sha, attempt)
    adopted = copy.deepcopy(ownership)
    adopted.update(container_id=CONTAINER, log_volume=VOLUME)
    proof = {'source_batch': SOURCE_BATCH, 'attempt': attempt, 'manifest_sha256': expected_sha,
             'source_ownership_sha256': value['journal_sha256']['ownership.json'],
             'container_id': CONTAINER, 'log_volume': VOLUME}
    # Must finish fsync before any start. Failure here does NOT invoke rollback
    # against an unowned container or rewrite the source ownership.
    adapter.adopt(attempt, record, adopted, proof)
    current = STEPS[9]
    try:
        adapter.write('09-started.json', {'step': current})
        adapter.start_exact(CONTAINER)
        adapter.verify_broker(running=True)
        adapter.write('09-verified.json', {'step': current})
        for index in range(10, len(STEPS)):
            current = STEPS[index]
            adapter.write(f'{index:02d}-started.json', {'step': current})
            adapter.perform(current, SOURCE_BATCH)
            adapter.write(f'{index:02d}-verified.json', {'step': current})
        adapter.write('apply-verified.json', {'status': 'STEP1_CONFIGURATION_CONNECTIONS_VERIFIED'})
        return {'status': 'STEP1_CONFIGURATION_CONNECTIONS_VERIFIED', 'device_verified': False}
    except BaseException as error:
        code = 'RESUME09_STEP_FAILED'
        if type(error).__name__ in ('InstallError', 'ResumeError') and re.fullmatch(r'[A-Z][A-Z0-9_]{0,127}', str(error)):
            code = str(error)
        try:
            adapter.write('failure-stage.json', {'step': current, 'code': code})
        except Exception:
            pass
        try:
            result = adapter.rollback(record)
            adapter.write('apply-failed.json', result)
        except BaseException:
            raise ResumeError('RESUME09_FAILED_ROLLBACK_INCOMPLETE') from None
        raise ResumeError('RESUME09_FAILED') from None
