"""Restore the exact V1 root launcher after a failed ED1 V2 cold boot.

Run manually from Thonny's computer. Never delete V2 app slots, configuration,
queues, history, or the device-side V1 backup. No automatic board reset.
"""

import binascii
import hashlib
import os

V1_MAIN = "85fdd3d6acbe6c95c0beb5d8db6eac84e01c8a84a5b480e138f5e3ea8f457a3e"
V2_MAIN = "98041ee05f36ec6d2f7d97ccceb9a100dad6692979ed8eec4cb27d620e8f6639"
OLD_APP_SLOTS = "d5362d26979d09855f41d52f7c530b40fa1f151a76c8372a165ea70ffbb20e3a"
NEW_APP_SLOTS = "be46a74b7a9f685274c2ee6b48de6ee192a12a40502ba5f47a3bd84c15e679e2"
OLD_CONFIG_STORE = "412692c1d34ed0b9ec0c775800d0e0e5fa201a7e3251bb7faaefaea1cc8b1b04"
NEW_CONFIG_STORE = "e0c8151c497daf0a1cdc17f98e9451472fba6ab4ab1c46af43a1cf7255a51f28"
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


def copy_replace(source, target, expected_old, expected_new):
    if sha256_file(source) != expected_new:
        raise ValueError("BACKUP_HASH_MISMATCH:" + source)
    current = sha256_file(target) if exists(target) else None
    if current == expected_new:
        return
    if current not in (expected_old, None):
        raise ValueError("CURRENT_ROOT_FILE_CHANGED:" + target)
    temporary = target + ".v1-next"
    if exists(temporary):
        raise ValueError("ROLLBACK_TEMPORARY_EXISTS:" + temporary)
    with open(source, "rb") as original, open(temporary, "wb") as staged:
        while True:
            block = original.read(1024)
            if not block:
                break
            written = staged.write(block)
            if type(written) is int and written != len(block):
                raise OSError("ROLLBACK_PARTIAL_COPY")
        staged.flush()
    sync = getattr(os, "sync", None)
    if callable(sync):
        sync()
    if sha256_file(temporary) != expected_new:
        raise ValueError("ROLLBACK_STAGE_HASH_MISMATCH")
    os.rename(temporary, target)
    if callable(sync):
        sync()
    if sha256_file(target) != expected_new:
        raise ValueError("ROLLBACK_FINAL_HASH_MISMATCH")


def rollback_files(root="/"):
    backup = path(root, "ed1/" + BACKUP_NAME)
    main = path(root, "main.py")
    old_main = path(backup, "main.py")
    old_app = path(backup, "app_slots.py")
    old_store = path(backup, "config_store.py")
    if exists(main) and sha256_file(main) not in (V1_MAIN, V2_MAIN):
        raise ValueError("ROOT_MAIN_CHANGED")
    if sha256_file(old_main) != V1_MAIN or sha256_file(old_app) != OLD_APP_SLOTS or \
            sha256_file(old_store) != OLD_CONFIG_STORE:
        raise ValueError("V1_BACKUP_NOT_VERIFIED")
    if not exists(path(root, "device_config.py")) or not exists(path(root, "telemetry-queue.json")):
        raise ValueError("PRIVATE_OR_QUEUE_FILE_MISSING")
    targets = (
        (main, old_main, V2_MAIN, V1_MAIN),
        (path(root, "app_slots.py"), old_app, NEW_APP_SLOTS, OLD_APP_SLOTS),
        (path(root, "root/app_slots.py"), old_app, NEW_APP_SLOTS, OLD_APP_SLOTS),
        (path(root, "config_store.py"), old_store, NEW_CONFIG_STORE, OLD_CONFIG_STORE),
        (path(root, "root/config_store.py"), old_store, NEW_CONFIG_STORE, OLD_CONFIG_STORE),
    )
    for target, _, old_hash, new_hash in targets:
        if exists(target) and sha256_file(target) not in (old_hash, new_hash):
            raise ValueError("ROOT_FILE_CHANGED:" + target)
    for target, source, old_hash, new_hash in targets:
        copy_replace(source, target, old_hash, new_hash)
    print("V1_ROOT_RESTORED_NO_REBOOT", sha256_file(main))
    print("V2_STATE_AND_QUEUES_PRESERVED")


if __name__ == "__main__":
    rollback_files()
