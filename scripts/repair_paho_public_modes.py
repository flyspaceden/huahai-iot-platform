"""One scoped public-code permission repair. Requires reviewed root execution.

No package install, account changes, network connection, secrets or service start.
Validate all bytes first; fail closed on path/inode/content drift. A mid-operation
failure may leave some public files readable and is reported, never retried here.
"""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import types

PYTHON = '/opt/huahai-iot-platform/.venv/bin/python'
SITE = Path('/opt/huahai-iot-platform/.venv/lib/python3.12/site-packages')
ROOTS = (SITE / 'paho', SITE / 'paho_mqtt-2.1.0.dist-info')
VALIDATOR = Path('/root/huahai-mqtt-recovery-740db80/mqtt_step1_recovery.py')
VALIDATOR_SHA = 'c6c1d4c76ceb78ac0a0c9b51d1ddbbfe12995c76f96a76aa488b76e221dd71b3'
WHEEL = Path('/root/huahai-mqtt-recovery-740db80/paho_mqtt-2.1.0-py3-none-any.whl')
WHEEL_SHA = '6db9ba9b34ed5bc6b6e3812718c7e06e2fd7444540df2455d2c51bd58808feee'
MAX_BYTES = 32 * 1024 * 1024


class RepairError(RuntimeError):
    pass


def need(ok, code):
    if not ok:
        raise RepairError(code)


def parents(path):
    for parent in path.parents:
        s = parent.lstat()
        need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and s.st_gid == 0
             and not s.st_mode & 0o022, 'UNTRUSTED_PARENT')


def no_acl(path):
    need(not any(n in ('system.posix_acl_access', 'system.posix_acl_default')
                 for n in os.listxattr(path, follow_symlinks=False)), 'UNEXPECTED_ACL')


def record(path, return_bytes=False):
    parents(path)
    no_acl(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        s = os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and s.st_gid == 0
             and s.st_nlink == 1 and not s.st_mode & 0o022 and s.st_size <= MAX_BYTES,
             'UNTRUSTED_FILE')
        raw = f.read(MAX_BYTES + 1)
        after = os.fstat(f.fileno())
        need(len(raw) == s.st_size and (s.st_size, s.st_mtime_ns) ==
             (after.st_size, after.st_mtime_ns), 'FILE_CHANGED_DURING_READ')
    result = (s.st_dev, s.st_ino, s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode),
              s.st_size, s.st_mtime_ns, hashlib.sha256(raw).hexdigest())
    return raw if return_bytes else result


def directory(path):
    parents(path)
    no_acl(path)
    s = path.lstat()
    need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and s.st_gid == 0
         and not s.st_mode & 0o022, 'UNTRUSTED_DIRECTORY')
    return (s.st_dev, s.st_ino, s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode),
            tuple(sorted(p.name for p in path.iterdir())))


def tree():
    result = {}
    for root in ROOTS:
        directory(root)
        for path in (root, *sorted(root.rglob('*'))):
            s = path.lstat()
            if stat.S_ISDIR(s.st_mode):
                result[path] = ('directory', directory(path))
            else:
                need(stat.S_ISREG(s.st_mode), 'SPECIAL_OR_SYMLINK_FILE')
                result[path] = ('file', record(path))
    return result


def main():
    sys.dont_write_bytecode = True
    need(sys.platform == 'linux' and os.geteuid() == 0, 'LINUX_ROOT_REQUIRED')
    need(Path(sys.executable).resolve() == Path(PYTHON).resolve(), 'WRONG_PYTHON')
    os.umask(0o077)
    record(Path(__file__).absolute())
    validator_bytes = record(VALIDATOR, True)
    need(hashlib.sha256(validator_bytes).hexdigest() == VALIDATOR_SHA, 'VALIDATOR_HASH_MISMATCH')
    need(record(WHEEL)[-1] == WHEEL_SHA, 'WHEEL_HASH_MISMATCH')
    module = types.ModuleType('reviewed_paho_validator')
    exec(compile(validator_bytes, str(VALIDATOR), 'exec'), module.__dict__)
    module.verify_paho_files(WHEEL, SITE, lambda p: record(p, True), directory)
    before = tree()
    need(tree() == before, 'TREE_CHANGED_BEFORE_REPAIR')
    changed = 0
    try:
        for path, (kind, expected) in sorted(before.items()):
            current = directory(path) if kind == 'directory' else record(path)
            need(current == expected, 'TARGET_CHANGED_BEFORE_CHMOD')
            mode = 0o755 if kind == 'directory' else 0o644
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            if kind == 'directory':
                flags |= os.O_DIRECTORY
            fd = os.open(path, flags)
            try:
                s = os.fstat(fd)
                need((s.st_dev, s.st_ino, s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode))
                     == expected[:5], 'OPEN_TARGET_CHANGED')
                if kind == 'file':
                    digest = hashlib.sha256()
                    count = 0
                    while True:
                        chunk = os.read(fd, 1024 * 1024)
                        if not chunk:
                            break
                        count += len(chunk)
                        need(count <= MAX_BYTES, 'OPEN_FILE_SIZE_CHANGED')
                        digest.update(chunk)
                    need(count == expected[5] and digest.hexdigest() == expected[-1], 'OPEN_FILE_CONTENT_CHANGED')
                else:
                    need(tuple(sorted(os.listdir(fd))) == expected[5], 'OPEN_DIRECTORY_CHANGED')
                os.fchmod(fd, mode)
                os.fsync(fd)
            finally:
                os.close(fd)
            changed += 1
        module.verify_paho_files(WHEEL, SITE, lambda p: record(p, True), directory)
        after = tree()
        need(set(before) == set(after), 'TREE_MEMBERS_CHANGED')
        for path, (kind, old) in before.items():
            new_kind, current = after[path]
            need(kind == new_kind and current[:4] == old[:4]
                 and current[5:] == old[5:] and current[4] == (0o755 if kind == 'directory' else 0o644),
                 'POST_REPAIR_CONTENT_OR_IDENTITY_DRIFT')
        for uid in (995, 994):
            code = ('import os; os.setgroups([]); os.setgid(' + str(uid) + '); os.setuid(' + str(uid)
                    + '); import paho.mqtt.client as c; assert c.__file__ == '
                    + repr(str(SITE / 'paho/mqtt/client.py')) + '; print("IMPORT_OK")')
            result = subprocess.run([PYTHON, '-I', '-B', '-c', code], capture_output=True,
                                    text=True, timeout=15)
            need(result.returncode == 0 and result.stdout.strip() == 'IMPORT_OK', 'SERVICE_UID_IMPORT_FAILED')
        print(json.dumps({'status': 'PAHO_PUBLIC_CODE_MODES_REPAIRED', 'paths_verified': len(after),
                          'directory_mode': '0755', 'file_mode': '0644',
                          'service_uid_imports': {'995': 'OK', '994': 'OK'}, 'services_started': False}))
    except BaseException:
        print(json.dumps({'status': 'FAILED_PARTIAL_MODE_REPAIR', 'paths_processed': changed}))
        raise


if __name__ == '__main__':
    try:
        main()
    except BaseException as e:
        code = str(e) if isinstance(e, RepairError) else 'REPAIR_FAILED_REVIEW_REQUIRED'
        print(json.dumps({'status': 'FAILED', 'reason': code}))
        raise SystemExit(1)
