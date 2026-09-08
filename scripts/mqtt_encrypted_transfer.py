"""Local-only encrypted archive transport; no network, execution, or installation.

Unpack requires a manifest received through an independently trusted channel.
AES-CBC is used only with that manifest's SHA256 checked BEFORE decryption.
The key and manifest must be private files owned by the executing user.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import tarfile
import tempfile

ENCRYPT_OPENSSL = '/opt/homebrew/opt/openssl@3/bin/openssl'
MAX_BYTES = 256 * 1024 * 1024
MAX_EXPANDED = 512 * 1024 * 1024
MAX_MEMBERS = 4096
MAX_MANIFEST = 2 * 1024 * 1024


class TransferError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise TransferError(message)


def check_user(local_test):
    require(os.geteuid() == 0 or local_test, 'root required; local tests require explicit opt-in')


def check_parent_chain(path, local_test=False):
    # Explicit local-test mode permits macOS /var -> /private/var and user
    # temporary directories. Production mode never skips ancestor checks.
    path = Path(path).absolute()
    require('..' not in path.parts, 'parent traversal forbidden')
    if local_test:
        return
    for parent in reversed(path.parents):
        info = parent.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid in (0, os.geteuid()) and
                info.st_mode & 0o022 == 0, 'unsafe private-file/output ancestor')


def check_file(path, private=False, limit=MAX_BYTES):
    info = Path(path).lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'single-link regular file required')
    require(info.st_size <= limit, 'input size limit exceeded')
    if private:
        require(info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0,
                'private file must be owned by current user with no group/other access')


def sha256(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(chunk)
    return result.hexdigest()


def unique_json(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, 'duplicate JSON key')
        result[key] = value
    return result


def read_manifest(path, local_test=False):
    check_parent_chain(path, local_test)
    check_file(path, private=True, limit=MAX_MANIFEST)
    return json.loads(Path(path).read_bytes(), object_pairs_hook=unique_json)


def valid_sha(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None


def safe_name(name):
    require(isinstance(name, str) and bool(name) and not name.startswith('/') and
            '\\' not in name and ':' not in name and not any(ord(c) < 32 for c in name) and
            all(p not in ('', '.', '..', '__MACOSX') and not p.startswith('._') for p in name.split('/')),
            'unsafe archive member')
    return name


def validate_members(members):
    require(isinstance(members, dict) and 0 < len(members) <= MAX_MEMBERS, 'invalid member map')
    for name, value in members.items():
        safe_name(name)
        require(valid_sha(value), 'invalid member digest')


def verify_archive(path, plain_sha, expected):
    check_file(path)
    require(valid_sha(plain_sha) and sha256(path) == plain_sha, 'plaintext SHA256 mismatch')
    validate_members(expected)
    seen, expanded = set(), 0
    with tarfile.open(path, 'r:*') as archive:
        for member in archive:
            name = safe_name(member.name)
            require(name not in seen and name in expected, 'duplicate or unexpected archive member')
            require(member.isfile() and not member.issparse(), 'archive links, directories, sparse and special entries forbidden')
            seen.add(name)
            expanded += member.size
            require(len(seen) <= MAX_MEMBERS and 0 <= member.size <= MAX_EXPANDED and expanded <= MAX_EXPANDED,
                    'archive expansion limit exceeded')
            h = hashlib.sha256()
            with archive.extractfile(member) as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    h.update(chunk)
            require(h.hexdigest() == expected[name], 'archive member SHA256 mismatch')
    require(seen == set(expected), 'missing archive members')


def private_write(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)


def snapshot(source, destination):
    check_file(source)
    # Bound the copy even if the caller's file changes during the read.
    with Path(source).open('rb') as src:
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as dst:
            total = 0
            for chunk in iter(lambda: src.read(1024 * 1024), b''):
                total += len(chunk)
                require(total <= MAX_BYTES, 'input size limit exceeded')
                dst.write(chunk)


def crypt(source, destination, key, executable, decrypt=False, local_test=False):
    require(Path(executable).is_absolute() and Path(executable).is_file(), 'explicit OpenSSL executable required')
    check_parent_chain(key, local_test)
    check_file(key, private=True, limit=1024)
    with Path(key).open('rb') as key_file:
        key_bytes = key_file.read()
        require(re.fullmatch(b'[0-9a-f]{64}\n', key_bytes) is not None, 'invalid transfer key file')
        key_file.seek(0)
        # Only an inherited file descriptor reaches argv; key material never does.
        cmd = [executable, 'enc', '-aes-256-cbc', '-pbkdf2', '-iter', '200000', '-md', 'sha256']
        cmd += ['-d'] if decrypt else ['-salt', '-saltlen', '8']
        cmd += ['-in', str(source), '-out', str(destination), '-pass', f'fd:{key_file.fileno()}']
        private_write(destination, b'')
        try:
            result = subprocess.run(cmd, pass_fds=(key_file.fileno(),), stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=180, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise TransferError('OpenSSL process failed') from exc
        require(result.returncode == 0, 'OpenSSL encryption/decryption failed')
    check_file(destination, private=True)


def new_output(path, local_test=False):
    path = Path(path).absolute()
    check_parent_chain(path, local_test)
    path.mkdir(mode=0o700, parents=False, exist_ok=False)
    os.chmod(path, 0o700)
    return path


def cleanup_created(path, identity, local_test):
    check_parent_chain(path, local_test)
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and
            info.st_mode & 0o077 == 0 and (info.st_dev, info.st_ino) == identity,
            'refusing cleanup of replaced or unsafe output directory')
    shutil.rmtree(path)


def pack(archive_path, freeze_path, output, local_test=False):
    check_user(local_test)
    frozen = read_manifest(freeze_path, local_test)
    require(isinstance(frozen, dict) and set(frozen) == {'sha256', 'members'}, 'invalid freeze schema')
    output = new_output(output, local_test)
    identity = (output.stat().st_dev, output.stat().st_ino)
    try:
        with tempfile.TemporaryDirectory(prefix='.staging-', dir=output) as staging:
            plain = Path(staging) / 'payload.tar'
            snapshot(archive_path, plain)
            verify_archive(plain, frozen['sha256'], frozen['members'])
            key = output / 'transfer.key'
            private_write(key, secrets.token_hex(32).encode() + b'\n')
            cipher = output / 'bundle.enc'
            crypt(plain, cipher, key, ENCRYPT_OPENSSL, local_test=local_test)
            manifest = {'version': 1, 'cipher_sha256': sha256(cipher),
                        'plain_sha256': frozen['sha256'], 'members': frozen['members']}
            private_write(output / 'transfer-manifest.json', (json.dumps(manifest, indent=2) + '\n').encode())
        return manifest
    except BaseException:
        cleanup_created(output, identity, local_test)
        raise


def unpack(cipher_path, manifest_path, key_path, output, openssl='/usr/bin/openssl', local_test=False):
    check_user(local_test)
    manifest = read_manifest(manifest_path, local_test)
    require(isinstance(manifest, dict) and set(manifest) == {'version', 'cipher_sha256', 'plain_sha256', 'members'}
            and type(manifest['version']) is int and manifest['version'] == 1, 'invalid transfer manifest schema')
    require(valid_sha(manifest['cipher_sha256']) and valid_sha(manifest['plain_sha256']), 'invalid digest')
    validate_members(manifest['members'])
    check_parent_chain(key_path, local_test)
    check_file(key_path, private=True, limit=1024)
    output = new_output(output, local_test)
    identity = (output.stat().st_dev, output.stat().st_ino)
    try:
        with tempfile.TemporaryDirectory(prefix='.staging-', dir=output) as staging:
            cipher, plain = Path(staging) / 'bundle.enc', Path(staging) / 'payload.tar'
            snapshot(cipher_path, cipher)
            require(sha256(cipher) == manifest['cipher_sha256'], 'ciphertext SHA256 mismatch')
            crypt(cipher, plain, key_path, openssl, decrypt=True, local_test=local_test)
            verify_archive(plain, manifest['plain_sha256'], manifest['members'])
            payload = output / 'payload'
            payload.mkdir(mode=0o700)
            # Never extract archive attributes or execute members. All members
            # already passed exact membership and hash checks on a private copy.
            with tarfile.open(plain, 'r:*') as archive:
                for member in archive:
                    target = payload / safe_name(member.name)
                    current = payload
                    for component in Path(member.name).parts[:-1]:
                        current = current / component
                        current.mkdir(mode=0o700, exist_ok=True)
                    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                    with archive.extractfile(member) as src, os.fdopen(fd, 'wb') as dst:
                        shutil.copyfileobj(src, dst, 1024 * 1024)
        return {'plain_sha256': manifest['plain_sha256'], 'members_verified': len(manifest['members']),
                'payload_path': str(output / 'payload'), 'installed': False}
    except BaseException:
        cleanup_created(output, identity, local_test)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='mode', required=True)
    p = subs.add_parser('pack')
    p.add_argument('--archive', required=True)
    p.add_argument('--freeze', required=True)
    u = subs.add_parser('unpack')
    u.add_argument('--cipher', required=True)
    u.add_argument('--manifest', required=True, help='private manifest delivered through independently trusted channel')
    u.add_argument('--key', required=True)
    u.add_argument('--openssl', default='/usr/bin/openssl')
    for command in (p, u):
        command.add_argument('--output', required=True, help='new private output directory; must not exist')
        command.add_argument('--allow-current-user-for-local-test', action='store_true')
    args = parser.parse_args()
    try:
        if args.mode == 'pack':
            result = pack(args.archive, args.freeze, args.output, args.allow_current_user_for_local_test)
        else:
            result = unpack(args.cipher, args.manifest, args.key, args.output, args.openssl,
                            args.allow_current_user_for_local_test)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, tarfile.TarError) as exc:
        parser.exit(1, 'FAIL: ' + str(exc) + '\n')


if __name__ == '__main__':
    main()
