#!/usr/bin/env python3
"""One incident only: restore an already-bootstrapped, rolled-back MQTT runtime.

Never calls useradd/usermod, pip, image load/create, migrations or bootstrap.
collect/inspect are read-only; restore needs an independently reviewed state SHA.
Only aggregate state hashes leave this program, never individual secret hashes.
"""
from __future__ import annotations
import argparse
import copy
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import stat
import sys
from types import SimpleNamespace
from contextlib import contextmanager
import signal

SOURCE = '20260908T200713Z-84607fa9'
FAILED = '20260908T232916Z-90cc196a'
BACKUP_SHA = '4db813192733f5be0bebd32a26582f2212d5d08e3ece3818532f2131406e03f6'
TOOLS = Path('/root/huahai-mqtt-resume09-775961f')
ARTIFACTS = Path('/root/huahai-mqtt-recovery-740db80')
FREEZE_SHA = '93315d1e2c2973f0609143fb1cd55974e96a2467d48e5a2d320b9a6646081cce'
DEPS = {
    'mqtt_step1_install': '220230a8f016e503a968114bb03ee81b5f32b4b27ff1cd10f89b7f9343f12b5e',
    'mqtt_step1_gate': 'e2131f0524be3834dc6204094efd11939c4288c71c0921be6ecbc6ebaad9c7cb',
    'mqtt_image_identity': 'c1fa73e6d93efe33b4d870aa36571f20f09d5251ace41f4e0e1a13df64fd5b26',
    'mqtt_step1_recovery': 'c6c1d4c76ceb78ac0a0c9b51d1ddbbfe12995c76f96a76aa488b76e221dd71b3',
}
CONTAINER = '6e559155a21db0b25605f81166af1322bf1b12ac9f4760fc55b063fc66651e93'
VOLUME = '5e1836cc08318f48e3a451525b7fdac7f53c0ce8d2810631493860c3ae007bc6'
IMAGE = 'sha256:fea15f5ae5618af61bdc660d0b498b51012ee11c55272bcf47a52494d7730273'
USERS = {'huahai-mqtt-ingest': 995, 'huahai-mqtt-provisioner': 994}
ROLES = {'huahai_mqtt_ingest_login': (21267, 'huahai_mqtt'),
         'huahai_mqtt_provisioner_login': (21269, 'huahai_mqtt_provisioner')}
SECRETS = (('pg-ingest', 'huahai-mqtt-ingest', 'postgres.password'),
           ('ingest', 'huahai-mqtt-ingest', 'broker.password'),
           ('pg-provisioner', 'huahai-mqtt-provisioner', 'postgres.password'),
           ('provision', 'huahai-mqtt-provisioner', 'broker-provision.password'),
           ('expiry', 'huahai-mqtt-provisioner', 'broker-expiry.password'))
STEPS = ('restore_secret_access', 'enable_pg', 'install_code', 'install_units',
         'add_flag', 'verify_user_access', 'start_broker', 'restart_original',
         'start_workers', 'final_verify')
SERVICE_UNITS = frozenset({'huahai-mqtt-ingest.service', 'huahai-mqtt-provision.service', 'huahai-mqtt-expiry.service'})
TIMER_UNITS = frozenset({'huahai-mqtt-provision.timer', 'huahai-mqtt-expiry.timer'})


class IncidentError(RuntimeError):
    pass


def need(ok, code):
    if not ok:
        raise IncidentError(code)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


@contextmanager
def soft_deadline(seconds, code):
    """Best-effort Python deadline; dispatcher retains the independent hard cap."""
    previous = signal.getsignal(signal.SIGALRM)
    def expired(signum, frame):
        raise IncidentError(code)
    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def stopped_unit_state(raw, name):
    need(name in SERVICE_UNITS | TIMER_UNITS, 'UNAPPROVED_MQTT_UNIT')
    try:
        lines = raw.decode('utf-8').splitlines()
    except (AttributeError, UnicodeError):
        raise IncidentError('MQTT_UNIT_QUERY_INVALID') from None
    values = {}
    for line in lines:
        if not line:
            continue
        key, separator, value = line.partition('=')
        need(separator and key not in values, 'MQTT_UNIT_QUERY_INVALID')
        values[key] = value
    required = {'LoadState', 'ActiveState'} | ({'MainPID'} if name in SERVICE_UNITS else set())
    need(set(values) == required, 'MQTT_UNIT_QUERY_INCOMPLETE')
    need(values['LoadState'] in ('not-found', 'loaded')
         and values['ActiveState'] in ('inactive', 'failed')
         and (name in TIMER_UNITS or values['MainPID'] == '0'),
         'MQTT_UNIT_NOT_STOPPED')
    return values


