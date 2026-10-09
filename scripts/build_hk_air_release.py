"""Prepare the bounded HK address release; never deploy or read credentials."""

import hashlib
import json
import shutil
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "output/hk-air-release-20261009-r1"
REMOTE = "/data/releases/huahai-hk-air-20261009-r1"
RUNTIME_PATH = "src/huahai_iot/sensor_address_maintenance.py"
BEFORE_RUNTIME = "0b763e8ec9627e372e08ef66b386772517295b1cac2ec6d8ef78cab9f349a650"
OLD_INDEX = "3b35d7acdc6ba1d8c150d300b6bfcd9cdd883ee73c645eb57e69df92ffe198e0"

SCHEMA_WRAPPER = r'''
import fcntl,hashlib,json,os,subprocess,sys
from pathlib import Path
import psycopg
ROOT=Path(REMOTE)
SQL=ROOT/'021_hk_th_address_profile.sql'
BACKUP=Path('/data/backups/huahai-hk-air-schema-20261009-r1')
EXPECTED={'sensor_address_change_create':'c0453f61743fb9a1fae2c99f26db4bb2',
          'sensor_address_change_claim':'c78662a9cac91df1bdd1284e8835e5c0'}
assert hashlib.sha256(SQL.read_bytes()).hexdigest()==SQL_SHA
password=Path('/opt/huahai-iot/container-secrets/postgres_superuser_password').read_text().strip()
dsn='host=127.0.0.1 port=5432 dbname=huahai_iot user=huahai_owner'
with psycopg.connect(dsn,password=password,connect_timeout=5) as conn:
    assert conn.execute('SELECT current_database()').fetchone()[0]=='huahai_iot'
    rows=conn.execute("SELECT proname,pg_get_functiondef(oid),md5(pg_get_functiondef(oid)) FROM pg_proc WHERE (pronamespace='admin_rpc'::regnamespace AND proname='sensor_address_change_create') OR (pronamespace='service_rpc'::regnamespace AND proname='sensor_address_change_claim')").fetchall()
    assert {r[0]:r[2] for r in rows}==EXPECTED,'FUNCTION_BASELINE_CHANGED'
    assert conn.execute("SELECT to_regprocedure('admin_rpc.sensor_hk_address_readiness(uuid)')").fetchone()[0] is None
    assert conn.execute("SELECT desired_revision=8 AND reported_revision=8 AND sync_status='APPLIED' FROM iot.sensor_configuration_state WHERE gateway_id='365aab14-1781-4dfe-9a8a-ea06abe81923'").fetchone()[0] is True
if '--apply' not in sys.argv:
    print(json.dumps({'status':'DRY_RUN_READY','migration':'021','function_baselines_verified':2}))
    raise SystemExit(0)
with open('/run/huahai-aquaculture-release.lock','a+b') as lock:
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    assert not BACKUP.exists(),'BACKUP_ALREADY_EXISTS'
    BACKUP.mkdir(mode=0o700)
    rollback=BACKUP/'functions-before.sql'
    rollback.write_text('\n'.join(r[1]+';' for r in rows))
    rollback.chmod(0o600)
    dump=BACKUP/'huahai_iot.dump'
    fd=os.open(dump,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'wb') as output:
        subprocess.run(['docker','exec','--env','PGPASSWORD','huahai-iot-postgres-1',
                        'pg_dump','-U','huahai_owner','-d','huahai_iot','-Fc'],
                       env={**os.environ,'PGPASSWORD':password},stdout=output,check=True,timeout=120)
    with psycopg.connect(dsn,password=password,connect_timeout=5,autocommit=True) as conn:
        current=conn.execute("SELECT proname,md5(pg_get_functiondef(oid)) FROM pg_proc WHERE (pronamespace='admin_rpc'::regnamespace AND proname='sensor_address_change_create') OR (pronamespace='service_rpc'::regnamespace AND proname='sensor_address_change_claim')").fetchall()
        assert dict(current)==EXPECTED,'FUNCTION_BASELINE_CHANGED'
        source='\n'.join(line for line in SQL.read_text().splitlines() if not line.startswith('\\'))
        conn.execute(source)
        assert conn.execute("SELECT has_table_privilege('huahai_admin_data_rpc_owner','iot.sensor_control_state','SELECT')").fetchone()[0] is False
        assert conn.execute("SELECT has_function_privilege('huahai_admin_login','admin_rpc.sensor_hk_address_readiness(uuid)','EXECUTE')").fetchone()[0] is False
    print(json.dumps({'status':'APPLIED','migration':'021','backup':str(BACKUP),
                      'dump_sha256':hashlib.sha256(dump.read_bytes()).hexdigest()}))
'''

