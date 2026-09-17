"""Deploy only refresh UI assets; preserve authentication and other HTML edits."""
import fcntl
import hashlib
import os
from pathlib import Path
import shutil
import tarfile

backup = Path('/data/backups/huahai-refresh30-20260917')
screen = Path('/www/wwwroot/huahainongke.com/screen')
admin = Path('/var/www/huahai-iot-admin/dist/api')
lock = os.open('/run/huahai-aquaculture-release.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
def sha(raw): return hashlib.sha256(raw).hexdigest()
checks = {
 'app.js': ('d6ca12c41e67bcb16fd8e7e4bca225f30acbf48c187fcbb37bedabb2483a83b9',
            '323f9bc7cef18433b413109d833bbf3d1a4933cc16ed6f689f9083afe36ef886'),
 'huahai-dashboard-client.js': ('8b1af2974e0ae3c5022268a838e168af06f4c59198651e28b1757dcc4b61bdb0',
                              '0eef4b6eef5bd2256cc37f125bf91a2eac384ed5ef1e6a1a1c19cf589d1819bb'),
}
for name,(before,after) in checks.items():
 assert sha((screen/name).read_bytes()) == before
 assert sha((backup/name).read_bytes()) == after
assert sha((admin/'index.html').read_bytes()) == 'aa895ce6fedc82bb709574aabbcc793d6b0230f5e2bf58c2af796d151c098e40'
assert sha((backup/'refresh30-admin-20260917.tar.gz').read_bytes()) == 'dafb33493d21aa4786f6ab6f08059ab3728da29be39fbbff65ca9ae1223b40b7'
index = (screen/'index.html').read_text()
assert index.count('./app.js?v=20260917-dynamic-sites2') == 1
assert not (backup/'screen-before').exists()
(backup/'screen-before').mkdir(mode=0o700)
for name in (*checks,'index.html'): shutil.copy2(screen/name,backup/'screen-before'/name)
shutil.copy2(admin/'index.html',backup/'admin-index-before.html')
with tarfile.open(backup/'refresh30-admin-20260917.tar.gz') as archive:
 members = [m for m in archive.getmembers() if not m.isdir()]
 assert {m.name for m in members} == {'./index.html','./assets/index-wiBywWXE.css','./assets/index-BhJGfSZs.js'}
 assert all(m.isfile() for m in members)
 assets = {m.name[2:]:archive.extractfile(m).read() for m in members}
def atomic(path,raw):
 assert not path.is_symlink()
 info=path.stat() if path.exists() else (admin/'index.html').stat()
 tmp=path.with_name(path.name+'.refresh-new')
 fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
 with os.fdopen(fd,'wb') as out:
  out.write(raw);out.flush();os.fsync(out.fileno())
 os.chmod(tmp,info.st_mode&0o777);os.chown(tmp,info.st_uid,info.st_gid)
 os.replace(tmp,path)
try:
 for name in ['huahai-dashboard-client.js','app.js']: atomic(screen/name,(backup/name).read_bytes())
 for name,raw in assets.items():
  if name=='index.html':continue
  if (admin/name).exists(): assert (admin/name).read_bytes()==raw
  else: atomic(admin/name,raw)
 atomic(screen/'index.html',index.replace('./app.js?v=20260917-dynamic-sites2','./app.js?v=20260917-refresh30').encode())
 atomic(admin/'index.html',assets['index.html'])
except Exception:
 for name in (*checks,'index.html'): atomic(screen/name,(backup/'screen-before'/name).read_bytes())
 atomic(admin/'index.html',(backup/'admin-index-before.html').read_bytes())
 raise
print('REFRESH30_DEPLOYED_SCREEN_AND_ADMIN')