def verify_stopped_unit(run, name):
    need(name in SERVICE_UNITS | TIMER_UNITS, 'UNAPPROVED_MQTT_UNIT')
    argv = ['systemctl', 'show', name, '-p', 'LoadState', '-p', 'ActiveState']
    if name in SERVICE_UNITS:
        argv += ['-p', 'MainPID']
    return stopped_unit_state(run(argv, allowed=(0, 1)), name)


def trusted(path):
    path = Path(path)
    for parent in path.parents:
        s = parent.lstat()
        need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022, 'UNTRUSTED_PARENT')
    s = path.lstat()
    need(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and s.st_nlink == 1
         and not s.st_mode & 0o022 and s.st_size < 2**20, 'UNTRUSTED_FILE')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        raw = f.read(2**20)
        need(len(raw) == s.st_size and os.fstat(f.fileno()).st_ino == s.st_ino, 'READ_DRIFT')
        return raw


def load_installer():
    need(sys.platform == 'linux' and os.geteuid() == 0, 'LINUX_ROOT_REQUIRED')
    trusted(Path(__file__).absolute())
    for name, checksum in DEPS.items():
        need(name not in sys.modules and sha(trusted(TOOLS / (name + '.py'))) == checksum, 'DEPENDENCY_DRIFT')
    sys.path.insert(0, str(TOOLS))
    return importlib.import_module('mqtt_step1_install')


def expected_envs():
    common = 'HUAI_ENV=test\nHUAI_STORAGE_BACKEND=database\nHUAI_ALLOW_TEST_SOURCE=true\nHUAI_MQTT_ENABLED=true\nHUAI_MQTT_HOST=localhost\nHUAI_MQTT_PORT=18883\nHUAI_MQTT_CA_FILE=/etc/huahai-mqtt/TEST_ONLY-ca.crt\n'
    ingest = common + 'HUAI_POSTGRES_DSN="host=127.0.0.1 port=5432 dbname=huahai_iot user=huahai_mqtt_ingest_login"\nHUAI_POSTGRES_PASSWORD_FILE=/var/lib/huahai-mqtt-ingest/secrets/postgres.password\nHUAI_MQTT_INGEST_USERNAME=huahai-mqtt-ingest\nHUAI_MQTT_INGEST_CLIENT_ID=huahai-mqtt-ingest\nHUAI_MQTT_INGEST_PASSWORD_FILE=/var/lib/huahai-mqtt-ingest/secrets/broker.password\n'
    result = {'ingest.env': ingest.encode()}
    for suffix, name in (('provision', 'approval-provisioner.env'), ('expiry', 'provisioner.env')):
        value = common + 'HUAI_MQTT_PROVISIONER_DSN="host=127.0.0.1 port=5432 dbname=huahai_iot user=huahai_mqtt_provisioner_login"\nHUAI_MQTT_PROVISIONER_PASSWORD_FILE=/var/lib/huahai-mqtt-provisioner/secrets/postgres.password\n'
        value += 'HUAI_MQTT_CONTROL_USERNAME=huahai-mqtt-' + suffix + '\nHUAI_MQTT_CONTROL_CLIENT_ID=huahai-mqtt-' + suffix + '\nHUAI_MQTT_CONTROL_PASSWORD_FILE=/var/lib/huahai-mqtt-provisioner/secrets/broker-' + suffix + '.password\n'
        result[name] = value.encode()
    return result


