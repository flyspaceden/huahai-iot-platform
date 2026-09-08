#!/usr/bin/env python3
"""Linux adapter for reviewed, one-shot phase09 continuation. No auto-retry."""
from __future__ import annotations
import argparse
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
import marshal
import re


class LinuxAdapter:
    def __init__(self, installer, coordinator, args, freeze):
        self.m, self.r, self.args = installer, coordinator, args
        self.source = installer.BACKUP_ROOT / coordinator.SOURCE_BATCH
        self.host = installer.LinuxHost(args, freeze, installer.Journal(self.source))
        self.source_stage = self.source / 'stage'
        self.source_bootstrap = self.source / 'bootstrap-secrets'

    def read_source(self, name):
        self.m.need(name in self.r.REQUIRED_JOURNALS, 'UNAPPROVED_SOURCE_RECORD')
        self.m.root_trusted_path(self.source / name)
        return self.m.regular_bytes(self.source / name, private=True)

    def source_names(self):
        return [p.name for p in self.source.iterdir() if p.name.endswith('.json')]

    def validate_artifacts(self):
        self.host.validate_artifacts()
        self.verify_source_stage()

    def verify_source_stage(self):
        m, stage = self.m, self.source_stage
        m.need(stage.is_dir() and not stage.is_symlink(), 'SOURCE_STAGE_MISSING')
        expected = set(self.host.freeze['payload']['members'])
        allowed_dirs = set()
        for name in expected:
            allowed_dirs.update(str(p) for p in Path(name).parents if str(p) != '.')
            if name.endswith('.py'):
                allowed_dirs.add(str(Path(name).parent / '__pycache__'))
            m.root_trusted_path(stage / name)
            m.need(m.fs_record(stage / name)['sha256'] == self.host.freeze['payload']['members'][name], 'SOURCE_STAGE_DRIFT')
        for path in stage.rglob('*'):
            relative = str(path.relative_to(stage))
            info = path.lstat()
            m.need(not path.is_symlink() and info.st_uid == 0 and not info.st_mode & 0o022, 'SOURCE_STAGE_UNTRUSTED')
            if stat.S_ISDIR(info.st_mode):
                m.need(relative in allowed_dirs, 'SOURCE_STAGE_EXTRA_DIRECTORY')
            elif relative not in expected:
                m.root_trusted_path(path)
                if relative == 'mqtt-migrations.json':
                    required = {Path(name).name: self.host.freeze['payload']['members'][name] for name in m.SQL}
                    m.need(m.gate.read_json(path) == required, 'SOURCE_MIGRATION_MANIFEST_DRIFT')
                else:
                    match = re.fullmatch(r'(.+)\.' + re.escape(sys.implementation.cache_tag) + r'\.pyc', path.name)
                    m.need(path.parent.name == '__pycache__' and match is not None, 'SOURCE_STAGE_EXTRA_FILE')
                    source = path.parent.parent / (match[1] + '.py')
                    m.need(str(source.relative_to(stage)) in expected, 'SOURCE_CACHE_WITHOUT_SOURCE')
                    raw = m.regular_bytes(path)
                    m.need(raw[:4] == importlib.util.MAGIC_NUMBER and len(raw) > 16
                           and marshal.loads(raw[16:]) == compile(m.regular_bytes(source), str(source), 'exec', dont_inherit=True),
                           'SOURCE_CACHE_DRIFT')

    def verify_backup(self, record):
        for name in ('database_path', 'roles_path'):
            self.m.root_trusted_path(Path(record['backup'][name]))
        old_host = object.__new__(self.m.LinuxHost)
        old_host.journal = self.m.Journal(self.source)
        old_host.verify_backup(record['backup'])

    def snapshot(self):
        return self.host.snapshot()

    def verify_integrity(self, ownership):
        m, host = self.m, self.host
        m.need(set(ownership.get('users', {})) == set(m.OS_USERS), 'SOURCE_USER_OWNERSHIP_INCOMPLETE')
        m.need(set(ownership.get('pg_roles', {})) == {row[0] for row in m.PG_LOGINS}, 'SOURCE_ROLE_OWNERSHIP_INCOMPLETE')
        host._ownership = copy.deepcopy(ownership)
        files, directories, users, roles = {}, {}, {}, {}

        def file(path, uid=0, gid=0, mode=None):
            for parent in path.parents:
                info = parent.lstat()
                allowed = 1883 if parent == m.DATA / 'broker-data' else 0
                m.need(stat.S_ISDIR(info.st_mode) and info.st_uid == allowed and not info.st_mode & 0o022,
                       'PARTIAL_FILE_PARENT_UNTRUSTED')
            record = m.fs_record(path)
            m.need(record.get('exists') and record['uid'] == uid and record['gid'] == gid
                   and (record['mode'] == mode if mode is not None else not record['mode'] & 0o022),
                   'PARTIAL_FILE_METADATA_DRIFT')
            files[str(path)] = record

        def directory(path, names, uid=0, gid=0, mode=0o700):
            for parent in path.parents:
                info = parent.lstat()
                allowed = uid if parent in {Path('/var/lib') / name for name in m.OS_USERS} else 0
                m.need(stat.S_ISDIR(info.st_mode) and info.st_uid == allowed and not info.st_mode & 0o022,
                       'PARTIAL_DIRECTORY_PARENT_UNTRUSTED')
            info = path.lstat()
            m.need(stat.S_ISDIR(info.st_mode) and info.st_uid == uid and info.st_gid == gid
                   and stat.S_IMODE(info.st_mode) == mode
                   and {p.name for p in path.iterdir()} == set(names), 'PARTIAL_DIRECTORY_DRIFT')
            directories[str(path)] = {'uid': uid, 'gid': gid, 'mode': mode, 'names': sorted(names)}

        for name, expected in host.freeze['payload']['members'].items():
            m.need(m.fs_record(self.source_stage / name).get('sha256') == expected, 'SOURCE_STAGE_DRIFT')
        for name in m.CODE:
            m.need(m.fs_record(m.APP / name).get('sha256') == host.freeze['payload']['members'][name], 'PARTIAL_CODE_DRIFT')
        for name, expected in host.freeze['protected'].items():
            if name != 'src/huahai_iot_admin/api.py':
                m.need(m.fs_record(m.APP / name).get('sha256') == expected, 'PROTECTED_CODE_DRIFT')
        for name, expected in ownership['users'].items():
            account = m.pwd.getpwnam(name)
            m.need((account.pw_uid, account.pw_gid, account.pw_gecos) ==
                   (expected['uid'], expected['gid'], expected['gecos'])
                   and account.pw_gecos == 'huahai-mqtt-step1-' + self.r.SOURCE_BATCH
                   and account.pw_shell == '/usr/sbin/nologin'
                   and account.pw_dir == '/var/lib/' + name
                   and os.getgrouplist(name, account.pw_gid) == [account.pw_gid], 'SOURCE_USER_DRIFT')
            users[name] = expected
            directory(Path('/var/lib') / name, ['secrets'], account.pw_uid, account.pw_gid)
            directory(Path('/var/lib') / name / 'secrets', [], account.pw_uid, account.pw_gid)
        with host.connection(readonly=True) as connection:
            for name, expected in ownership['pg_roles'].items():
                row = connection.execute("SELECT oid,shobj_description(oid,'pg_authid') FROM pg_roles WHERE rolname=%s", (name,)).fetchone()
                m.need(row == (expected['oid'], expected['comment'])
                       and expected['comment'] == 'huahai-mqtt-step1-' + self.r.SOURCE_BATCH, 'SOURCE_PG_ROLE_DRIFT')
                roles[name] = expected
            markers = connection.execute("SELECT migration_key,contract_checksum,status FROM iam.schema_migrations WHERE migration_key LIKE 'mqtt%' ORDER BY 1").fetchall()
            expected = [('mqtt_' + Path(name).stem, host.freeze['payload']['members'][name], 'APPLIED') for name in m.SQL]
            m.need(markers == expected, 'SOURCE_MIGRATIONS_DRIFT')
        host.verify_pg_logins()
        host.verify_pg_permission_boundaries()
        m.need(host.pending_mqtt_count() == 0, 'SOURCE_PENDING_MQTT')
        m.need(host.ports_free(), 'SOURCE_MQTT_PORT_IN_USE')
        host.verify_existing_paho()
        for unit in m.UNITS:
            m.need(not m.fs_record(Path('/etc/systemd/system') / Path(unit).name)['exists'], 'SOURCE_MQTT_UNIT_PRESENT')
            state = m.run(['systemctl', 'is-active', Path(unit).name], allowed=(0, 3, 4)).strip()
            m.need(state in (b'inactive', b'unknown'), 'SOURCE_MQTT_UNIT_NOT_INACTIVE')
        for unit in ('huahai-iot', 'huahai-iot-admin'):
            m.need(m.run(['systemctl', 'is-active', unit]).strip() == b'active', 'ORIGINAL_SERVICE_NOT_ACTIVE')
        host.readyz(8080)
        host.readyz(8081)
        secret_names = [name + '.password' for name in ('bootstrap', 'ingest', 'provision', 'expiry', 'pg-ingest', 'pg-provisioner')]
        directory(self.source_bootstrap, secret_names + ['TEST_ONLY-ca.key', 'server.csr', 'server.ext'])
        for name in secret_names + ['TEST_ONLY-ca.key']:
            file(self.source_bootstrap / name, mode=0o400)
        for name in ('server.csr', 'server.ext'):
            file(self.source_bootstrap / name, mode=0o600)
        local = m.DATA / 'certificates/local'
        directory(m.DATA, ['broker-data', 'certificates'], mode=0o755)
        directory(m.DATA / 'certificates', ['local'], gid=1883, mode=0o750)
        directory(local, ['ca.crt', 'server.crt', 'server.key'], gid=1883, mode=0o750)
        directory(m.DATA / 'broker-data', ['dynamic-security.json'], 1883, 1883)
        file(m.DATA / 'broker-data/dynamic-security.json', 1883, 1883, 0o600)
        file(local / 'server.key', 1883, 1883, 0o400)
        for name in ('ca.crt', 'server.crt'):
            file(local / name, mode=0o644)
        directory(m.ETC, ['TEST_ONLY-ca.crt', 'compose.step1.yaml', 'mosquitto-step1.conf'], mode=0o755)
        for name in ('TEST_ONLY-ca.crt', 'compose.step1.yaml', 'mosquitto-step1.conf'):
            file(m.ETC / name, mode=0o644)
        file(self.source / 'private-credentials-export.json', mode=0o400)
        m.need(m.regular_bytes(m.ETC / 'TEST_ONLY-ca.crt') == m.regular_bytes(local / 'ca.crt'), 'CA_COPY_DRIFT')
        m.run(['openssl', 'verify', '-CAfile', local / 'ca.crt', '-verify_hostname', 'localhost', local / 'server.crt'])
        for key, cert in ((local / 'server.key', local / 'server.crt'),
                          (self.source_bootstrap / 'TEST_ONLY-ca.key', local / 'ca.crt')):
            m.need(m.run(['openssl', 'pkey', '-in', key, '-pubout']) ==
                   m.run(['openssl', 'x509', '-in', cert, '-pubkey', '-noout']), 'CERT_KEY_MISMATCH')
        host.verify_broker_files_before_create()
        return {'files': files, 'directories': directories, 'users': users, 'roles': roles,
                'markers': [list(row) for row in markers]}

    def inspect_container(self):
        return json.loads(self.m.run(['docker', 'inspect', self.r.CONTAINER]))[0]

    def verify_broker(self, *, running):
        self.host.verify_broker(running=running)

    def adopt(self, attempt, record, ownership, proof):
        m = self.m
        journal = m.Journal(m.BACKUP_ROOT / attempt)
        journal.create()
        journal.write_new('source-reference.json', proof)
        m.write_file(journal.directory / 'backup-state.json', self.read_source('backup-state.json'))
        m.write_file(journal.directory / 'source-ownership.json', self.read_source('ownership.json'))
        m.write_file(journal.directory / 'private-credentials-export.json',
                     self.read_source('private-credentials-export.json'), 0o400)
        self.host.journal = journal
        self.host.stage = self.source_stage
        self.host.bootstrap = self.source_bootstrap
        self.host._ownership = copy.deepcopy(ownership)
        self.host.save_ownership()
        journal.write_new('adoption-verified.json', proof)

    def write(self, name, value):
        return self.host.journal.write_new(name, value)

    def start_exact(self, container_id):
        self.m.need(container_id == self.r.CONTAINER, 'UNAPPROVED_START_CONTAINER')
        info = self.inspect_container()
        self.m.need(info['Id'] == container_id and info['State']['Status'] == 'created'
                    and not info['State']['Running'], 'CONTAINER_CHANGED_BEFORE_START')
        self.host.verify_broker(running=False)
        self.m.run(['docker', 'start', container_id])

    def perform(self, step, batch):
        self.m.need(step in self.r.STEPS[10:] and batch == self.r.SOURCE_BATCH, 'UNAPPROVED_RESUME_STEP')
        self.validate_artifacts()
        getattr(self.host, step)()

    def rollback(self, record):
        # Safety stop does not depend on backup readability. Restore does.
        self.host.stop_new_ingress_and_control(self.r.SOURCE_BATCH)
        self.host.stop_existing_worker()
        self.verify_backup(record)
        driver = self.m.Driver(self.host, self.host.journal, self.r.SOURCE_BATCH, self.args.approved_freeze_sha256)
        return driver._rollback(record)


