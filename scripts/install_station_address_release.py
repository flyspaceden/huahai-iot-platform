"""Bounded station-address release with exact baseline checks and retained-data rollback."""
import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

STAGE = Path('/data/releases/huahai-station-address-20261002/candidate')
BACKUP = Path('/data/backups/huahai-station-address-20261002')
ROOT = Path('/opt/huahai-iot-platform')
STATIC = Path('/var/www/huahai-iot-admin/dist/api')
NAMES = {'models.py', 'phase2.py', 'postgres_repository.py', 'metadata_repository.py'}
MIGRATION = 'gateway_onboarding_002_station_address'
SERVICE = 'huahai-iot-admin.service'
ASSET_REF = re.compile(r'(?:assets/|\./)?([A-Za-z0-9_-]+-[A-Za-z0-9_-]{8}\.(?:js|css|geojson))')


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def run(args, **kwargs):
    result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=240, **kwargs)
    if result.returncode:
        raise RuntimeError('COMMAND_FAILED:' + Path(args[0]).name)
    return result.stdout


def atomic(path, raw, mode=0o644, uid=0, gid=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=str(path.parent), prefix='.station-address-')
    try:
        os.fchmod(fd, mode)
        os.fchown(fd, uid, gid)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, str(path))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def connect():
    import psycopg
    return psycopg.connect(host='127.0.0.1', dbname='huahai_iot', user='huahai_owner',
        password=Path('/opt/huahai-iot/container-secrets/postgres_superuser_password').read_text().strip())


def snapshot(conn):
    return {
        'identities': conn.execute('SELECT gateway_id::text,node_id,credential_version,status,sync_status,approval_id::text,desired_hash,source_policy FROM iot.mqtt_identities ORDER BY gateway_id').fetchall(),
        'configs': conn.execute('SELECT gateway_id::text,desired_revision,reported_revision,sync_status FROM iot.sensor_configuration_state ORDER BY gateway_id').fetchall(),
        'apps': conn.execute('SELECT gateway_id::text,active_release_id::text,status,local_health FROM iot.sensor_app_gateway_state ORDER BY gateway_id').fetchall(),
        'stations': conn.execute('SELECT station_id::text,organization_id::text,station_code,name,status,source_type,data_truth,province,city,district,latitude,longitude FROM iot.stations ORDER BY station_id').fetchall(),
    }


def ready():
    for _ in range(20):
        try:
            with urllib.request.urlopen('http://127.0.0.1:8081/healthz', timeout=2) as response:
                if response.status == 200:
                    return
        except Exception:
            pass
        time.sleep(1)
    raise RuntimeError('ADMIN_HEALTH_FAILED')


def install_iot(manifest, manifest_sha, apply):
    targets = {}
    for name, item in manifest['sources'].items():
        path = ROOT / 'src/huahai_iot_admin' / name
        assert not path.is_symlink() and sha(path.read_bytes()) == item['before']
        compile((STAGE / 'backend' / name).read_bytes(), name, 'exec')
        targets[path] = STAGE / 'backend' / name
    assert run(['systemctl', 'is-active', SERVICE]).strip() == b'active'
    ready()
    with connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        assert not conn.execute('SELECT 1 FROM iam.schema_migrations WHERE migration_key=%s', (MIGRATION,)).fetchone()
        assert not conn.execute("SELECT 1 FROM information_schema.columns WHERE table_schema='iot' AND table_name='stations' AND column_name='address_detail'").fetchone()
        before = snapshot(conn)
    print('STATION_IOT_PREFLIGHT_PASS', flush=True)
    if not apply:
        return
    assert not BACKUP.exists()
    BACKUP.mkdir(mode=0o700, parents=True)
    saved = {}
    for path in targets:
        stat = path.stat()
        saved[path] = (path.read_bytes(), stat.st_mode & 0o777, stat.st_uid, stat.st_gid)
        atomic(BACKUP / 'files' / str(path).lstrip('/'), saved[path][0], 0o600)
    atomic(BACKUP / 'state-before.json', json.dumps(before, sort_keys=True, default=str).encode(), 0o600)
    atomic(BACKUP / 'file-metadata.json', json.dumps({str(p): list(v[1:]) for p, v in saved.items()}).encode(), 0o600)
    dump = run(['docker', 'exec', 'huahai-iot-postgres-1', 'sh', '-c', 'export PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")"; exec pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"'])
    atomic(BACKUP / 'database-before.dump', dump, 0o600)
    run(['docker', 'exec', '-i', 'huahai-iot-postgres-1', 'pg_restore', '-l'], input=dump)
    atomic(BACKUP / 'database.sha256', sha(dump).encode(), 0o600)
    print('STATION_BACKUP_READY', len(dump), flush=True)
    schema_applied = False
    try:
        run(['systemctl', 'stop', SERVICE])
        migration = (STAGE / 'station-address.sql').read_text()
        assert migration.count('\nBEGIN;\n') == 1 and migration.rstrip().endswith('COMMIT;')
        transaction_sql = migration.replace('\nBEGIN;\n', '\n', 1).rsplit('\nCOMMIT;', 1)[0]
        with connect() as conn:
            conn.execute(transaction_sql)
            conn.execute("INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,details) VALUES(%s,%s,'APPLIED',%s::jsonb)",
                (MIGRATION, sha(migration.encode()), json.dumps({'manifest_sha256': manifest_sha, 'scope': 'nullable address metadata only; no historical fill'})))
        schema_applied = True
        for path, source in targets.items():
            atomic(path, source.read_bytes(), *saved[path][1:])
        run(['systemctl', 'start', SERVICE])
        ready()
        with connect() as conn:
            conn.execute('SET TRANSACTION READ ONLY')
            after = snapshot(conn)
            assert before == after
            assert conn.execute('SELECT count(*) FROM iot.stations WHERE address_detail IS NOT NULL').fetchone()[0] == 0
        atomic(BACKUP / 'state-after.json', json.dumps(after, sort_keys=True, default=str).encode(), 0o600)
        atomic(BACKUP / 'success.json', json.dumps({'manifest_sha256': manifest_sha, 'legacy_state_unchanged': True, 'device_updates': 0, 'ingest_restarted': False}).encode(), 0o600)
        print('STATION_IOT_DEPLOY_PASS_EXISTING_STATE_UNCHANGED', flush=True)
    except Exception:
        errors = []
        try:
            run(['systemctl', 'stop', SERVICE])
        except Exception:
            errors.append('STOP_ADMIN')
        for path, saved_value in saved.items():
            try:
                atomic(path, *saved_value)
                assert sha(path.read_bytes()) == sha(saved_value[0])
            except Exception:
                errors.append('RESTORE_SOURCE:' + path.name)
        try:
            run(['systemctl', 'start', SERVICE])
            ready()
        except Exception:
            errors.append('RESTORE_ADMIN')
        atomic(BACKUP / 'rollback.json', json.dumps({'complete': not errors, 'errors': errors, 'additive_schema_retained': schema_applied}).encode(), 0o600)
        print('STATION_ROLLBACK_INCOMPLETE' if errors else 'STATION_ROLLBACK_VERIFIED', flush=True)
        raise RuntimeError('STATION_DEPLOY_FAILED')