def validate_failure(records, installer_steps):
    expected = {f'{i:02d}-{s}.json' for i in range(9, 17) for s in ('started', 'verified')}
    expected |= {'17-started.json', 'failure-stage.json', 'apply-failed.json', 'adoption-verified.json',
                 'backup-state.json', 'ownership.json', 'private-credentials-export.json',
                 'source-ownership.json', 'source-reference.json'}
    need(set(records) == expected, 'UNREVIEWED_FAILED_JOURNAL')
    for i in range(9, 17):
        for suffix in ('started', 'verified'):
            need(records[f'{i:02d}-{suffix}.json'] == {'step': installer_steps[i]}, 'FAILED_STEP_DRIFT')
    need(records['17-started.json'] == {'step': installer_steps[17]}, 'FAILED_STEP_DRIFT')
    need(records['failure-stage.json'] == {'step': installer_steps[17], 'code': 'SUBPROCESS_FAILED'}, 'FAILURE_DRIFT')
    need(records['apply-failed.json'] == {'status': 'ROLLED_BACK_CODE_ONLY', 'database': 'PRESERVED',
         'broker_data': 'PRESERVED', 'credentials': 'ROOT_ONLY_PRESERVED'}, 'ROLLBACK_NOT_COMPLETE')
    adoption = records['adoption-verified.json']
    need(adoption.get('attempt') == FAILED and adoption.get('source_batch') == SOURCE
         and adoption.get('container_id') == CONTAINER and adoption.get('log_volume') == VOLUME
         and adoption.get('manifest_sha256') == '3557ec8b8b80e8571ad1856f1668ad390b1b08f3e883790e1b33dcf5c4fbbe21'
         and adoption.get('source_ownership_sha256') == 'ce5da79746d650a0bb380333e958ccb7cf9bee9e701b9c6df44c8469f0c15398'
         and records['source-reference.json'] == adoption, 'ADOPTION_DRIFT')


def validate_dynsec(doc):
    services = {'huahai-mqtt-ingest', 'huahai-mqtt-provision', 'huahai-mqtt-expiry'}
    clients = doc.get('clients', [])
    need(isinstance(clients, list) and all(isinstance(x, dict) for x in clients), 'DYNSEC_CLIENTS_INVALID')
    by_name = {x.get('username'): x for x in clients}
    need(len(clients) == 4 and set(by_name) == services | {'huahai-mqtt-bootstrap'}
         and by_name['huahai-mqtt-bootstrap'].get('disabled') is True and not doc.get('groups', []), 'DYNSEC_IDENTITIES_DRIFT')
    for name in services:
        c = by_name[name]
        need(c.get('clientid') == name and not c.get('groups', []) and not c.get('disabled', False)
             and c.get('roles') in ([{'rolename': name}], [{'rolename': name, 'priority': 0}]), 'DYNSEC_SERVICE_DRIFT')
    defaults = doc.get('defaultACLAccess')
    need(isinstance(defaults, dict) and defaults == {k: False for k in ('publishClientSend', 'publishClientReceive', 'subscribe', 'unsubscribe')}
         and all(value is False for value in defaults.values()), 'DYNSEC_DEFAULTS_DRIFT')
    roles = doc.get('roles', [])
    need(isinstance(roles, list) and all(isinstance(x, dict) for x in roles), 'DYNSEC_ROLES_INVALID')
    mapped = {x.get('rolename'): x for x in roles}
    need(len(roles) == 4 and set(mapped) == services | {'admin'}, 'DYNSEC_ROLES_DRIFT')
    control = '$CONTROL/dynamic-security/v1'
    for name in services:
        expected = [('subscribePattern', 'huahai/v1/devices/+/telemetry'), ('publishClientReceive', 'huahai/v1/devices/+/telemetry'), ('publishClientSend', 'huahai/v1/devices/+/receipts')] if name == 'huahai-mqtt-ingest' else [('publishClientSend', control), ('subscribeLiteral', control + '/response'), ('publishClientReceive', control + '/response')]
        acls = mapped[name].get('acls', [])
        need(len(acls) == 3 and all(set(x) <= {'acltype', 'topic', 'allow', 'priority'} and x.get('allow') is True
             and type(x.get('priority', 0)) is int and x.get('priority', 0) == 0 for x in acls), 'DYNSEC_ACL_DRIFT')
        need(sorted((x.get('acltype'), x.get('topic')) for x in acls) == sorted(expected), 'DYNSEC_ACL_DRIFT')


