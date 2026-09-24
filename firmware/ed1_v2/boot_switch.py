"""One-time ED1 V1 -> V2 root launcher switch, run manually from Thonny.

The signed B application must already be HEALTHY. Stage the two reviewed
root dependencies as /ed1/app_slots_v101.py and /ed1/config_store_v101.py.
This script backs up the old root files, tests same-filesystem replacement,
then replaces only the two launcher dependencies and /main.py. It never
deletes queues or private configuration and never reboots the board.
"""

import binascii
import hashlib
import os
import sys

OLD_MAIN = "85fdd3d6acbe6c95c0beb5d8db6eac84e01c8a84a5b480e138f5e3ea8f457a3e"
V2_MAIN = "98041ee05f36ec6d2f7d97ccceb9a100dad6692979ed8eec4cb27d620e8f6639"
OLD_APP_SLOTS = "d5362d26979d09855f41d52f7c530b40fa1f151a76c8372a165ea70ffbb20e3a"
NEW_APP_SLOTS = "be46a74b7a9f685274c2ee6b48de6ee192a12a40502ba5f47a3bd84c15e679e2"
OLD_CONFIG_STORE = "412692c1d34ed0b9ec0c775800d0e0e5fa201a7e3251bb7faaefaea1cc8b1b04"
NEW_CONFIG_STORE = "e0c8151c497daf0a1cdc17f98e9451472fba6ab4ab1c46af43a1cf7255a51f28"
B_MANIFEST = "e6b4163c55563a738fd7ef38a2db55aeb7901f8e94081b1814c58f25998d9b25"
BACKUP_NAME = "backup-v1-before-v2-20260924"


def path(root, name):
    return root.rstrip("/") + "/" + name


def exists(name):
    try:
        os.stat(name)
        return True
    except OSError as error:
        if error.args and error.args[0] in (2, "ENOENT", "No such file or directory"):
            return False
        raise


def sha256_file(name):
    digest = hashlib.sha256()
    with open(name, "rb") as stream:
        while True:
            block = stream.read(1024)
            if not block:
                break
            digest.update(block)
    return binascii.hexlify(digest.digest()).decode()


def sync():
    method = getattr(os, "sync", None)
    if callable(method):
        method()


def copy_verified(source, target, expected):
    if exists(target):
        if sha256_file(target) != expected:
            raise ValueError("EXISTING_DESTINATION_MISMATCH:" + target)
        return
    with open(source, "rb") as origin, open(target, "wb") as destination:
        while True:
            part = origin.read(1024)
            if not part:
                break
            written = destination.write(part)
            if type(written) is int and written != len(part):
                raise OSError("PARTIAL_COPY")
        destination.flush()
    sync()
    if sha256_file(target) != expected:
        raise ValueError("COPIED_FILE_HASH_MISMATCH:" + target)


def check_replace_capability(root):
    old = path(root, "ed1/.v2-rename-old")
    new = path(root, "ed1/.v2-rename-new")
    if exists(old) or exists(new):
        raise ValueError("RENAME_TEST_COLLISION")
    try:
        with open(old, "wb") as stream:
            stream.write(b"old")
        with open(new, "wb") as stream:
            stream.write(b"new")
        sync()
        try:
            os.rename(new, old)
        except OSError:
            raise ValueError("ATOMIC_REPLACE_UNSUPPORTED") from None
        with open(old, "rb") as stream:
            if stream.read() != b"new":
                raise ValueError("ATOMIC_REPLACE_UNVERIFIED")
    finally:
        for name in (old, new):
            if exists(name):
                with open(name, "rb") as stream:
                    content = stream.read(4)
                if content in (b"old", b"new"):
                    os.remove(name)


def replace_checked(source, target, old_hash, new_hash):
    current = sha256_file(target)
    if current == new_hash:
        return
    if current != old_hash:
        raise ValueError("TARGET_CHANGED:" + target)
    temporary = target + ".v2-next"
    if exists(temporary):
        raise ValueError("TEMPORARY_PATH_EXISTS:" + temporary)
    copy_verified(source, temporary, new_hash)
    os.rename(temporary, target)
    sync()
    if sha256_file(target) != new_hash:
        raise ValueError("REPLACED_FILE_HASH_MISMATCH:" + target)


