"""One-time, offline ED1 recovery of the ADDRESS_CHANGE sequence journal bug.

Run this in Thonny only after copying the reviewed 1.0.6 manifest and six app
files into /ed1/recovery-106. It stages the package in the inactive A/B slot.
It neither erases the command journal nor edits credentials or telemetry queue.
After RECOVERY_STAGE_OK, physically reboot once to let the stable launcher
trial-boot the verified package. Never save this script as main.py.
"""

import binascii
import hashlib
import json
import sys


ROOT = "/ed1"
SOURCE = ROOT + "/recovery-106"
PACKAGE_SHA256 = "944ccd21b8c6d44d431a2ab0c145d238d1f239dd63c1e3bf938147021e87914f"
FILES = (
    "application.py", "control_runtime.py", "mqtt_outbox.py",
    "network_runtime.py", "scheduler.py", "template_codec.py",
)


def digest(raw):
    return binascii.hexlify(hashlib.sha256(raw).digest()).decode("ascii")


class LocalTransport:
    def fetch(self, name, grant=None):
        if name not in FILES:
            raise ValueError("RECOVERY_FILE_NOT_ALLOWED")
        with open(SOURCE + "/" + name, "rb") as stream:
            return stream.read()


def stage(config=None, manager_type=None, store_type=None):
    for directory in ("/", ROOT + "/support"):
        if directory not in sys.path:
            sys.path.insert(0, directory)
    if config is None:
        import device_config as config
    if manager_type is None:
        from app_slots import AppSlots as manager_type
    if store_type is None:
        from config_store import ConfigStore as store_type
    config.validate()
    if (getattr(config, "APP_ROOT", None) != ROOT
            or getattr(config, "NODE_ID", None) != "ed1-yangjiang-01"
            or getattr(config, "HARDWARE", None) != "ED1-V1"
            or getattr(config, "VENDOR_FIRMWARE", None) != "1.0.9"
            or getattr(config, "CONFIG_SCHEMA", None) != "HH-CONFIG-v1"
            or getattr(config, "LAUNCHER_VERSION", None) != "1.0.0"):
        raise ValueError("RECOVERY_DEVICE_MISMATCH")
    manager = manager_type(
        ROOT, LocalTransport(), hardware=config.HARDWARE,
        vendor_firmware=config.VENDOR_FIRMWARE,
        config_schema=config.CONFIG_SCHEMA,
        launcher_version=config.LAUNCHER_VERSION,
    )
    state = manager.state()
    if (state.get("status") != "HEALTHY" or state.get("active_version") != "1.0.5"
            or state.get("pending_slot") is not None):
        raise ValueError("RECOVERY_SLOT_STATE_CHANGED")
    record = store_type(ROOT + "/state/control-sequence").load()
    if record is None or record.get("epoch") != 1 or record.get("seq") != 43:
        raise ValueError("RECOVERY_JOURNAL_CHANGED")
    body = json.loads(record["payload"].decode("ascii"))
    if (type(body) is not dict or set(body) !=
            {"schema", "kind", "epoch", "seq", "payload_sha256", "version"}
            or body.get("schema") != "HH-CONTROL-SEQUENCE-v1"
            or body.get("kind") != "ADDRESS_CHANGE"
            or body.get("epoch") != 1 or body.get("seq") != 43
            or body.get("version") is not None):
        raise ValueError("RECOVERY_JOURNAL_UNEXPECTED")
    with open(SOURCE + "/manifest.json", "rb") as stream:
        raw = stream.read(16 * 1024 + 1)
    if len(raw) > 16 * 1024 or digest(raw) != PACKAGE_SHA256:
        raise ValueError("RECOVERY_MANIFEST_MISMATCH")
    manifest = json.loads(raw.decode("ascii"))
    if manifest.get("version") != "1.0.6" or manifest.get("total_size") != 124855:
        raise ValueError("RECOVERY_PACKAGE_MISMATCH")
    staged = manager.install(manifest, manifest_raw=raw)
    if (staged.get("status") != "TRIAL_READY"
            or staged.get("pending_version") != "1.0.6"
            or staged.get("active_version") != "1.0.5"
            or staged.get("pending_package_sha256") != PACKAGE_SHA256):
        raise ValueError("RECOVERY_STAGE_NOT_READY")
    return staged


if __name__ == "__main__":
    try:
        result = stage()
        print("RECOVERY_STAGE_OK", result["pending_slot"], result["pending_version"])
        print("POWER_CYCLE_ONCE_TO_TRIAL_BOOT; DO_NOT_DELETE_QUEUE_OR_JOURNAL")
    except Exception as error:
        print("RECOVERY_STOPPED", type(error).__name__)
        print("NO_POWER_CYCLE_UNTIL_STATE_IS_REVIEWED")
