"""Freeze the category-only overlay; exclude credential/firmware candidates."""

import argparse
import hashlib
import json
import shutil
import tarfile
from pathlib import Path

import build_sensor_inventory_static_release as static

ROOT = Path(__file__).resolve().parents[1]
NAME = "huahai-category-collection-20261004-r2"
REMOTE = "/data/releases/" + NAME
BASELINE = {
    "src/huahai_iot/metadata.py": "90f4f6ab74073e4cf33502c1f138108df735ee12c1f7c3beac50cb1191f40e65",
    "src/huahai_iot/mqtt_storage.py": "81444d3c14febbee573ef9e1b3b0f74e1c5d85a12665e9ac0ed5881213db03f6",
    "src/huahai_iot/mqtt_v2_storage.py": "2044c7659b03019bac5ff80b1ecc802d30a7d461d423a65f1d4b45d9e30f7cff",
}
FUNCTIONS = {
    "enforce_single_active_sensor_per_station_metric": "1e02286d13524e38a41f7e92589c3893ad8d6709aab7ef8fdbfc17eda44ce74f",
    "assert_calibration_request": "fb274d86a99fc874ee0ab105bf41c32faab369b671902ce19fb54ae3e4ae0ab2",
    "create_calibration_change_request": "43732f077415ebea3685444d29015a8139e416e5e158fa3335bf5fc300843c3b",
}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ui-build", required=True, type=Path)
    a = p.parse_args()
    output = ROOT / "output" / NAME
    if output.exists():
        raise SystemExit("Preserve the existing candidate; use a new release name")
    output.mkdir(parents=True)
    records = {}
    for name, old in BASELINE.items():
        raw = (ROOT / name).read_bytes()
        compile(raw, name, "exec")
        destination = output / "backend" / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(raw)
        records[name] = {"candidate_sha256": hashlib.sha256(raw).hexdigest(), "expected_before": old}
    manifest = json.dumps(records, sort_keys=True, indent=2).encode()
    (output / "backend-manifest.json").write_bytes(manifest)
    shutil.copyfile(
        ROOT / "scripts/install_sensor_runtime_release.py", output / "install_sensor_runtime_release.py"
    )
    wrapper = f"""import json, sys
from pathlib import Path
import install_sensor_runtime_release as installer
installer.SERVICES = ('huahai-iot.service','huahai-mqtt-ingest.service','huahai-channel-worker.service','huahai-tcp-pilot.service')
installer.TIMERS = ()
installer.ONESHOTS = ()
installer.CANDIDATE_REF = {NAME!r}
config=installer.ReleaseConfig(stage_src=Path({REMOTE + "/backend/src"!r}),backup_dir=Path('/data/backups/huahai-category-runtime-20261004-r2'),manifest=Path({REMOTE + "/backend-manifest.json"!r}),manifest_sha256={hashlib.sha256(manifest).hexdigest()!r},required_paths=frozenset({tuple(BASELINE)!r}),wait_seconds=30)
print(json.dumps(installer.install(config,apply='--apply' in sys.argv),sort_keys=True))
"""
    (output / "install_backend.py").write_text(wrapper)
    sql = (ROOT / "sql/postgresql/sensor_config/020_category_independent_collection.sql").read_bytes()
    (output / "020_category_independent_collection.sql").write_bytes(sql)
    apply_schema = f"""import fcntl,hashlib,json,os,subprocess,sys
from pathlib import Path
import psycopg
BACKUP=Path('/data/backups/huahai-category-collection-db-20261004-r2')
SQL=Path({REMOTE + "/020_category_independent_collection.sql"!r})
EXPECTED={FUNCTIONS!r}
assert hashlib.sha256(SQL.read_bytes()).hexdigest()=={hashlib.sha256(sql).hexdigest()!r}
with open('/run/huahai-aquaculture-release.lock','a+') as lock:
 fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
 secret=Path('/opt/huahai-iot/container-secrets/postgres_superuser_password').read_text().strip()
 with psycopg.connect('host=127.0.0.1 port=5432 dbname=huahai_iot user=huahai_owner',password=secret) as c:
  rows=c.execute("SELECT p.proname,pg_get_functiondef(p.oid) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE (n.nspname='iot' AND p.proname='enforce_single_active_sensor_per_station_metric') OR (n.nspname='admin_rpc' AND p.proname IN ('assert_calibration_request','create_calibration_change_request'))").fetchall()
  assert {{n:hashlib.sha256(s.encode()).hexdigest() for n,s in rows}}==EXPECTED,'FUNCTION_BASELINE_CHANGED'
  assert c.execute("SELECT to_regprocedure('iot.sensor_configuration_metric_check(uuid,jsonb)') IS NULL").fetchone()[0],'PREFLIGHT_BASELINE_CHANGED'
  if '--apply' not in sys.argv:
   print('SCHEMA_DRY_RUN_READY');sys.exit(0)
  if BACKUP.exists():raise SystemExit('BACKUP_ALREADY_EXISTS')
  BACKUP.mkdir(mode=0o700)
  for name,raw in [('functions-before.sql',';\\n'.join(s for n,s in rows)+';\\n'),('source-baseline.json',json.dumps(EXPECTED))]:
   fd=os.open(BACKUP/name,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
   with os.fdopen(fd,'w') as f:f.write(raw);f.flush();os.fsync(f.fileno())
  fd=os.open(BACKUP/'huahai_iot.dump',os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
  with os.fdopen(fd,'wb') as f:
   result=subprocess.run(['docker','exec','-e','PGPASSWORD','huahai-iot-postgres-1','pg_dump','-U','huahai_owner','-d','huahai_iot','-Fc'],env=dict(os.environ,PGPASSWORD=secret),stdout=f,stderr=subprocess.PIPE)
   if result.returncode:raise SystemExit('PRIVATE_BACKUP_FAILED')
   f.flush();os.fsync(f.fileno())
  c.execute(SQL.read_text())
  print('SCHEMA_APPLIED_PRIVATE_BACKUP',str(BACKUP),hashlib.sha256((BACKUP/'huahai_iot.dump').read_bytes()).hexdigest())
"""
    compile(apply_schema, "apply_schema.py", "exec")
    (output / "apply_schema.py").write_text(apply_schema)
    static.BUILD = a.ui_build
    static.OUTPUT = output / "static"
    static.REMOTE = REMOTE + "/static"
    static.BACKUP = "/var/backups/huahai-iot-admin-static/category-collection-20261004-r2"
    static.OLD_INDEX = "5d42eb391040209df19b224b57fa5dbb04110dd809bf0641b85ad42477cb2aa7"
    static.main()
    files = {
        str(f.relative_to(output)): hashlib.sha256(f.read_bytes()).hexdigest()
        for f in output.rglob("*")
        if f.is_file()
    }
    (output / "release-files.json").write_text(json.dumps(files, sort_keys=True, indent=2))
    archive = output.parent / (NAME + ".tar.gz")
    with tarfile.open(archive, "w:gz") as t:
        t.add(output, arcname=NAME)
    print("CANDIDATE", archive, hashlib.sha256(archive.read_bytes()).hexdigest())


if __name__ == "__main__":
    main()
