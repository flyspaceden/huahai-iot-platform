"""Private, target-pinned maintenance. Run in Thonny; do not save to the box.

Only the literal MQTT_PASSWORD assignment in device_config.py is replaced.
The approved current password is injected into a private generated copy;
this public template is not runnable until those placeholders are replaced.
No network, UART, reset, factory/boot change or queue rewrite occurs here.
"""
import os
import sys
import binascii
try:
    import hashlib
except ImportError:
    import uhashlib as hashlib

DEVICE_ROOT = '/'
EXPECTED_NODE = 'pending-node-0a2ba766c9fb4a97f72cf1af'
EXPECTED_MAIN = '98041ee05f36ec6d2f7d97ccceb9a100dad6692979ed8eec4cb27d620e8f6639'
OLD_PASSWORD_SHA256 = '99fa62d9e5a173a3c06f6ef6b4b747c9fb2a36bdb0a0f1b6a686d4b1b0666c2b'
CURRENT_PASSWORD_SHA256 = 'c4eb80bb215923ec4cf3a4128c401dbaa42a887edf40f4b873f047f19b6b13d3'
EXPECTED_UID_SHA256 = '__INJECT_UID_SHA256__'
EXPECTED_USERNAME_SHA256 = '__INJECT_USERNAME_SHA256__'
EXPECTED_CLIENT_ID_SHA256 = '__INJECT_CLIENT_ID_SHA256__'
REPLACEMENT_MQTT_PASSWORD = '__INJECT_CURRENT_PASSWORD__'
BACKUP_NAME = 'private-config-before-mqtt-v2-20261004'

class MaintenanceStopped(Exception):
    def __init__(self, reason):
        self.reason_code = reason

def fail(reason):
    raise MaintenanceStopped(reason)

def path(relative):
    return DEVICE_ROOT.rstrip('/') + '/' + relative

def sha256(data):
    digest = hashlib.sha256()
    digest.update(data)
    return binascii.hexlify(digest.digest()).decode()

def info(filename):
    try:
        item = getattr(os, 'lstat', os.stat)(filename)
    except OSError as error:
        if error.args and error.args[0] == 2:
            return None
        raise
    if item[0] & 0xF000 == 0xA000:
        fail('SYMLINK_REJECTED')
    return item

def read(filename, maximum=32768):
    item = info(filename)
    if item is None or item[0] & 0xF000 != 0x8000 or item[6] > maximum:
        fail('FILE_INVALID')
    with open(filename, 'rb') as stream:
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        fail('FILE_TOO_LARGE')
    return data

def digest(filename):
    return sha256(read(filename, 2 * 1024 * 1024)) if info(filename) is not None else None

def sync():
    callback = getattr(os, 'sync', None)
    if callable(callback):
        callback()

def snapshot():
    result = {name: digest(path(name)) for name in ('main.py', 'boot.py', 'factory.py', 'app_slots.py', 'config_store.py')}
    def walk(directory, depth=0):
        item = info(directory)
        if item is None:
            return
        if item[0] & 0xF000 != 0x4000 or depth > 8:
            fail('STATE_DIRECTORY_INVALID')
        for name in os.listdir(directory):
            filename = directory + '/' + name
            child = info(filename)
            if child[0] & 0xF000 == 0x4000:
                walk(filename, depth + 1)
            else:
                if len(result) >= 128:
                    fail('STATE_FILE_LIMIT')
                result[filename] = digest(filename)
    walk(path('ed1/state'))
    return result

def replace_assignment(original, old_password, new_password):
    lines = original.decode('utf-8').split('\n')
    matches = 0
    for index, line in enumerate(lines):
        parts = line.split('=', 1)
        if len(parts) != 2 or parts[0].strip() != 'MQTT_PASSWORD':
            continue
        if parts[1].strip() not in ("'" + old_password + "'", '"' + old_password + '"'):
            fail('PASSWORD_ASSIGNMENT_NOT_LITERAL')
        ending = '\r' if line.endswith('\r') else ''
        lines[index] = parts[0] + '= ' + repr(new_password) + ending
        matches += 1
    if matches != 1:
        fail('PASSWORD_ASSIGNMENT_NOT_UNIQUE')
    return '\n'.join(lines).encode('utf-8')

