"""Reviewed local identity maintenance; run with the application stopped.

Transfer the private signed package via the authorized serial installer to
/ed1/private/credential-migration.json. This script never changes startup,
device_config.py, sensor state, or the telemetry queue, and never prints secrets.
The installed reviewed runtime must explicitly enable identity maintenance.
"""

import binascii
import hashlib
import os
import sys
import time


def execute(config=None, hardware_uid=None, clock=None, slot_manager=None, launcher_path="/main.py"):
    if "application" in sys.modules:
        raise ValueError("STOP_APPLICATION_BEFORE_IDENTITY_MAINTENANCE")
    if config is None:
        import device_config as config
    if getattr(config, "CREDENTIAL_MIGRATION_ENABLED", False) is not True:
        raise ValueError("REVIEWED_IDENTITY_RUNTIME_REQUIRED")
    config.validate()
    if hardware_uid is None:
        import machine

        hardware_uid = binascii.hexlify(machine.unique_id()).decode()
    hardware = binascii.hexlify(hashlib.sha256(hardware_uid.encode()).digest()).decode()
    support = getattr(config, "SUPPORT_PATH", "/ed1/support")
    if support not in sys.path:
        sys.path.insert(0, support)
    from credential_store import CredentialStore

    root = getattr(config, "APP_ROOT", "/ed1").rstrip("/")
    root_info = getattr(os, "lstat", os.stat)(launcher_path)
    if root_info[0] & 0o170000 != 0o100000 or root_info[6] > 65536:
        raise ValueError("REVIEWED_CREDENTIAL_ROOT_REQUIRED")
    with open(launcher_path, "rb") as stream:
        launcher = stream.read(65537)
    if b'CREDENTIAL_RUNTIME_SCHEMA = "HH-CREDENTIAL-ROOT-v1"' not in launcher:
        raise ValueError("REVIEWED_CREDENTIAL_ROOT_REQUIRED")
    if slot_manager is None:
        from app_slots import AppSlots

        class NoDownload:
            def fetch(self, _path):
                raise ValueError("IDENTITY_MAINTENANCE_DOES_NOT_DOWNLOAD_APPS")

        slot_manager = AppSlots(
            root,
            NoDownload(),
            hardware=config.HARDWARE,
            vendor_firmware=config.VENDOR_FIRMWARE,
            config_schema=getattr(config, "CONFIG_SCHEMA", "HH-CONFIG-v1"),
            launcher_version=getattr(config, "LAUNCHER_VERSION", "1.0.0"),
            node_id=config.NODE_ID,
        )
    slot = slot_manager.state()
    if slot.get("status") != "HEALTHY" or slot.get("pending_slot") is not None:
        raise ValueError("FINISH_APPLICATION_CHANGE_BEFORE_IDENTITY_MAINTENANCE")
    package_path = root + "/private/credential-migration.json"
    info = getattr(os, "lstat", os.stat)(package_path)
    if info[0] & 0o170000 != 0o100000 or info[6] > 4096:
        raise ValueError("PRIVATE_PACKAGE_FILE_INVALID")
    with open(package_path, "rb") as stream:
        raw = stream.read(4097)
    clock = clock or time
    epoch = clock.gmtime(0)[0]
    now = clock.time()
    if epoch not in (1970, 2000) or type(now) is not int:
        raise ValueError("VERIFIED_DEVICE_CLOCK_REQUIRED")
    now_ms = (now + (946684800 if epoch == 2000 else 0)) * 1000
    store = CredentialStore(config, root + "/state/identity", hardware)
    return store.stage(raw, now_ms)


if __name__ == "__main__":
    try:
        print("CREDENTIAL_MAINTENANCE", execute())
    except Exception:
        print("CREDENTIAL_MAINTENANCE_STOPPED")
