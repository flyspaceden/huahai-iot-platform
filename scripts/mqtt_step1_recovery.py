"""Read-only validation for an explicitly reviewed early-failure recovery.

No automatic discovery, installation, deletion, or modification of old journals.
The caller must verify root-owned paths and the independent manifest SHA first.
"""
import copy
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import zipfile
import importlib.util
import marshal
import sys
import stat

JOURNALS = {'backup-state.json', 'apply-started.json', '00-started.json',
            '00-verified.json', '01-started.json', 'apply-failed.json'}


def require(ok, code):
    if not ok:
        raise ValueError(code)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def validate_source(manifest, new_batch, read, names):
    require(set(manifest) == {'old_batch', 'old_freeze_sha256', 'old_backup_sha256',
                             'journal_sha256'}, 'RECOVERY_MANIFEST_FIELDS')
    old = manifest['old_batch']
    require(isinstance(old, str) and re.fullmatch(r'\d{8}T\d{6}Z-[a-f0-9]{8}', old)
            and old != new_batch, 'RECOVERY_BATCH_INVALID')
    hashes = manifest['journal_sha256']
    require(isinstance(hashes, dict) and set(hashes) == JOURNALS, 'RECOVERY_JOURNAL_SET')
    records = {}
    for name, expected in hashes.items():
        require(isinstance(expected, str) and re.fullmatch('[a-f0-9]{64}', expected), 'RECOVERY_INVALID_SHA')
        raw = read(name)
        require(digest(raw) == expected, 'RECOVERY_JOURNAL_DRIFT')
        records[name] = json.loads(raw)
    require(hashes['backup-state.json'] == manifest['old_backup_sha256'], 'RECOVERY_BACKUP_SHA_MISMATCH')
    backup = records['backup-state.json']
    require(backup.get('batch') == old and backup.get('freeze_sha') == manifest['old_freeze_sha256']
            and backup.get('status') == 'BACKUP_VERIFIED', 'RECOVERY_BACKUP_CONTEXT')
    require(records['apply-started.json'] == {'batch': old}, 'RECOVERY_APPLY_CONTEXT')
    for name in ('00-started.json', '00-verified.json'):
        require(records[name] == {'step': 'install_offline_wheel'}, 'RECOVERY_FIRST_STEP')
    require(records['01-started.json'] == {'step': 'load_and_verify_image'}, 'RECOVERY_FAILED_STEP')
    require(records['apply-failed.json'] == {'status': 'ROLLED_BACK_CODE_ONLY',
        'database': 'PRESERVED', 'broker_data': 'PRESERVED', 'credentials': 'ROOT_ONLY_PRESERVED'},
        'RECOVERY_ROLLBACK_INCOMPLETE')
    for name in names:
        require(name in JOURNALS | {'admin.env.backup', 'database-toc.txt', 'database.dump',
            'files', 'huahai-iot-admin-unit.txt', 'huahai-iot-unit.txt', 'roles.sql', 'stage'},
            'RECOVERY_UNREVIEWED_JOURNAL')
        if re.match(r'^\d{2}-', name):
            require(name in ('00-started.json', '00-verified.json', '01-started.json'), 'RECOVERY_LATER_STEP')
        require(not name.startswith('intent-') and name != 'apply-verified.json', 'RECOVERY_UNEXPECTED_MUTATION')
    return backup


def validate_snapshot(snapshot, old_baseline):
    require(snapshot.get('paho') == '2.1.0' and old_baseline.get('paho') == '', 'RECOVERY_PAHO_VERSION')
    normalized = copy.deepcopy(snapshot)
    normalized['paho'] = ''
    require(normalized == old_baseline, 'RECOVERY_UNEXPECTED_STATE_DRIFT')


def verify_paho_files(wheel, site_packages, trusted_read, trusted_directory):
    """Compare installed source/metadata with frozen wheel; never import Paho."""
    root = Path(site_packages)
    expected = set()
    with zipfile.ZipFile(wheel) as archive:
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            name = PurePosixPath(entry.filename)
            require(not name.is_absolute() and '..' not in name.parts
                    and name.parts[0] in ('paho', 'paho_mqtt-2.1.0.dist-info'), 'RECOVERY_WHEEL_PATH')
            if name.name == 'RECORD':  # pip rewrites RECORD for generated files
                continue
            expected.add(str(name))
            require(trusted_read(root / str(name)) == archive.read(entry), 'RECOVERY_PAHO_FILE_DRIFT')
    allowed_generated = {'paho_mqtt-2.1.0.dist-info/' + n for n in ('RECORD', 'INSTALLER', 'REQUESTED')}
    allowed_directories = set()
    for name in expected:
        allowed_directories.update(str(parent) for parent in PurePosixPath(name).parents if str(parent) != '.')
        if name.endswith('.py'):
            allowed_directories.add(str(PurePosixPath(name).parent / '__pycache__'))
    for folder in ('paho', 'paho_mqtt-2.1.0.dist-info'):
        trusted_directory(root / folder)
        for path in (root / folder).rglob('*'):
            require(not path.is_symlink(), 'RECOVERY_PAHO_SYMLINK')
            mode = path.lstat().st_mode
            relative = path.relative_to(root)
            if stat.S_ISDIR(mode):
                require(str(relative) in allowed_directories, 'RECOVERY_PAHO_EXTRA_DIRECTORY')
                trusted_directory(path)
            elif stat.S_ISREG(mode):
                if '__pycache__' in relative.parts and path.suffix == '.pyc':
                    pattern = r'(.+)\.' + re.escape(sys.implementation.cache_tag) + r'(?:\.opt-([12]))?\.pyc'
                    match = re.fullmatch(pattern, path.name)
                    require(match is not None and path.parent.name == '__pycache__', 'RECOVERY_PAHO_CACHE_NAME')
                    source = path.parent.parent / (match[1] + '.py')
                    require(str(source.relative_to(root)) in expected, 'RECOVERY_PAHO_CACHE_SOURCE')
                    raw = trusted_read(path)
                    require(raw[:4] == importlib.util.MAGIC_NUMBER and len(raw) > 16, 'RECOVERY_PAHO_CACHE_FORMAT')
                    compiled = compile(trusted_read(source), str(source), 'exec',
                                       dont_inherit=True, optimize=int(match[2] or 0))
                    require(marshal.loads(raw[16:]) == compiled, 'RECOVERY_PAHO_CACHE_DRIFT')
                    continue
                require(str(relative) in expected | allowed_generated, 'RECOVERY_PAHO_EXTRA_FILE')
                trusted_read(path)
            else:
                raise ValueError('RECOVERY_PAHO_SPECIAL_FILE')
    return {'version': '2.1.0', 'verified_wheel_files': len(expected)}