RUNTIME_WRAPPER = r'''
import json,sys
from pathlib import Path
import install_sensor_runtime_release as installer
installer.SERVICES=('huahai-iot-admin.service','huahai-config-dispatch.service')
installer.TIMERS=()
installer.ONESHOTS=()
config=installer.ReleaseConfig(stage_src=Path(REMOTE+'/backend/src'),
    backup_dir=Path('/data/backups/huahai-hk-air-runtime-20261009-r1'),
    manifest=Path(REMOTE+'/backend-manifest.json'),manifest_sha256=MANIFEST_SHA,
    required_paths=frozenset(('src/huahai_iot/sensor_address_maintenance.py',)),wait_seconds=30)
print(json.dumps(installer.install(config,apply='--apply' in sys.argv),sort_keys=True))
'''


def build():
    if OUTPUT.exists():
        raise ValueError("NEW_OUTPUT_DIRECTORY_REQUIRED")
    OUTPUT.mkdir(parents=True)
    target = OUTPUT / "backend" / RUNTIME_PATH
    target.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / RUNTIME_PATH, target)
    records = {RUNTIME_PATH: {"candidate_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                              "expected_before": BEFORE_RUNTIME}}
    manifest = json.dumps({"files": records}, sort_keys=True, separators=(",", ":")).encode()
    (OUTPUT / "backend-manifest.json").write_bytes(manifest)
    shutil.copyfile(ROOT / "scripts/install_sensor_runtime_release.py",
                    OUTPUT / "install_sensor_runtime_release.py")
    shutil.copyfile(ROOT / "scripts/register_sensor_app_release.py", OUTPUT / "register_sensor_app_release.py")
    sql = ROOT / "sql/postgresql/sensor_config/021_hk_th_address_profile.sql"
    shutil.copyfile(sql, OUTPUT / sql.name)
    sql_sha = hashlib.sha256(sql.read_bytes()).hexdigest()
    (OUTPUT / "apply_schema.py").write_text(f"REMOTE={REMOTE!r}\nSQL_SHA={sql_sha!r}\n" + SCHEMA_WRAPPER)
    (OUTPUT / "apply_runtime.py").write_text(
        f"REMOTE={REMOTE!r}\nMANIFEST_SHA={hashlib.sha256(manifest).hexdigest()!r}\n" + RUNTIME_WRAPPER
    )
    shutil.copytree(ROOT / "output/hk-air-release-1.1.1-r2", OUTPUT / "app")
    for file in OUTPUT.rglob("*.py"):
        compile(file.read_bytes(), str(file), "exec")
    archive = OUTPUT.with_suffix(".tar.gz")
    with tarfile.open(archive, "w:gz") as package:
        for file in sorted(OUTPUT.rglob("*")):
            if file.is_file():
                package.add(file, arcname=file.relative_to(OUTPUT).as_posix())
    return {"archive": str(archive), "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            "sql_sha256": sql_sha, "backend_manifest_sha256": hashlib.sha256(manifest).hexdigest(),
            "runtime_candidate_sha256": records[RUNTIME_PATH]["candidate_sha256"]}


if __name__ == "__main__":
    print(json.dumps(build(), sort_keys=True))
