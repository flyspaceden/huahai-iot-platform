"""Mocked coordinator and fixed-adapter security tests; never installs anything."""
import base64
from copy import deepcopy
import hashlib
import hmac
import json
import os
from pathlib import Path
import tempfile
import stat
import types
import sys
import unittest
from unittest.mock import Mock, patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import mqtt_step1_install as m

BATCH = '20260908T034000Z-deadbeef'
FREEZE = 'f' * 64


class MemoryJournal:
    def __init__(self):
        self.items = {}
        self.created = False

    def create(self):
        if self.created:
            raise FileExistsError()
        self.created = True

    def write_new(self, name, data):
        if name in self.items:
            raise FileExistsError()
        raw = json.dumps(data, sort_keys=True).encode()
        self.items[name] = (raw, deepcopy(data))
        return m.sha(raw)

    def read(self, name, checksum):
        raw, data = self.items[name]
        m.need(m.digest_string(checksum), 'REVIEWED_BACKUP_STATE_SHA_REQUIRED')
        m.need(m.sha(raw) == checksum, 'BACKUP_STATE_SHA_MISMATCH')
        return deepcopy(data)


class MockHost:
    def __init__(self):
        self.events = []
        self.state = {'protected_sha': 'old', 'mqtt_objects': []}
        self.pending = 0
        self.fail = None

    def validate_artifacts(self):
        self.events.append('artifacts')

    def snapshot(self):
        self.events.append('snapshot')
        return deepcopy(self.state)

    def validate_initial_baseline(self, state):
        self.events.append('baseline')
        m.need(state['mqtt_objects'] == [], 'PARTIAL_MQTT_DATABASE_STATE')

    def backup(self, batch, state):
        self.events.append('backup')
        return {'dump_sha': 'valid', 'old_files': 'old'}

    def verify_backup(self, backup):
        self.events.append('verify_backup')
        m.need(backup['dump_sha'] == 'valid', 'BACKUP_DRIFT')

    def perform(self, step, batch):
        self.events.append(step)
        if self.fail == step:
            raise RuntimeError('SENSITIVE SQL WITH PASSWORD must never propagate')

    def stop_new_ingress_and_control(self, batch):
        self.events.append('stop_new')

    def stop_existing_worker(self):
        self.events.append('stop_old')

    def retain_credentials_root_only(self, batch):
        self.events.append('retain_secrets')

    def pending_mqtt_count(self):
        self.events.append('pending')
        if isinstance(self.pending, Exception):
            raise self.pending
        return self.pending

    def restore_exact_old_code_env_units(self, backup):
        self.events.append('restore')

    def disable_batch_owned_logins_and_os_accounts(self, batch):
        self.events.append('disable_accounts')

    def restart_and_verify_old_worker(self):
        self.events.append('restart_old')


