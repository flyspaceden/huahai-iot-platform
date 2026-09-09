#!/usr/bin/env python3
"""Local review candidate: fixed IoT SSH transport installation, no approved actions.

Run through independent root console only. The package manifest pins exactly the
entry and dispatcher. No website key generation, SG changes or MQTT actions.
"""
import argparse
import base64
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import tempfile

ACCOUNT = 'huahai-deploy'
BASE = Path('/opt/huahai-deploy')
ETC = Path('/etc/huahai-deploy')
STATE = Path('/var/lib/huahai-deploy')
HOME = Path('/var/lib/huahai-deploy-home')
ENTRY = BASE / 'ssh-entry.sh'
DISPATCH = ETC / 'huahai_deploy_dispatcher.py'
REGISTRY = ETC / 'approved-actions.json'
AUTH = Path('/etc/ssh/authorized_keys/huahai-deploy')
DROP = Path('/etc/ssh/sshd_config.d/81-huahai-deploy.conf')
SUDO = Path('/etc/sudoers.d/huahai-deploy')
BACKUPS = Path('/var/backups/huahai-deploy-channel')
SUDO_COMMAND = '/usr/bin/python3 -I -S -B /etc/huahai-deploy/huahai_deploy_dispatcher.py'
FILES = {'ssh-entry.sh', 'huahai_deploy_dispatcher.py'}
TARGETS = {ENTRY, DISPATCH, REGISTRY, AUTH, DROP, SUDO}

def check(ok, code):
    if not ok:
        raise RuntimeError(code)

def sha(data):
    return hashlib.sha256(data).hexdigest()

def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':')).encode()

