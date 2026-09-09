#!/usr/bin/python3
"""Console-approved actions only. The SSH principal cannot supply execution inputs."""
import hashlib
import json
import os
from pathlib import Path
import re
import select
import signal
import stat
import subprocess
import sys
import time
import fcntl

ROOT = Path('/etc/huahai-deploy')
STATE = Path('/var/lib/huahai-deploy')
PYTHON = '/opt/huahai-iot-platform/.venv/bin/python'
ID = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}\Z')
SHA = re.compile(r'[0-9a-f]{64}\Z')
CODE = re.compile(r'[A-Z][A-Z0-9_]{0,63}\Z')


class Rejected(Exception):
    pass


def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise Rejected('DUPLICATE_FIELD')
            result[key] = value
        return result
    def constant(_):
        raise Rejected('NONFINITE_JSON')
    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, UnicodeError, TypeError):
        raise Rejected('INVALID_JSON') from None


def request(raw):
    if len(raw) > 4096:
        raise Rejected('REQUEST_TOO_LARGE')
    obj = strict_json(raw)
    if not isinstance(obj, dict) or set(obj) != {'action_id'} or not isinstance(obj['action_id'], str) or not ID.fullmatch(obj['action_id']):
        raise Rejected('INVALID_REQUEST')
    return obj['action_id']


def registry(raw):
    obj = strict_json(raw)
    if not isinstance(obj, dict) or set(obj) != {'version', 'actions'} or type(obj['version']) is not int or obj['version'] != 1 or not isinstance(obj['actions'], dict):
        raise Rejected('INVALID_REGISTRY')
    for key, action in obj['actions'].items():
        if not ID.fullmatch(key) or not isinstance(action, dict) or set(action) != {'argv', 'files', 'read_only', 'timeout', 'codes', 'hash_fields', 'boolean_fields'}:
            raise Rejected('INVALID_ACTION')
        argv = action['argv']
        if not isinstance(argv, list) or len(argv) < 4 or argv[:3] != [PYTHON, '-I', '-B'] or any(not isinstance(x, str) or '\x00' in x for x in argv):
            raise Rejected('INVALID_ARGV')
        files = action['files']
        if not isinstance(files, dict) or argv[3] not in files or not files:
            raise Rejected('UNAPPROVED_SCRIPT')
        for path, digest in files.items():
            if not path.startswith('/') or '..' in Path(path).parts or not isinstance(digest, str) or not SHA.fullmatch(digest):
                raise Rejected('INVALID_APPROVAL')
        if type(action['read_only']) is not bool or type(action['timeout']) is not int or not 1 <= action['timeout'] <= 900:
            raise Rejected('INVALID_LIMIT')
        if not isinstance(action['codes'], list) or not action['codes'] or any(not isinstance(c, str) or not CODE.fullmatch(c) for c in action['codes']):
            raise Rejected('INVALID_CODES')
        if not isinstance(action['hash_fields'], list) or any(not isinstance(c, str) or not ID.fullmatch(c) for c in action['hash_fields']) or 'status' in action['hash_fields']:
            raise Rejected('INVALID_HASH_FIELDS')
        boolean_fields = action['boolean_fields']
        if not isinstance(boolean_fields, list) or any(not isinstance(c, str) or not ID.fullmatch(c) for c in boolean_fields):
            raise Rejected('INVALID_BOOLEAN_FIELDS')
        all_fields = ['status', *action['hash_fields'], *boolean_fields]
        if len(set(all_fields)) != len(all_fields):
            raise Rejected('DUPLICATE_RESULT_FIELDS')
    return obj['actions']


def trusted(path, private=False, allow_links=False):
    """Validate lexical parents and, for the fixed interpreter only, symlink targets."""
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise Rejected('UNTRUSTED_PATH')
    seen = set()
    def walk(target):
        if str(target) in seen:
            raise Rejected('LINK_LOOP')
        seen.add(str(target))
        for item in reversed([target, *target.parents]):
            st = item.lstat()
            if st.st_uid != 0 or (not stat.S_ISLNK(st.st_mode) and st.st_mode & 0o022):
                raise Rejected('UNTRUSTED_OWNER_MODE')
            if stat.S_ISLNK(st.st_mode):
                if not allow_links:
                    raise Rejected('SYMLINK_DENIED')
                link = Path(os.readlink(item))
                walk(Path(os.path.abspath(item.parent / link)) if not link.is_absolute() else link)
            elif not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
                raise Rejected('SPECIAL_FILE_DENIED')
        return target.stat()
    st = walk(path)
    if private and st.st_mode & 0o077:
        raise Rejected('NOT_PRIVATE')
    return st


def read_trusted(path, limit=1048576, private=False):
    st = trusted(path, private=private)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > limit:
        raise Rejected('INVALID_FILE')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if os.fstat(fd) != st:
            raise Rejected('FILE_CHANGED')
        data = os.read(fd, limit + 1)
        if len(data) > limit:
            raise Rejected('FILE_TOO_LARGE')
        return data
    finally:
        os.close(fd)


