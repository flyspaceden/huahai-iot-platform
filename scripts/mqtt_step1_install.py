#!/usr/bin/env python3
"""Step-1 coordinator and fixed Linux adapter; independent freeze SHA required.

LOCAL REVIEW CANDIDATE. No dynamic command/adapter loading. Offline preflight is
read-only; other CLI phases require Linux root and the platform virtualenv. Apply
requires a separately reviewed backup state SHA. No whole database restoration.
Only step-1 loopback configuration/connections are verified here; telemetry and
business acceptance must still be performed independently before release closure.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, ExitStack
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import base64
import grp
import hmac
import importlib.util
import pwd
import secrets
import socket
import ssl
import subprocess
import sys
import tarfile
import time
from typing import Protocol


def root_trusted_path(path):
    """Linux artifact trust: every component root-owned, non-writable by others.

    This trust policy is only for executable/artifact inputs, not the explicitly
    verified uid999 PostgreSQL secret or existing business environment files.
    """
    path = Path(path).absolute()
    for component in (*reversed(path.parents), path):
        info = component.lstat()
        if stat.S_ISLNK(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise RuntimeError('UNTRUSTED_ROOT_ARTIFACT_PATH')
        if component == path:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise RuntimeError('UNTRUSTED_ROOT_ARTIFACT_FILE')
        elif not stat.S_ISDIR(info.st_mode):
            raise RuntimeError('UNTRUSTED_ROOT_ARTIFACT_ANCESTOR')
    return path


# Validate the sibling before importing executable gate code on the privileged
# target. The coordinator itself must also be launched from a trusted root path.
if sys.platform == 'linux' and os.geteuid() == 0:
    root_trusted_path(__file__)
    root_trusted_path(Path(__file__).parent / 'mqtt_step1_gate.py')
    root_trusted_path(Path(__file__).parent / 'mqtt_image_identity.py')
    root_trusted_path(Path(__file__).parent / 'mqtt_step1_recovery.py')

import mqtt_step1_gate as gate
import mqtt_image_identity as image_identity
import mqtt_step1_recovery as recovery

CODE = tuple('src/huahai_iot/' + name + '.py' for name in (
    'mqtt_identity', 'mqtt_identity_expiry', 'mqtt_ingest', 'mqtt_payload_adapter',
    'mqtt_provision_worker', 'mqtt_rate_limit', 'mqtt_storage', 'runtime', 'config',
)) + tuple('src/huahai_iot_admin/' + name + '.py' for name in (
    'api', 'mqtt_admin', 'mqtt_admin_repository',
))
SQL = tuple('sql/postgresql/mqtt/' + name for name in (
    '001_mqtt_ingress.sql', '002_rate_limit.sql', '003_identity_lifecycle.sql',
    '004_receipt_delivery.sql', '005_admin_requests.sql', '006_request_approval.sql',
))
UNITS = tuple('deploy/mqtt/' + name for name in (
    'huahai-mqtt-ingest.service', 'huahai-mqtt-provision.service',
    'huahai-mqtt-provision.timer', 'huahai-mqtt-expiry.service', 'huahai-mqtt-expiry.timer',
))
ROOT_FILES = ('scripts/apply_mqtt_migrations.py',
              'scripts/bootstrap_mqtt_service_identities.py',
              'deploy/mqtt/compose.step1.yaml', 'deploy/mqtt/mosquitto-step1.conf',
              'deploy/mqtt-requirements.lock')
MEMBERS = frozenset(CODE + SQL + UNITS + ROOT_FILES)
OLD = {
    'src/huahai_iot/runtime.py': '27768b91f449e89e394987e96253041951a088c1a8fe239f466818024242ad9d',
    'src/huahai_iot/config.py': '4bb4916512d85d4e40eb4a2b95f1faf9aefdb2fd4932eb2dd6bb139ad296a3a7',
    'src/huahai_iot_admin/api.py': '468f3e4eb1cd2134dbc9312cb70e2439bc67c3b90b941b19051bb27264c09217',
}
WORKER_SHA = '4daffcf199a7ba04205fa5109223f2d37013d07ed39f7a8b20cd61a113040251'
BACKUP_ROOT = Path('/data/backups/huahai-mqtt-step1')
TERMINAL = ('PROCESSED', 'REJECTED', 'DEAD')
PENDING_SQL = (
    'SELECT count(*) FROM iot.mqtt_bindings b '
    'JOIN iot.ingest_messages m ON m.message_id=b.inbox_id '
    'WHERE m.status IS NULL OR m.status NOT IN (%s,%s,%s)'
)
STEPS = (
    'install_offline_wheel', 'load_and_verify_image', 'create_batch_owned_os_users',
    'generate_local_test_ca_and_credentials', 'install_twelve_code_files',
    'apply_six_migrations_transactionally',
    'create_restricted_pg_logins', 'install_fixed_broker_files',
    'initialize_dynsec_via_stdin', 'start_and_verify_loopback_broker',
    'bootstrap_three_broker_identities', 'copy_verified_service_secrets',
    'write_test_only_service_environments', 'install_five_service_units',
    'add_existing_worker_mqtt_flag', 'restart_existing_worker', 'restart_admin_backend',
    'start_ingest_and_control_workers', 'verify_configuration_and_connections',
)


class InstallError(RuntimeError):
    """Fixed non-secret codes only; underlying tool stderr is never printed."""


def need(ok, code):
    if not ok:
        raise InstallError(code)


def verify_broker_mount_layout(mounts, expected_log_volume=None):
    """Only the three fixed binds and the image-declared local log volume."""
    need(isinstance(mounts, list) and len(mounts) == 4, 'BROKER_MOUNT_MISMATCH')
    by_destination = {item.get('Destination'): item for item in mounts}
    expected = {'/mosquitto/config/mosquitto.conf': ('/etc/huahai-mqtt/mosquitto-step1.conf', False),
                '/mosquitto/certs': ('/data/huahai-mqtt/certificates', False),
                '/mosquitto/data': ('/data/huahai-mqtt/broker-data', True)}
    need(set(by_destination) == set(expected) | {'/mosquitto/log'}, 'BROKER_MOUNT_MISMATCH')
    for destination, (source, writable) in expected.items():
        mount = by_destination[destination]
        need(mount.get('Type') == 'bind' and mount.get('Source') == source
             and mount.get('RW') is writable, 'BROKER_BIND_MISMATCH')
    log = by_destination['/mosquitto/log']
    name = log.get('Name')
    need(isinstance(name, str) and re.fullmatch('[a-f0-9]{64}', name)
         and log.get('Type') == 'volume' and log.get('Driver') == 'local'
         and log.get('RW') is True
         and log.get('Source') == '/var/lib/docker/volumes/' + name + '/_data'
         and (expected_log_volume is None or name == expected_log_volume), 'BROKER_LOG_VOLUME_MISMATCH')
    return name


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def digest_string(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None


def batch_id(value):
    need(isinstance(value, str) and re.fullmatch(r'\d{8}T\d{6}Z-[0-9a-f]{8}', value),
         'EXPLICIT_UNIQUE_UTC_BATCH_REQUIRED')
    try:
        dt.datetime.strptime(value[:16], '%Y%m%dT%H%M%SZ')
    except ValueError:
        raise InstallError('INVALID_BATCH_DATE') from None
    return value


def regular_bytes(path, *, private=False, maximum=2 * 1024 * 1024):
    """Reject symlink parents too; descriptors prevent leaf replacement races."""
    path = Path(path).absolute()
    for ancestor in (path.parent, *path.parents):
        need(not ancestor.is_symlink(), 'SYMLINK_PARENT_FORBIDDEN')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'UNSAFE_REGULAR_FILE')
        if private:
            need(info.st_uid == 0 and stat.S_IMODE(info.st_mode) in (0o400, 0o600),
                 'ROOT_PRIVATE_FILE_REQUIRED')
        need(info.st_size <= maximum, 'FILE_TOO_LARGE')
        data = stream.read(maximum + 1)
        need(len(data) <= maximum, 'FILE_TOO_LARGE')
        return data


def validate_freeze(freeze_path, approved_sha, plan, image, wheel):
    """approved_sha is a separately reviewed freeze SHA, never read from itself."""
    need(digest_string(approved_sha), 'APPROVED_FREEZE_SHA_REQUIRED')
    raw = regular_bytes(freeze_path)
    need(sha(raw) == approved_sha, 'FREEZE_SHA_MISMATCH')
    freeze = gate.parse_json(raw)
    gate.exact_keys(freeze, ('payload', 'dependencies', 'protected'), 'installer freeze')
    dependency = freeze['dependencies']
    need(set(dependency) == {'mqtt_step1_install.py', 'mqtt_step1_gate.py', 'mqtt_image_identity.py', 'mqtt_step1_recovery.py'},
         'EXACT_DRIVER_DEPENDENCIES_REQUIRED')
    for name, checksum in dependency.items():
        need(digest_string(checksum) and sha(regular_bytes(Path(__file__).parent / name)) == checksum,
             'DRIVER_DEPENDENCY_HASH_MISMATCH')
    need(set(freeze['payload']['members']) == MEMBERS, 'EXACT_STEP1_MEMBERS_REQUIRED')
    protected = freeze['protected']
    need(isinstance(protected, dict) and len(protected) >= 8, 'PROTECTED_LIVE_BASELINE_REQUIRED')
    need(protected.get('src/huahai_iot/worker.py') == WORKER_SHA,
         'WORKER_BASELINE_REQUIRED')
    for name, checksum in protected.items():
        need(gate.safe_name(name) == name and digest_string(checksum), 'INVALID_PROTECTED_MEMBER')
        need(name not in MEMBERS or name == 'src/huahai_iot_admin/api.py',
             'PROTECTED_FILE_OVERLAPS_INSTALL')
    need(protected.get('src/huahai_iot_admin/api.py') == OLD['src/huahai_iot_admin/api.py'],
         'FISH_API_ORIGINAL_SHA_REQUIRED')
    gate.validate_plan(plan, freeze['payload'])
    gate.validate_image(image)
    gate.validate_wheel(wheel)
    return freeze


def linux_artifact_trust(args):
    """Run before trusted-data reads; repeat immediately before pip/Docker load."""
    for path in (__file__, Path(__file__).parent / 'mqtt_step1_gate.py',
                 Path(__file__).parent / 'mqtt_image_identity.py', args.plan,
                 Path(__file__).parent / 'mqtt_step1_recovery.py',
                 args.freeze, args.image, args.wheel):
        root_trusted_path(path)
    if getattr(args, 'recovery_manifest', None):
        root_trusted_path(args.recovery_manifest)
    # The plan is trusted before reading the indirect payload pathname.
    plan = gate.read_json(args.plan)
    root_trusted_path(plan['payload']['path'])


def enable_worker_flag(raw):
    """Preserve bytes; inspect only the requested key; reject duplicates/overrides."""
    need(b'\x00' not in raw, 'INVALID_ENV_FILE')
    pattern = rb'^\s*(?:export\s+)?HUAI_MQTT_ENABLED\s*='
    need(not any(re.match(pattern, line) for line in raw.splitlines()),
         'UNEXPECTED_EXISTING_MQTT_FLAG')
    return raw + (b'' if not raw or raw.endswith(b'\n') else b'\n') + b'HUAI_MQTT_ENABLED=true\n'


def pending_count(connection):
    """Call only after stopping ingress, broker, control workers and existing worker.

    Connection must be the verified owner connection; an absent table is safe only
    if the adapter also proves *all* MQTT objects/markers are absent. SQL errors
    are never interpreted as zero pending. Unknown future statuses block rollback.
    """
    row = connection.execute(PENDING_SQL, TERMINAL).fetchone()
    need(row is not None and type(row[0]) is int and row[0] >= 0, 'INVALID_PENDING_COUNT')
    return row[0]


class HostAdapter(Protocol):
    """Security contract for the separately reviewed Linux integration.

    No operation accepts arbitrary commands. backup returns ONLY non-secret
    metadata: digests, paths, file existence, owner/mode and verified dump listing.
    DB dump must use pg_dump -Fc inside huahai-iot-postgres-1; password read there
    from POSTGRES_PASSWORD_FILE, stdout redirected to root-only file; pg_restore
    --list required. Roles dump must use --roles-only --no-role-passwords.
    Snapshot must include complete protected files, old code/env/units, live DB
    role/function/table/migration inventory and explicit verified database name.

    Every mutator must journal before creation, record batch ownership and verify
    ownership again before rollback. Credentials remain in root-only private
    storage; SQL uses psycopg.sql.Identifier/Literal, no command-line secrets.
    Owner DSN is explicitly supplied without password and password file verified.
    Broker is fixed image ID, 1883:1883, loopback 18883, 128MiB/.5CPU/64PIDs/NNP.
    CA key stays outside certificate mounts; server key 1883:1883 0400, certs RO.
    Three distinct Broker client IDs; initial passwords >=32 random chars from
    files root 0400; mosquitto_ctrl initial password through stdin, never argv.
    Only exact 12 code, 6 SQL, 5 units and root files above may be installed.
    No DB restore/drop, no site TLS, no certificate sync or device operations.
    """
    def validate_artifacts(self) -> None: ...
    def snapshot(self) -> dict: ...
    def validate_initial_baseline(self, snapshot: dict) -> None: ...
    def backup(self, batch: str, snapshot: dict) -> dict: ...
    def verify_backup(self, backup: dict) -> None: ...
    def perform(self, step: str, batch: str) -> None: ...
    def stop_new_ingress_and_control(self, batch: str) -> None: ...
    def stop_existing_worker(self) -> None: ...
    def pending_mqtt_count(self) -> int: ...
    def restore_exact_old_code_env_units(self, backup: dict) -> None: ...
    def disable_batch_owned_logins_and_os_accounts(self, batch: str) -> None: ...
    def retain_credentials_root_only(self, batch: str) -> None: ...
    def restart_and_verify_old_worker(self) -> None: ...


class Journal:
    """Durable private state; no automatic reuse of a prior batch directory."""
    def __init__(self, directory):
        self.directory = Path(directory)

    def create(self):
        need(os.geteuid() == 0, 'ROOT_REQUIRED')
        self.directory.mkdir(mode=0o700, parents=False, exist_ok=False)

    def write_new(self, name, value):
        need(re.fullmatch(r'[a-z0-9_-]+\.json', name), 'INVALID_JOURNAL_NAME')
        raw = json.dumps(value, sort_keys=True, separators=(',', ':')).encode() + b'\n'
        fd = os.open(self.directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        directory_fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        return sha(raw)

    def read(self, name, approved_sha):
        need(digest_string(approved_sha), 'REVIEWED_BACKUP_STATE_SHA_REQUIRED')
        raw = regular_bytes(self.directory / name, private=True)
        need(sha(raw) == approved_sha, 'BACKUP_STATE_SHA_MISMATCH')
        return gate.parse_json(raw)


@contextmanager
def exclusive_lock(path):
    """Root-only fixed install lock, retained across entire preflight/apply/rollback."""
    need(os.geteuid() == 0, 'ROOT_REQUIRED')
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        need(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
             and stat.S_IMODE(info.st_mode) == 0o600, 'UNSAFE_LOCK')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise InstallError('ANOTHER_INSTALLER_ACTIVE') from None
        yield
    finally:
        os.close(fd)


class Driver:
    def __init__(self, host: HostAdapter, journal: Journal, batch: str, freeze_sha: str):
        self.host, self.journal = host, journal
        self.batch = batch_id(batch)
        need(digest_string(freeze_sha), 'APPROVED_FREEZE_SHA_REQUIRED')
        self.freeze_sha = freeze_sha

    def preflight(self):
        self.host.validate_artifacts()
        state = self.host.snapshot()
        self.host.validate_initial_baseline(state)
        return state

    def backup(self):
        baseline = self.preflight()
        self.journal.create()
        backup = self.host.backup(self.batch, baseline)
        self.host.verify_backup(backup)
        need(self.host.snapshot() == baseline, 'LIVE_STATE_DRIFT_DURING_BACKUP')
        record = {'batch': self.batch, 'freeze_sha': self.freeze_sha,
                  'baseline': baseline, 'backup': backup, 'status': 'BACKUP_VERIFIED',
                  'recovery_binding': self.host.recovery_binding() if hasattr(self.host, 'recovery_binding') else None}
        checksum = self.journal.write_new('backup-state.json', record)
        return {'status': 'BACKUP_REVIEW_REQUIRED', 'backup_state_sha256': checksum}

    def reviewed_backup(self, checksum):
        record = self.journal.read('backup-state.json', checksum)
        need(record.get('batch') == self.batch and record.get('freeze_sha') == self.freeze_sha
             and record.get('status') == 'BACKUP_VERIFIED', 'BACKUP_APPROVAL_CONTEXT_MISMATCH')
        binding = self.host.recovery_binding() if hasattr(self.host, 'recovery_binding') else None
        need(record.get('recovery_binding') == binding, 'RECOVERY_APPROVAL_CONTEXT_MISMATCH')
        self.host.verify_backup(record['backup'])
        return record

    def apply(self, checksum):
        record = self.reviewed_backup(checksum)
        self.host.validate_artifacts()
        need(self.host.snapshot() == record['baseline'], 'LIVE_STATE_DRIFT_AFTER_REVIEW')
        self.host.validate_initial_baseline(record['baseline'])
        self.journal.write_new('apply-started.json', {'batch': self.batch})
        current_step = 'NOT_STARTED'
        try:
            for index, step in enumerate(STEPS):
                current_step = step
                self.journal.write_new(f'{index:02d}-started.json', {'step': step})
                self.host.perform(step, self.batch)
                self.journal.write_new(f'{index:02d}-verified.json', {'step': step})
            self.journal.write_new('apply-verified.json', {'status': 'STEP1_CONFIGURATION_CONNECTIONS_VERIFIED'})
            return {'status': 'STEP1_CONFIGURATION_CONNECTIONS_VERIFIED', 'device_verified': False,
                    'telemetry_end_to_end_verified': False,
                    'business_regression_verified': False,
                    'credentials_export': str(self.journal.directory / 'private-credentials-export.json')
                    if hasattr(self.journal, 'directory') else 'PRIVATE_BATCH_DIRECTORY'}
        except BaseException as error:
            # A failed installation never becomes success because rollback succeeded.
            code = str(error) if isinstance(error, InstallError) else 'UNEXPECTED_EXCEPTION'
            if not re.fullmatch(r'[A-Z][A-Z0-9_]{0,127}', code):
                code = 'UNEXPECTED_EXCEPTION'
            # No raw exception text, SQL, subprocess output or credentials.
            # A diagnostic write failure must not prevent safety rollback.
            try:
                self.journal.write_new('failure-stage.json', {'step': current_step, 'code': code})
            except Exception:
                pass
            try:
                result = self._rollback(record)
                self.journal.write_new('apply-failed.json', result)
            except BaseException:
                raise InstallError('APPLY_FAILED_ROLLBACK_INCOMPLETE') from None
            raise InstallError('APPLY_FAILED_' + result['status']) from None

    def rollback(self, checksum):
        record = self.reviewed_backup(checksum)
        return self._rollback(record)

    def _rollback(self, record):
        # Stop all producers first. Stop the shared worker to make pending state
        # stable and prevent restoring old runtime while it is importing/running.
        self.host.stop_new_ingress_and_control(self.batch)
        self.host.stop_existing_worker()
        self.host.retain_credentials_root_only(self.batch)
        count = self.host.pending_mqtt_count()  # SQL failure keeps worker stopped.
        need(type(count) is int and count >= 0, 'INVALID_PENDING_COUNT')
        if count:
            # No account disable here: new runtime may still need these for a
            # separately reviewed drain. MQTT tables/audit/data stay intact.
            return {'status': 'BLOCKED_PENDING_MQTT_MESSAGES', 'pending_count': count,
                    'existing_worker': 'STOPPED', 'runtime_env': 'PRESERVED',
                    'database': 'PRESERVED'}
        self.host.restore_exact_old_code_env_units(record['backup'])
        self.host.disable_batch_owned_logins_and_os_accounts(self.batch)
        self.host.restart_and_verify_old_worker()
        return {'status': 'ROLLED_BACK_CODE_ONLY', 'database': 'PRESERVED',
                'broker_data': 'PRESERVED', 'credentials': 'ROOT_ONLY_PRESERVED'}


APP = Path('/opt/huahai-iot-platform')
PYTHON = APP / '.venv/bin/python'
ETC = Path('/etc/huahai-mqtt')
DATA = Path('/data/huahai-mqtt')
OWNER_PASSWORD = Path('/opt/huahai-iot/container-secrets/postgres_superuser_password')
OWNER_DSN = 'host=127.0.0.1 port=5432 dbname=huahai_iot user=huahai_owner'
PG_CONTAINER = 'huahai-iot-postgres-1'
BROKER = 'huahai-mqtt-broker'
OS_USERS = ('huahai-mqtt-ingest', 'huahai-mqtt-provisioner')
PG_LOGINS = (('huahai_mqtt_ingest_login', 'huahai_mqtt', OS_USERS[0]),
             ('huahai_mqtt_provisioner_login', 'huahai_mqtt_provisioner', OS_USERS[1]))


def run(argv, *, data=None, stdin_file=None, output=None, timeout=180, env=None, allowed=(0,), child_umask=None):
    """Never shell=True and never propagate stderr/argv in exceptions."""
    clean_env = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8',
                 'PYTHONPATH': str(APP / 'src'), 'PYTHONDONTWRITEBYTECODE': '1'}
    if env:
        clean_env.update(env)
    need(data is None or stdin_file is None, 'AMBIGUOUS_SUBPROCESS_STDIN')
    try:
        with ExitStack() as stack:
            kwargs = {}
            if child_umask is not None:
                need(child_umask == 0o022, 'UNAPPROVED_CHILD_UMASK')
                kwargs['umask'] = child_umask
            if stdin_file is not None:
                stream = stack.enter_context(os.fdopen(os.open(stdin_file, os.O_RDONLY | os.O_NOFOLLOW), 'rb'))
                info = os.fstat(stream.fileno())
                need(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                     and stat.S_IMODE(info.st_mode) in (0o400, 0o600), 'PRIVATE_STDIN_FILE_REQUIRED')
                kwargs['stdin'] = stream
            if data is not None:
                kwargs['input'] = data
            result = subprocess.run([str(x) for x in argv], stdout=output or subprocess.PIPE,
                                    stderr=subprocess.PIPE, timeout=timeout, env=clean_env, check=False, **kwargs)
        need(result.returncode in allowed, 'SUBPROCESS_FAILED')
        return result.stdout if output is None else b''
    except (subprocess.SubprocessError, OSError):
        raise InstallError('SUBPROCESS_FAILED') from None


def fs_record(path, *, maximum=32 * 1024**2, private=False):
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return {'exists': False}
    path = path.absolute()
    for ancestor in path.parents:
        need(not ancestor.is_symlink(), 'SYMLINK_PARENT_FORBIDDEN')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    digest = hashlib.sha256()
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= maximum,
             'UNSAFE_OR_OVERSIZED_HASH_FILE')
        if private:
            need(info.st_uid == 0 and stat.S_IMODE(info.st_mode) in (0o400, 0o600), 'PRIVATE_HASH_FILE_REQUIRED')
        total = 0
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            total += len(chunk)
            need(total <= maximum, 'HASH_FILE_SIZE_LIMIT')
            digest.update(chunk)
        need(total == info.st_size and os.fstat(stream.fileno()).st_mtime_ns == info.st_mtime_ns,
             'FILE_CHANGED_WHILE_HASHING')
    return {'exists': True, 'sha256': digest.hexdigest(), 'uid': info.st_uid, 'gid': info.st_gid,
            'mode': stat.S_IMODE(info.st_mode)}


def mkdir_new(path, mode=0o700, uid=0, gid=0):
    path = Path(path)
    need(not path.exists() and not path.is_symlink(), 'CREATE_DIRECTORY_COLLISION')
    path.mkdir(mode=mode)
    os.chown(path, uid, gid)
    os.chmod(path, mode)


def write_file(path, raw, mode=0o600, uid=0, gid=0, *, replace=False):
    path = Path(path)
    need(not path.is_symlink() and not path.parent.is_symlink(), 'SYMLINK_WRITE_FORBIDDEN')
    # Random O_EXCL sibling; explicit final target. os.replace is only used after
    # caller validates original SHA and journals the narrowly scoped mutation.
    temp = path.parent / ('.mqtt-' + secrets.token_hex(12))
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            os.fchown(stream.fileno(), uid, gid)
            os.fchmod(stream.fileno(), mode)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            need(path.is_file() and not path.is_symlink(), 'REPLACE_TARGET_MISSING')
            os.replace(temp, path)
        else:
            os.link(temp, path, follow_symlinks=False)  # fails if target exists
            temp.unlink()
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if temp.exists():
            temp.unlink()


def scram_verifier(password):
    """Only a SCRAM verifier is sent to PostgreSQL; plaintext stays in private files."""
    salt = secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac('sha256', password.encode('ascii'), salt, 4096)
    client = hmac.digest(salted, b'Client Key', 'sha256')
    stored = hashlib.sha256(client).digest()
    server = hmac.digest(salted, b'Server Key', 'sha256')
    enc = lambda b: base64.b64encode(b).decode('ascii')
    return 'SCRAM-SHA-256$4096:' + enc(salt) + '$' + enc(stored) + ':' + enc(server)


class LinuxHost:
    """Fixed-path root adapter. All methods are invoked only from explicit CLI phases."""
    def __init__(self, args, freeze, journal):
        need(os.geteuid() == 0 and sys.platform == 'linux', 'LINUX_ROOT_REQUIRED')
        self.args, self.freeze, self.journal = args, freeze, journal
        self.stage = journal.directory / 'stage'
        self.bootstrap = journal.directory / 'bootstrap-secrets'
        self.owner_dsn = args.owner_dsn
        self.owner_password_file = args.owner_password_file
        need(self.owner_dsn == OWNER_DSN and Path(self.owner_password_file) == OWNER_PASSWORD,
             'EXACT_VERIFIED_OWNER_REFERENCE_REQUIRED')
        self.expected_database = args.expected_database
        need(self.expected_database == 'huahai_iot', 'EXACT_DATABASE_REQUIRED')
        self._ownership = None
        sys.path.insert(0, str(APP / 'src'))

    def validate_artifacts(self):
        linux_artifact_trust(self.args)
        validate_freeze(self.args.freeze, self.args.approved_freeze_sha256,
                        gate.read_json(self.args.plan), self.args.image, self.args.wheel)
        need(Path(sys.executable).resolve() == PYTHON.resolve(), 'RUN_WITH_PLATFORM_VENV_PYTHON')
        import psycopg  # available in the deployed platform virtualenv
        need(bool(psycopg), 'PSYCOPG_REQUIRED')

    @contextmanager
    def connection(self, *, readonly=False):
        import psycopg
        info = OWNER_PASSWORD.stat()
        need(info.st_uid == 999 and info.st_gid == 999 and stat.S_IMODE(info.st_mode) == 0o400,
             'OWNER_PASSWORD_REFERENCE_DRIFT')
        password = regular_bytes(OWNER_PASSWORD, maximum=512).decode('ascii').strip()
        need(32 <= len(password) <= 256 and '\n' not in password, 'INVALID_OWNER_PASSWORD_FILE')
        with psycopg.connect(self.owner_dsn, password=password, connect_timeout=10) as connection:
            if readonly:
                connection.execute('SET TRANSACTION READ ONLY')
            row = connection.execute('SELECT current_database(),session_user').fetchone()
            need(row == ('huahai_iot', 'huahai_owner'), 'OWNER_DATABASE_IDENTITY_MISMATCH')
            yield connection

    def db_inventory(self):
        with self.connection(readonly=True) as c:
            return {
                'tables': c.execute("SELECT schemaname,tablename FROM pg_tables WHERE "
                                    "schemaname IN ('iot','iam') AND tablename LIKE 'mqtt%' ORDER BY 1,2").fetchall(),
                'functions': c.execute("SELECT n.nspname,p.proname,p.oid::regprocedure::text "
                    "FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
                    "WHERE n.nspname IN ('iot','admin_rpc') AND p.proname LIKE 'mqtt%' ORDER BY 1,2,3").fetchall(),
                'roles': c.execute("SELECT rolname,rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,"
                    "rolreplication,rolbypassrls FROM pg_roles WHERE rolname LIKE 'huahai_mqtt%' ORDER BY 1").fetchall(),
                'markers': c.execute("SELECT migration_key,contract_checksum,status FROM iam.schema_migrations "
                    "WHERE migration_key LIKE 'mqtt%' ORDER BY 1").fetchall(),
                'fish_baseline': c.execute("SELECT migration_key,status FROM iam.schema_migrations WHERE "
                    "migration_key IN ('020_admin_advice_ingest_visibility','021_aquaculture_alerts') ORDER BY 1").fetchall(),
            }

    def snapshot(self):
        files = {name: fs_record(APP / name) for name in set(CODE) | set(self.freeze['protected'])}
        files['deploy/.env'] = fs_record(APP / 'deploy/.env')
        units = {Path(name).name: fs_record(Path('/etc/systemd/system') / Path(name).name) for name in UNITS}
        # Normalize tuples so read-back JSON has identical value types.
        result = {'files': files, 'units': units, 'database': self.db_inventory(),
                  'worker_active': run(['systemctl', 'is-active', 'huahai-iot']).decode().strip(),
                  'worker_unit': sha(run(['systemctl', 'cat', 'huahai-iot'])),
                  'admin_active': run(['systemctl', 'is-active', 'huahai-iot-admin']).decode().strip(),
                  'admin_unit': sha(run(['systemctl', 'cat', 'huahai-iot-admin'])),
                  'admin_env': fs_record('/etc/huahai-iot-admin/admin.env'),
                  'new_paths': {str(p): p.exists() or p.is_symlink() for p in (DATA, ETC,
                      *(Path('/var/lib') / user for user in OS_USERS))},
                  'new_users': {u: self.user_exists(u) for u in OS_USERS},
                  'broker_exists': bool(run(['docker', 'ps', '-aq', '--filter', 'name=^/' + BROKER + '$']).strip()),
                  'paho': run([PYTHON, '-c', "import importlib.metadata as m; print(m.version('paho-mqtt'))"], allowed=(0,1)).decode().strip(),
                  'ports_free': self.ports_free()}
        return json.loads(json.dumps(result))

    @staticmethod
    def user_exists(name):
        try:
            pwd.getpwnam(name)
            return True
        except KeyError:
            return False

    @staticmethod
    def ports_free():
        raw = run(['ss', '-H', '-ltn']).decode()
        return not any(re.search(r':(?:1883|18883|8883)$', line.split()[3])
                       for line in raw.splitlines() if len(line.split()) >= 4)

    def validate_initial_baseline(self, snapshot):
        recovering = bool(getattr(self.args, 'recovery_manifest', None))
        if recovering:
            self.validate_recovery_state(snapshot)
        need(snapshot['worker_active'] == 'active', 'EXISTING_WORKER_NOT_ACTIVE')
        need(snapshot['admin_active'] == 'active', 'EXISTING_ADMIN_NOT_ACTIVE')
        for path, minimum in ((APP, 1024**3), (Path('/data'), 4 * 1024**3)):
            space = os.statvfs(path)
            need(space.f_bavail * space.f_frsize >= minimum, 'INSUFFICIENT_INSTALL_OR_BACKUP_SPACE')
        for lookup in (pwd.getpwuid, grp.getgrgid):
            try:
                lookup(1883)
            except KeyError:
                continue
            raise InstallError('BROKER_1883_HOST_ID_COLLISION_REQUIRES_REVIEW')
        for name in CODE:
            record = snapshot['files'][name]
            need(record.get('sha256') == OLD[name] if name in OLD else record == {'exists': False},
                 'CODE_BASELINE_DRIFT')
        for name, checksum in self.freeze['protected'].items():
            need(snapshot['files'][name].get('sha256') == checksum, 'PROTECTED_BASELINE_DRIFT')
        need(not any(snapshot['new_paths'].values()) and not any(snapshot['new_users'].values()),
             'STEP1_PATH_OR_USER_ALREADY_EXISTS')
        for user in OS_USERS:
            try:
                grp.getgrnam(user)
            except KeyError:
                continue
            raise InstallError('STEP1_GROUP_ALREADY_EXISTS')
        need(not snapshot['broker_exists'] and (recovering or not snapshot['paho']) and snapshot['ports_free'],
             'BROKER_DEPENDENCY_OR_PORT_ALREADY_PRESENT')
        need(all(v == {'exists': False} for v in snapshot['units'].values()), 'STEP1_UNIT_ALREADY_PRESENT')
        db = snapshot['database']
        need(not any(db[k] for k in ('tables', 'functions', 'roles', 'markers')), 'PARTIAL_MQTT_DATABASE_STATE')
        need(dict(db['fish_baseline']) == {'020_admin_advice_ingest_visibility': 'APPLIED',
             '021_aquaculture_alerts': 'APPLIED'}, 'FISH_BASELINE_NOT_READY')
        env = regular_bytes(APP / 'deploy/.env')
        enable_worker_flag(env)
        for key, expected in ((b'HUAI_ENV', b'demo'), (b'HUAI_STORAGE_BACKEND', b'database')):
            matches = [re.match(rb'^\s*(?:export\s+)?' + key + rb'\s*=\s*(.*?)\s*$', line)
                       for line in env.splitlines()]
            values = [match[1].strip(b'\"\'') for match in matches if match]
            need(values == [expected], 'EXISTING_WORKER_ENV_BASELINE_DRIFT')
        need(snapshot['files']['deploy/.env']['exists'], 'EXISTING_ENV_MISSING')
        # Never print the unit, environment or Docker inspection result.
        unit = run(['systemctl', 'show', 'huahai-iot', '-p', 'User', '-p', 'WorkingDirectory', '-p', 'ExecStart'])
        need(b'User=huahai-iot\n' in unit and b'WorkingDirectory=/opt/huahai-iot-platform\n' in unit
             and b'/opt/huahai-iot-platform/.venv/bin/huahai-iot' in unit, 'WORKER_UNIT_DRIFT')
        admin = run(['systemctl', 'show', 'huahai-iot-admin', '-p', 'User', '-p', 'WorkingDirectory'])
        need(b'User=huahai-iot-admin\n' in admin and b'WorkingDirectory=/opt/huahai-iot-platform\n' in admin,
             'ADMIN_UNIT_DRIFT')
        database = json.loads(run(['docker', 'inspect', PG_CONTAINER]))[0]
        values = {}
        for entry in database['Config']['Env']:
            key, _, value = entry.partition('=')
            need(key not in values, 'DUPLICATE_DATABASE_CONTAINER_ENV')
            values[key] = value
        need(values.get('POSTGRES_USER') == 'huahai_owner' and values.get('POSTGRES_DB') == 'huahai_iot',
             'DATABASE_CONTAINER_IDENTITY_DRIFT')
        password_path = values.get('POSTGRES_PASSWORD_FILE')
        need(password_path and not values.get('POSTGRES_PASSWORD'), 'DATABASE_PASSWORD_FILE_REQUIRED')
        matches = []
        for mount in database['Mounts']:
            destination = Path(mount['Destination'])
            if Path(password_path) == destination or destination in Path(password_path).parents:
                matches.append(Path(mount['Source']) / Path(password_path).relative_to(destination))
        need(matches == [OWNER_PASSWORD], 'DATABASE_PASSWORD_MOUNT_DRIFT')

    def backup(self, batch, snapshot):
        dump = self.journal.directory / 'database.dump'
        roles = self.journal.directory / 'roles.sql'
        # Fixed shell text runs INSIDE the known PostgreSQL container. No secret
        # or user-provided text is interpolated into it or command arguments.
        base = 'set -eu; test "$POSTGRES_USER" = huahai_owner; test "$POSTGRES_DB" = huahai_iot; '
        base += 'test -f "$POSTGRES_PASSWORD_FILE"; export PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")"; '
        for path, command in ((dump, 'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc'),
                              (roles, 'exec pg_dumpall -U "$POSTGRES_USER" --roles-only --no-role-passwords')):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'wb') as out:
                run(['docker', 'exec', PG_CONTAINER, 'sh', '-ec', base + command], output=out, timeout=600)
                out.flush()
                os.fsync(out.fileno())
        fs_record(dump, private=True, maximum=2 * 1024**3)
        listing = run(['docker', 'exec', '-i', PG_CONTAINER, 'pg_restore', '--list'], stdin_file=dump, timeout=120)
        need(b'TOC Entries:' in listing and b'TABLE' in listing, 'PG_CUSTOM_DUMP_NOT_VERIFIED')
        write_file(self.journal.directory / 'database-toc.txt', listing)
        mkdir_new(self.journal.directory / 'files')
        for unit in ('huahai-iot', 'huahai-iot-admin'):
            write_file(self.journal.directory / (unit + '-unit.txt'), run(['systemctl', 'cat', unit]))
        write_file(self.journal.directory / 'admin.env.backup', regular_bytes('/etc/huahai-iot-admin/admin.env'))
        saved = {}
        for index, (name, record) in enumerate(sorted(snapshot['files'].items())):
            if record['exists']:
                raw = regular_bytes(APP / name, maximum=32 * 1024**2)
                need(sha(raw) == record['sha256'], 'BACKUP_SOURCE_DRIFT')
                destination = self.journal.directory / 'files' / f'{index:03d}.bin'
                write_file(destination, raw)
                saved[name] = {'backup': str(destination), **record}
            else:
                saved[name] = record
        return {'database': fs_record(dump, private=True, maximum=2 * 1024**3), 'database_path': str(dump), 'roles': fs_record(roles),
                'roles_path': str(roles), 'toc_sha256': sha(listing), 'files': saved,
                'units': snapshot['units'], 'admin_env': snapshot['admin_env'],
                'admin_unit': snapshot['admin_unit']}

    def verify_backup(self, backup):
        for key in ('database', 'roles'):
            path = Path(backup[key + '_path'])
            need(path.parent == self.journal.directory and
                 fs_record(path, private=True, maximum=2 * 1024**3 if key == 'database' else 32 * 1024**2) == backup[key], 'BACKUP_DRIFT')
        for record in backup['files'].values():
            if record['exists']:
                path = Path(record['backup'])
                need(path.parent == self.journal.directory / 'files', 'BACKUP_PATH_ESCAPE')
                need(sha(regular_bytes(path, private=True, maximum=32 * 1024**2)) == record['sha256'], 'BACKUP_DRIFT')
        listing = run(['docker', 'exec', '-i', PG_CONTAINER, 'pg_restore', '--list'],
                      stdin_file=backup['database_path'])
        need(sha(listing) == backup['toc_sha256'], 'BACKUP_DUMP_LISTING_DRIFT')

    def stage_payload(self):
        if self.stage.exists():
            for name, checksum in self.freeze['payload']['members'].items():
                need(sha(regular_bytes(self.stage / name)) == checksum, 'STAGED_PAYLOAD_DRIFT')
            return
        mkdir_new(self.stage, 0o755)
        plan = gate.read_json(self.args.plan)
        with tarfile.open(plan['payload']['path'], 'r:*') as archive:
            entries = gate.tar_members(archive)
            need(set(entries) == MEMBERS, 'STAGED_MEMBERS_MISMATCH')
            for name in sorted(MEMBERS):
                target = self.stage / name
                target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
                raw = gate.member_bytes(archive, entries, name, gate.MAX_EXPANDED)
                need(sha(raw) == self.freeze['payload']['members'][name], 'STAGE_HASH_MISMATCH')
                write_file(target, raw, 0o755 if name.startswith('scripts/') else 0o644)

    def ownership(self):
        if self._ownership is None:
            path = self.journal.directory / 'ownership.json'
            self._ownership = gate.parse_json(regular_bytes(path, private=True)) if path.exists() else {'batch': self.args.batch, 'users': {}, 'pg_roles': {}}
        need(self._ownership['batch'] == self.args.batch, 'BATCH_OWNERSHIP_MISMATCH')
        return self._ownership

    def save_ownership(self):
        path = self.journal.directory / 'ownership.json'
        write_file(path, json.dumps(self.ownership(), sort_keys=True).encode(), replace=path.exists())

    def perform(self, step, batch):
        need(step in STEPS and batch == self.args.batch, 'UNAPPROVED_STEP')
        self.stage_payload()
        getattr(self, step)()

    def install_offline_wheel(self):
        self.validate_artifacts()
        if getattr(self.args, 'recovery_manifest', None):
            self.verify_existing_paho()
            return
        run([PYTHON, '-m', 'pip', 'install', '--no-index', '--no-deps', '--require-hashes',
             '--find-links', Path(self.args.wheel).parent, '-r', self.stage / 'deploy/mqtt-requirements.lock'],
            child_umask=0o022)
        need(run([PYTHON, '-c', "import importlib.metadata as m; print(m.version('paho-mqtt'))"]).strip() == b'2.1.0', 'PAHO_VERSION_MISMATCH')
        self.verify_existing_paho()

    def load_and_verify_image(self):
        self.validate_artifacts()
        image_identity.validate_archive(self.args.image)
        if not getattr(self.args, 'recovery_manifest', None):
            try:
                run(['docker', 'load', '--input', self.args.image], timeout=300)
            except InstallError:
                raise InstallError('DOCKER_IMAGE_LOAD_COMMAND_FAILED') from None
        identity = self.resolve_loaded_image()
        self.ownership()['runtime_image_id'] = identity
        self.save_ownership()

    def resolve_loaded_image(self):
        image_identity.validate_archive(self.args.image)
        verified = []
        for identity in (image_identity.CONFIG_ID, image_identity.MANIFEST_ID):
            raw = run(['docker', 'image', 'inspect', identity], allowed=(0, 1))
            info = json.loads(raw)
            if info:
                verified.append(image_identity.validate_identity(info, identity))
        need(bool(verified), 'LOADED_IMAGE_MISMATCH')
        return verified[0]

    def recovery_binding(self):
        path = getattr(self.args, 'recovery_manifest', None)
        if not path:
            return None
        root_trusted_path(path)
        raw = regular_bytes(path)
        expected = self.args.reviewed_recovery_sha256
        need(digest_string(expected) and sha(raw) == expected, 'RECOVERY_MANIFEST_SHA_MISMATCH')
        return expected

    def verify_existing_paho(self):
        gate.validate_wheel(self.args.wheel)
        site = run([PYTHON, '-c', 'import sysconfig; print(sysconfig.get_path("purelib"))']).decode().strip()
        path = Path(site)
        need(path.is_absolute() and str(path).startswith(str(APP / '.venv') + '/'), 'RECOVERY_SITE_PACKAGES_OUTSIDE_VENV')

        def read(target):
            root_trusted_path(target)
            need(target.stat().st_mode & 0o044 == 0o044, 'PAHO_NOT_READABLE_BY_SERVICE_USERS')
            return regular_bytes(target)

        def directory(target):
            for component in (target, *target.parents):
                info = component.lstat()
                need(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
                     'RECOVERY_UNTRUSTED_PACKAGE_DIRECTORY')
                need(info.st_mode & 0o055 == 0o055, 'PAHO_PATH_NOT_TRAVERSABLE_BY_SERVICE_USERS')

        return recovery.verify_paho_files(self.args.wheel, path, read, directory)

    def validate_recovery_state(self, snapshot):
        self.recovery_binding()
        manifest = gate.read_json(self.args.recovery_manifest)
        old_batch = batch_id(manifest.get('old_batch'))
        need(old_batch != self.args.batch, 'RECOVERY_MUST_USE_NEW_BATCH')
        old_directory = BACKUP_ROOT / old_batch

        def read(name):
            target = old_directory / name
            root_trusted_path(target)
            return regular_bytes(target, private=True)

        old = recovery.validate_source(manifest, self.args.batch, read,
                                       [path.name for path in old_directory.iterdir()])
        recovery.validate_snapshot(snapshot, old['baseline'])
        old_host = object.__new__(LinuxHost)
        old_host.journal = Journal(old_directory)
        old_host.verify_backup(old['backup'])
        self.verify_existing_paho()
        self.resolve_loaded_image()

    def runtime_image_id(self):
        image_identity.validate_archive(self.args.image)
        identity = self.recorded_image_id()
        info = json.loads(run(['docker', 'image', 'inspect', identity]))
        return image_identity.validate_identity(info, identity)

    def recorded_image_id(self):
        # Safety stop must not depend on archive availability or image lookup.
        identity = self.ownership().get('runtime_image_id')
        need(identity in (image_identity.CONFIG_ID, image_identity.MANIFEST_ID), 'RUNTIME_IMAGE_NOT_VERIFIED')
        return identity

    def broker_file_bytes(self, name):
        raw = regular_bytes(self.stage / 'deploy/mqtt' / name)
        need(sha(raw) == self.freeze['payload']['members']['deploy/mqtt/' + name], 'BROKER_TEMPLATE_DRIFT')
        if name == 'compose.step1.yaml':
            original = ('    image: ' + gate.IMAGE_ID + '\n').encode()
            need(raw.count(original) == 1, 'BROKER_TEMPLATE_IMAGE_MISMATCH')
            raw = raw.replace(original, ('    image: ' + self.runtime_image_id() + '\n').encode())
        return raw

    def create_batch_owned_os_users(self):
        marker = 'huahai-mqtt-step1-' + self.args.batch
        for name in OS_USERS:
            need(not self.user_exists(name), 'OS_USER_COLLISION')
            self.journal.write_new('intent-user-' + name + '.json', {'name': name, 'batch': self.args.batch,
                'gecos': marker, 'home': '/var/lib/' + name, 'shell': '/usr/sbin/nologin'})
            run(['useradd', '--system', '--user-group', '--no-create-home', '--home-dir', '/var/lib/' + name,
                 '--shell', '/usr/sbin/nologin', '--comment', marker, name])
            user = pwd.getpwnam(name)
            need(user.pw_gecos == marker and user.pw_shell == '/usr/sbin/nologin', 'OS_USER_CREATION_MISMATCH')
            need(os.getgrouplist(name, user.pw_gid) == [user.pw_gid], 'OS_USER_PRIVILEGED_GROUPS')
            self.ownership()['users'][name] = {'uid': user.pw_uid, 'gid': user.pw_gid, 'gecos': marker}
            self.save_ownership()
            mkdir_new(Path('/var/lib') / name, 0o700, user.pw_uid, user.pw_gid)
            mkdir_new(Path('/var/lib') / name / 'secrets', 0o700, user.pw_uid, user.pw_gid)

    def generate_local_test_ca_and_credentials(self):
        mkdir_new(DATA, 0o755)
        mkdir_new(DATA / 'broker-data', 0o700, 1883, 1883)
        mkdir_new(DATA / 'certificates', 0o750, 0, 1883)
        mkdir_new(DATA / 'certificates/local', 0o750, 0, 1883)
        mkdir_new(self.bootstrap)
        for name in ('bootstrap', 'ingest', 'provision', 'expiry', 'pg-ingest', 'pg-provisioner'):
            write_file(self.bootstrap / (name + '.password'), secrets.token_urlsafe(48).encode() + b'\n', 0o400)
        local = DATA / 'certificates/local'
        ca_key = self.bootstrap / 'TEST_ONLY-ca.key'
        # No private material appears in argv; filenames and public certificate
        # subject/SAN are not secrets. Both certs expire in 30 days.
        run(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:3072', '-out', ca_key])
        os.chmod(ca_key, 0o400)
        run(['openssl', 'req', '-new', '-x509', '-key', ca_key, '-sha256', '-days', '30',
             '-subj', '/CN=Huahai MQTT TEST_ONLY Local CA', '-out', local / 'ca.crt',
             '-addext', 'basicConstraints=critical,CA:TRUE', '-addext', 'keyUsage=critical,keyCertSign,cRLSign'])
        run(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048', '-out', local / 'server.key'])
        os.chown(local / 'server.key', 1883, 1883)
        os.chmod(local / 'server.key', 0o400)
        run(['openssl', 'req', '-new', '-key', local / 'server.key', '-subj', '/CN=localhost/OU=TEST_ONLY',
             '-out', self.bootstrap / 'server.csr'])
        extension = b'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost,IP:127.0.0.1\n'
        write_file(self.bootstrap / 'server.ext', extension)
        run(['openssl', 'x509', '-req', '-in', self.bootstrap / 'server.csr', '-CA', local / 'ca.crt',
             '-CAkey', ca_key, '-set_serial', str(secrets.randbits(120)), '-days', '30', '-sha256',
             '-extfile', self.bootstrap / 'server.ext', '-out', local / 'server.crt'])
        for name in ('ca.crt', 'server.crt'):
            os.chmod(local / name, 0o644)
        run(['openssl', 'verify', '-CAfile', local / 'ca.crt', '-verify_hostname', 'localhost', local / 'server.crt'])
        # Service users must traverse certificate directories but only Broker GID
        # sees the server key: publish a separate CA copy in /etc for clients.
        mkdir_new(ETC, 0o755)
        write_file(ETC / 'TEST_ONLY-ca.crt', regular_bytes(local / 'ca.crt'), 0o644)
        export = {'batch': self.args.batch, 'scope': 'STEP1_LOCAL_TEST_ONLY', 'credentials': []}
        for source, user, destination in (
            ('ingest', OS_USERS[0], 'broker.password'), ('provision', OS_USERS[1], 'broker-provision.password'),
            ('expiry', OS_USERS[1], 'broker-expiry.password'), ('pg-ingest', OS_USERS[0], 'postgres.password'),
            ('pg-provisioner', OS_USERS[1], 'postgres.password')):
            target = Path('/var/lib') / user / 'secrets' / destination
            raw = regular_bytes(self.bootstrap / (source + '.password'), private=True)
            export['credentials'].append({'name': source, 'secret': raw.decode().strip(), 'server_path': str(target)})
        write_file(self.journal.directory / 'private-credentials-export.json', json.dumps(export).encode(), 0o400)

    def helper(self, filename):
        path = self.stage / 'scripts' / filename
        need(sha(regular_bytes(path)) == self.freeze['payload']['members']['scripts/' + filename], 'HELPER_DRIFT')
        spec = importlib.util.spec_from_file_location('_mqtt_step1_' + filename.replace('.', '_'), path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def apply_six_migrations_transactionally(self):
        # Execute the reviewed helper, with frozen SQL manifest generated locally.
        # The helper imports runtime from existing APP; before install this API is
        # unchanged and the helper only uses postgres_connection_factory.
        helper = self.helper('apply_mqtt_migrations.py')
        manifest = self.stage / 'mqtt-migrations.json'
        write_file(manifest, json.dumps({Path(name).name: self.freeze['payload']['members'][name] for name in SQL}).encode())
        bundle = helper.load_bundle(self.stage / 'sql/postgresql/mqtt', manifest)
        with self.connection() as c:
            result = helper.migrate(c, bundle, self.expected_database, apply=True)
        need(result['status'] == 'APPLIED', 'MIGRATIONS_NOT_NEWLY_APPLIED')

    def create_restricted_pg_logins(self):
        from psycopg import sql
        with self.connection() as c:
            for role, group, user in PG_LOGINS:
                need(not c.execute('SELECT 1 FROM pg_roles WHERE rolname=%s', (role,)).fetchone(), 'PG_LOGIN_COLLISION')
                secret = self.pg_root_secret(user)
                c.execute(sql.SQL('CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT PASSWORD {}').format(sql.Identifier(role), sql.Literal(scram_verifier(secret))))
                c.execute(sql.SQL('GRANT {} TO {}').format(sql.Identifier(group), sql.Identifier(role)))
                marker = 'huahai-mqtt-step1-' + self.args.batch
                c.execute(sql.SQL('COMMENT ON ROLE {} IS {}').format(sql.Identifier(role), sql.Literal(marker)))
                oid = c.execute('SELECT oid FROM pg_roles WHERE rolname=%s', (role,)).fetchone()[0]
                self.ownership()['pg_roles'][role] = {'oid': oid, 'comment': marker}
            # Persist OIDs and batch comments before committing the role DDL. A
            # crash before commit leaves absent roles, which rollback skips;
            # a crash after commit still has exact OID ownership evidence.
            self.save_ownership()
            c.commit()
        self.verify_pg_logins()

    def verify_pg_logins(self):
        import psycopg
        with self.connection() as c:
            for role, group, user in PG_LOGINS:
                attributes = c.execute('SELECT rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls FROM pg_roles WHERE rolname=%s', (role,)).fetchone()
                need(attributes == (True, False, False, False, False, False), 'UNSAFE_PG_LOGIN_ATTRIBUTES')
                memberships = c.execute('SELECT g.rolname,m.admin_option FROM pg_auth_members m JOIN pg_roles g ON g.oid=m.roleid JOIN pg_roles r ON r.oid=m.member WHERE r.rolname=%s', (role,)).fetchall()
                need(memberships == [(group, False)], 'UNSAFE_PG_LOGIN_MEMBERSHIP')
                password = self.pg_root_secret(user)
                with psycopg.connect('host=127.0.0.1 port=5432 dbname=huahai_iot user=' + role, password=password, connect_timeout=10) as login:
                    need(login.execute('SELECT current_user').fetchone()[0] == role, 'PG_LOGIN_CONNECTION_FAILED')

    @contextmanager
    def permission_test_connection(self, role):
        """Dedicated fresh connection per probe, rollback even on unexpected success."""
        import psycopg
        accounts = {login: user for login, _, user in PG_LOGINS}
        need(role in accounts, 'UNAPPROVED_PERMISSION_TEST_ROLE')
        connection = psycopg.connect('host=127.0.0.1 port=5432 dbname=huahai_iot user=' + role,
            password=self.pg_root_secret(accounts[role]), connect_timeout=10)
        try:
            yield connection
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()

    def assert_database_denied(self, role, statement, parameters=(), *, sqlstate='42501', primary=None):
        with self.permission_test_connection(role) as connection:
            try:
                connection.execute(statement, parameters)
            except Exception as exc:
                need(getattr(exc, 'sqlstate', None) == sqlstate, 'UNEXPECTED_PERMISSION_TEST_SQLSTATE')
                if primary is not None:
                    need(getattr(getattr(exc, 'diag', None), 'message_primary', None) == primary,
                         'MQTT_NO_UPDATE_TRIGGER_NOT_PROVEN')
            else:
                raise InstallError('DATABASE_FORBIDDEN_OPERATION_SUCCEEDED')

    def verify_pg_permission_boundaries(self):
        ingest, provision = (entry[0] for entry in PG_LOGINS)
        with self.permission_test_connection(ingest) as connection:
            row = connection.execute('SELECT gateway_id FROM iot.gateways ORDER BY gateway_id LIMIT 1').fetchone()
            need(row is not None, 'NO_EXISTING_GATEWAY_TRIGGER_PROOF_BLOCKED')
            gateway_id = row[0]  # never logged or returned
        self.assert_database_denied(ingest,
            'UPDATE iot.gateways SET gateway_id=gateway_id WHERE gateway_id=%s', (gateway_id,),
            sqlstate='P0001', primary='MQTT role may lock but cannot mutate existing metadata')
        with self.permission_test_connection(provision) as connection:
            connection.execute('SELECT 1 FROM iot.mqtt_identities LIMIT 1').fetchone()
        for role in (ingest, provision):
            self.assert_database_denied(role, 'SELECT 1 FROM iam.admin_users LIMIT 1')
            for privileged_role in ('huahai_admin_login', 'huahai_admin_data_rpc_owner'):
                self.assert_database_denied(role, 'SET ROLE ' + privileged_role)

    def install_fixed_broker_files(self):
        for name in ('mosquitto-step1.conf', 'compose.step1.yaml'):
            write_file(ETC / name, self.broker_file_bytes(name), 0o644)

    def pg_root_secret(self, user):
        need(user in OS_USERS, 'UNKNOWN_PG_SECRET_OWNER')
        name = 'pg-ingest' if user == OS_USERS[0] else 'pg-provisioner'
        return regular_bytes(self.bootstrap / (name + '.password'), private=True).decode().strip()

    def initialize_dynsec_via_stdin(self):
        # Transient fixed-image helper has NO network or host namespaces and only
        # the new broker-data volume. mosquitto_ctrl interactive prompt reads stdin.
        password = regular_bytes(self.bootstrap / 'bootstrap.password', private=True)
        run(['docker', 'run', '--rm', '-i', '--network', 'none', '--user', '1883:1883',
             '--security-opt', 'no-new-privileges:true', '--memory', '128m', '--cpus', '0.5', '--pids-limit', '64',
             '--mount', 'type=bind,src=/data/huahai-mqtt/broker-data,dst=/mosquitto/data',
             '--entrypoint', 'mosquitto_ctrl', self.runtime_image_id(), 'dynsec', 'init',
             '/mosquitto/data/dynamic-security.json', 'huahai-mqtt-bootstrap'], data=password + password)
        path = DATA / 'broker-data/dynamic-security.json'
        info = path.stat()
        need(info.st_uid == 1883 and info.st_gid == 1883, 'DYNSEC_OWNER_MISMATCH')
        os.chmod(path, 0o600)

    def verify_broker_files_before_create(self):
        for name in ('compose.step1.yaml', 'mosquitto-step1.conf'):
            root_trusted_path(ETC / name)
            need(regular_bytes(ETC / name) == self.broker_file_bytes(name), 'BROKER_FILE_DRIFT_BEFORE_CREATE')

    def start_and_verify_loopback_broker(self):
        need(not run(['docker', 'ps', '-aq', '--filter', 'name=^/' + BROKER + '$']).strip(), 'BROKER_NAME_COLLISION')
        self.verify_broker_files_before_create()
        self.journal.write_new('intent-container.json', {'name': BROKER, 'batch': self.args.batch,
            'image_id': self.runtime_image_id(), 'stage': 'step1-loopback'})
        run(['docker', 'compose', '--project-name', 'huahai-mqtt-step1', '-f', ETC / 'compose.step1.yaml',
             'create', '--pull', 'never', '--no-build', 'broker'])
        info = json.loads(run(['docker', 'inspect', BROKER]))[0]
        self.verify_broker(running=False)
        self.ownership()['container_id'] = info['Id']
        self.ownership()['log_volume'] = verify_broker_mount_layout(info['Mounts'])
        self.save_ownership()
        run(['docker', 'start', BROKER])
        self.verify_broker()

    def verify_broker(self, *, running=True):
        info = json.loads(run(['docker', 'inspect', BROKER]))[0]
        recorded_container = self.ownership().get('container_id')
        need(recorded_container is None or info.get('Id') == recorded_container, 'BROKER_CONTAINER_ID_DRIFT')
        config, host = info['Config'], info['HostConfig']
        need(info['Image'] == self.runtime_image_id() and config['User'] == '1883:1883'
             and config['Labels'].get('com.huahai.service') == 'mqtt-broker'
             and host['PortBindings'] == {'8883/tcp': [{'HostIp': '127.0.0.1', 'HostPort': '18883'}]}
             and host['Memory'] == 128 * 1024**2 and host['NanoCpus'] == 500000000
             and host['PidsLimit'] == 64 and 'no-new-privileges:true' in host['SecurityOpt']
             and not host['Privileged'] and info['State']['Running'] is running, 'BROKER_CONFIG_MISMATCH')
        log_name = verify_broker_mount_layout(info['Mounts'], self.ownership().get('log_volume'))
        volumes = json.loads(run(['docker', 'volume', 'inspect', log_name]))
        need(len(volumes) == 1 and volumes[0].get('Name') == log_name
             and volumes[0].get('Driver') == 'local' and volumes[0].get('Scope') == 'local'
             and volumes[0].get('Options') in (None, {})
             and volumes[0].get('Mountpoint') == '/var/lib/docker/volumes/' + log_name + '/_data',
             'BROKER_LOG_VOLUME_DRIVER_MISMATCH')
        if not running:
            return
        context = ssl.create_default_context(cafile=str(ETC / 'TEST_ONLY-ca.crt'))
        for attempt in range(10):
            try:
                with socket.create_connection(('127.0.0.1', 18883), timeout=3) as raw:
                    with context.wrap_socket(raw, server_hostname='localhost'):
                        return
            except (OSError, ssl.SSLError):
                if attempt == 9:
                    raise InstallError('LOOPBACK_TLS_NOT_READY') from None
                time.sleep(0.5)

    def bootstrap_three_broker_identities(self):
        # Code is installed earlier with MQTT flag still disabled. A namespace
        # directory in PYTHONPATH cannot override an existing regular package.
        import huahai_iot.mqtt_identity as identity
        expected = APP / 'src/huahai_iot/mqtt_identity.py'
        need(Path(identity.__file__).resolve() == expected.resolve()
             and sha(regular_bytes(expected)) == self.freeze['payload']['members']['src/huahai_iot/mqtt_identity.py'],
             'BOOTSTRAP_IDENTITY_IMPORT_MISMATCH')
        helper = self.helper('bootstrap_mqtt_service_identities.py')
        result = helper.bootstrap_services('localhost', 18883, ETC / 'TEST_ONLY-ca.crt',
            {'huahai-mqtt-' + name: self.bootstrap / (name + '.password') for name in ('bootstrap', 'ingest', 'provision', 'expiry')})
        need(result['status'] == 'VERIFIED' and result['bootstrap_disabled'] is True, 'BROKER_BOOTSTRAP_NOT_VERIFIED')

    def copy_verified_service_secrets(self):
        # Called only after the initial helper has verified all three identities
        # and disabled bootstrap. Helper input remains distinct root-owned files.
        for source, user, destination in (
            ('ingest', OS_USERS[0], 'broker.password'), ('provision', OS_USERS[1], 'broker-provision.password'),
            ('expiry', OS_USERS[1], 'broker-expiry.password'), ('pg-ingest', OS_USERS[0], 'postgres.password'),
            ('pg-provisioner', OS_USERS[1], 'postgres.password')):
            account = pwd.getpwnam(user)
            target = Path('/var/lib') / user / 'secrets' / destination
            write_file(target, regular_bytes(self.bootstrap / (source + '.password'), private=True),
                       0o400, account.pw_uid, account.pw_gid)

    def install_twelve_code_files(self):
        for name in CODE:
            target = APP / name
            need(fs_record(target).get('sha256') == OLD[name] if name in OLD else not target.exists(), 'CODE_CHANGED_BEFORE_INSTALL')
            write_file(target, regular_bytes(self.stage / name), 0o644, replace=name in OLD)

    def write_test_only_service_environments(self):
        common = 'HUAI_ENV=test\nHUAI_STORAGE_BACKEND=database\nHUAI_ALLOW_TEST_SOURCE=true\nHUAI_MQTT_ENABLED=true\nHUAI_MQTT_HOST=localhost\nHUAI_MQTT_PORT=18883\nHUAI_MQTT_CA_FILE=/etc/huahai-mqtt/TEST_ONLY-ca.crt\n'
        ingest = common + 'HUAI_POSTGRES_DSN="host=127.0.0.1 port=5432 dbname=huahai_iot user=huahai_mqtt_ingest_login"\nHUAI_POSTGRES_PASSWORD_FILE=/var/lib/huahai-mqtt-ingest/secrets/postgres.password\nHUAI_MQTT_INGEST_USERNAME=huahai-mqtt-ingest\nHUAI_MQTT_INGEST_CLIENT_ID=huahai-mqtt-ingest\nHUAI_MQTT_INGEST_PASSWORD_FILE=/var/lib/huahai-mqtt-ingest/secrets/broker.password\n'
        write_file(ETC / 'ingest.env', ingest.encode())
        for suffix, filename in (('provision', 'approval-provisioner.env'), ('expiry', 'provisioner.env')):
            content = common + 'HUAI_MQTT_PROVISIONER_DSN="host=127.0.0.1 port=5432 dbname=huahai_iot user=huahai_mqtt_provisioner_login"\nHUAI_MQTT_PROVISIONER_PASSWORD_FILE=/var/lib/huahai-mqtt-provisioner/secrets/postgres.password\n'
            content += 'HUAI_MQTT_CONTROL_USERNAME=huahai-mqtt-' + suffix + '\nHUAI_MQTT_CONTROL_CLIENT_ID=huahai-mqtt-' + suffix + '\nHUAI_MQTT_CONTROL_PASSWORD_FILE=/var/lib/huahai-mqtt-provisioner/secrets/broker-' + suffix + '.password\n'
            write_file(ETC / filename, content.encode())

    def install_five_service_units(self):
        for name in UNITS:
            write_file(Path('/etc/systemd/system') / Path(name).name, regular_bytes(self.stage / name), 0o644)
        run(['systemctl', 'daemon-reload'])

    def add_existing_worker_mqtt_flag(self):
        target = APP / 'deploy/.env'
        record = gate.read_json(self.journal.directory / 'backup-state.json')['backup']['files']['deploy/.env']
        raw = regular_bytes(target)
        need(sha(raw) == record['sha256'], 'ENV_DRIFT_BEFORE_INSTALL')
        write_file(target, enable_worker_flag(raw), record['mode'], record['uid'], record['gid'], replace=True)

    def restart_existing_worker(self):
        run(['systemctl', 'restart', 'huahai-iot'])
        need(run(['systemctl', 'is-active', 'huahai-iot']).strip() == b'active', 'WORKER_RESTART_FAILED')

    def restart_admin_backend(self):
        backup = gate.read_json(self.journal.directory / 'backup-state.json')['backup']
        need(fs_record('/etc/huahai-iot-admin/admin.env') == backup['admin_env']
             and sha(run(['systemctl', 'cat', 'huahai-iot-admin'])) == backup['admin_unit'], 'ADMIN_CONFIG_DRIFT')
        run(['systemctl', 'restart', 'huahai-iot-admin'])
        need(run(['systemctl', 'is-active', 'huahai-iot-admin']).strip() == b'active', 'ADMIN_RESTART_FAILED')
        self.readyz(8081)

    @staticmethod
    def readyz(port):
        need(port in (8080, 8081), 'UNAPPROVED_READINESS_PORT')
        run(['curl', '--fail', '--silent', '--retry', '5', '--retry-connrefused', '--retry-delay', '1',
             '--max-time', '5', '--retry-max-time', '25', f'http://127.0.0.1:{port}/readyz'], timeout=35)

    def start_ingest_and_control_workers(self):
        run(['systemctl', 'enable', '--now', 'huahai-mqtt-ingest.service', 'huahai-mqtt-provision.timer', 'huahai-mqtt-expiry.timer'])
        run(['systemctl', 'start', 'huahai-mqtt-provision.service', 'huahai-mqtt-expiry.service'])

    def verify_configuration_and_connections(self):
        self.verify_broker()
        self.verify_pg_logins()
        self.verify_pg_permission_boundaries()
        # Do not reconnect fixed Broker service client IDs here: an audit using
        # those IDs would disconnect the now-running ingest/control clients.
        for unit in ('huahai-iot', 'huahai-mqtt-ingest', 'huahai-mqtt-provision.timer', 'huahai-mqtt-expiry.timer'):
            need(run(['systemctl', 'is-active', unit]).strip() == b'active', 'SERVICE_NOT_ACTIVE')
        for name in CODE:
            need(fs_record(APP / name)['sha256'] == self.freeze['payload']['members'][name], 'INSTALLED_CODE_DRIFT')
        for name, checksum in self.freeze['protected'].items():
            if name != 'src/huahai_iot_admin/api.py':
                need(fs_record(APP / name)['sha256'] == checksum, 'PROTECTED_CODE_DRIFT')
        for name in ('compose.step1.yaml', 'mosquitto-step1.conf'):
            need(fs_record(ETC / name)['sha256'] == sha(self.broker_file_bytes(name)),
                 'BROKER_FILE_DRIFT')
        for name in UNITS:
            need(fs_record(Path('/etc/systemd/system') / Path(name).name)['sha256'] == self.freeze['payload']['members'][name],
                 'UNIT_FILE_DRIFT')
        for filename in ('ingest.env', 'approval-provisioner.env', 'provisioner.env'):
            regular_bytes(ETC / filename, private=True)
        first = run(['systemctl', 'show', 'huahai-mqtt-ingest', '-p', 'MainPID', '-p', 'NRestarts'])
        time.sleep(2)
        second = run(['systemctl', 'show', 'huahai-mqtt-ingest', '-p', 'MainPID', '-p', 'NRestarts'])
        values = dict(line.split('=', 1) for line in second.decode().splitlines())
        need(first == second and int(values['MainPID']) > 0 and values['NRestarts'] == '0',
             'INGEST_PID_OR_RESTART_INSTABILITY')
        for service in ('huahai-mqtt-provision', 'huahai-mqtt-expiry'):
            result = run(['systemctl', 'show', service, '-p', 'Result', '-p', 'ExecMainStatus'])
            need(b'Result=success\n' in result and b'ExecMainStatus=0\n' in result, 'CONTROL_SERVICE_EXECUTION_FAILED')
        worker_pid = run(['systemctl', 'show', 'huahai-iot', '-p', 'MainPID', '--value']).strip()
        need(worker_pid.isdigit() and int(worker_pid) > 0, 'WORKER_PID_INVALID')
        # Read the actual process environment privately, retain only this one
        # approved flag, and never print/store the rest of its environment.
        raw_environment = regular_bytes(Path('/proc') / worker_pid.decode() / 'environ', maximum=128 * 1024)
        enabled = [entry for entry in raw_environment.split(b'\0') if entry.startswith(b'HUAI_MQTT_ENABLED=')]
        need(enabled == [b'HUAI_MQTT_ENABLED=true'], 'RUNNING_WORKER_MQTT_FLAG_MISSING')
        need(run(['systemctl', 'show', 'huahai-iot', '-p', 'MainPID', '--value']).strip() == worker_pid,
             'WORKER_PID_CHANGED_DURING_ENV_CHECK')
        self.verify_service_user_access()
        self.readyz(8080)
        self.readyz(8081)

    def verify_service_user_access(self):
        # A fixed script runs as each actual unprivileged service user. It opens
        # only that user's secrets, verifies import source SHA/location and CA,
        # and proves the other user's secret is inaccessible. No MQTT connection
        # is made, so live bound client IDs cannot be displaced.
        script = r'''import hashlib,importlib,json,os,ssl,sys
user=sys.argv[1]
expected=json.loads(sys.argv[2])
base='/var/lib/'+user+'/secrets/'
names=['broker.password','postgres.password'] if user=='huahai-mqtt-ingest' else ['broker-provision.password','broker-expiry.password','postgres.password']
for name in names:
    with open(base+name,'rb') as stream:
        assert len(stream.read().strip())>=32
ssl.create_default_context(cafile='/etc/huahai-mqtt/TEST_ONLY-ca.crt')
other='huahai-mqtt-provisioner' if user=='huahai-mqtt-ingest' else 'huahai-mqtt-ingest'
try:
    with open('/var/lib/'+other+'/secrets/postgres.password','rb') as stream:
        stream.read(1)
except PermissionError:
    pass
else:
    raise RuntimeError('CROSS_USER_SECRET_ACCESS')
for name,checksum in expected.items():
    module=importlib.import_module(name)
    path='/opt/huahai-iot-platform/src/'+name.replace('.','/')+'.py'
    assert os.path.realpath(module.__file__)==path
    with open(path,'rb') as stream:
        assert hashlib.sha256(stream.read()).hexdigest()==checksum
'''
        for user in OS_USERS:
            modules = ('huahai_iot.mqtt_ingest', 'huahai_iot.mqtt_storage') if user == OS_USERS[0] else (
                'huahai_iot.mqtt_provision_worker', 'huahai_iot.mqtt_identity_expiry', 'huahai_iot.mqtt_identity')
            expected = {module: self.freeze['payload']['members']['src/' + module.replace('.', '/') + '.py'] for module in modules}
            run(['runuser', '-u', user, '--', PYTHON, '-c', script, user, json.dumps(expected)], timeout=30)

    def stop_new_ingress_and_control(self, batch):
        need(batch == self.args.batch, 'BATCH_MISMATCH')
        # Stop/disable every scheduler first; only then stop the services it can
        # start. Pending-count is reached only after nonrunning state is proven.
        ordered = sorted(UNITS, key=lambda name: (not name.endswith('.timer'), name))
        for name in ordered:
            target = Path('/etc/systemd/system') / Path(name).name
            if target.exists():
                need(fs_record(target)['sha256'] == self.freeze['payload']['members'][name], 'NEW_UNIT_DRIFT_STOP_BLOCKED')
                run(['systemctl', 'stop', Path(name).name])
                run(['systemctl', 'disable', Path(name).name], allowed=(0,1))
                state = run(['systemctl', 'show', Path(name).name, '-p', 'ActiveState', '--value']).strip()
                need(state in (b'inactive', b'failed'), 'NEW_UNIT_STILL_RUNNING')
        if run(['docker', 'ps', '-aq', '--filter', 'name=^/' + BROKER + '$']).strip():
            info = json.loads(run(['docker', 'inspect', BROKER]))[0]
            if not self.ownership().get('container_id'):
                need(info['State']['Running'] is False, 'UNOWNED_RUNNING_BROKER_REQUIRES_REVIEW')
                raise InstallError('BLOCKED_UNRECORDED_CONTAINER_OWNERSHIP_MANUAL_REVIEW')
            host = info['HostConfig']
            need(self.ownership().get('log_volume') is not None, 'BROKER_LOG_OWNERSHIP_MISSING')
            verify_broker_mount_layout(info['Mounts'], self.ownership()['log_volume'])
            need(info['Id'] == self.ownership().get('container_id')
                 and info['Image'] == self.recorded_image_id() and info['Config']['User'] == '1883:1883'
                 and info['Config']['Labels'].get('com.huahai.service') == 'mqtt-broker'
                 and host['PortBindings'] == {'8883/tcp': [{'HostIp': '127.0.0.1', 'HostPort': '18883'}]}
                 and host['Memory'] == 128 * 1024**2 and host['NanoCpus'] == 500000000
                 and host['PidsLimit'] == 64 and 'no-new-privileges:true' in host['SecurityOpt']
                 and not host['Privileged'], 'BROKER_OWNERSHIP_DRIFT')
            run(['docker', 'stop', BROKER])

    def stop_existing_worker(self):
        run(['systemctl', 'stop', 'huahai-iot'])
        need(run(['systemctl', 'show', 'huahai-iot', '-p', 'ActiveState', '--value']).strip()
             in (b'inactive', b'failed'), 'EXISTING_WORKER_STILL_RUNNING')

    def pending_mqtt_count(self):
        with self.connection() as c:
            tables = c.execute("SELECT to_regclass('iot.mqtt_bindings')").fetchone()[0]
            if tables is None:
                # Initial pre-migration rollback only; partial schema cannot be
                # interpreted as an empty inbox.
                inventory = self.db_inventory()
                need(not any(inventory[k] for k in ('tables', 'functions', 'roles', 'markers')), 'PARTIAL_MQTT_STATE_ROLLBACK_BLOCKED')
                return 0
            return pending_count(c)

    def restore_exact_old_code_env_units(self, backup):
        run(['systemctl', 'stop', 'huahai-iot-admin'])
        for name in CODE + ('deploy/.env',):
            target = APP / name
            old = backup['files'][name]
            actual = fs_record(target)
            if old['exists']:
                if actual.get('sha256') == old['sha256']:
                    continue
                expected = sha(enable_worker_flag(regular_bytes(old['backup'], private=True))) if name == 'deploy/.env' else self.freeze['payload']['members'][name]
                need(actual.get('sha256') == expected, 'RESTORE_TARGET_CHANGED_BY_OTHER_ACTOR')
                write_file(target, regular_bytes(old['backup'], private=True), old['mode'], old['uid'], old['gid'], replace=True)
            elif actual['exists']:
                need(actual.get('sha256') == self.freeze['payload']['members'][name], 'NEW_CODE_DRIFT')
                destination = self.journal.directory / ('retained-' + name.replace('/', '_'))
                self.preserve_then_remove_exact_file(target, destination, actual['sha256'])
        for name in UNITS:
            target = Path('/etc/systemd/system') / Path(name).name
            if target.exists():
                need(fs_record(target)['sha256'] == self.freeze['payload']['members'][name], 'NEW_UNIT_DRIFT')
                destination = self.journal.directory / ('retained-' + Path(name).name)
                self.preserve_then_remove_exact_file(target, destination, self.freeze['payload']['members'][name])
        run(['systemctl', 'daemon-reload'])

    @staticmethod
    def preserve_then_remove_exact_file(target, destination, checksum):
        # /opt,/etc and /data may be different filesystems: durable private copy,
        # verify both SHA and original inode immediately before targeted unlink.
        info = target.lstat()
        need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'UNSAFE_RETAIN_SOURCE')
        raw = regular_bytes(target, maximum=32 * 1024**2)
        need(sha(raw) == checksum, 'RETAIN_SOURCE_DRIFT')
        write_file(destination, raw, 0o600)
        need(fs_record(destination, private=True)['sha256'] == checksum, 'RETAIN_COPY_NOT_VERIFIED')
        current = target.lstat()
        need((info.st_dev, info.st_ino) == (current.st_dev, current.st_ino)
             and fs_record(target)['sha256'] == checksum, 'RETAIN_SOURCE_REPLACED')
        target.unlink()  # one approved new code/unit file; verified private copy exists
        fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def disable_batch_owned_logins_and_os_accounts(self, batch):
        from psycopg import sql
        need(batch == self.args.batch, 'BATCH_MISMATCH')
        with self.connection() as c:
            for role, owned in self.ownership()['pg_roles'].items():
                row = c.execute("SELECT oid,shobj_description(oid,'pg_authid') FROM pg_roles WHERE rolname=%s", (role,)).fetchone()
                if row is None:
                    continue  # rolled-back CREATE transaction, no alias to mutate
                need(row == (owned['oid'], owned['comment']), 'PG_BATCH_OWNERSHIP_DRIFT')
                c.execute(sql.SQL('ALTER ROLE {} NOLOGIN').format(sql.Identifier(role)))
        for name in OS_USERS:
            if name not in self.ownership()['users'] and self.user_exists(name):
                intent_file = self.journal.directory / ('intent-user-' + name + '.json')
                need(intent_file.exists(), 'BLOCKED_UNRECORDED_OS_USER_MANUAL_REVIEW')
                intent = gate.parse_json(regular_bytes(intent_file, private=True))
                user = pwd.getpwnam(name)
                need(intent.get('batch') == batch and intent.get('name') == name
                     and user.pw_gecos == intent.get('gecos') and user.pw_dir == intent.get('home')
                     and user.pw_shell == intent.get('shell') and os.getgrouplist(name, user.pw_gid) == [user.pw_gid],
                     'BLOCKED_OS_USER_INTENT_MISMATCH')
                self.ownership()['users'][name] = {'uid': user.pw_uid, 'gid': user.pw_gid, 'gecos': user.pw_gecos}
                self.save_ownership()
        for name, owned in self.ownership()['users'].items():
            user = pwd.getpwnam(name)
            need((user.pw_uid, user.pw_gid, user.pw_gecos) == (owned['uid'], owned['gid'], owned['gecos']), 'OS_BATCH_OWNERSHIP_DRIFT')
            run(['usermod', '--lock', '--expiredate', '1970-01-02', name])
            directory = Path('/var/lib') / name / 'secrets'
            if directory.exists():
                need(not directory.is_symlink() and directory.stat().st_uid == user.pw_uid, 'SECRET_DIRECTORY_OWNER_DRIFT')
                for target in directory.iterdir():
                    info = target.lstat()
                    need(stat.S_ISREG(info.st_mode) and info.st_uid == user.pw_uid and info.st_nlink == 1,
                         'SECRET_FILE_OWNER_DRIFT')
                    os.chown(target, 0, 0)
                    os.chmod(target, 0o400)
                os.chown(directory, 0, 0)
                os.chmod(directory, 0o700)

    def retain_credentials_root_only(self, batch):
        need(batch == self.args.batch, 'BATCH_MISMATCH')
        # Originals already have 0700/0400 service permissions. Root-only export
        # and bootstrap copies remain in the private batch backup; never stdout.
        path = self.journal.directory / 'private-credentials-export.json'
        if path.exists():
            regular_bytes(path, private=True)

    def restart_and_verify_old_worker(self):
        self.restart_existing_worker()
        self.restart_admin_backend()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('preflight', 'backup', 'apply', 'rollback'))
    parser.add_argument('--batch', required=True)
    parser.add_argument('--freeze', type=Path, required=True)
    parser.add_argument('--approved-freeze-sha256', required=True)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--image', type=Path, required=True)
    parser.add_argument('--wheel', type=Path, required=True)
    parser.add_argument('--reviewed-backup-state-sha256')
    parser.add_argument('--recovery-manifest', type=Path)
    parser.add_argument('--reviewed-recovery-sha256')
    parser.add_argument('--owner-dsn', default=OWNER_DSN)
    parser.add_argument('--owner-password-file', type=Path, default=OWNER_PASSWORD)
    parser.add_argument('--expected-database', default='huahai_iot')
    parser.add_argument('--offline-only', action='store_true')
    args = parser.parse_args(argv)
    try:
        batch_id(args.batch)
        need(bool(args.recovery_manifest) == bool(args.reviewed_recovery_sha256), 'RECOVERY_ARGUMENTS_INCOMPLETE')
        if sys.platform == 'linux':
            linux_artifact_trust(args)
        freeze = validate_freeze(args.freeze, args.approved_freeze_sha256,
                                 gate.read_json(args.plan), args.image, args.wheel)
        if args.offline_only:
            need(args.phase == 'preflight', 'OFFLINE_ONLY_PREFLIGHT_ALLOWED')
            print(json.dumps({'status': 'OFFLINE_FREEZE_VERIFIED', 'installation_ready': False}))
            return 0
        need(os.geteuid() == 0 and sys.platform == 'linux', 'LINUX_ROOT_REQUIRED')
        os.umask(0o077)
        journal = Journal(BACKUP_ROOT / args.batch)
        host = LinuxHost(args, freeze, journal)
        driver = Driver(host, journal, args.batch, args.approved_freeze_sha256)
        with exclusive_lock('/run/lock/huahai-mqtt-step1.lock'):
            if args.phase == 'preflight':
                driver.preflight()
                result = {'status': 'PREFLIGHT_VERIFIED', 'installation_ready': False}
            elif args.phase == 'backup':
                if not BACKUP_ROOT.exists():
                    need(BACKUP_ROOT.parent.is_dir() and not BACKUP_ROOT.parent.is_symlink(), 'BACKUP_PARENT_REQUIRED')
                    mkdir_new(BACKUP_ROOT)
                need(BACKUP_ROOT.stat().st_uid == 0 and stat.S_IMODE(BACKUP_ROOT.stat().st_mode) == 0o700,
                     'PRIVATE_BACKUP_ROOT_REQUIRED')
                result = driver.backup()
            elif args.phase == 'apply':
                result = driver.apply(args.reviewed_backup_state_sha256)
            else:
                result = driver.rollback(args.reviewed_backup_state_sha256)
        print(json.dumps(result))
        if result['status'] == 'BLOCKED_PENDING_MQTT_MESSAGES':
            return 2
        return 0
    except Exception as exc:
        # Gate exceptions may contain arbitrary member names; all CLI failures
        # deliberately use a fixed code to avoid propagating secret tool output.
        print(json.dumps({'status': 'FAILED', 'installation_ready': False,
                          'reason': str(exc) if isinstance(exc, InstallError)
                          else 'STEP1_PHASE_FAILED_REVIEW_PRIVATE_JOURNAL'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
