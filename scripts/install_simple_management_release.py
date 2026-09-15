"""One-shot IoT ECS candidate installation with verified backup and recovery.

No account/password generation, no sensor measurements, no control commands.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tarfile
import time
import urllib.request

ROOT = Path('/opt/huahai-iot-platform')
BACKUP = Path('/data/backups/huahai-simple-management-20260915')
DROPIN = Path('/etc/systemd/system/huahai-mqtt-ingest.service.d/zzzzz-simple-management.conf')
SOURCES = ('src/huahai_iot/measurement_admission.py', 'src/huahai_iot/mqtt_storage.py',
           'src/huahai_iot/mqtt_ingest.py', 'src/huahai_iot_admin/mqtt_admin_repository.py')
SQLS = ('sql/postgresql/mqtt/011_simple_management_mode.sql',
        'sql/postgresql/mqtt/012_direct_mqtt_management.sql')
TIMERS = ['huahai-mqtt-provision.timer', 'huahai-mqtt-expiry.timer']
SERVICES = ['huahai-mqtt-ingest', 'huahai-iot-admin', 'huahai-iot']


def sha(raw): return hashlib.sha256(raw).hexdigest()


def run(args, **kwargs):
    p = subprocess.run(args, capture_output=True, timeout=120, **kwargs)
    if p.returncode:
        raise RuntimeError('COMMAND_FAILED:' + Path(args[0]).name)
    return p.stdout


def save(path, raw, mode=0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def install(package, expected_hash):
    import psycopg
    assert os.geteuid() == 0
    os.umask(0o077)
    assert sha(package.read_bytes()) == expected_hash
    network = json.loads(run(['ip', '-json', 'address', 'show']))
    assert any(a.get('local') == '172.17.228.115' for n in network for a in n.get('addr_info', []))
    lock = os.open('/run/huahai-aquaculture-release.lock', os.O_RDWR | os.O_NOFOLLOW)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    assert not BACKUP.exists() and not DROPIN.exists()
    with tarfile.open(package) as archive:
        entries = archive.getmembers()
        assert len(entries) == 7 and {e.name for e in entries} == set(SOURCES + SQLS) | {'manifest.json'}
        assert all(e.isfile() and e.size < 200000 for e in entries)
        files = {e.name: archive.extractfile(e).read() for e in entries}
    manifest = json.loads(files['manifest.json'])
    assert set(manifest['files']) == set(SOURCES + SQLS)
    assert all(sha(files[n]) == h for n, h in manifest['files'].items())
    before = {}
    for name in SOURCES:
        p = ROOT / name
        compile(files[name], name, 'exec')
        if name in manifest['expected_before']:
            info = p.lstat()
            assert stat.S_ISREG(info.st_mode) and sha(p.read_bytes()) == manifest['expected_before'][name]
            before[name] = (p.read_bytes(), info)
        else:
            assert not p.exists()
    password = Path('/opt/huahai-iot/container-secrets/postgres_superuser_password').read_text().strip()
    def connect():
        return psycopg.connect(host='127.0.0.1', dbname='huahai_iot', user='huahai_owner', password=password)
    with connect() as c:
        c.execute('SET TRANSACTION READ ONLY')
        migrations = c.execute("SELECT migration_key,contract_checksum,status FROM iam.schema_migrations "
                               "WHERE migration_key LIKE 'mqtt_%' ORDER BY migration_key").fetchall()
        assert len(migrations) == 10 and all(r[2] == 'APPLIED' for r in migrations)
        assert migrations[-1][:2] == ('mqtt_010_single_admin_pilot',
            '65075dc5f178abc8e6ec4811dc98fe4ac02b3cd76b112e438ec5a7344f5f8e9d')
        assert c.execute('SELECT count(*) FROM iot.mqtt_identities').fetchone()[0] == 0
        assert c.execute("SELECT auth_status FROM iot.gateways WHERE node_id='ed1-yangjiang-01'").fetchone() == ('PENDING',)
    BACKUP.mkdir(mode=0o700)
    save(BACKUP / 'baseline.json', json.dumps(migrations).encode())
    for n, (raw, _) in before.items(): save(BACKUP / Path(n).name, raw)
    dump = run(['docker', 'exec', 'huahai-iot-postgres-1', 'sh', '-c',
                'export PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")"; exec pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"'])
    save(BACKUP / 'database.dump', dump)
    run(['docker', 'exec', '-i', 'huahai-iot-postgres-1', 'pg_restore', '-l'], input=dump)
    save(BACKUP / 'database.sha256', sha(dump).encode())
    run(['systemctl', 'stop', *TIMERS, 'huahai-mqtt-provision.service', 'huahai-mqtt-expiry.service', *SERVICES])
    applied = False
    try:
        with connect() as c:
            c.execute("SET LOCAL lock_timeout='5s'")
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended('huahai-mqtt-schema-v1',73215))")
            for name in SQLS:
                sql = '\n'.join(line for line in files[name].decode().splitlines()
                                if line.strip() not in ('BEGIN;', 'COMMIT;'))
                c.execute(sql)
                c.execute("INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,details) "
                          "VALUES(%s,%s,'APPLIED','{\"release\":\"simple-management-20260915\"}')",
                          ('mqtt_' + Path(name).stem, sha(files[name])))
            c.execute("UPDATE iot.simple_device_management SET enabled=true,changed_at=now(),"
                      "reason='User confirmed direct management and uncalibrated device ingestion 2026-09-15'")
        applied = True
        save(BACKUP / 'schema-applied.json', json.dumps(manifest['files']).encode())
        reference = next(iter(before.values()))[1]
        for name in SOURCES:
            target = ROOT / name
            info = before[name][1] if name in before else reference
            temp = target.with_name(target.name + '.simple-new')
            save(temp, files[name])
            os.chmod(temp, stat.S_IMODE(info.st_mode))
            os.chown(temp, info.st_uid, info.st_gid)
            os.replace(temp, target)
        env = BACKUP / 'enabled.env'
        save(env, b'HUAI_MQTT_ALLOW_DEVICE_SOURCE=true\nHUAI_MQTT_ALLOW_UNCALIBRATED_DEVICE=true\n')
        save(DROPIN, ('[Service]\nEnvironmentFile=' + str(env) + '\n').encode(), 0o644)
        run(['systemctl', 'daemon-reload'])
        run(['systemctl', 'start', *SERVICES, *TIMERS])
        ready = False
        for _ in range(40):
            try:
                for port in [8080, 8081]:
                    with urllib.request.urlopen('http://127.0.0.1:' + str(port) + '/readyz', timeout=2) as response:
                        assert response.status == 200
                pid = int(run(['systemctl', 'show', 'huahai-mqtt-ingest', '-p', 'MainPID', '--value']))
                values = Path('/proc/' + str(pid) + '/environ').read_bytes().split(b'\0')
                assert b'HUAI_MQTT_ALLOW_DEVICE_SOURCE=true' in values
                assert b'HUAI_MQTT_ALLOW_UNCALIBRATED_DEVICE=true' in values
                ready = True
                break
            except (OSError, ValueError, AssertionError):
                time.sleep(.5)
        assert ready
        for unit in SERVICES + TIMERS:
            assert run(['systemctl', 'is-active', unit]).strip() == b'active'
        with connect() as c:
            assert c.execute('SELECT iot.simple_device_management_enabled()').fetchone()[0]
            assert c.execute('SELECT count(*) FROM iot.mqtt_identities').fetchone()[0] == 0
        answer = {'status': 'SIMPLE_MANAGEMENT_BACKEND_ENABLED', 'backup': str(BACKUP),
                  'package_sha256': expected_hash, 'device_credentials_created': False,
                  'frontend_deployed': False}
        save(BACKUP / 'verified.json', json.dumps(answer).encode())
        print(json.dumps(answer))
    except Exception:
        run(['systemctl', 'stop', *TIMERS, *SERVICES])
        if applied:
            with connect() as c:
                c.execute("UPDATE iot.simple_device_management SET enabled=false,reason='Deployment recovery'")
        for name, (raw, info) in before.items():
            target = ROOT / name
            temp = target.with_name(target.name + '.simple-restore')
            save(temp, raw)
            os.chmod(temp, stat.S_IMODE(info.st_mode))
            os.chown(temp, info.st_uid, info.st_gid)
            os.replace(temp, target)
        if DROPIN.exists(): os.rename(DROPIN, BACKUP / 'disabled-dropin.conf')
        run(['systemctl', 'daemon-reload'])
        run(['systemctl', 'start', *SERVICES, *TIMERS])
        print('DEPLOY_FAILED_OLD_CODE_RESTORED_INSPECT_BACKUP')
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('package', type=Path)
    parser.add_argument('sha256')
    args = parser.parse_args()
    install(args.package, args.sha256)