class RuntimeRepair:
    def __init__(self, m):
        self.m = m
        self.source = m.BACKUP_ROOT / SOURCE
        self.failed = m.BACKUP_ROOT / FAILED
        args = SimpleNamespace(batch=SOURCE, freeze=TOOLS / 'installer-freeze.json',
            approved_freeze_sha256=FREEZE_SHA, plan=TOOLS / 'plan.json',
            image=ARTIFACTS / 'mosquitto-amd64.tar', wheel=ARTIFACTS / 'paho_mqtt-2.1.0-py3-none-any.whl',
            owner_dsn=m.OWNER_DSN, owner_password_file=m.OWNER_PASSWORD, expected_database='huahai_iot',
            recovery_manifest=None, reviewed_recovery_sha256=None)
        m.linux_artifact_trust(args)
        self.freeze = m.validate_freeze(args.freeze, FREEZE_SHA, m.gate.read_json(args.plan), args.image, args.wheel)
        self.host = m.LinuxHost(args, self.freeze, m.Journal(self.source))
        self.backup_raw = trusted(self.source / 'backup-state.json')
        need(sha(self.backup_raw) == BACKUP_SHA, 'SOURCE_BACKUP_DRIFT')
        self.backup = json.loads(self.backup_raw)
        need(self.backup['batch'] == SOURCE and self.backup['status'] == 'BACKUP_VERIFIED'
             and self.backup['freeze_sha'] == '870cfff2c15e1e500f50cd6141f845b125167bc1b070e2af9d49a151ef92a181', 'SOURCE_BACKUP_CONTEXT')

    def verify_backup(self):
        old = object.__new__(self.m.LinuxHost)
        old.journal = self.m.Journal(self.source)
        old.verify_backup(self.backup['backup'])

    def secret_state(self):
        """Returns private hash records in memory only; accepts exact root OR service ownership."""
        result = {}
        for path in (Path('/'), Path('/var'), Path('/var/lib')):
            s = path.lstat()
            need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022, 'SECRET_PARENT_DRIFT')
        for user, uid in USERS.items():
            root = Path('/var/lib') / user
            s = root.lstat()
            need(stat.S_ISDIR(s.st_mode) and s.st_uid == uid and s.st_gid == uid
                 and stat.S_IMODE(s.st_mode) == 0o700, 'SERVICE_HOME_DRIFT')
            directory = root / 'secrets'
            s = directory.lstat()
            names = {name for _, u, name in SECRETS if u == user}
            need(stat.S_ISDIR(s.st_mode) and (s.st_uid, s.st_gid) in ((0, 0), (uid, uid))
                 and stat.S_IMODE(s.st_mode) == 0o700 and {p.name for p in directory.iterdir()} == names,
                 'SECRET_DIRECTORY_DRIFT')
            result[str(directory)] = {'uid': s.st_uid, 'gid': s.st_gid, 'mode': stat.S_IMODE(s.st_mode),
                                      'dev': s.st_dev, 'ino': s.st_ino}
        for original, user, name in SECRETS:
            uid = USERS[user]
            path = Path('/var/lib') / user / 'secrets' / name
            s = path.lstat()
            need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and (s.st_uid, s.st_gid) in ((0, 0), (uid, uid))
                 and stat.S_IMODE(s.st_mode) == 0o400, 'SECRET_FILE_DRIFT')
            raw = self.m.regular_bytes(path, maximum=1024)
            origin = self.source / 'bootstrap-secrets' / (original + '.password')
            need(stat.S_IMODE(origin.lstat().st_mode) == 0o400, 'BOOTSTRAP_MODE_DRIFT')
            bootstrap = trusted(origin)
            need(raw == bootstrap and len(raw) == 65, 'SECRET_CONTENT_DRIFT')
            result[str(path)] = {'uid': s.st_uid, 'gid': s.st_gid, 'mode': 0o400,
                                'dev': s.st_dev, 'ino': s.st_ino, 'sha256': sha(raw)}
        return result

    def secret_modes(self, rootize=False):
        before = self.secret_state()
        for original, user, name in SECRETS:
            path = Path('/var/lib') / user / 'secrets' / name
            expected = before[str(path)]
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                s = os.fstat(fd)
                need((s.st_dev, s.st_ino) == (expected['dev'], expected['ino'])
                     and sha(os.read(fd, 1025)) == expected['sha256'], 'SECRET_CHANGED_BEFORE_CHOWN')
                uid = 0 if rootize else USERS[user]
                os.fchown(fd, uid, uid)
                os.fchmod(fd, 0o400)
            finally:
                os.close(fd)
        for user, uid in USERS.items():
            path = Path('/var/lib') / user / 'secrets'
            s = path.lstat()
            need((s.st_dev, s.st_ino) == (before[str(path)]['dev'], before[str(path)]['ino']), 'SECRET_DIRECTORY_CHANGED')
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                current = os.fstat(fd)
                need((current.st_dev, current.st_ino) == (s.st_dev, s.st_ino), 'OPEN_SECRET_DIRECTORY_CHANGED')
                owner = 0 if rootize else uid
                os.fchown(fd, owner, owner)
                os.fchmod(fd, 0o700)
            finally:
                os.close(fd)
        after = self.secret_state()
        for user, uid in USERS.items():
            owner = 0 if rootize else uid
            directory = Path('/var/lib') / user / 'secrets'
            for path in (directory, *(directory / n for _, u, n in SECRETS if u == user)):
                need((after[str(path)]['uid'], after[str(path)]['gid']) == (owner, owner), 'SECRET_OWNER_RESTORE_FAILED')

    def pg_state(self, login):
        result = {}
        with self.host.connection(readonly=True) as c:
            for name in ROLES:
                result[name] = list(self.checked_pg_role(c, name, login))
        return result

    @staticmethod
    def checked_pg_role(connection, name, login):
        oid, membership = ROLES[name]
        row = connection.execute("SELECT oid,shobj_description(oid,'pg_authid'),rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls,rolinherit FROM pg_roles WHERE rolname=%s", (name,)).fetchone()
        need(row == (oid, 'huahai-mqtt-step1-' + SOURCE, login, False, False, False, False, False, True), 'PG_ROLE_DRIFT')
        groups = connection.execute('SELECT r.rolname,a.admin_option FROM pg_auth_members a JOIN pg_roles r ON r.oid=a.roleid WHERE a.member=%s ORDER BY 1', (oid,)).fetchall()
        need(groups == [(membership, False)], 'PG_MEMBERSHIP_DRIFT')
        return row

    def set_pg_login(self, enabled):
        from psycopg import sql
        with self.host.connection() as c:
            # Check BOTH roles before executing any LOGIN; checks and changes
            # share one transaction. NOLOGIN remains a fail-safe identity-only
            # operation even if privilege attributes have drifted.
            for name, (oid, _) in ROLES.items():
                if enabled:
                    self.checked_pg_role(c, name, False)
                else:
                    row = c.execute("SELECT oid,shobj_description(oid,'pg_authid') FROM pg_roles WHERE rolname=%s", (name,)).fetchone()
                    need(row == (oid, 'huahai-mqtt-step1-' + SOURCE), 'PG_OWNERSHIP_DRIFT')
            for name in ROLES:
                c.execute(sql.SQL('ALTER ROLE {} ' + ('LOGIN' if enabled else 'NOLOGIN')).format(sql.Identifier(name)))
            for name, (oid, _) in ROLES.items():
                row = c.execute("SELECT oid,shobj_description(oid,'pg_authid'),rolcanlogin FROM pg_roles WHERE rolname=%s", (name,)).fetchone()
                need(row == (oid, 'huahai-mqtt-step1-' + SOURCE, enabled), 'PG_LOGIN_CHANGE_FAILED')

    def library_access(self):
        self.host.verify_existing_paho()
        for user, uid in USERS.items():
            code = f'import os; assert os.getuid()=={uid}; import paho.mqtt.client; import psycopg; print("IMPORT_OK")'
            need(self.m.run(['runuser', '-u', user, '--', self.m.PYTHON, '-I', '-B', '-c', code]).strip() == b'IMPORT_OK', 'LIBRARY_ACCESS_FAILED')

    def inspect_state(self):
        m, h = self.m, self.host
        h.validate_artifacts()
        self.verify_backup()
        raw = {p.name: trusted(p) for p in self.failed.glob('*.json')}
        need(stat.S_IMODE((self.failed / 'private-credentials-export.json').lstat().st_mode) == 0o400
             and raw['private-credentials-export.json'] == trusted(self.source / 'private-credentials-export.json'), 'EXPORT_DRIFT')
        records = {name: json.loads(value) for name, value in raw.items()}
        validate_failure(records, m.STEPS)
        need(sha(raw['backup-state.json']) == BACKUP_SHA, 'FAILED_BACKUP_DRIFT')
        o = records['ownership.json']
        need(set(o) == {'batch', 'users', 'pg_roles', 'runtime_image_id', 'container_id', 'log_volume'}
             and o['batch'] == SOURCE and o['container_id'] == CONTAINER and o['log_volume'] == VOLUME
             and o['runtime_image_id'] == IMAGE and set(o['users']) == set(USERS)
             and set(o['pg_roles']) == set(ROLES), 'OWNERSHIP_DRIFT')
        for user, uid in USERS.items():
            account = m.pwd.getpwnam(user)
            need(o['users'][user] == {'uid': uid, 'gid': uid, 'gecos': 'huahai-mqtt-step1-' + SOURCE}
                 and (account.pw_uid, account.pw_gid, account.pw_gecos, account.pw_dir, account.pw_shell) ==
                 (uid, uid, 'huahai-mqtt-step1-' + SOURCE, '/var/lib/' + user, '/usr/sbin/nologin')
                 and os.getgrouplist(user, uid) == [uid], 'OS_IDENTITY_DRIFT')
        for name, (oid, _) in ROLES.items():
            need(o['pg_roles'][name] == {'oid': oid, 'comment': 'huahai-mqtt-step1-' + SOURCE}, 'ROLE_OWNERSHIP_DRIFT')
        h._ownership = copy.deepcopy(o)
        for name, expected in self.freeze['payload']['members'].items():
            m.root_trusted_path(h.stage / name)
            need(sha(m.regular_bytes(h.stage / name)) == expected, 'SOURCE_PAYLOAD_DRIFT')
        snapshot = h.snapshot()
        for name in m.CODE + ('deploy/.env',):
            old = self.backup['backup']['files'][name]
            need(snapshot['files'][name] == {k: v for k, v in old.items() if k != 'backup'}, 'OLD_CODE_OR_ENV_DRIFT')
        for name, expected in self.freeze['protected'].items():
            if name not in m.CODE:
                need(snapshot['files'][name]['sha256'] == expected, 'PROTECTED_CODE_DRIFT')
        need(snapshot['admin_env'] == self.backup['backup']['admin_env']
             and snapshot['admin_unit'] == self.backup['backup']['admin_unit']
             and snapshot['worker_unit'] == self.backup['baseline']['worker_unit'], 'ORIGINAL_CONFIGURATION_DRIFT')
        for name, record in snapshot['units'].items():
            need(record == {'exists': False}, 'MQTT_UNIT_PRESENT')
            verify_stopped_unit(m.run, name)
        need(snapshot['worker_active'] == snapshot['admin_active'] == 'active' and h.ports_free(), 'SERVICE_OR_PORT_DRIFT')
        h.readyz(8080); h.readyz(8081)
        envs = expected_envs()
        need({p.name for p in m.ETC.iterdir()} == set(envs) | {'TEST_ONLY-ca.crt', 'compose.step1.yaml', 'mosquitto-step1.conf'}, 'ETC_MEMBERS_DRIFT')
        for name, value in envs.items():
            need(m.regular_bytes(m.ETC / name, private=True) == value, 'SERVICE_ENV_DRIFT')
        need(snapshot['database']['markers'] == [[('mqtt_' + Path(name).stem), self.freeze['payload']['members'][name], 'APPLIED'] for name in m.SQL], 'MIGRATION_DRIFT')
        need(h.pending_mqtt_count() == 0, 'PENDING_MQTT')
        pg = self.pg_state(False)
        secrets = self.secret_state()
        self.library_access()
        i = json.loads(m.run(['docker', 'inspect', CONTAINER]))[0]
        need(i['Id'] == CONTAINER and i['State']['Status'] == 'exited' and not i['State']['Running']
             and i['State']['Pid'] == 0 and i['State']['StartedAt'] == '2026-09-08T23:38:00.916862532Z'
             and i['State']['FinishedAt'] == '2026-09-08T23:38:09.576748946Z', 'BROKER_STATE_DRIFT')
        h.verify_broker(running=False)
        h.verify_broker_files_before_create()  # content check only, no create
        private = {}
        for path in [h.bootstrap / (n + '.password') for n in ('bootstrap', 'ingest', 'provision', 'expiry', 'pg-ingest', 'pg-provisioner')]:
            need(stat.S_IMODE(path.lstat().st_mode) == 0o400, 'BOOTSTRAP_MODE_DRIFT')
            private[str(path)] = sha(trusted(path))
        for path in (m.DATA / 'broker-data/dynamic-security.json', m.DATA / 'certificates/local/server.key',
                     m.DATA / 'certificates/local/server.crt', m.DATA / 'certificates/local/ca.crt', m.ETC / 'TEST_ONLY-ca.crt'):
            value = m.fs_record(path)
            uid, mode = (1883, 0o600) if path.name == 'dynamic-security.json' else (1883, 0o400) if path.name == 'server.key' else (0, 0o644)
            need(value['uid'] == value['gid'] == uid and value['mode'] == mode, 'TLS_OR_DYNSEC_METADATA_DRIFT')
            private[str(path)] = value
        need(m.regular_bytes(m.ETC / 'TEST_ONLY-ca.crt') == m.regular_bytes(m.DATA / 'certificates/local/ca.crt'), 'CA_DRIFT')
        validate_dynsec(json.loads(m.regular_bytes(m.DATA / 'broker-data/dynamic-security.json')))
        m.run(['openssl', 'verify', '-CAfile', m.DATA / 'certificates/local/ca.crt', '-verify_hostname', 'localhost', m.DATA / 'certificates/local/server.crt'])
        need(m.run(['openssl', 'pkey', '-in', m.DATA / 'certificates/local/server.key', '-pubout']) ==
             m.run(['openssl', 'x509', '-in', m.DATA / 'certificates/local/server.crt', '-pubkey', '-noout']), 'SERVER_KEY_CERT_MISMATCH')
        self.ownership = o
        return {'source': SOURCE, 'failed': FAILED, 'backup': BACKUP_SHA, 'journal_sha256': {n: sha(v) for n, v in raw.items()},
                'snapshot': snapshot, 'pg': pg, 'secrets': secrets, 'private_files': private,
                'container': {'Id': i['Id'], 'State': i['State'], 'Mounts': i['Mounts']}}

    def adopt(self, attempt, state_sha):
        journal = self.m.Journal(self.m.BACKUP_ROOT / attempt)
        journal.create()
        journal.write_new('source-reference.json', {'source': SOURCE, 'failed': FAILED, 'state_sha256': state_sha})
        self.m.write_file(journal.directory / 'backup-state.json', self.backup_raw)
        self.m.write_file(journal.directory / 'private-credentials-export.json', trusted(self.failed / 'private-credentials-export.json'), 0o400)
        self.host.journal = journal
        self.host._ownership = copy.deepcopy(self.ownership)
        self.host.save_ownership()

    def perform(self, step):
        h = self.host
        if step == 'restore_secret_access': self.secret_modes()
        elif step == 'enable_pg':
            self.set_pg_login(True); h.verify_pg_logins(); h.verify_pg_permission_boundaries()
        elif step == 'install_code': h.install_twelve_code_files()
        elif step == 'install_units': h.install_five_service_units()
        elif step == 'add_flag': h.add_existing_worker_mqtt_flag()
        elif step == 'verify_user_access': h.verify_service_user_access()
        elif step == 'start_broker':
            h.verify_broker(running=False)
            self.m.run(['docker', 'start', CONTAINER]); h.verify_broker()
        elif step == 'restart_original': h.restart_existing_worker(); h.restart_admin_backend()
        elif step == 'start_workers': h.start_ingest_and_control_workers()
        elif step == 'final_verify': h.verify_configuration_and_connections()
        else: raise IncidentError('UNAPPROVED_STEP')

    def write(self, name, value):
        self.host.journal.write_new(name, value)

    def rollback(self):
        h = self.host
        h.stop_new_ingress_and_control(SOURCE)
        h.stop_existing_worker()
        self.verify_backup()
        count = h.pending_mqtt_count()
        need(type(count) is int and count >= 0, 'INVALID_PENDING_COUNT')
        if count:
            return {'status': 'BLOCKED_PENDING_MQTT_MESSAGES', 'pending': count, 'worker': 'STOPPED'}
        h.restore_exact_old_code_env_units(self.backup['backup'])
        self.set_pg_login(False)
        self.secret_modes(rootize=True)
        h.restart_existing_worker(); h.restart_admin_backend()
        return {'status': 'ROLLED_BACK_CODE_ONLY', 'os_accounts_unchanged': True, 'database': 'PRESERVED'}