class CoordinatorTest(unittest.TestCase):
    def setUp(self):
        self.host = MockHost()
        self.journal = MemoryJournal()
        self.driver = m.Driver(self.host, self.journal, BATCH, FREEZE)

    def test_pip_child_umask_does_not_weaken_parent_secret_umask(self):
        original = os.umask(0o077)
        try:
            value = m.run([sys.executable, '-I', '-B', '-c', 'import os; print(os.umask(0))'], child_umask=0o022)
            self.assertEqual(int(value), 0o022)
            self.assertEqual(os.umask(0o077), 0o077)
            with self.assertRaisesRegex(m.InstallError, 'UNAPPROVED_CHILD_UMASK'):
                m.run([sys.executable, '-c', 'pass'], child_umask=0)
        finally:
            os.umask(original)

    def backup(self):
        return self.driver.backup()['backup_state_sha256']

    def test_preflight_never_mutates(self):
        self.driver.preflight()
        self.assertEqual(self.host.events, ['artifacts', 'snapshot', 'baseline'])
        self.assertFalse(self.journal.created)

    def test_recovery_binding_pinned_through_backup_and_apply(self):
        self.host.recovery_binding = lambda: 'a' * 64
        approved = self.backup()
        self.driver.reviewed_backup(approved)
        self.host.recovery_binding = lambda: 'b' * 64
        with self.assertRaisesRegex(m.InstallError, 'RECOVERY_APPROVAL_CONTEXT_MISMATCH'):
            self.driver.apply(approved)
        self.host.recovery_binding = lambda: None
        with self.assertRaisesRegex(m.InstallError, 'RECOVERY_APPROVAL_CONTEXT_MISMATCH'):
            self.driver.apply(approved)
        self.assertFalse(any(e in m.STEPS for e in self.host.events))

    def test_recovery_binding_accepts_unchanged_context(self):
        self.host.recovery_binding = lambda: 'a' * 64
        approved = self.backup()
        self.driver.apply(approved)
        self.assertEqual([e for e in self.host.events if e in m.STEPS], list(m.STEPS))

    def test_unique_batch_and_sha_required(self):
        for invalid in ('', '../evil', '20260230T000000Z-deadbeef', '20260908T034000Z', BATCH + '/x'):
            with self.assertRaises(m.InstallError):
                m.batch_id(invalid)
        for invalid in (None, '', 'self-approved', 'F' * 64):
            with self.assertRaises(m.InstallError):
                m.Driver(self.host, self.journal, BATCH, invalid)

    def test_no_apply_without_reviewed_backup_hash(self):
        self.backup()
        for invalid in (None, '', 'e' * 64):
            with self.assertRaises(m.InstallError):
                self.driver.apply(invalid)
        self.assertFalse(any(e in m.STEPS for e in self.host.events))

    def test_backup_cannot_reuse_batch(self):
        self.backup()
        with self.assertRaises(FileExistsError):
            self.backup()

    def test_drift_after_backup_blocks_all_apply_steps(self):
        approved = self.backup()
        self.host.state['protected_sha'] = 'new'
        with self.assertRaisesRegex(m.InstallError, 'LIVE_STATE_DRIFT_AFTER_REVIEW'):
            self.driver.apply(approved)
        self.assertFalse(any(e in m.STEPS for e in self.host.events))

    def test_complete_order_and_exact_code_before_helpers(self):
        approved = self.backup()
        result = self.driver.apply(approved)
        actual = [e for e in self.host.events if e in m.STEPS]
        self.assertEqual(actual, list(m.STEPS))
        self.assertFalse(result['device_verified'])
        self.assertLess(actual.index('install_twelve_code_files'), actual.index('apply_six_migrations_transactionally'))
        self.assertLess(actual.index('bootstrap_three_broker_identities'), actual.index('start_ingest_and_control_workers'))
        self.assertLess(actual.index('bootstrap_three_broker_identities'), actual.index('copy_verified_service_secrets'))
        self.assertLess(actual.index('copy_verified_service_secrets'), actual.index('start_ingest_and_control_workers'))
        self.assertLess(actual.index('apply_six_migrations_transactionally'), actual.index('restart_admin_backend'))
        self.assertLess(actual.index('add_existing_worker_mqtt_flag'), actual.index('restart_existing_worker'))
        self.assertEqual(actual[-1], 'verify_configuration_and_connections')

    def test_every_failure_is_non_success_and_rollback_is_ordered(self):
        for step in m.STEPS:
            with self.subTest(step=step):
                host, journal = MockHost(), MemoryJournal()
                driver = m.Driver(host, journal, BATCH, FREEZE)
                approved = driver.backup()['backup_state_sha256']
                host.fail = step
                with self.assertRaisesRegex(m.InstallError, '^APPLY_FAILED_ROLLED_BACK_CODE_ONLY$'):
                    driver.apply(approved)
                self.assertNotIn('apply-verified.json', journal.items)
                self.assertEqual(host.events[-7:], ['stop_new', 'stop_old', 'retain_secrets', 'pending',
                    'restore', 'disable_accounts', 'restart_old'])

    def test_pending_preserves_new_runtime_and_leaves_old_worker_stopped(self):
        approved = self.backup()
        self.host.pending = 1
        result = self.driver.rollback(approved)
        self.assertEqual(result['status'], 'BLOCKED_PENDING_MQTT_MESSAGES')
        self.assertEqual(result['runtime_env'], 'PRESERVED')
        self.assertEqual(result['existing_worker'], 'STOPPED')
        self.assertFalse(any(e in self.host.events for e in ('restore', 'disable_accounts', 'restart_old')))

    def test_pending_check_error_cannot_downgrade_runtime(self):
        approved = self.backup()
        self.host.pending = RuntimeError('DB unavailable')
        self.host.fail = m.STEPS[-1]
        with self.assertRaisesRegex(m.InstallError, 'APPLY_FAILED_ROLLBACK_INCOMPLETE'):
            self.driver.apply(approved)
        self.assertNotIn('restore', self.host.events)
        self.assertNotIn('restart_old', self.host.events)

    def test_reapply_same_batch_fails_before_any_additional_mutations(self):
        approved = self.backup()
        self.driver.apply(approved)
        count = len([e for e in self.host.events if e in m.STEPS])
        with self.assertRaises(FileExistsError):
            self.driver.apply(approved)
        self.assertEqual(count, len([e for e in self.host.events if e in m.STEPS]))


