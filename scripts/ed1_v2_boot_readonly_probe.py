"""Run in the ED1 V2 Thonny editor without saving to the device.

Only reads boot/profile and slot metadata. No UART, networking, file writes,
reset, calibration or hardware-address operation occurs here.
"""
import os
import json
try:
    import hashlib
except ImportError:
    import uhashlib as hashlib
import binascii
import machine

def safe_reason(error):
    return getattr(error, 'reason_code', None) or type(error).__name__

def digest(path):
    try:
        h = hashlib.sha256()
        with open(path, 'rb') as stream:
            while True:
                block = stream.read(1024)
                if not block:
                    break
                h.update(block)
        return binascii.hexlify(h.digest()).decode()
    except Exception as error:
        return safe_reason(error)

print('HH_ED1_V2_BOOT_READ_ONLY_V1')
print('FIRMWARE', os.uname())
print('RESET_CAUSE', machine.reset_cause())
print('ROOT_FILES', os.listdir('/'))
print('MAIN_SHA256', digest('/main.py'))
print('BOOT_SHA256', digest('/boot.py'))
print('FACTORY_SHA256', digest('/factory.py'))
try:
    import device_config as cfg
    cfg.validate()
    print('PRIVATE_CONFIG_VALID', True)
    for name in ('NODE_ID', 'NETWORK_MODE', 'UPLOAD_ENABLED', 'HARDWARE', 'VENDOR_FIRMWARE', 'TEST_ITERATIONS'):
        print(name, getattr(cfg, name, 'ABSENT'))
    from config_store import ConfigStore
    record = ConfigStore(getattr(cfg, 'APP_ROOT', '/ed1').rstrip('/') + '/state/records').load()
    state = json.loads(record['payload']) if record else {}
    print('SLOT_STATE_RECORD', {name: state.get(name) for name in ('status', 'active_slot', 'active_version', 'pending_slot', 'pending_version', 'trial_attempts')})
except Exception as error:
    print('BOOT_READ_ERROR', safe_reason(error))
print('PROBE_DONE_NO_NETWORK_NO_WRITES_NO_RESET')
