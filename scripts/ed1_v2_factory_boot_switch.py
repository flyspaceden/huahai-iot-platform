"""One-time reversible factory-entry isolation for the inspected ED1 V2.

Run in Thonny without saving to the device. Only the exact inspected vendor
factory.py is moved to a verified backup. Platform launcher, credentials,
application slots, configuration journal and telemetry queue are preserved.
Then disconnect debugging and physically power-cycle to test cold startup.
"""
import os
import json
import binascii
try:
    import hashlib
except ImportError:
    import uhashlib as hashlib

ACTION = 'switch'
DEVICE_ROOT = '/'
EXPECTED_NODE = 'pending-node-0a2ba766c9fb4a97f72cf1af'
FACTORY_SHA256 = 'b39c4a774b00dee44921feb595a7624d2c1c0a6728b83b8ec411cbaa1cc41e11'
MAIN_SHA256 = '98041ee05f36ec6d2f7d97ccceb9a100dad6692979ed8eec4cb27d620e8f6639'
BOOT_SHA256 = '16f5b4bcb120e9a032242b47967e649a0cc577b41939e81ef7d4b4da181bd17f'
BACKUP_NAME = 'vendor-factory-backup-20261004'

def fail(reason):
    raise ValueError(reason)

def path(relative):
    return DEVICE_ROOT.rstrip('/') + '/' + relative

def info(filename):
    try:
        stat = getattr(os, 'lstat', os.stat)(filename)
    except OSError as error:
        if error.args and error.args[0] == 2:
            return None
        raise
    if stat[0] & 0xF000 == 0xA000:
        fail('SYMLINK_PATH_REJECTED')
    return stat

def digest(filename):
    stat = info(filename)
    if stat is None:
        return None
    if stat[0] & 0xF000 != 0x8000 or stat[6] > 2 * 1024 * 1024:
        fail('FILE_NOT_REGULAR_OR_TOO_LARGE')
    h = hashlib.sha256()
    with open(filename, 'rb') as stream:
        while True:
            block = stream.read(1024)
            if not block:
                break
            h.update(block)
    return binascii.hexlify(h.digest()).decode()

def sync():
    method = getattr(os, 'sync', None)
    if callable(method):
        method()

def protected_snapshot():
    result = {}
    for relative in ('main.py', 'boot.py', 'device_config.py', 'app_slots.py', 'config_store.py'):
        result[relative] = digest(path(relative))
    def walk(directory, depth=0):
        stat = info(directory)
        if stat is None:
            return
        if stat[0] & 0xF000 != 0x4000 or depth > 8:
            fail('STATE_DIRECTORY_INVALID')
        for name in os.listdir(directory):
            filename = directory + '/' + name
            child = info(filename)
            if child[0] & 0xF000 == 0x4000:
                walk(filename, depth + 1)
            else:
                if len(result) >= 128:
                    fail('STATE_FILE_LIMIT_EXCEEDED')
                result[filename] = digest(filename)
    walk(path('ed1/state'))
    return result

def check_profile(config=None, store_type=None, check_machine=True):
    if config is None:
        import device_config as config
    config.validate()
    if (getattr(config, 'NODE_ID', None) != EXPECTED_NODE
            or getattr(config, 'HARDWARE', None) != 'ED1-V2'
            or getattr(config, 'VENDOR_FIRMWARE', None) != '2.1.6'
            or getattr(config, 'APP_ROOT', None) != path('ed1')
            or getattr(config, 'UPLOAD_ENABLED', None) is not True):
        fail('TARGET_DEVICE_PROFILE_MISMATCH')
    if check_machine and os.uname().machine != 'HaaS506-ED1 module V2.1.6 with ESP32S3':
        fail('PHYSICAL_FIRMWARE_MISMATCH')
    if digest(path('main.py')) != MAIN_SHA256 or digest(path('boot.py')) != BOOT_SHA256:
        fail('STARTUP_FILES_CHANGED')
    if store_type is None:
        from config_store import ConfigStore as store_type
    record = store_type(path('ed1/state/records')).load()
    state = json.loads(record['payload']) if record else {}
    if (state.get('status') != 'HEALTHY' or state.get('active_slot') != 'A'
            or state.get('active_version') != '1.1.0' or state.get('pending_slot') is not None):
        fail('APPLICATION_SLOT_STATE_CHANGED')
    return protected_snapshot()