def load_coordinator(path, expected):
    # Self and sibling root trust before code import; independent SHA supplied by operator.
    for target in (Path(__file__).absolute(), path):
        for component in (*reversed(target.parents), target):
            info = component.lstat()
            if info.st_uid != 0 or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
                raise RuntimeError('UNTRUSTED_RESUME_PATH')
        if not stat.S_ISREG(target.lstat().st_mode) or target.lstat().st_nlink != 1:
            raise RuntimeError('UNTRUSTED_RESUME_FILE')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise RuntimeError('COORDINATOR_SHA_MISMATCH')
    spec = importlib.util.spec_from_file_location('mqtt_resume09', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('collect', 'inspect', 'resume'))
    for name in ('manifest', 'manifest-sha256', 'coordinator-sha256', 'attempt', 'freeze', 'freeze-sha256', 'plan', 'image', 'wheel'):
        parser.add_argument('--' + name, required=True)
    args = parser.parse_args()
    m = r = None
    try:
        if sys.platform != 'linux' or os.geteuid() != 0:
            raise RuntimeError('LINUX_ROOT_REQUIRED')
        os.umask(0o077)
        # Helpers execute from the preserved source stage; never add pyc there.
        sys.dont_write_bytecode = True
        r = load_coordinator(Path(__file__).absolute().parent / 'mqtt_resume09.py', args.coordinator_sha256)
        m, manifest = r.load_installer(Path(args.manifest), args.manifest_sha256)
        host_args = argparse.Namespace(batch=r.SOURCE_BATCH, freeze=Path(args.freeze),
            approved_freeze_sha256=args.freeze_sha256, plan=Path(args.plan), image=Path(args.image),
            wheel=Path(args.wheel), owner_dsn=m.OWNER_DSN, owner_password_file=m.OWNER_PASSWORD,
            expected_database='huahai_iot', recovery_manifest=None, reviewed_recovery_sha256=None)
        m.linux_artifact_trust(host_args)
        freeze = m.validate_freeze(host_args.freeze, args.freeze_sha256, m.gate.read_json(host_args.plan), host_args.image, host_args.wheel)
        adapter = LinuxAdapter(m, r, host_args, freeze)
        with m.exclusive_lock('/run/lock/huahai-mqtt-step1.lock'):
            raw = r.trusted_bytes(Path(args.manifest))
            if args.phase == 'collect':
                # Evidence only: never creates an attempt or starts a service.
                # These hashes must be reviewed and pinned before inspect/resume.
                adapter.validate_artifacts()
                m.need(set(adapter.source_names()) == r.REQUIRED_JOURNALS, 'UNREVIEWED_SOURCE_JOURNAL')
                records = {}
                for name, expected in manifest['journal_sha256'].items():
                    value = adapter.read_source(name)
                    m.need(r.digest(value) == expected, 'SOURCE_JOURNAL_DRIFT')
                    records[name] = r.parse(value)
                adapter.verify_backup(records['backup-state.json'])
                integrity = adapter.verify_integrity(records['ownership.json'])
                result = {'status': 'RESUME09_EVIDENCE_COLLECTED', 'installed': False,
                          'snapshot_sha256': r.digest(r.canonical(adapter.snapshot())),
                          'integrity_sha256': r.digest(r.canonical(integrity))}
            elif args.phase == 'inspect':
                r.inspect(adapter, raw, args.manifest_sha256, args.attempt)
                result = {'status': 'RESUME09_INSPECT_VERIFIED', 'installed': False}
            else:
                result = r.resume(adapter, raw, args.manifest_sha256, args.attempt)
        print(json.dumps(result))
    except BaseException as error:
        code = 'RESUME09_FAILED_CHECK_PRIVATE_JOURNAL'
        if ((m is not None and isinstance(error, m.InstallError))
                or (r is not None and isinstance(error, r.ResumeError))):
            if re.fullmatch(r'[A-Z][A-Z0-9_]{0,127}', str(error)):
                code = str(error)
        print(json.dumps({'status': 'FAILED', 'reason': code}))
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