def execute(adapter, phase, attempt, reviewed_sha=None):
    need(phase in ('collect', 'inspect', 'restore'), 'INVALID_PHASE')
    need(isinstance(attempt, str) and re.fullmatch(r'\d{8}T\d{6}Z-[a-f0-9]{8}', attempt)
         and attempt not in (SOURCE, FAILED), 'FRESH_ATTEMPT_REQUIRED')
    state = adapter.inspect_state()
    checksum = sha(canonical(state))
    if phase == 'collect':
        return {'status': 'POSTROLLBACK_EVIDENCE_COLLECTED', 'state_sha256': checksum, 'services_started': False}
    need(isinstance(reviewed_sha, str) and re.fullmatch('[a-f0-9]{64}', reviewed_sha)
         and checksum == reviewed_sha, 'REVIEWED_STATE_DRIFT')
    if phase == 'inspect':
        return {'status': 'POSTROLLBACK_INSPECT_VERIFIED', 'services_started': False}
    adapter.adopt(attempt, checksum)
    step = 'NOT_STARTED'
    try:
        for index, step in enumerate(STEPS):
            adapter.write(f'{index:02d}-started.json', {'step': step})
            adapter.perform(step)
            adapter.write(f'{index:02d}-verified.json', {'step': step})
        adapter.write('complete.json', {'status': 'MQTT_POSTROLLBACK_RUNTIME_VERIFIED'})
        return {'status': 'MQTT_POSTROLLBACK_RUNTIME_VERIFIED', 'real_device_verified': False}
    except BaseException:
        # Cancel the restore deadline before allocating a separate rollback budget.
        # Stop-first rollback must not wait for diagnostic file writes.
        signal.setitimer(signal.ITIMER_REAL, 0)
        with soft_deadline(240, 'ROLLBACK_SOFT_DEADLINE'):
            result = adapter.rollback()
            adapter.write('failure-stage.json', {'step': step, 'code': 'RESTORE_STEP_FAILED'})
            adapter.write('rollback.json', result)
        raise IncidentError('RESTORE_FAILED_' + result['status']) from None


def main():
    sys.dont_write_bytecode = True
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('collect', 'inspect', 'restore'))
    parser.add_argument('--attempt', required=True)
    parser.add_argument('--reviewed-state-sha256')
    args = parser.parse_args()
    try:
        os.umask(0o077)
        m = load_installer()
        with m.exclusive_lock('/run/lock/huahai-mqtt-step1.lock'):
            if args.phase == 'restore':
                # 600s restore + up to 240s rollback leaves margin under the
                # dispatcher's 900s hard limit; blocked kernel I/O is not guaranteed.
                with soft_deadline(600, 'RESTORE_SOFT_DEADLINE'):
                    result = execute(RuntimeRepair(m), args.phase, args.attempt, args.reviewed_state_sha256)
            else:
                result = execute(RuntimeRepair(m), args.phase, args.attempt, args.reviewed_state_sha256)
        print(json.dumps(result))
        return 0
    except BaseException as error:
        code = str(error) if isinstance(error, IncidentError) and re.fullmatch('[A-Z][A-Z0-9_]+', str(error)) else 'POSTROLLBACK_FAILED_REVIEW_REQUIRED'
        print(json.dumps({'status': 'FAILED', 'reason': code}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