def execute(action='switch', config=None, store_type=None, check_machine=True):
    if action not in ('switch', 'restore'):
        fail('ACTION_INVALID')
    before = check_profile(config, store_type, check_machine)
    root = info(path('ed1'))
    if root is None or root[0] & 0xF000 != 0x4000:
        fail('ED1_ROOT_INVALID')
    factory = path('factory.py')
    directory = path('ed1/' + BACKUP_NAME)
    backup = directory + '/factory.py.original'
    original = digest(factory)
    directory_info = info(directory)
    if directory_info is not None and directory_info[0] & 0xF000 != 0x4000:
        fail('BACKUP_DIRECTORY_INVALID')
    saved = digest(backup) if directory_info is not None else None
    if action == 'switch':
        if original is None and saved == FACTORY_SHA256:
            return 'ALREADY_SWITCHED', backup
        if original != FACTORY_SHA256:
            fail('FACTORY_SOURCE_NOT_INSPECTED')
        if directory_info is not None and os.listdir(directory):
            fail('BACKUP_ALREADY_EXISTS')
        if directory_info is None:
            os.mkdir(directory)
            sync()
        if digest(factory) != FACTORY_SHA256 or protected_snapshot() != before:
            fail('PREFLIGHT_STATE_CHANGED')
        os.rename(factory, backup)
        sync()
        try:
            if digest(backup) != FACTORY_SHA256 or info(factory) is not None:
                fail('FACTORY_BACKUP_VERIFICATION_FAILED')
            if protected_snapshot() != before:
                fail('PROTECTED_STATE_CHANGED')
        except Exception:
            if info(factory) is None and digest(backup) == FACTORY_SHA256:
                os.rename(backup, factory)
                sync()
            raise
        return 'FACTORY_ENTRY_BACKED_UP', backup
    if saved != FACTORY_SHA256:
        fail('VERIFIED_BACKUP_REQUIRED')
    if original == FACTORY_SHA256:
        return 'ALREADY_RESTORED', backup
    if original is not None:
        fail('EXISTING_FACTORY_NOT_OVERWRITTEN')
    temporary = directory + '/factory.restore.tmp'
    if info(temporary) is not None:
        fail('RESTORE_TEMP_ALREADY_EXISTS')
    with open(backup, 'rb') as source:
        with open(temporary, 'wb') as target:
            while True:
                block = source.read(1024)
                if not block:
                    break
                target.write(block)
    sync()
    if digest(temporary) != FACTORY_SHA256 or info(factory) is not None:
        fail('RESTORE_PRECOMMIT_CHANGED')
    os.rename(temporary, factory)
    sync()
    if digest(factory) != FACTORY_SHA256 or protected_snapshot() != before:
        fail('RESTORED_BUT_POSTCHECK_FAILED')
    return 'FACTORY_RESTORED_BACKUP_PRESERVED', backup

if __name__ == '__main__':
    try:
        status, backup = execute(ACTION)
        print('FACTORY_STARTUP_SWITCH_RESULT', status)
        print('FACTORY_BACKUP', backup)
        print('MAIN_PRIVATE_CONFIG_AND_STATE_UNCHANGED')
        print('CLOSE_THONNY_DISCONNECT_USB_AND_POWER_CYCLE_ONCE')
    except Exception as error:
        reason = error.args[0] if isinstance(error, ValueError) and error.args else type(error).__name__
        print('FACTORY_STARTUP_SWITCH_STOPPED', reason)
        print('KEEP_FILES_AND_SEND_THIS_OUTPUT; DO_NOT_DELETE_ANYTHING')
