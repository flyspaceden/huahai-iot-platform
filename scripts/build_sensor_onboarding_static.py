"""Freeze the reviewed frontend-only candidate; this script never installs it."""
import hashlib
import json
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / 'admin-web/dist/api'
OUT = ROOT / 'output/sensor-onboarding-ux-20261010-r3'
BASELINE = '1bf9dcbcd8138c9137a323ef1af5b8fc62b5a0e4'
EXPECTED_INDEX = 'ebf7ed244d3d10c2b76f5e6d66eed556bbf57b86b4728f978db42e3c2f5c2d32'
EXPECTED_VHOST = 'f22c2b00bde3d6d48d292841d5a4d77be647f5f4afa423aeea4b02231cdbdff9'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT).decode().strip()


def main():
    if git('status', '--porcelain', '--untracked-files=no'):
        raise RuntimeError('COMMITTED_CLEAN_CANDIDATE_REQUIRED')
    paths = sorted(p for p in BUILD.rglob('*') if p.is_file())
    assert len(paths) == 7 and 'content="api"' in (BUILD / 'index.html').read_text()
    assert all(p.relative_to(BUILD).as_posix() == 'index.html' or p.parent == BUILD / 'assets' for p in paths)
    # Each other live feature remains the exact latest committed baseline.
    changed = git('diff', '--name-only', BASELINE, '--', 'admin-web').splitlines()
    allowed = {'admin-web/onboarding-preview.html'} | {'admin-web/src/' + name for name in (
        'App.tsx', 'SensorConfigurationWorkspace.tsx', 'SensorDocumentUploader.tsx',
        'AdminSidebar.tsx', 'AdminSidebar.test.tsx',
        'SensorDocumentUploader.local-parser.test.tsx', 'SensorInventoryWorkspace.tsx',
        'SensorOnboardingWorkspace.tsx', 'SensorOnboardingWorkspace.test.tsx',
        'SensorOnboardingPortal.tsx', 'SensorOnboardingPortal.test.tsx',
        'SensorReadProbe.tsx', 'SensorReadProbe.test.tsx', 'SensorTemplateWorkspace.tsx', 'sensor-onboarding.css',
        'test/onboarding-preview.tsx',
    )}
    assert set(changed) <= allowed, 'UNRELATED_FRONTEND_CHANGE'
    OUT.mkdir(parents=True, exist_ok=True)
    archive = OUT / 'frontend.tar.gz'
    with tarfile.open(archive, 'w:gz') as package:
        for path in paths:
            package.add(path, arcname=path.relative_to(BUILD).as_posix())
    source = {p.relative_to(ROOT).as_posix(): sha(p.read_bytes()) for p in sorted((ROOT / 'admin-web/src').rglob('*')) if p.is_file()}
    source_raw = json.dumps(source, indent=2, sort_keys=True).encode()
    (OUT / 'source-manifest.json').write_bytes(source_raw)
    manifest = {'commit': git('rev-parse', 'HEAD'), 'source_base': BASELINE, 'source_snapshot_sha256': sha(source_raw),
                'scope': 'frontend-only: guided sensor onboarding; no device, backend or telemetry writes',
                'build_env': {'VITE_ADMIN_MODE': 'api', 'VITE_DISEASE_DEMO_ENABLED': '1', 'VITE_PATHOGEN_REPORTS_ENABLED': 'unset'},
                'expected_index': EXPECTED_INDEX, 'expected_vhost': EXPECTED_VHOST,
                'archive_sha256': sha(archive.read_bytes()),
                'files': {p.relative_to(BUILD).as_posix(): {'sha256': sha(p.read_bytes()), 'size': p.stat().st_size} for p in paths}}
    raw = json.dumps(manifest, indent=2, sort_keys=True).encode()
    (OUT / 'manifest.json').write_bytes(raw)
    installer = (ROOT / 'scripts/install_sensor_onboarding_static.py').read_text()
    assert installer.count('@MANIFEST_SHA@') == 1
    (OUT / 'install_edge.py').write_text(installer.replace('@MANIFEST_SHA@', sha(raw)))
    with tarfile.open(archive) as package:
        assert set(package.getnames()) == set(manifest['files'])
        for name, record in manifest['files'].items():
            assert sha(package.extractfile(name).read()) == record['sha256']
    print(json.dumps({'package': str(OUT), 'commit': manifest['commit'], 'index_sha256': manifest['files']['index.html']['sha256'], 'archive_sha256': manifest['archive_sha256'], 'manifest_sha256': sha(raw), 'files': len(paths)}))


if __name__ == '__main__':
    main()