def verify_action(action):
    trusted(PYTHON, allow_links=True)
    for path, expected in action['files'].items():
        if hashlib.sha256(read_trusted(path, limit=64 * 1024 * 1024)).hexdigest() != expected:
            raise Rejected('ARTIFACT_MISMATCH')


def sanitized_result(raw, action):
    obj = strict_json(raw)
    if not isinstance(obj, dict) or set(obj) != {'status', *action['hash_fields'], *action['boolean_fields']} or obj['status'] not in action['codes']:
        raise Rejected('INVALID_CHILD_RESULT')
    if any(not isinstance(obj[k], str) or not SHA.fullmatch(obj[k]) for k in action['hash_fields']):
        raise Rejected('INVALID_CHILD_RESULT')
    if any(type(obj[k]) is not bool for k in action['boolean_fields']):
        raise Rejected('INVALID_CHILD_RESULT')
    return obj


def execute(action):
    # No raw stderr is retained or returned. Bound stdout while draining it.
    proc = subprocess.Popen(action['argv'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1'},
                            cwd='/', start_new_session=True)
    data = bytearray()
    deadline = time.monotonic() + action['timeout']
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Rejected('ACTION_TIMEOUT')
            ready, _, _ = select.select([proc.stdout], [], [], min(remaining, .2))
            if ready:
                chunk = os.read(proc.stdout.fileno(), 8192)
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > 8192:
                    raise Rejected('CHILD_OUTPUT_LIMIT')
        if proc.wait(timeout=max(.001, deadline-time.monotonic())) != 0:
            raise Rejected('ACTION_FAILED')
        return sanitized_result(data, action)
    finally:
        # Kill remaining process-group children even if the leader exited.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
        proc.stdout.close()


class Journal:
    def __init__(self, root):
        self.root = Path(root)

    def write(self, name, value):
        fd = os.open(self.root / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            data = json.dumps(value, sort_keys=True).encode()
            with os.fdopen(fd, 'wb') as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            dfd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except BaseException:
            # Preserve any partial record; its existence permanently blocks replay.
            raise

    def begin(self, key, action):
        if (self.root / (key + '.started.json')).exists():
            raise Rejected('ACTION_ALREADY_ATTEMPTED')
        self.write(key + '.started.json', {'action_id': key, 'nonce': os.urandom(16).hex(), 'started_unix': time.time(), 'approval_sha256': hashlib.sha256(json.dumps(action, sort_keys=True).encode()).hexdigest()})

    def finish(self, key, result):
        self.write(key + '.finished.json', result)


def dispatch(raw, actions, journal, executor=execute, verifier=verify_action):
    key = request(raw)
    if key not in actions:
        raise Rejected('UNKNOWN_ACTION')
    action = actions[key]
    verifier(action)
    if not action['read_only']:
        journal.begin(key, action)
    try:
        result = executor(action)
    except Exception:
        if not action['read_only']:
            journal.finish(key, {'status': 'REQUIRES_ATTENTION'})
        raise
    if not action['read_only']:
        journal.finish(key, {'status': 'COMPLETED'})
    return {'status': 'COMPLETED', 'result': result}


def bounded_stdin():
    deadline = time.monotonic() + 10
    data = bytearray()
    while True:
        wait = deadline-time.monotonic()
        if wait <= 0 or not select.select([0], [], [], wait)[0]:
            raise Rejected('INPUT_TIMEOUT')
        chunk = os.read(0, 4097-len(data))
        if not chunk:
            return bytes(data)
        data.extend(chunk)
        if len(data) > 4096:
            raise Rejected('REQUEST_TOO_LARGE')


def main():
    try:
        if os.geteuid() != 0 or len(sys.argv) != 1:
            raise Rejected('INVOCATION_DENIED')
        os.umask(0o077)
        self_stat = trusted(Path(__file__).absolute())
        if not stat.S_ISREG(self_stat.st_mode) or self_stat.st_nlink != 1:
            raise Rejected('INVALID_DISPATCHER')
        if not stat.S_ISDIR(trusted(ROOT, private=True).st_mode) or not stat.S_ISDIR(trusted(STATE, private=True).st_mode):
            raise Rejected('INVALID_ROOT_DIRECTORY')
        actions = registry(read_trusted(ROOT / 'approved-actions.json', private=True))
        raw = bounded_stdin()
        lock = os.open(STATE / 'dispatcher.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            lock_stat = trusted(STATE / 'dispatcher.lock', private=True)
            if not stat.S_ISREG(lock_stat.st_mode) or lock_stat.st_nlink != 1 or os.fstat(lock) != lock_stat:
                raise Rejected('INVALID_LOCK')
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = dispatch(raw, actions, Journal(STATE))
        finally:
            os.close(lock)
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception:
        print('{"status":"REQUIRES_ATTENTION"}')
        return 1


if __name__ == '__main__':
    sys.exit(main())
