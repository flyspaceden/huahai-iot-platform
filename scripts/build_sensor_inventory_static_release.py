"""Package the API-mode inventory UI for the existing atomic static installer."""
import hashlib
import json
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / 'admin-web/dist/api'
OUTPUT = ROOT / 'output/sensor-inventory-20260930'
REMOTE = '/data/releases/huahai-sensor-inventory-20260930'
BACKUP = '/var/backups/huahai-iot-admin-static/sensor-inventory-20260930'
OLD_INDEX = 'd1bdcd8fc87a2eb672f4e0c552d7bde7c05f1833896f6b654efccc4040684030'

def main():
    files = sorted(p for p in BUILD.rglob('*') if p.is_file())
    index = (BUILD / 'index.html').read_text()
    if 'content="api"' not in index or not files or len(files) > 16:
        raise SystemExit('API_BUILD_INVALID')
    OUTPUT.mkdir(parents=True, exist_ok=True)
    archive = OUTPUT / 'admin-static.tar.gz'
    with tarfile.open(archive, 'w:gz') as package:
        for p in files:
            package.add(p, arcname=p.relative_to(BUILD).as_posix())
    manifest = {'old_index_sha256': OLD_INDEX, 'archive_sha256': hashlib.sha256(archive.read_bytes()).hexdigest(), 'files': {p.relative_to(BUILD).as_posix(): {'sha256': hashlib.sha256(p.read_bytes()).hexdigest(), 'size': p.stat().st_size} for p in files}}
    raw = json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2).encode()
    (OUTPUT / 'manifest.json').write_bytes(raw)
    (OUTPUT / 'install_sensor_admin_static.py').write_bytes((ROOT / 'scripts/install_sensor_admin_static.py').read_bytes())
    wrapper = '''import hashlib, json, sys
from pathlib import Path
import install_sensor_admin_static as installer
raw = Path(REMOTE + '/manifest.json').read_bytes()
if hashlib.sha256(raw).hexdigest() != MANIFEST_SHA:
    raise SystemExit('MANIFEST_SHA256_MISMATCH')
m = json.loads(raw)
installer.ARCHIVE_SHA256 = m['archive_sha256']
installer.EXPECTED_FILES = tuple(sorted(m['files']))
installer.EXPECTED_FILE_SHA256 = {k: v['sha256'] for k, v in m['files'].items()}
installer.EXPECTED_FILE_SIZES = {k: v['size'] for k, v in m['files'].items()}
result = installer.install(target_root=installer.DEFAULT_TARGET_ROOT, archive=Path(REMOTE + '/admin-static.tar.gz'), backup_dir=Path(BACKUP), apply='--apply' in sys.argv, expected_old_index_sha256=m['old_index_sha256'], lock_path=installer.RELEASE_LOCK)
print(json.dumps(result, sort_keys=True))
'''
    prefix = f'REMOTE = {REMOTE!r}\nBACKUP = {BACKUP!r}\nMANIFEST_SHA = {hashlib.sha256(raw).hexdigest()!r}\n'
    (OUTPUT / 'install_inventory.py').write_text(prefix + wrapper)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))

if __name__ == '__main__':
    main()
