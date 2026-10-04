"""Freeze the display-only backend/static candidate; never deploy or copy secrets."""
import hashlib
import json
from pathlib import Path
import shutil
import tarfile

import build_sensor_inventory_static_release as static

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'output/sensor-display-completion-20261004-r2'
REMOTE = '/data/releases/huahai-sensor-display-completion-20261004-r2'
BASELINE = {
    'src/huahai_iot_admin/phase5.py': '84664c591495308021a168fd7c9ed550edc4b397729f202ba1740fdaf3068499',
    'src/huahai_iot_admin/tdengine_repository.py': '02ad8d4aee1be486b93bc1f65eb40569cfbdcf9d168bb2842bb07d7db66de133',
    'src/huahai_iot/screen_auto_publication.py': None,
}

def main():
    OUTPUT.mkdir(parents=True,exist_ok=True)
    records={}
    for name,old in BASELINE.items():
        raw=(ROOT/name).read_bytes()
        compile(raw,name,'exec')
        target=OUTPUT/'backend'/name
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(raw)
        records[name]={'candidate_sha256':hashlib.sha256(raw).hexdigest(),'expected_before':old}
    manifest=json.dumps(records,sort_keys=True,indent=2).encode()
    (OUTPUT/'backend-manifest.json').write_bytes(manifest)
    shutil.copyfile(ROOT/'scripts/install_sensor_runtime_release.py',OUTPUT/'install_sensor_runtime_release.py')
    prefix=f"REMOTE = {REMOTE!r}\nMANIFEST_SHA = {hashlib.sha256(manifest).hexdigest()!r}\n"
    wrapper='''import json, sys
from pathlib import Path
import install_sensor_runtime_release as installer
installer.SERVICES = ('huahai-iot.service', 'huahai-iot-admin.service')
installer.TIMERS = ()
installer.ONESHOTS = ()
config = installer.ReleaseConfig(stage_src=Path(REMOTE+'/backend/src'), backup_dir=Path('/data/backups/huahai-sensor-display-runtime-20261004'),manifest=Path(REMOTE+'/backend-manifest.json'),manifest_sha256=MANIFEST_SHA,required_paths=frozenset(('src/huahai_iot_admin/phase5.py','src/huahai_iot_admin/tdengine_repository.py','src/huahai_iot/screen_auto_publication.py')),wait_seconds=30)
print(json.dumps(installer.install(config,apply='--apply' in sys.argv),sort_keys=True))
'''
    (OUTPUT/'install_backend.py').write_text(prefix+wrapper)
    for name in ('sql/postgresql/screens/004_first_stored_auto_publication.sql','sql/postgresql/screens/005_unified_channel_telemetry.sql','deploy/screens/huahai-screen-auto-publication.service'):
        target=OUTPUT/name
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(ROOT/name,target)
    static.OUTPUT=OUTPUT/'static'
    static.REMOTE=REMOTE+'/static'
    static.BACKUP='/var/backups/huahai-iot-admin-static/sensor-display-completion-20261004'
    static.OLD_INDEX='c0a2d8ad6ba5c695ccfcf7ab09cfc6f38f89ad6a0f826a5be2bfd24bcb6faead'
    static.main()
    evidence={path.relative_to(OUTPUT).as_posix():hashlib.sha256(path.read_bytes()).hexdigest() for path in OUTPUT.rglob('*') if path.is_file()}
    (OUTPUT/'release-files.json').write_text(json.dumps(evidence,sort_keys=True,indent=2))
    archive=OUTPUT.parent/'sensor-display-completion-20261004-r2.tar.gz'
    with tarfile.open(archive,'w:gz') as package:
        package.add(OUTPUT,arcname='sensor-display-completion-20261004-r2')
    print('CANDIDATE_ARCHIVE',archive)
    print('CANDIDATE_ARCHIVE_SHA256',hashlib.sha256(archive.read_bytes()).hexdigest())

if __name__=='__main__':
    main()
