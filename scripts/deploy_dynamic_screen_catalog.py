"""Narrow screen app deployment; preserve other assets and password gate."""
import fcntl
import hashlib
import os
from pathlib import Path
import shutil

root = Path('/www/wwwroot/huahainongke.com/screen')
backup = Path('/data/backups/huahai-screen-catalog-20260917-v2')
candidate = backup / 'app-new.js'
lock = os.open('/run/huahai-aquaculture-release.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
assert hashlib.sha256((root/'app.js').read_bytes()).hexdigest() == 'c57572c6af84fa7da198231461b91418e84fd1ef3129b837a9a7fd984c7532f3'
assert hashlib.sha256(candidate.read_bytes()).hexdigest() == 'd6ca12c41e67bcb16fd8e7e4bca225f30acbf48c187fcbb37bedabb2483a83b9'
old_index = (root/'index.html').read_text()
assert old_index.count('./app.js?v=20260917-dynamic-sites') == 1
assert not (backup/'app-before.js').exists() and not (backup/'index-before.html').exists()
shutil.copy2(root/'app.js', backup/'app-before.js')
shutil.copy2(root/'index.html', backup/'index-before.html')
def replace(path, data):
    assert not path.is_symlink()
    info = path.stat()
    tmp = path.with_name(path.name+'.catalog-new')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd,'wb') as out:
        out.write(data); out.flush(); os.fsync(out.fileno())
    os.chmod(tmp, info.st_mode & 0o777); os.chown(tmp, info.st_uid, info.st_gid)
    os.replace(tmp,path)
try:
    replace(root/'app.js',candidate.read_bytes())
    replace(root/'index.html',old_index.replace('./app.js?v=20260917-dynamic-sites','./app.js?v=20260917-dynamic-sites2').encode())
except Exception:
    shutil.copy2(backup/'app-before.js',root/'app.js')
    shutil.copy2(backup/'index-before.html',root/'index.html')
    raise
print('SCREEN_DYNAMIC_CATALOG_DEPLOYED')
