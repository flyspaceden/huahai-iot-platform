"""Release rejects unbound inputs before mutations and restores the old index on failure."""
import importlib.util
import json
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('station_release', ROOT / 'scripts/install_station_address_release.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


def candidate(tmp_path):
    stage = tmp_path / 'stage'
    files = {'backend/' + name: b'x = 1\n' for name in release.NAMES}
    files.update({'station-address.sql': b'-- SQL\n', 'install_station_address_release.py': b'# installer\n',
        'frontend/index.html': b'<script src="/assets/index-AbCdEf12.js"></script>',
        'frontend/assets/index-AbCdEf12.js': b'console.log("candidate")'})
    for name, raw in files.items():
        path = stage / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    manifest = {'sources': {name: {'before': 'unused'} for name in release.NAMES},
        'files': {name: release.sha(raw) for name, raw in files.items()}, 'edge_index_before': release.sha(b'old index')}
    return stage, manifest


def save_manifest(stage, manifest):
    raw = json.dumps(manifest).encode()
    (stage / 'manifest.json').write_bytes(raw)
    return release.sha(raw)


@pytest.mark.parametrize('missing', ['backend/' + name for name in sorted(release.NAMES)] + [
    'station-address.sql', 'install_station_address_release.py', 'frontend/index.html', 'frontend/assets/index-AbCdEf12.js'])
def test_reject_missing_manifest_entry_even_when_file_remains(tmp_path, missing):
    stage, manifest = candidate(tmp_path)
    manifest['files'].pop(missing)
    before = {str(p): p.read_bytes() for p in stage.rglob('*') if p.is_file()}
    with pytest.raises(AssertionError):
        release.validate_candidate(stage, save_manifest(stage, manifest))
    assert all(Path(name).read_bytes() == raw for name, raw in before.items())


def test_reject_tampered_file(tmp_path):
    stage, manifest = candidate(tmp_path)
    digest = save_manifest(stage, manifest)
    (stage / 'backend/models.py').write_text('tampered')
    with pytest.raises(AssertionError):
        release.validate_candidate(stage, digest)


def test_failed_edge_index_switch_restores_old_index_and_keeps_assets(tmp_path, monkeypatch):
    stage, manifest = candidate(tmp_path)
    digest = save_manifest(stage, manifest)
    release.validate_candidate(stage, digest)
    static = tmp_path / 'static'
    static.mkdir()
    index = static / 'index.html'
    index.write_bytes(b'old index')
    old_asset = static / 'assets/previous-old.js'
    old_asset.parent.mkdir()
    old_asset.write_bytes(b'old asset')
    monkeypatch.setattr(release, 'STAGE', stage)
    monkeypatch.setattr(release, 'STATIC', static)
    monkeypatch.setattr(release, 'BACKUP', tmp_path / 'backup')
    actual_atomic = release.atomic

    def atomic(path, raw, mode=0o644, uid=0, gid=0):
        if path == index and raw != b'old index':
            raise OSError('injected index switch failure')
        actual_atomic(path, raw, mode, os.getuid(), os.getgid())

    monkeypatch.setattr(release, 'atomic', atomic)
    with pytest.raises(RuntimeError, match='EDGE_DEPLOY_FAILED'):
        release.install_edge(manifest, digest, True)
    assert index.read_bytes() == b'old index'
    assert old_asset.read_bytes() == b'old asset'
    assert (Path(str(tmp_path / 'backup') + '-edge') / 'index-before.html').read_bytes() == b'old index'