def switch_files(root="/"):
    main = path(root, "main.py")
    v2_main = path(root, "root/main.py")
    staged_app = path(root, "ed1/app_slots_v101.py")
    staged_store = path(root, "ed1/config_store_v101.py")
    targets = (
        (path(root, "root/app_slots.py"), staged_app, OLD_APP_SLOTS, NEW_APP_SLOTS),
        (path(root, "app_slots.py"), staged_app, OLD_APP_SLOTS, NEW_APP_SLOTS),
        (path(root, "root/config_store.py"), staged_store, OLD_CONFIG_STORE, NEW_CONFIG_STORE),
        (path(root, "config_store.py"), staged_store, OLD_CONFIG_STORE, NEW_CONFIG_STORE),
    )
    if sha256_file(main) != OLD_MAIN or sha256_file(v2_main) != V2_MAIN:
        raise ValueError("ROOT_MAIN_NOT_EXPECTED")
    if sha256_file(staged_app) != NEW_APP_SLOTS or sha256_file(staged_store) != NEW_CONFIG_STORE:
        raise ValueError("STAGED_ROOT_LIBS_INVALID")
    for target, _, old_hash, new_hash in targets:
        if sha256_file(target) not in (old_hash, new_hash):
            raise ValueError("ROOT_DEPENDENCY_CHANGED:" + target)
    if not exists(path(root, "device_config.py")) or not exists(path(root, "telemetry-queue.json")):
        raise ValueError("V1_PRIVATE_FILES_MISSING")
    statvfs = os.statvfs(root)
    if statvfs[1] * statvfs[4] < 1024 * 1024:
        raise ValueError("DEVICE_SPACE_LOW")
    check_replace_capability(root)
    backup_dir = path(root, "ed1/" + BACKUP_NAME)
    if not exists(backup_dir):
        os.mkdir(backup_dir)
    copies = (
        (main, path(backup_dir, "main.py"), OLD_MAIN),
        (path(root, "root/app_slots.py"), path(backup_dir, "app_slots.py"), OLD_APP_SLOTS),
        (path(root, "root/config_store.py"), path(backup_dir, "config_store.py"), OLD_CONFIG_STORE),
    )
    for source, target, expected in copies:
        if exists(target):
            if sha256_file(target) != expected:
                raise ValueError("BACKUP_CHANGED:" + target)
        elif sha256_file(source) == expected:
            copy_verified(source, target, expected)
        else:
            raise ValueError("OLD_BACKUP_SOURCE_MISSING:" + source)
    print("V1_BACKUP_VERIFIED", backup_dir)
    for target, source, old_hash, new_hash in targets:
        replace_checked(source, target, old_hash, new_hash)
    if any(sha256_file(target) != new_hash for target, _, _, new_hash in targets):
        raise ValueError("ROOT_LIBS_NOT_COMPLETE")
    replace_checked(v2_main, main, OLD_MAIN, V2_MAIN)
    print("V2_ROOT_MAIN_INSTALLED_NO_REBOOT", sha256_file(main))
    print("V2_BOOT_SWITCH_DONE_BACKUP_PRESERVED")


def verified_b_slot():
    import device_config

    if device_config.validate() is not True or device_config.UPLOAD_ENABLED is not True:
        raise ValueError("PRIVATE_CONFIG_NOT_READY")
    while "/root" in sys.path:
        sys.path.remove("/root")
    sys.path.insert(0, "/root")
    sys.modules.pop("main", None)
    import main as launcher

    state = launcher.select_slot(
        hardware=device_config.HARDWARE,
        vendor_firmware=device_config.VENDOR_FIRMWARE,
        config_schema=device_config.CONFIG_SCHEMA,
        launcher_version=device_config.LAUNCHER_VERSION,
    )["state"]
    if (
        state.get("status") != "HEALTHY"
        or state.get("active_slot") != "B"
        or state.get("active_version") != "1.0.1"
        or state.get("active_package_sha256") != B_MANIFEST
        or state.get("pending_slot") is not None
    ):
        raise ValueError("B_SLOT_NOT_HEALTHY")
    return True


if __name__ == "__main__":
    verified_b_slot()
    print("V2_BOOT_SWITCH_PREFLIGHT_OK")
    switch_files()
