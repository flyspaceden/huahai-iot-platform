"""发布获准的静态前端：保留旧资源，只原子切换入口，不改服务与配置。"""
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tarfile

INCOMING = Path('/tmp/huahai-sensor-onboarding-20261010-r2')
ROOT = Path('/var/www/huahai-iot-admin/dist/api')
BASE = Path('/data/backups/huahai-sensor-onboarding-20261010-r2/edge')
VHOST = Path('/www/server/panel/vhost/nginx/iot-admin.huahainongke.com.conf')
HOST = 'iot-admin.huahainongke.com'
EXPECTED_MANIFEST_SHA = '@MANIFEST_SHA@'

def digest(data):
    return hashlib.sha256(data).hexdigest()

def sha(path):
    return digest(path.read_bytes())

def run(args, timeout=30):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout).stdout

def served(path):
    return run(['curl', '-fsS', '--max-time', '20', '--resolve', HOST + ':443:127.0.0.1', 'https://' + HOST + '/' + path])

def anonymous_status():
    return run(['curl', '-sS', '-o', '/dev/null', '-w', '%{http_code}', '--max-time', '20', '--resolve', HOST + ':443:127.0.0.1', 'https://' + HOST + '/api/iot/admin/v1/screens']).decode()

def atomic(path, data):
    assert not path.is_symlink()
    meta = path.stat() if path.exists() else (ROOT / 'index.html').stat()
    temp = path.with_name('.' + path.name + '.market-entry-new')
    created = False
    try:
        with temp.open('xb') as stream:
            created = True
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chown(temp, meta.st_uid, meta.st_gid)
        os.chmod(temp, stat.S_IMODE(meta.st_mode))
        assert sha(temp) == digest(data)
        os.replace(temp, path)
        directory = os.open(str(path.parent), os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if created and temp.exists():
            temp.unlink()

def interrupted(signum, frame):
    raise RuntimeError('Release interrupted')

assert os.geteuid() == 0
assert len(sys.argv) == 2 and sys.argv[1] in ('--check', '--apply', '--rollback')
os.umask(0o077)
for sig in (signal.SIGTERM, signal.SIGHUP):
    signal.signal(sig, interrupted)
locks = []
for lock_path in ('/run/huahai-aquaculture-release.lock', '/run/huahai-screen-static-release.lock', '/run/huahai-gateway-release.lock'):
    lock = open(lock_path, 'a+')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    locks.append(lock)

assert not ROOT.is_symlink() and not (ROOT / 'assets').is_symlink()
manifest_root = BASE if sys.argv[1] == '--rollback' else INCOMING
assert not manifest_root.is_symlink() and not (manifest_root / 'manifest.json').is_symlink()
assert sha(manifest_root / 'manifest.json') == EXPECTED_MANIFEST_SHA
manifest = json.loads((manifest_root / 'manifest.json').read_text())
assert sha(VHOST) == manifest['expected_vhost'], 'Vhost drift'
assert not (ROOT / 'index.html').is_symlink()
run(['nginx', '-t'])
assert anonymous_status() == '401', 'Anonymous API gate changed'

if sys.argv[1] == '--rollback':
    assert BASE.is_dir() and not BASE.is_symlink()
    backup = BASE / 'index-before.html'
    assert not backup.is_symlink() and sha(backup) == manifest['expected_index']
    assert sha(ROOT / 'index.html') == manifest['files']['index.html']['sha256'], 'Refuse to replace another release'
    atomic(ROOT / 'index.html', backup.read_bytes())
    assert digest(served('screens/overview')) == manifest['expected_index']
    print(json.dumps({'status': 'ROLLED_BACK', 'index_sha256': sha(ROOT / 'index.html')}), flush=True)
    sys.exit(0)

assert sha(ROOT / 'index.html') == manifest['expected_index'], 'Frontend drift'
assert digest(served('screens/overview')) == manifest['expected_index'], 'Served frontend drift'
archive = (INCOMING / 'frontend.tar.gz').read_bytes()
assert digest(archive) == manifest['archive_sha256']
files = {}
with tarfile.open(fileobj=io.BytesIO(archive), mode='r:gz') as tar:
    members = tar.getmembers()
    assert len(members) == len(manifest['files']) == 7
    assert {member.name for member in members} == set(manifest['files'])
    for member in members:
        assert member.isfile()
        assert member.name == 'index.html' or re.fullmatch(r'assets/[A-Za-z0-9_.-]+', member.name)
        assert member.size == manifest['files'][member.name]['size'] and member.size < 2_000_000
        data = tar.extractfile(member).read()
        assert digest(data) == manifest['files'][member.name]['sha256']
        target = ROOT / member.name
        assert not target.is_symlink()
        if member.name != 'index.html' and target.exists():
            assert sha(target) == digest(data), 'Asset collision'
        files[member.name] = data

assert not BASE.exists(), 'Release backup already exists; inspect before retry'
if sys.argv[1] == '--check':
    print(json.dumps({'status': 'DRY_RUN_READY', 'commit': manifest['commit'], 'files': len(files)}), flush=True)
    sys.exit(0)

BASE.mkdir(parents=True, mode=0o700)
old = (ROOT / 'index.html').read_bytes()
(BASE / 'index-before.html').write_bytes(old)
(BASE / 'manifest.json').write_bytes((INCOMING / 'manifest.json').read_bytes())
(BASE / 'install_edge.py').write_bytes(Path(__file__).read_bytes())
run(['tar', '-czf', str(BASE / 'static-before.tar.gz'), '-C', str(ROOT.parent), 'api'], timeout=180)
switched = False
try:
    for name, data in files.items():
        if name != 'index.html' and not (ROOT / name).exists():
            atomic(ROOT / name, data)
    assert sha(ROOT / 'index.html') == manifest['expected_index']
    assert sha(VHOST) == manifest['expected_vhost']
    # 提前标记，任何原子切换后的异常均进入恢复旧入口路径。
    switched = True
    atomic(ROOT / 'index.html', files['index.html'])
    for name, data in files.items():
        assert digest(served('screens/overview' if name == 'index.html' else name)) == digest(data)
    assert anonymous_status() == '401'
    assert sha(VHOST) == manifest['expected_vhost']
    receipt = {'status': 'APPLIED', 'commit': manifest['commit'], 'index_sha256': sha(ROOT / 'index.html'), 'files': len(files), 'backup': str(BASE), 'vhost_unchanged': True, 'anonymous_api': 401}
    (BASE / 'receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
except BaseException:
    if switched:
        atomic(ROOT / 'index.html', old)
        assert digest(served('screens/overview')) == manifest['expected_index']
    raise
print(json.dumps(receipt), flush=True)