def install_edge(manifest, manifest_sha, apply):
    index = STATIC / 'index.html'
    assert not index.is_symlink() and sha(index.read_bytes()) == manifest['edge_index_before']
    for relative in manifest['files']:
        if not relative.startswith('frontend/'):
            continue
        target = STATIC / relative[len('frontend/'):]
        assert not target.is_symlink()
        if target.exists() and target != index:
            assert sha(target.read_bytes()) == manifest['files'][relative]
    print('STATION_EDGE_PREFLIGHT_PASS', flush=True)
    if not apply:
        return
    backup = Path(str(BACKUP) + '-edge')
    assert not backup.exists()
    backup.mkdir(mode=0o700, parents=True)
    before = index.read_bytes()
    stat = index.stat()
    atomic(backup / 'index-before.html', before, 0o600)
    try:
        for relative in manifest['files']:
            if relative.startswith('frontend/assets/'):
                atomic(STATIC / relative[len('frontend/'):], (STAGE / relative).read_bytes())
        atomic(index, (STAGE / 'frontend/index.html').read_bytes(), stat.st_mode & 0o777, stat.st_uid, stat.st_gid)
        assert sha(index.read_bytes()) == manifest['files']['frontend/index.html']
        atomic(backup / 'success.json', json.dumps({'manifest_sha256': manifest_sha, 'old_hashed_assets_preserved': True, 'nginx_unchanged': True}).encode(), 0o600)
        print('STATION_EDGE_DEPLOY_PASS', flush=True)
    except Exception:
        try:
            atomic(index, before, stat.st_mode & 0o777, stat.st_uid, stat.st_gid)
            assert sha(index.read_bytes()) == manifest['edge_index_before']
        except Exception:
            print('STATION_EDGE_ROLLBACK_INCOMPLETE', flush=True)
            raise RuntimeError('EDGE_RESTORE_FAILED')
        print('STATION_EDGE_ROLLBACK_VERIFIED', flush=True)
        raise RuntimeError('EDGE_DEPLOY_FAILED')


def validate_candidate(stage, manifest_sha):
    raw = (stage / 'manifest.json').read_bytes()
    assert sha(raw) == manifest_sha
    manifest = json.loads(raw)
    required = {'backend/' + name for name in NAMES} | {'station-address.sql', 'install_station_address_release.py', 'frontend/index.html'}
    assert set(manifest['sources']) == NAMES and required <= set(manifest['files'])
    assert all(name in required or re.fullmatch(r'frontend/assets/[A-Za-z0-9_-]+\.(js|css|geojson)', name) for name in manifest['files'])
    assert all(not (stage / name).is_symlink() and sha((stage / name).read_bytes()) == digest for name, digest in manifest['files'].items())
    pending, seen = ['frontend/index.html'], set()
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        if not name.endswith(('.html', '.js', '.css')):
            continue
        for asset in ASSET_REF.findall((stage / name).read_text()):
            dependency = 'frontend/assets/' + asset
            assert dependency in manifest['files']
            pending.append(dependency)
    assert seen == {name for name in manifest['files'] if name.startswith('frontend/')}
    return manifest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--target', choices=['iot', 'edge'], required=True)
    parser.add_argument('--manifest-sha', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    assert os.geteuid() == 0
    os.umask(0o077)
    lock = os.open('/run/huahai-gateway-release.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    manifest = validate_candidate(STAGE, args.manifest_sha)
    if args.target == 'iot':
        install_iot(manifest, args.manifest_sha, args.apply)
    else:
        install_edge(manifest, args.manifest_sha, args.apply)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print('SAFE_STATION_RELEASE_FAILURE:' + type(error).__name__, flush=True)
        raise SystemExit(1)
