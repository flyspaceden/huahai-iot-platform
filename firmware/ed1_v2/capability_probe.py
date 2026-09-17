"""Read-only Phase 0 probe: no UART/network/filesystem writes or watchdog arming.

Run manually on the device, never save this file as main.py.
"""

import sys


def hmac_sha256(hashlib, key, message):
    if len(key) > 64:
        key = hashlib.sha256(key).digest()
    key = key + b"\x00" * (64 - len(key))
    inner = bytes(byte ^ 0x36 for byte in key)
    outer = bytes(byte ^ 0x5C for byte in key)
    return hashlib.sha256(outer + hashlib.sha256(inner + message).digest()).digest()


def run():
    print("HH_CONFIG_CAPABILITY_PROBE_V1_READ_ONLY")
    if getattr(sys.implementation, "name", "") != "micropython":
        print("NOT_DEVICE_NO_HARDWARE_CLAIM")
        return
    import binascii
    import gc
    import hashlib
    import os
    import time

    import machine

    print("FIRMWARE", os.uname().machine, os.uname().release)
    print("HEAP_FREE_BYTES", gc.mem_free())
    try:
        filesystem = os.statvfs("/")
        print("FS_TOTAL_BYTES", filesystem[1] * filesystem[2])
        print("FS_AVAILABLE_BYTES", filesystem[1] * filesystem[4])
    except (OSError, AttributeError):
        print("FS_CAPACITY_UNKNOWN")
    print("WDT_API_PRESENT_NOT_ARMED", hasattr(machine, "WDT"))
    print("RESET_CAUSE", machine.reset_cause() if hasattr(machine, "reset_cause") else "unknown")
    print("EPOCH_YEAR", time.gmtime(0)[0])
    expected = "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7"
    actual = binascii.hexlify(hmac_sha256(hashlib, b"\x0b" * 20, b"Hi There")).decode()
    print("HMAC_RFC4231_CASE1", "PASS" if actual == expected else "FAIL")
    print("HAS_RENAME_NOT_POWERLOSS_TESTED", hasattr(os, "rename"))
    print("HAS_SYNC_NOT_POWERLOSS_TESTED", hasattr(os, "sync"))
    print("PROBE_DONE_NO_IO_CONFIGURATION_CHANGED")


if __name__ == "__main__":
    run()