def write_once(filename, data):
    if info(filename) is not None:
        if read(filename) != data:
            fail('EXISTING_MAINTENANCE_FILE_CHANGED')
        return
    with open(filename, 'wb') as stream:
        stream.write(data)
    sync()
    if read(filename) != data:
        fail('MAINTENANCE_FILE_VERIFY_FAILED')

def execute(config=None, check_machine=True):
    if config is None:
        import device_config as config
    config.validate()
    if (getattr(config, 'NODE_ID', None) != EXPECTED_NODE
            or getattr(config, 'HARDWARE', None) != 'ED1-V2'
            or getattr(config, 'VENDOR_FIRMWARE', None) != '2.1.6'
            or getattr(config, 'APP_ROOT', None) != path('ed1')
            or getattr(config, 'UPLOAD_ENABLED', None) is not True):
        fail('TARGET_PROFILE_MISMATCH')
    if check_machine:
        import machine
        if os.uname().machine != 'HaaS506-ED1 module V2.1.6 with ESP32S3':
            fail('PHYSICAL_FIRMWARE_MISMATCH')
        uid = binascii.hexlify(machine.unique_id()).decode()
        if sha256(uid.encode()) != EXPECTED_UID_SHA256:
            fail('PHYSICAL_DEVICE_MISMATCH')
    if 'application' in sys.modules:
        fail('APPLICATION_ALREADY_RUNNING')
    if sha256(config.MQTT_USERNAME.encode()) != EXPECTED_USERNAME_SHA256 or sha256(config.MQTT_CLIENT_ID.encode()) != EXPECTED_CLIENT_ID_SHA256:
        fail('MQTT_IDENTITY_MISMATCH')
    if digest(path('main.py')) != EXPECTED_MAIN:
        fail('LAUNCHER_CHANGED')
    if sha256(REPLACEMENT_MQTT_PASSWORD.encode()) != CURRENT_PASSWORD_SHA256:
        fail('PRIVATE_PAYLOAD_NOT_VALID')
    current_hash = sha256(config.MQTT_PASSWORD.encode())
    original = read(path('device_config.py'))
    if current_hash == CURRENT_PASSWORD_SHA256:
        replace_assignment(original, config.MQTT_PASSWORD, config.MQTT_PASSWORD)
        return 'ALREADY_CURRENT'
    if current_hash != OLD_PASSWORD_SHA256:
        fail('DEVICE_CREDENTIAL_CHANGED')
    updated = replace_assignment(original, config.MQTT_PASSWORD, REPLACEMENT_MQTT_PASSWORD)
    before = snapshot()
    directory = path('ed1/' + BACKUP_NAME)
    item = info(directory)
    if item is None:
        os.mkdir(directory)
        sync()
    elif item[0] & 0xF000 != 0x4000:
        fail('BACKUP_DIRECTORY_INVALID')
    write_once(directory + '/device_config.py.original', original)
    temporary = directory + '/device_config.new.tmp'
    write_once(temporary, updated)
    if read(path('device_config.py')) != original or snapshot() != before:
        fail('PRECOMMIT_STATE_CHANGED')
    # Never delete the current config. If this firmware refuses replacement,
    # leave the original and the verified staged copy in place for diagnosis.
    os.rename(temporary, path('device_config.py'))
    sync()
    if read(path('device_config.py')) != updated:
        fail('UPDATED_CONFIG_POSTCHECK_FAILED')
    if snapshot() != before:
        fail('UPDATED_PROTECTED_STATE_CHANGED_KEEP_NEW_CONFIG')
    return 'CURRENT_CREDENTIAL_INSTALLED'

if __name__ == '__main__':
    print('HH_ED1_V2_MQTT_CREDENTIAL_SYNC_V1_PRIVATE')
    try:
        result = execute()
        print('MQTT_CREDENTIAL_SYNC_RESULT', result)
        print('MQTT_CREDENTIAL_SHA256', CURRENT_PASSWORD_SHA256)
        print('NODE_KEY_STARTUP_SAMPLING_QUEUE_PRESERVED')
        print('RUN_RUNTIME_TRACE_V3_NEXT; NO_REINSTALL_NO_RESET')
    except Exception as error:
        print('MQTT_CREDENTIAL_SYNC_STOPPED', getattr(error, 'reason_code', None) or type(error).__name__)
        print('KEEP_FILES_AND_SEND_OUTPUT_ONLY; DO_NOT_SEND_THIS_PRIVATE_SCRIPT')