def trusted(path):
    path = Path(path)
    for p in [path, *path.parents]:
        s = p.lstat()
        check(not stat.S_ISLNK(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022, 'UNTRUSTED_PATH')
        check(stat.S_ISDIR(s.st_mode) or (p == path and stat.S_ISREG(s.st_mode) and s.st_nlink == 1), 'SPECIAL_PATH')

def read(path):
    trusted(path)
    check(Path(path).is_file() and Path(path).stat().st_size <= 4 * 1024 * 1024, 'INVALID_FILE')
    return Path(path).read_bytes()

def absent(path):
    p = Path(path)
    check(not p.exists() and not p.is_symlink(), 'TARGET_COLLISION')
    while not p.parent.exists():
        p = p.parent
        check(not p.is_symlink(), 'PARENT_SYMLINK')
    trusted(p.parent)

def public_key(data):
    check(len(data) <= 1024 and data.endswith(b'\n') and data.count(b'\n') == 1, 'INVALID_PUBLIC_KEY')
    fields = data.decode('ascii').strip().split()
    check(len(fields) in (2, 3) and fields[0] == 'ssh-ed25519', 'INVALID_PUBLIC_KEY')
    try:
        blob = base64.b64decode(fields[1], validate=True)
    except ValueError:
        raise RuntimeError('INVALID_PUBLIC_KEY') from None
    check(len(blob) == 51 and blob[:19] == b'\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20', 'INVALID_PUBLIC_KEY')
    return ' '.join(fields[:2])

def batch(value):
    check(re.fullmatch(r'\d{8}T\d{6}Z-[0-9a-f]{8}', value) is not None, 'INVALID_BATCH')
    return value

def run(argv):
    result = subprocess.run(argv, capture_output=True, timeout=30,
                            env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C'})
    check(result.returncode == 0, 'SUBPROCESS_FAILED')
    return result.stdout

def configs(key):
    flags = {'ForceCommand': str(ENTRY), 'AuthorizedKeysFile': str(AUTH),
             'AuthenticationMethods': 'publickey', 'PubkeyAuthentication': 'yes',
             'PasswordAuthentication': 'no', 'KbdInteractiveAuthentication': 'no',
             'PermitTTY': 'no', 'DisableForwarding': 'yes', 'AllowAgentForwarding': 'no',
             'AllowTcpForwarding': 'no', 'AllowStreamLocalForwarding': 'no',
             'X11Forwarding': 'no', 'PermitTunnel': 'no', 'PermitUserRC': 'no', 'MaxSessions': '1'}
    drop = f'Match User {ACCOUNT}\n' + ''.join(f'    {k} {v}\n' for k, v in flags.items()) + 'Match all\n'
    return {AUTH: (f'from="172.17.228.114/32",restrict,command="{ENTRY}" {key}\n'.encode(), 0o644),
            DROP: (drop.encode(), 0o644), SUDO: (f'{ACCOUNT} ALL=(root) NOPASSWD: NOSETENV: {SUDO_COMMAND}\n'.encode(), 0o440),
            REGISTRY: (canonical({'version': 1, 'actions': {}}) + b'\n', 0o600)}, flags

def effective(config=None, user=ACCOUNT, addr='172.17.228.114'):
    argv = ['/usr/sbin/sshd', '-T'] + (['-f', str(config)] if config else [])
    return run(argv + ['-C', f'user={user},host=huahai-iot,addr={addr},laddr=172.17.228.115,lport=22'])

def verify_flags(config=None):
    actual = dict(line.split(' ', 1) for line in effective(config).decode().splitlines())
    check(all(actual.get(k.lower()) == v for k, v in configs('')[1].items()), 'SSH_EFFECTIVE_MISMATCH')

def candidate(config):
    with tempfile.TemporaryDirectory(prefix='huahai-deploy-check-') as root:
        root = Path(root)
        drops = root / 'drops'
        drops.mkdir()
        for p in Path('/etc/ssh/sshd_config.d').iterdir():
            (drops / p.name).write_bytes(read(p))
        (drops / DROP.name).write_bytes(config[DROP][0])
        text = read('/etc/ssh/sshd_config').decode()
        check(len(re.findall(r'(?m)^Include /etc/ssh/sshd_config\.d/\*\.conf\s*$', text)) == 1, 'SSH_INCLUDE_LAYOUT')
        main = root / 'sshd_config'
        main.write_text(text.replace('/etc/ssh/sshd_config.d/*.conf', str(drops / '*.conf')))
        sudo = root / 'sudoers'
        sudo.write_bytes(config[SUDO][0])
        run(['/usr/sbin/visudo', '-cf', str(sudo)])
        run(['/usr/sbin/sshd', '-t', '-f', str(main)])
        verify_flags(main)
        for user in ('root', 'huahai-cert-sync'):
            for addr in ('172.17.228.114', '47.96.60.1', '118.31.243.1'):
                check(effective(main, user, addr) == effective(None, user, addr), 'EXISTING_SSH_CHANGED')

def payload(args):
    check(sha(read(__file__)) == args.script_sha, 'SCRIPT_SHA')
    manifest = read(args.manifest)
    check(sha(manifest) == args.package_sha, 'PACKAGE_SHA')
    values = json.loads(manifest)
    check(set(values) == FILES, 'PACKAGE_MEMBERS')
    out = {}
    for name, expected in values.items():
        check(isinstance(expected, str) and re.fullmatch('[0-9a-f]{64}', expected), 'PACKAGE_DIGEST')
        data = read(Path(args.package_dir) / name)
        check(sha(data) == expected, 'PAYLOAD_SHA')
        out[ENTRY if name == 'ssh-entry.sh' else DISPATCH] = (data, 0o755 if name.endswith('.sh') else 0o600)
    key = read(args.public_key)
    check(sha(key) == args.public_key_sha, 'PUBLIC_KEY_SHA')
    out.update(configs(public_key(key))[0])
    return out

def baseline():
    paths = [Path('/etc/ssh/sshd_config'), Path('/etc/sudoers')]
    for folder in ('/etc/ssh/sshd_config.d', '/etc/sudoers.d', '/etc/ssh/authorized_keys'):
        trusted(folder)
        paths.extend(sorted(Path(folder).iterdir()))
    return {str(p): sha(read(p)) for p in paths}

def preflight(args):
    files = payload(args)
    batch(args.batch)
    addresses = json.loads(run(['/usr/sbin/ip', '-j', '-4', 'address', 'show']))
    local = {a.get('local') for interface in addresses for a in interface.get('addr_info', [])}
    check('172.17.228.115' in local and '172.17.228.114' not in local, 'WRONG_TARGET_HOST')
    for p in [BASE, ETC, STATE, HOME, *TARGETS, BACKUPS / args.batch]:
        absent(p)
    for getter in (pwd.getpwnam, grp.getgrnam):
        try:
            getter(ACCOUNT)
        except KeyError:
            pass
        else:
            raise RuntimeError('ACCOUNT_COLLISION')
    state = {'batch': args.batch, 'script': args.script_sha, 'package': args.package_sha,
             'key': args.public_key_sha, 'baseline': baseline(), 'machine': sha(read('/etc/machine-id'))}
    run(['/usr/sbin/sshd', '-t'])
    run(['/usr/sbin/visudo', '-c'])
    candidate(files)
    return state

def write_new(path, data, mode, on_created=None):
    absent(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, 'wb') as f:
        if on_created is not None:
            s = os.fstat(f.fileno())
            on_created(s.st_dev, s.st_ino)
        os.fchmod(f.fileno(), mode)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    parent = os.open(Path(path).parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)

def verify(args):
    for p, (data, mode) in payload(args).items():
        check(read(p) == data and stat.S_IMODE(p.stat().st_mode) == mode, 'INSTALLED_FILE_DRIFT')
    for p, mode in ((BASE, 0o755), (ETC, 0o700), (STATE, 0o700), (HOME, 0o755)):
        trusted(p)
        check(stat.S_IMODE(p.stat().st_mode) == mode, 'DIRECTORY_MODE')
    user = pwd.getpwnam(ACCOUNT)
    group = grp.getgrnam(ACCOUNT)
    check(user.pw_gid == group.gr_gid and set(os.getgrouplist(ACCOUNT, group.gr_gid)) == {group.gr_gid}
          and user.pw_shell == '/bin/sh' and user.pw_dir == str(HOME)
          and user.pw_gecos == 'huahai-deploy-' + batch(args.batch), 'ACCOUNT_DRIFT')
    import spwd
    check(spwd.getspnam(ACCOUNT).sp_pwdp.startswith('!'), 'PASSWORD_NOT_LOCKED')
    verify_flags()
    run(['/usr/sbin/sshd', '-t'])
    run(['/usr/sbin/visudo', '-c'])

def apply(args):
    reviewed = read(args.preflight)
    check(sha(reviewed) == args.preflight_sha and json.loads(reviewed) == preflight(args), 'PREFLIGHT_DRIFT')
    files = payload(args)
    if not BACKUPS.exists():
        BACKUPS.mkdir(mode=0o700)
    trusted(BACKUPS)
    folder = BACKUPS / batch(args.batch)
    folder.mkdir(mode=0o700)
    write_new(folder / 'preflight.json', reviewed, 0o600)
    for i, (p, digest) in enumerate(json.loads(reviewed)['baseline'].items()):
        data = read(p)
        check(sha(data) == digest, 'BASELINE_DRIFT')
        write_new(folder / f'baseline-{i}.bin', data, 0o600)
    marker = 'huahai-deploy-' + args.batch
    created = []
    owned_uid = None
    try:
        for p, mode in ((BASE, 0o755), (ETC, 0o700), (STATE, 0o700), (HOME, 0o755)):
            p.mkdir(mode=mode)
            p.chmod(mode)
        write_new(folder / 'account-intent.json', canonical({'marker': marker}), 0o600)
        run(['/usr/sbin/useradd', '--system', '--user-group', '--no-create-home', '--home-dir', str(HOME),
             '--shell', '/bin/sh', '--password', '!', '--comment', marker, ACCOUNT])
        account = pwd.getpwnam(ACCOUNT)
        check(account.pw_gecos == marker and account.pw_uid != 0, 'CREATED_ACCOUNT_MISMATCH')
        owned_uid = account.pw_uid
        write_new(folder / 'account-owned.json', canonical({'marker': marker, 'uid': owned_uid, 'gid': account.pw_gid}), 0o600)
        for i, (p, (data, mode)) in enumerate(files.items()):
            write_new(folder / f'file-intent-{i}.json', canonical({'path': str(p), 'sha': sha(data)}), 0o600)
            def record_created(dev, ino, p=p, data=data, i=i):
                created.append((p, sha(data), dev, ino))
                write_new(folder / f'file-owned-{i}.json', canonical({'path': str(p), 'sha': sha(data), 'dev': dev, 'ino': ino}), 0o600)
            write_new(p, data, mode, record_created)
        verify(args)
        for p, digest in json.loads(reviewed)['baseline'].items():
            check(sha(read(p)) == digest, 'EXISTING_SECURITY_CONFIG_CHANGED')
        run(['/usr/bin/systemctl', 'reload', 'ssh'])
        write_new(folder / 'verified.json', canonical({'status': 'EMPTY_REGISTRY_INSTALLED'}), 0o600)
    except BaseException:
        errors = []
        try:
            account = pwd.getpwnam(ACCOUNT)
            check(account.pw_gecos == marker and (owned_uid is None or account.pw_uid == owned_uid), 'ROLLBACK_ACCOUNT_DRIFT')
            run(['/usr/sbin/usermod', '-L', '-e', '1', '-s', '/usr/sbin/nologin', ACCOUNT])
        except KeyError:
            pass
        except Exception:
            errors.append('ACCOUNT_LOCK')
        priority = {AUTH: 0, SUDO: 1, DROP: 2}
        for i, (p, digest, dev, ino) in enumerate(sorted(created, key=lambda item: priority.get(item[0], 3))):
            try:
                if not p.exists() and not p.is_symlink():
                    continue
                verify_owned(p, digest, dev, ino)
                write_new(folder / f'quarantined-{i}.bin', read(p), 0o600)
                verify_owned(p, digest, dev, ino)
                p.unlink()
            except Exception:
                errors.append('FILE_QUARANTINE')
        try:
            run(['/usr/sbin/sshd', '-t'])
            run(['/usr/sbin/visudo', '-c'])
            run(['/usr/bin/systemctl', 'reload', 'ssh'])
        except Exception:
            errors.append('SSH_RELOAD')
        write_new(folder / 'failure.json', canonical({'errors': errors, 'account_retained': True}), 0o600)
        raise RuntimeError('ROLLBACK_INCOMPLETE' if errors else 'FAILED_NEW_GRANTS_REMOVED') from None

def verify_owned(path, digest, dev, ino):
    s = path.lstat()
    check(path in TARGETS and (s.st_dev, s.st_ino) == (dev, ino)
          and sha(read(path)) == digest, 'ROLLBACK_FILE_DRIFT')

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('preflight', 'apply', 'verify'))
    for name in ('batch', 'script-sha', 'manifest', 'package-dir', 'package-sha', 'public-key', 'public-key-sha'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--preflight')
    parser.add_argument('--preflight-sha')
    args = parser.parse_args()
    check(os.geteuid() == 0, 'ROOT_CONSOLE_REQUIRED')
    os.umask(0o077)
    trusted('/run')
    fd = os.open('/run/huahai-deploy-channel.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    s = os.fstat(fd)
    check(s.st_uid == 0 and stat.S_ISREG(s.st_mode) and s.st_nlink == 1
          and stat.S_IMODE(s.st_mode) == 0o600, 'LOCK_TRUST')
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if args.phase == 'preflight':
        print(canonical(preflight(args)).decode())
    else:
        (apply if args.phase == 'apply' else verify)(args)
        print('DEPLOY_CHANNEL_' + args.phase.upper() + '_VERIFIED_EMPTY_REGISTRY')

if __name__ == '__main__':
    main()