class SecurityTest(unittest.TestCase):
    def test_member_allowlist_excludes_unrelated_surfaces(self):
        self.assertEqual(len(m.CODE), 12)
        self.assertEqual(len(m.SQL), 6)
        self.assertEqual(len(m.UNITS), 5)
        self.assertEqual(len(m.MEMBERS), 28)
        for member in m.MEMBERS:
            self.assertFalse(any(x in member for x in ('certificate', 'nginx', '021_', '022_', 'admin-web', '.env')))
        self.assertNotIn('src/huahai_iot/worker.py', m.MEMBERS)

    def test_pending_query_uses_actual_inbox_join_and_terminal_states(self):
        c = Mock()
        c.execute.return_value.fetchone.return_value = (2,)
        self.assertEqual(m.pending_count(c), 2)
        c.execute.assert_called_once_with(m.PENDING_SQL, ('PROCESSED', 'REJECTED', 'DEAD'))
        self.assertIn('m.message_id=b.inbox_id', m.PENDING_SQL)
        for invalid in (None, (-1,), (True,), ('0',)):
            c.execute.return_value.fetchone.return_value = invalid
            with self.assertRaises(m.InstallError):
                m.pending_count(c)

    def test_existing_env_preserves_raw_bytes_and_rejects_overrides(self):
        original = b'# untouched\r\nOTHER_PASSWORD=not_logged\r\nHUAI_ENV=demo'
        self.assertEqual(m.enable_worker_flag(original), original + b'\nHUAI_MQTT_ENABLED=true\n')
        for key in (b'HUAI_MQTT_ENABLED=true\n', b' export HUAI_MQTT_ENABLED = false\n', b'HUAI_MQTT_ENABLED="true"\n'):
            with self.assertRaises(m.InstallError):
                m.enable_worker_flag(key)

    def test_secret_scram_verifier_is_valid_and_not_plaintext(self):
        password = 'A9_test_private_password_1234567890'
        verifier = m.scram_verifier(password)
        self.assertNotIn(password, verifier)
        algorithm, parameters, keys = verifier.split('$')
        iterations, salt = parameters.split(':')
        stored, server = keys.split(':')
        salted = hashlib.pbkdf2_hmac('sha256', password.encode(), base64.b64decode(salt), int(iterations))
        expected_stored = hashlib.sha256(hmac.digest(salted, b'Client Key', 'sha256')).digest()
        self.assertEqual(base64.b64decode(stored), expected_stored)
        self.assertEqual(base64.b64decode(server), hmac.digest(salted, b'Server Key', 'sha256'))
        self.assertEqual(algorithm, 'SCRAM-SHA-256')

    def test_safe_file_read_rejects_symlinks_and_hardlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'secret'
            path.write_bytes(b'private')
            symlink = Path(directory) / 'link'
            symlink.symlink_to(path)
            with self.assertRaises((m.InstallError, OSError)):
                m.regular_bytes(symlink)
            hardlink = Path(directory) / 'hardlink'
            os.link(path, hardlink)
            with self.assertRaises(m.InstallError):
                m.regular_bytes(path)

    def test_run_never_surfaces_stderr_or_secret_arguments(self):
        with patch.object(m.subprocess, 'run', return_value=Mock(returncode=1, stderr=b'SECRET', stdout=b'')) as mock:
            with self.assertRaisesRegex(m.InstallError, '^SUBPROCESS_FAILED$'):
                m.run(['openssl', 'test'])
            self.assertNotIn('shell', mock.call_args.kwargs)
            self.assertNotIn('HOME', mock.call_args.kwargs['env'])

    def test_failed_cli_freeze_never_calls_host_or_mutates(self):
        with patch.object(m, 'validate_freeze', side_effect=ValueError('SECRET')), \
             patch.object(m.gate, 'read_json', return_value={}), \
             patch.object(m, 'LinuxHost') as host, patch('builtins.print') as output:
            code = m.main(['apply', '--batch', BATCH, '--freeze', '/nonexistent',
                '--approved-freeze-sha256', FREEZE, '--plan', '/nonexistent',
                '--image', '/none', '--wheel', '/none'])
            self.assertEqual(code, 1)
            host.assert_not_called()
            self.assertNotIn('SECRET', str(output.call_args))

    def test_freeze_requires_out_of_band_sha_before_reading_file(self):
        with patch.object(m, 'regular_bytes') as read:
            with self.assertRaisesRegex(m.InstallError, 'APPROVED_FREEZE_SHA_REQUIRED'):
                m.validate_freeze('/none', None, {}, '/none', '/none')
            read.assert_not_called()

    def test_linux_adapter_has_every_fixed_step(self):
        for step in m.STEPS:
            self.assertTrue(callable(getattr(m.LinuxHost, step, None)), step)

    def test_broker_cannot_start_before_durable_container_id(self):
        from test_mqtt_broker_mounts import mounts
        host = object.__new__(m.LinuxHost)
        host.runtime_image_id = lambda: m.gate.IMAGE_ID
        host.verify_broker_files_before_create = Mock()
        events, owned = [], {}
        host.args = Mock(batch=BATCH)
        host.journal = Mock()
        host.ownership = lambda: owned
        host.verify_broker = lambda **kwargs: events.append(('verify', kwargs))
        host.save_ownership = lambda: events.append(('persist', deepcopy(owned)))

        def runner(argv, **kwargs):
            events.append(('command', [str(x) for x in argv]))
            if argv[:2] == ['docker', 'ps']:
                return b''
            if argv[:2] == ['docker', 'inspect']:
                return json.dumps([{'Id': 'exact-container-id', 'Mounts': mounts()}]).encode()
            return b''

        with patch.object(m, 'run', side_effect=runner):
            host.start_and_verify_loopback_broker()
        persist = next(i for i, e in enumerate(events) if e[0] == 'persist')
        start = next(i for i, e in enumerate(events) if e == ('command', ['docker', 'start', m.BROKER]))
        self.assertLess(persist, start)
        self.assertEqual(events[persist][1]['container_id'], 'exact-container-id')
        self.assertTrue(any(e[0] == 'command' and 'create' in e[1] for e in events))
        self.assertFalse(any(e[0] == 'command' and 'up' in e[1] for e in events))
        events.clear()
        host.save_ownership = Mock(side_effect=OSError('disk full'))
        with patch.object(m, 'run', side_effect=runner), self.assertRaises(OSError):
            host.start_and_verify_loopback_broker()
        self.assertNotIn(('command', ['docker', 'start', m.BROKER]), events)

    def test_retained_new_code_copies_across_filesystems_before_exact_unlink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / 'module.py'
            target.write_bytes(b'new mqtt code')
            host = object.__new__(m.LinuxHost)
            host.args = Mock(batch=BATCH)
            host.freeze = {'payload': {'members': {'module.py': m.sha(b'new mqtt code')}}}
            host.journal = Mock(directory=root / 'different-filesystem')
            host.journal.directory.mkdir()
            backup = {'files': {'module.py': {'exists': False}, 'deploy/.env': {'exists': True,
                      'sha256': 'same'}}}
            real_record = m.fs_record
            def record(path, **kwargs):
                return {'exists': True, 'sha256': 'same'} if str(path).endswith('deploy/.env') else real_record(path)
            with patch.object(m, 'APP', root), patch.object(m, 'CODE', ('module.py',)), \
                 patch.object(m, 'UNITS', ()), patch.object(m, 'run'), \
                 patch.object(m, 'fs_record', side_effect=record), patch.object(m.os, 'fchown'):
                host.restore_exact_old_code_env_units(backup)
            retained = host.journal.directory / 'retained-module.py'
            self.assertFalse(target.exists())
            self.assertEqual(retained.read_bytes(), b'new mqtt code')
            self.assertEqual(retained.stat().st_mode & 0o777, 0o600)

    def test_stream_hash_explicit_bound(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory).resolve() / 'bounded.dump'
            with target.open('wb') as stream:
                stream.truncate(2 * 1024**2)
            with self.assertRaises(m.InstallError):
                m.fs_record(target, maximum=1024**2)
            record = m.fs_record(target, maximum=3 * 1024**2)
            self.assertEqual(record['sha256'], hashlib.sha256(b'\0' * (2 * 1024**2)).hexdigest())

    def test_stdin_file_and_secret_input_are_mutually_exclusive(self):
        with patch.object(m.subprocess, 'run') as run:
            with self.assertRaisesRegex(m.InstallError, 'AMBIGUOUS_SUBPROCESS_STDIN'):
                m.run(['pg_restore', '--list'], data=b'secret', stdin_file='/backup.dump')
            run.assert_not_called()

    def test_rollback_stops_all_timers_before_any_service(self):
        host = object.__new__(m.LinuxHost)
        host.args = Mock(batch=BATCH)
        host.freeze = {'payload': {'members': {name: 'expected' for name in m.UNITS}}}
        commands = []
        def run(argv, **kwargs):
            commands.append(argv)
            if argv[:2] == ['systemctl', 'show']:
                return b'inactive\n'
            return b''
        with patch.object(m.Path, 'exists', return_value=True), patch.object(m, 'fs_record', return_value={'sha256': 'expected'}), \
             patch.object(m, 'run', side_effect=run):
            host.stop_new_ingress_and_control(BATCH)
        stopped = [c[2] for c in commands if c[:2] == ['systemctl', 'stop']]
        self.assertTrue(all(name.endswith('.timer') for name in stopped[:2]))
        self.assertTrue(all(name.endswith('.service') for name in stopped[2:]))

    def test_root_artifact_trust_rejects_unsafe_ancestors_before_read(self):
        def record(path):
            return types.SimpleNamespace(st_uid=0, st_mode=(stat.S_IFREG | 0o644)
                if str(path) == '/trusted/package/file' else (stat.S_IFDIR | 0o755), st_nlink=1)
        with patch.object(m.Path, 'lstat', autospec=True, side_effect=record):
            m.root_trusted_path('/trusted/package/file')
        for bad in (types.SimpleNamespace(st_uid=1000, st_mode=stat.S_IFDIR | 0o755, st_nlink=1),
                    types.SimpleNamespace(st_uid=0, st_mode=stat.S_IFDIR | 0o775, st_nlink=1),
                    types.SimpleNamespace(st_uid=0, st_mode=stat.S_IFLNK | 0o777, st_nlink=1)):
            with patch.object(m.Path, 'lstat', autospec=True,
                              side_effect=lambda path: bad if str(path) == '/trusted' else record(path)):
                with self.assertRaisesRegex(RuntimeError, 'UNTRUSTED_ROOT_ARTIFACT_PATH'):
                    m.root_trusted_path('/trusted/package/file')

    def test_artifact_trust_checks_plan_before_indirect_payload_and_excludes_owner_secret(self):
        args = Mock(plan='/root/plan.json', freeze='/root/freeze.json', image='/root/image.tar', wheel='/root/paho.whl')
        events = []
        def read(path):
            self.assertIn(('trust', args.plan), events)
            events.append(('read', path))
            return {'payload': {'path': '/root/payload.tar'}}
        with patch.object(m, 'root_trusted_path', side_effect=lambda path: events.append(('trust', str(path)))), \
             patch.object(m.gate, 'read_json', side_effect=read):
            m.linux_artifact_trust(args)
        self.assertEqual(events[-1], ('trust', '/root/payload.tar'))
        self.assertNotIn(('trust', str(m.OWNER_PASSWORD)), events)

    def test_actual_pg_probes_use_fresh_connections_and_always_rollback(self):
        class PGError(Exception):
            def __init__(self, code, primary='denied'):
                self.sqlstate = code
                self.diag = Mock(message_primary=primary)
        connections = []
        def connect(*args, **kwargs):
            connection = Mock()
            def execute(statement, parameters=()):
                if statement.startswith('UPDATE '):
                    raise PGError('P0001', 'MQTT role may lock but cannot mutate existing metadata')
                if 'iam.admin_users' in statement or statement.startswith('SET ROLE'):
                    raise PGError('42501')
                return Mock(fetchone=Mock(return_value=('fixture-gateway',)))
            connection.execute.side_effect = execute
            connections.append(connection)
            return connection
        host = object.__new__(m.LinuxHost)
        host.pg_root_secret = Mock(return_value='test-password-not-logged')
        with patch.dict(sys.modules, {'psycopg': Mock(connect=connect)}):
            host.verify_pg_permission_boundaries()
        self.assertEqual(len(connections), 9)
        for connection in connections:
            connection.rollback.assert_called_once()
            connection.close.assert_called_once()
            connection.commit.assert_not_called()

    def test_unexpected_successful_metadata_update_rolls_back_and_fails(self):
        connection = Mock()
        host = object.__new__(m.LinuxHost)
        host.pg_root_secret = Mock(return_value='test-password-not-logged')
        with patch.dict(sys.modules, {'psycopg': Mock(connect=Mock(return_value=connection))}):
            with self.assertRaisesRegex(m.InstallError, 'DATABASE_FORBIDDEN_OPERATION_SUCCEEDED'):
                host.assert_database_denied('huahai_mqtt_ingest_login', 'UPDATE iot.gateways SET gateway_id=gateway_id',
                    sqlstate='P0001', primary='MQTT role may lock but cannot mutate existing metadata')
        connection.rollback.assert_called_once()
        connection.close.assert_called_once()
        connection.commit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
