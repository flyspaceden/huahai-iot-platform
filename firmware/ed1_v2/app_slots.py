"""Data-only A/B application-slot primitives for the ED1 V2 launcher.

This module validates a controlled release manifest and copies its Python
files through an injected fixed-origin transport.  It never imports, parses,
or runs a downloaded file.  ``main.py``, ``boot.py``, ``factory.py`` and
credential/queue names are permanently outside the package allowlist.  The
launcher, device identity, credentials, and telemetry queue are therefore
kept outside ``apps/A`` and ``apps/B``.

The slot manager does not reboot the box or decide that a candidate is
healthy.  It persists a bounded trial state; the stable root launcher calls
``mark_healthy`` only after its own local/cloud health evidence, or calls
``trial_failure``/``revert`` when the candidate cannot run.
"""

import binascii
import hashlib
import json
import os

try:
    from config_store import MAX_RECORD_BYTES, ConfigStore
except ImportError:
    ConfigStore = None
    MAX_RECORD_BYTES = 40 * 1024

PACKAGE_SCHEMA = "HH-APP-PACKAGE-v1"
STATE_SCHEMA = "HH-APP-SLOTS-v1"
MAX_FILES = 32
MAX_FILE_BYTES = 64 * 1024
MAX_TOTAL_BYTES = 128 * 1024  # 没有单独列出的型号都用这个
PACKAGE_LIMITS = {"ED2-V1": 256 * 1024}
MAX_MANIFEST_BYTES = 16 * 1024
MAX_STATE_BYTES = 4096
MAX_TRIAL_ATTEMPTS = 3
SPACE_RESERVE_BYTES = 8 * 1024
# This file is written by the slot manager, never accepted from a release
# manifest.  Keeping the exact server bytes in each managed directory lets a
# later boot re-hash the directory instead of trusting only the small state
# record.  A leading dot also makes it impossible for ``validate_package_path``
# to mistake the metadata for application code.
SLOT_MANIFEST_NAME = ".hh-slot-manifest"
MAX_SLOT_SCAN_ENTRIES = MAX_FILES * 2 + 4

_MANIFEST_REQUIRED = frozenset(
    (
        "schema",
        "version",
        "files",
        "total_size",
        "target_hardware",
        "vendor_firmware_min",
        "vendor_firmware_max",
        "config_schema_min",
        "config_schema_max",
        "min_launcher_version",
    )
)
_MANIFEST_OPTIONAL = frozenset()
_FILE_KEYS = frozenset(("path", "size", "sha256"))
_DIGITS = "0123456789abcdef"
_PROTECTED_BASENAMES = frozenset(
    (
        "main.py",
        "boot.py",
        "factory.py",
        "credentials.py",
        "device_config.py",
        "queue.py",
        "mqtt_queue.py",
        "telemetry_queue.py",
        "telemetry-queue.json",
    )
)
_STATE_KEYS = frozenset(
    (
        "schema",
        "generation",
        "active_slot",
        "active_version",
        "previous_slot",
        "previous_version",
        "active_package_sha256",
        "previous_package_sha256",
        "pending_slot",
        "pending_version",
        "pending_package_sha256",
        "trial_attempts",
        "max_trial_attempts",
        "status",
    )
)
_SLOTS = ("A", "B")
_STATUSES = ("EMPTY", "TRIAL_READY", "TRIAL_BOOT", "HEALTHY", "ROLLED_BACK")
_RELEASE_PATH_PREFIX = "/api/iot/control/v1/devices"
_RELEASE_ACK_STATUSES = (
    "RECEIVED",
    "DOWNLOADING",
    "VERIFIED",
    "REBOOT_PENDING",
    "TRIAL_BOOT",
    "HEALTHY",
    "DOWNLOAD_FAILED",
    "VERIFY_FAILED",
    "BOOT_FAILED",
    "ROLLED_BACK",
    "RECOVERY_REQUIRED",
)


class AppSlotsError(ValueError):
    """Stable reason for rejected package or slot-state input."""

    def __init__(self, reason_code):
        self.reason_code = reason_code
        # 盒子上的 MicroPython 没有 ValueError.__init__，调用会变成 AttributeError。


SlotError = AppSlotsError


def _error(reason):
    raise AppSlotsError(reason)


def _token(value, reason, maximum=128):
    if type(value) is not str or not 1 <= len(value) <= maximum:
        _error(reason)
    first = value[0]
    if not (("A" <= first <= "Z") or ("a" <= first <= "z") or ("0" <= first <= "9")):
        _error(reason)
    for char in value[1:]:
        if not (("A" <= char <= "Z") or ("a" <= char <= "z") or ("0" <= char <= "9") or char in "_.:-"):
            _error(reason)
    return value


def _counter(value, reason, minimum=0, maximum=(1 << 63) - 1):
    if type(value) is not int or not minimum <= value <= maximum:
        _error(reason)
    return value


def _numeric_version(value, reason):
    if type(value) is not str or not value or len(value) > 32:
        _error(reason)
    parts = value.split(".")
    if not 1 <= len(parts) <= 4:
        _error(reason)
    numbers = []
    for part in parts:
        if not part or not all("0" <= char <= "9" for char in part):
            _error(reason)
        numbers.append(int(part))
    while len(numbers) < 4:
        numbers.append(0)
    return tuple(numbers[:4])


def _digest(value, reason="INVALID_SHA256"):
    if type(value) is not str or len(value) != 64:
        _error(reason)
    for char in value:
        if char not in _DIGITS:
            _error(reason)
    return value


def _digest_hex(payload):
    return binascii.hexlify(hashlib.sha256(payload).digest()).decode("ascii")


def _mode_is_directory(mode):
    return (mode & 0o170000) == 0o040000


def _mode_is_regular(mode):
    return (mode & 0o170000) == 0o100000


def _mode_is_symlink(mode):
    return (mode & 0o170000) == 0o120000


def _missing(error):
    return bool(error.args) and error.args[0] in (2, "ENOENT", "No such file or directory")


def _path_info(path):
    try:
        return os.lstat(path) if hasattr(os, "lstat") else os.stat(path)
    except OSError as error:
        if _missing(error):
            return None
        raise


def _mkdir_recursive(path):
    if path in ("", "."):
        return
    absolute = path.startswith("/")
    current = "/" if absolute else ""
    for part in path.split("/"):
        if not part:
            continue
        current = (current + part) if current in ("", "/") else (current + "/" + part)
        info = _path_info(current)
        if info is None:
            os.mkdir(current)
        elif _mode_is_symlink(info[0]):
            _error("APP_DIRECTORY_SYMLINK")
        elif not _mode_is_directory(info[0]):
            _error("APP_DIRECTORY_UNTRUSTED")


def _json_bytes(value, maximum):
    try:
        raw = _portable_json(value).encode("utf-8")
    except Exception:
        _error("INVALID_JSON_VALUE")
    if len(raw) > maximum:
        _error("JSON_TOO_LARGE")
    return raw


def release_ack_message(
    node,
    epoch,
    offer_seq,
    ack_seq,
    nonce,
    boot_id,
    version,
    package_sha256,
    destination_slot,
    status,
    local_health="UNKNOWN",
    cloud_confirmation=None,
    error_code=None,
):
    _token(node, "INVALID_NODE_ID", 64)
    _counter(epoch, "INVALID_RELEASE_EPOCH")
    _counter(offer_seq, "INVALID_RELEASE_SEQUENCE")
    _counter(ack_seq, "INVALID_RELEASE_ACK_SEQUENCE")
    _token(nonce, "INVALID_BOOT_NONCE", 128)
    _token(boot_id, "INVALID_BOOT_ID", 128)
    _token(version, "INVALID_RELEASE_VERSION", 64)
    _digest(package_sha256, "INVALID_RELEASE_PACKAGE_HASH")
    if destination_slot not in ("A", "B"):
        _error("INVALID_RELEASE_SLOT")
    if status not in _RELEASE_ACK_STATUSES:
        _error("INVALID_RELEASE_ACK_STATUS")
    if local_health not in ("UNKNOWN", "HEALTHY", "FAILED"):
        _error("INVALID_LOCAL_HEALTH")
    if type(cloud_confirmation) not in (type(None), bool):
        _error("INVALID_CLOUD_CONFIRMATION")
    if status == "HEALTHY" and local_health != "HEALTHY":
        _error("HEALTHY_REQUIRES_LOCAL_HEALTH")
    if error_code is not None:
        _token(error_code, "INVALID_RELEASE_ERROR_CODE", 128)
    result = {
        "node": node,
        "epoch": epoch,
        "seq": offer_seq,
        "ack_seq": ack_seq,
        "nonce": nonce,
        "boot_id": boot_id,
        "version": version,
        "package_sha256": package_sha256,
        "destination_slot": destination_slot,
        "status": status,
        "local_health": local_health,
        "cloud_confirmation": cloud_confirmation,
    }
    if error_code is not None:
        result["error_code"] = error_code
    _json_bytes(result, 4096)
    return result


def hello_message(node, epoch, nonce, boot_id, reported_revision=None, reported_hash=None, capabilities=None):
    _token(node, "INVALID_NODE_ID", 64)
    _counter(epoch, "INVALID_EPOCH")
    _token(nonce, "INVALID_BOOT_NONCE", 128)
    _token(boot_id, "INVALID_BOOT_ID", 128)
    if (reported_revision is None) != (reported_hash is None):
        _error("INVALID_REPORTED_CONFIGURATION")
    if reported_revision is not None:
        _counter(reported_revision, "INVALID_REPORTED_REVISION", 1)
        _digest(reported_hash, "INVALID_REPORTED_HASH")
    if capabilities is None:
        capabilities = {}
    if type(capabilities) is not dict:
        _error("INVALID_CAPABILITIES")
    _json_bytes(capabilities, 4096)
    result = {
        "node": node,
        "epoch": epoch,
        "boot_nonce": nonce,
        "boot_id": boot_id,
        "reported_revision": reported_revision,
        "reported_hash": reported_hash,
        "capabilities": dict(capabilities),
    }
    _json_bytes(result, 4096)
    return result


def ack_message(node, epoch, seq, ack_seq, nonce, boot_id, revision, payload_sha256, status, error_code=None):
    _token(node, "INVALID_NODE_ID", 64)
    _counter(epoch, "INVALID_EPOCH")
    _counter(seq, "INVALID_SEQ")
    _counter(ack_seq, "INVALID_ACK_SEQ")
    _token(nonce, "INVALID_NONCE", 128)
    _token(boot_id, "INVALID_BOOT_ID", 128)
    _counter(revision, "INVALID_REVISION", 1)
    _digest(payload_sha256, "INVALID_PAYLOAD_SHA256")
    if status not in (
        "RECEIVED",
        "VALIDATED",
        "APPLYING",
        "APPLIED",
        "APPLIED_WITH_WARNINGS",
        "REJECTED",
        "FAILED",
        "ROLLED_BACK",
    ):
        _error("INVALID_ACK_STATUS")
    if error_code is not None:
        _token(error_code, "INVALID_ERROR_CODE", 128)
    result = {
        "node": node,
        "epoch": epoch,
        "seq": seq,
        "ack_seq": ack_seq,
        "nonce": nonce,
        "boot_id": boot_id,
        "revision": revision,
        "payload_sha256": payload_sha256,
        "status": status,
    }
    if error_code is not None:
        result["error_code"] = error_code
    _json_bytes(result, 4096)
    return result


def derive_serial_timing(devices, bus):
    """Return bounded timeout/inter-frame values for one RS485 snapshot."""
    largest = 5
    for device in devices:
        for block in device.get("template", {}).get("blocks", []):
            largest = max(largest, 5 + block.get("count", 0) * 2)
    bits = 1 + bus["data_bits"] + (0 if bus["parity"] == "N" else 1) + bus["stop_bits"]
    wire_ms = ((8 + largest) * bits * 1000 + bus["baudrate"] - 1) // bus["baudrate"]
    timeout = max(1000, wire_ms + 100)
    if timeout > 10000:
        _error("SERIAL_TIMING_EXCEEDS_BOUND")
    return timeout, min(1000, max(5, (bits * 3500 + bus["baudrate"] - 1) // bus["baudrate"]))


def _portable_json(value):
    """Minimal deterministic JSON encoder using only primitive values."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if type(value) is int:
        return str(value)
    if type(value) is float:
        if value != value or value == float("inf") or value == float("-inf"):
            _error("INVALID_JSON_VALUE")
        return repr(value)
    if type(value) is str:
        return json.dumps(value)
    if type(value) is list:
        return "[" + ",".join(_portable_json(item) for item in value) + "]"
    if type(value) is dict:
        keys = list(value.keys())
        if any(type(key) is not str for key in keys):
            _error("INVALID_JSON_VALUE")
        keys.sort()
        return "{" + ",".join(json.dumps(key) + ":" + _portable_json(value[key]) for key in keys) + "}"
    _error("INVALID_JSON_VALUE")


# Stable launcher API v1: shared by application and its durable outbox.
# Keep the encoder in one place so both produce identical canonical bytes.
portable_json = _portable_json


def _unique_json(raw):
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                _error("DUPLICATE_JSON_KEY")
            result[key] = value
        return result

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs)
    except TypeError:
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            _error("INVALID_JSON")
    except AppSlotsError:
        raise
    except Exception:
        _error("INVALID_JSON")


def validate_package_path(path):
    """Validate one relative, single-file Python package path.

    Nested directories are allowed, but every component is a plain ASCII
    token; ``.``/``..``, absolute paths, backslashes, and protected root files
    are rejected.  The resulting path is safe to join beneath one slot.
    """
    if type(path) is not str or not 1 <= len(path) <= 160:
        _error("INVALID_PACKAGE_PATH")
    if path.startswith("/") or "\\" in path or "\x00" in path or ".." in path:
        _error("INVALID_PACKAGE_PATH")
    parts = path.split("/")
    for part in parts:
        if not part or part in (".", ".."):
            _error("INVALID_PACKAGE_PATH")
        if not (("A" <= part[0] <= "Z") or ("a" <= part[0] <= "z") or ("0" <= part[0] <= "9")):
            _error("INVALID_PACKAGE_PATH")
        if not all(
            ("A" <= char <= "Z") or ("a" <= char <= "z") or ("0" <= char <= "9") or char in "_.-"
            for char in part
        ):
            _error("INVALID_PACKAGE_PATH")
    if not path.endswith(".py"):
        _error("PACKAGE_FILE_TYPE_FORBIDDEN")
    if parts[-1] in _PROTECTED_BASENAMES:
        _error("PROTECTED_FILE_FORBIDDEN")
    return path


def _validate_slot_component(value, reason="SLOT_PATH_INVALID"):
    """Validate one directory component without accepting hidden paths."""
    if type(value) is not str or not 1 <= len(value) <= 64:
        _error(reason)
    if value in (".", "..") or value[0] == ".":
        _error(reason)
    if not (("A" <= value[0] <= "Z") or ("a" <= value[0] <= "z") or ("0" <= value[0] <= "9")):
        _error(reason)
    if not all(
        ("A" <= char <= "Z") or ("a" <= char <= "z") or ("0" <= char <= "9") or char in "_.-"
        for char in value
    ):
        _error(reason)
    return value


def package_limit(hardware):
    """这个型号的程序包总字节上限。"""
    return PACKAGE_LIMITS.get(hardware, MAX_TOTAL_BYTES) if type(hardware) is str else MAX_TOTAL_BYTES


def validate_manifest(
    manifest, hardware=None, vendor_firmware=None, config_schema="HH-CONFIG-v1", launcher_version=None
):
    """Validate a controlled package manifest without downloading anything."""
    if type(manifest) is not dict:
        _error("INVALID_MANIFEST")
    keys = set(manifest.keys())
    if not keys >= _MANIFEST_REQUIRED or not keys <= _MANIFEST_REQUIRED | _MANIFEST_OPTIONAL:
        _error("INVALID_MANIFEST_FIELDS")
    if manifest["schema"] != PACKAGE_SCHEMA:
        _error("INVALID_PACKAGE_SCHEMA")
    _token(manifest["version"], "INVALID_PACKAGE_VERSION")
    limit = package_limit(manifest["target_hardware"])
    total_size = _counter(manifest["total_size"], "INVALID_TOTAL_SIZE", 1, limit)
    files = manifest["files"]
    if type(files) is not list or not 1 <= len(files) <= MAX_FILES:
        _error("INVALID_PACKAGE_FILE_COUNT")
    seen = set()
    measured_total = 0
    for item in files:
        if type(item) is not dict or set(item.keys()) != _FILE_KEYS:
            _error("INVALID_PACKAGE_FILE_FIELDS")
        path = validate_package_path(item["path"])
        if path in seen:
            _error("DUPLICATE_PACKAGE_FILE")
        seen.add(path)
        size = _counter(item["size"], "INVALID_PACKAGE_FILE_SIZE", 0, MAX_FILE_BYTES)
        _digest(item["sha256"], "INVALID_PACKAGE_FILE_SHA256")
        measured_total += size
        if measured_total > limit:
            _error("PACKAGE_TOTAL_TOO_LARGE")
    if measured_total != total_size:
        _error("PACKAGE_TOTAL_MISMATCH")
    if hardware is None or vendor_firmware is None or launcher_version is None:
        _error("COMPATIBILITY_CONTEXT_REQUIRED")
    for field in (
        "vendor_firmware_min",
        "vendor_firmware_max",
        "config_schema_min",
        "config_schema_max",
        "min_launcher_version",
    ):
        _token(manifest[field], "INVALID_" + field.upper())
    firmware_min = _numeric_version(manifest["vendor_firmware_min"], "INVALID_VENDOR_FIRMWARE_MIN")
    firmware_max = _numeric_version(manifest["vendor_firmware_max"], "INVALID_VENDOR_FIRMWARE_MAX")
    if firmware_min > firmware_max:
        _error("INVALID_VENDOR_FIRMWARE_RANGE")
    launcher_min = _numeric_version(manifest["min_launcher_version"], "INVALID_MIN_LAUNCHER_VERSION")
    checked_firmware = _numeric_version(vendor_firmware, "INVALID_VENDOR_FIRMWARE")
    checked_launcher = _numeric_version(launcher_version, "INVALID_LAUNCHER_VERSION")
    if not firmware_min <= checked_firmware <= firmware_max:
        _error("VENDOR_FIRMWARE_INCOMPATIBLE")
    if checked_launcher < launcher_min:
        _error("LAUNCHER_VERSION_INCOMPATIBLE")
    target = manifest.get("target_hardware")
    _token(target, "INVALID_TARGET_HARDWARE")
    _token(hardware, "INVALID_HARDWARE")
    if hardware != target:
        _error("TARGET_HARDWARE_MISMATCH")
    _token(config_schema, "INVALID_CONFIG_SCHEMA")
    if manifest["config_schema_min"] != manifest["config_schema_max"]:
        _error("INVALID_CONFIG_SCHEMA_RANGE")
    if manifest["config_schema_min"] != config_schema:
        _error("CONFIG_SCHEMA_INCOMPATIBLE")
    return manifest


def canonical_manifest_bytes(manifest_raw):
    """Return the exact bounded manifest bytes supplied by the server.

    A device must not invent a package fingerprint by serializing a parsed
    mapping: whitespace/key order are part of the server-authenticated bytes.
    """
    if type(manifest_raw) is not bytes or not 1 <= len(manifest_raw) <= MAX_MANIFEST_BYTES:
        _error("MANIFEST_RAW_REQUIRED")
    return manifest_raw


def manifest_sha256(manifest_raw):
    return _digest_hex(canonical_manifest_bytes(manifest_raw))


def _default_state():
    return {
        "schema": STATE_SCHEMA,
        "generation": 0,
        "active_slot": None,
        "active_version": None,
        "previous_slot": None,
        "previous_version": None,
        "active_package_sha256": None,
        "previous_package_sha256": None,
        "pending_slot": None,
        "pending_version": None,
        "pending_package_sha256": None,
        "trial_attempts": 0,
        "max_trial_attempts": MAX_TRIAL_ATTEMPTS,
        "status": "EMPTY",
    }


def _validate_state(value):
    if type(value) is not dict or set(value.keys()) != _STATE_KEYS:
        _error("INVALID_SLOT_STATE_FIELDS")
    if value["schema"] != STATE_SCHEMA:
        _error("INVALID_SLOT_STATE_SCHEMA")
    _counter(value["generation"], "INVALID_STATE_GENERATION")
    for field in ("active_slot", "previous_slot", "pending_slot"):
        slot = value[field]
        if slot is not None and slot not in _SLOTS:
            _error("INVALID_" + field.upper())
    for field in ("active_version", "previous_version", "pending_version"):
        version = value[field]
        if version is not None:
            _token(version, "INVALID_" + field.upper())
    for field in ("active_package_sha256", "previous_package_sha256", "pending_package_sha256"):
        digest = value[field]
        if digest is not None:
            _digest(digest, "INVALID_" + field.upper())
    _counter(value["trial_attempts"], "INVALID_TRIAL_ATTEMPTS", 0, MAX_TRIAL_ATTEMPTS)
    _counter(value["max_trial_attempts"], "INVALID_MAX_TRIAL_ATTEMPTS", 1, MAX_TRIAL_ATTEMPTS)
    if value["status"] not in _STATUSES:
        _error("INVALID_SLOT_STATUS")
    if value["status"] == "EMPTY" and value["active_slot"] is not None:
        _error("INVALID_EMPTY_SLOT_STATE")
    if value["active_slot"] is None and value["active_version"] is not None:
        _error("INVALID_ACTIVE_VERSION_STATE")
    if value["active_slot"] is not None and value["active_version"] is None:
        _error("INVALID_ACTIVE_VERSION_STATE")
    if (
        value["pending_slot"] is None
        and value["previous_slot"] is not None
        and value["previous_slot"] == value["active_slot"]
    ):
        _error("INVALID_PREVIOUS_SLOT_STATE")
    if (value["previous_slot"] is None) != (value["previous_version"] is None):
        _error("INVALID_PREVIOUS_VERSION_STATE")
    if (value["active_slot"] is None) != (value["active_package_sha256"] is None):
        _error("INVALID_ACTIVE_PACKAGE_STATE")
    if (value["previous_slot"] is None) != (value["previous_package_sha256"] is None):
        _error("INVALID_PREVIOUS_PACKAGE_STATE")
    if (value["pending_slot"] is None) != (value["pending_package_sha256"] is None):
        _error("INVALID_PENDING_PACKAGE_STATE")
    if value["pending_slot"] is None and value["pending_version"] is not None:
        _error("INVALID_PENDING_VERSION_STATE")
    if value["pending_slot"] is not None and value["pending_version"] is None:
        _error("INVALID_PENDING_VERSION_STATE")
    if value["pending_slot"] is not None and value["pending_slot"] == value["active_slot"]:
        _error("PENDING_SLOT_IS_ACTIVE")
    if value["status"] == "EMPTY" and any(
        value[field] is not None
        for field in ("previous_slot", "previous_version", "pending_slot", "pending_version")
    ):
        _error("INVALID_EMPTY_SLOT_STATE")
    if value["status"] == "HEALTHY" and (value["active_slot"] is None or value["pending_slot"] is not None):
        _error("INVALID_HEALTHY_SLOT_STATE")
    if value["status"] in ("TRIAL_READY", "TRIAL_BOOT") and value["pending_slot"] is None:
        _error("INVALID_TRIAL_SLOT_STATE")
    if value["status"] == "ROLLED_BACK" and value["pending_slot"] is not None:
        _error("INVALID_ROLLBACK_SLOT_STATE")
    return value


def _next_generation(value):
    if value["generation"] >= (1 << 63) - 1:
        _error("STATE_GENERATION_EXHAUSTED")
    return value["generation"] + 1


class FixedOriginTransport:
    """Adapter that pins every relative fetch to one caller-supplied origin."""

    def __init__(self, origin, fetch):
        if callable(origin) and type(fetch) is str:
            origin, fetch = fetch, origin
        if type(origin) is not str or len(origin) <= len("https://") or not origin.startswith("https://"):
            _error("INVALID_RELEASE_ORIGIN")
        if any(char in origin for char in "\r\n?#"):
            _error("INVALID_RELEASE_ORIGIN")
        if not callable(fetch):
            _error("INVALID_DOWNLOAD_TRANSPORT")
        self.origin = origin.rstrip("/")
        self._fetch = fetch

    def fetch(self, relative_path, grant=None):
        validate_package_path(relative_path)
        try:
            return self._fetch(self.origin, relative_path, grant)
        except TypeError:
            # The original two-argument adapter remains supported for local
            # commissioning doubles.  A fixed-origin transport may therefore
            # opt into the grant without making the grant part of a URL.
            return self._fetch(self.origin, relative_path)


class AppSlots:
    """A/B slot manager with state confined to ``root/state`` and ``root/apps``."""

    def __init__(
        self,
        root,
        transport,
        max_trial_attempts=MAX_TRIAL_ATTEMPTS,
        hardware=None,
        vendor_firmware=None,
        config_schema="HH-CONFIG-v1",
        launcher_version=None,
        manual_operator_profile=False,
        node_id=None,
    ):
        if type(root) is not str or not root or "\x00" in root:
            _error("INVALID_APP_ROOT")
        cleaned = root.rstrip("/")
        if not cleaned or cleaned == "." or any(part == ".." for part in cleaned.split("/")):
            _error("UNSAFE_APP_ROOT")
        if not callable(getattr(transport, "fetch", None)):
            _error("INVALID_DOWNLOAD_TRANSPORT")
        if ConfigStore is None:
            _error("CONFIG_STORE_UNAVAILABLE")
        _counter(max_trial_attempts, "INVALID_MAX_TRIAL_ATTEMPTS", 1, MAX_TRIAL_ATTEMPTS)
        if type(manual_operator_profile) is not bool:
            _error("INVALID_OPERATOR_PROFILE")
        if node_id is not None:
            node_id = _token(node_id, "INVALID_NODE_ID", 64)
        self.root = root
        self.apps_dir = root.rstrip("/") + "/apps"
        self.state_dir = root.rstrip("/") + "/state"
        self.state_store = ConfigStore(self.state_dir + "/records")
        self.transport = transport
        self.max_trial_attempts = max_trial_attempts
        self.hardware = hardware
        self.vendor_firmware = vendor_firmware
        self.config_schema = config_schema
        self.launcher_version = launcher_version
        self.manual_operator_profile = manual_operator_profile
        # ``None`` preserves the small relative-path adapter used by manual
        # tests.  The real network adapter supplies the node so APP_RELEASE
        # file fetches are converted to the server's exact fixed path.
        self.node_id = node_id

    def _ensure_directory(self, path):
        _mkdir_recursive(path)
        info = _path_info(path)
        if info is None or _mode_is_symlink(info[0]) or not _mode_is_directory(info[0]):
            _error("APP_DIRECTORY_UNTRUSTED")

    def _ensure_root(self):
        if self._check_root():
            return
        _mkdir_recursive(self.root)

    def _space_check_path(self):
        """Find an existing ancestor without creating any release paths."""
        path = self.root.rstrip("/") or "/"
        while path not in ("", "/") and _path_info(path) is None:
            path = path.rsplit("/", 1)[0] or "/"
        return path

    def _require_space(self, total_size, *, manual=False):
        """Reserve room for staging, an inactive replacement, and state."""
        statvfs = getattr(os, "statvfs", None)
        if not callable(statvfs):
            if manual and self.manual_operator_profile:
                return
            _error("SPACE_CHECK_UNAVAILABLE")
        try:
            info = statvfs(self._space_check_path())
            block_size = info[1] or info[0]
            available_blocks = info[4]
            if type(block_size) is not int or type(available_blocks) is not int:
                raise ValueError
            available = block_size * available_blocks
        except Exception:
            if manual and self.manual_operator_profile:
                return
            _error("SPACE_CHECK_UNAVAILABLE")
        # Keep both the existing active slot and the complete inactive staging
        # copy recoverable; include two state records and a small filesystem
        # reserve.  This check runs before _ensure_root/_mkdir_staging.
        required = total_size * 2 + MAX_RECORD_BYTES * 2 + SPACE_RESERVE_BYTES
        if available < required:
            _error("INSUFFICIENT_SPACE")

    def _check_root(self):
        info = _path_info(self.root)
        if info is None:
            return False
        if _mode_is_symlink(info[0]) or not _mode_is_directory(info[0]):
            _error("APP_ROOT_UNTRUSTED")
        return True

    def _slot_path(self, slot):
        if slot not in _SLOTS:
            _error("INVALID_SLOT")
        return self.apps_dir + "/" + slot

    def _slot_manifest_path(self, slot):
        return self._slot_path(slot) + "/" + SLOT_MANIFEST_NAME

    def _read_bounded_file(self, path, maximum, missing_reason, invalid_reason):
        """Read one regular file with a hard byte bound and no symlink follow."""
        info = self._lstat_checked(path)
        if info is None:
            _error(missing_reason)
        if not _mode_is_regular(info[0]):
            _error(invalid_reason)
        if type(info[6]) is not int or info[6] > maximum:
            _error(invalid_reason)
        try:
            with open(path, "rb") as stream:
                raw = stream.read(maximum + 1)
        except Exception:
            _error(invalid_reason)
        if type(raw) is not bytes or len(raw) > maximum:
            _error(invalid_reason)
        return raw

    def _read_slot_manifest(self, slot):
        """Read and validate the exact manifest persisted inside one slot."""
        self._require_slot_directory(slot, "SLOT_DIRECTORY_MISSING")
        raw = self._read_bounded_file(
            self._slot_manifest_path(slot),
            MAX_MANIFEST_BYTES,
            "SLOT_MANIFEST_MISSING",
            "SLOT_MANIFEST_INVALID",
        )
        try:
            manifest = _unique_json(raw)
        except AppSlotsError:
            _error("SLOT_MANIFEST_INVALID")
        try:
            validate_manifest(
                manifest,
                hardware=self.hardware,
                vendor_firmware=self.vendor_firmware,
                config_schema=self.config_schema,
                launcher_version=self.launcher_version,
            )
        except AppSlotsError:
            _error("SLOT_MANIFEST_INVALID")
        return manifest, raw

    def _count_tree_entries(self, path, remaining, depth=0):
        """Bound a managed-tree walk before any recovery deletion."""
        if depth > MAX_FILES:
            _error("SLOT_TREE_TOO_DEEP")
        info = self._lstat_checked(path)
        if info is None:
            return 0
        if _mode_is_regular(info[0]):
            return 1
        if not _mode_is_directory(info[0]):
            _error("SLOT_ENTRY_UNSUPPORTED")
        names = os.listdir(path)
        if type(names) is not list or len(names) > MAX_SLOT_SCAN_ENTRIES:
            _error("SLOT_TREE_TOO_LARGE")
        total = 1
        for name in names:
            if type(name) is not str or name in (".", ".."):
                _error("SLOT_PATH_INVALID")
            total += self._count_tree_entries(
                path + "/" + name,
                remaining - total,
                depth + 1,
            )
            if total > remaining:
                _error("SLOT_TREE_TOO_LARGE")
        return total

    def _skip_runtime_cache(self, path, depth, limit):
        """Bound CPython's optional cache without treating it as package code."""
        if depth > MAX_FILES:
            _error("SLOT_TREE_TOO_DEEP")
        names = os.listdir(path)
        if type(names) is not list or len(names) > MAX_FILES:
            _error("SLOT_TREE_TOO_LARGE")
        for name in names:
            if type(name) is not str or not name.endswith(".pyc"):
                _error("SLOT_CACHE_INVALID")
            info = self._lstat_checked(path + "/" + name)
            if not _mode_is_regular(info[0]) or info[6] > limit:
                _error("SLOT_CACHE_INVALID")

    def _verify_slot_metadata(self, slot, expected_version=None, expected_package_sha256=None):
        """Check only the bounded manifest identity for a managed slot.

        This is intentionally cheap enough for state/hello reads.  Full source
        file hashing remains an explicit execution-boundary operation in
        ``verify_slot`` and the trial/promotion/rollback paths below.
        """
        if expected_version is not None:
            _token(expected_version, "INVALID_EXPECTED_SLOT_VERSION", 128)
        if expected_package_sha256 is not None:
            _digest(expected_package_sha256, "INVALID_EXPECTED_SLOT_HASH")
        manifest, manifest_raw = self._read_slot_manifest(slot)
        package_sha256 = manifest_sha256(manifest_raw)
        if expected_version is not None and manifest["version"] != expected_version:
            _error("SLOT_MANIFEST_MISMATCH")
        if expected_package_sha256 is not None and package_sha256 != expected_package_sha256:
            _error("SLOT_MANIFEST_MISMATCH")
        return manifest, manifest_raw, package_sha256

    def _verify_package_directory(
        self, slot, expected_manifest, expected_package_sha256, manifest=None, manifest_raw=None
    ):
        """Verify a complete managed slot before it can be selected.

        The metadata file is the exact manifest bytes received from the
        server.  Every other regular file must be listed there, and every
        listed file is bounded, re-read, and hashed.  Directories and entries
        are bounded as well so recovery cannot recurse through an untrusted
        tree indefinitely.
        """
        if manifest is None or manifest_raw is None:
            manifest, manifest_raw, _package_sha256 = self._verify_slot_metadata(
                slot,
                expected_package_sha256=expected_package_sha256,
            )
        if manifest != expected_manifest:
            _error("SLOT_MANIFEST_CONTENT_MISMATCH")
        if manifest_sha256(manifest_raw) != expected_package_sha256:
            _error("SLOT_MANIFEST_MISMATCH")
        expected = {}
        for item in manifest["files"]:
            expected[item["path"]] = item
        found = set()
        metadata_count = [0]
        entries = [0]

        def walk(directory, prefix="", depth=0):
            if depth > MAX_FILES:
                _error("SLOT_TREE_TOO_DEEP")
            names = os.listdir(directory)
            if type(names) is not list or len(names) > MAX_SLOT_SCAN_ENTRIES:
                _error("SLOT_TREE_TOO_LARGE")
            for name in names:
                if type(name) is not str or name in (".", ".."):
                    _error("SLOT_PATH_INVALID")
                relative = name if not prefix else prefix + "/" + name
                if len(relative) > 160:
                    _error("SLOT_PATH_INVALID")
                path = directory + "/" + name
                info = self._lstat_checked(path)
                entries[0] += 1
                if entries[0] > MAX_SLOT_SCAN_ENTRIES:
                    _error("SLOT_TREE_TOO_LARGE")
                # The manager-owned metadata name is the only permitted
                # hidden entry, and it is valid only at the slot root.
                if not prefix and name == SLOT_MANIFEST_NAME:
                    if not _mode_is_regular(info[0]):
                        _error("SLOT_MANIFEST_INVALID")
                    metadata_count[0] += 1
                    continue
                if not prefix and name == "__pycache__":
                    if not _mode_is_directory(info[0]):
                        _error("SLOT_CACHE_INVALID")
                    self._skip_runtime_cache(path, depth + 1, package_limit(manifest["target_hardware"]))
                    continue
                _validate_slot_component(name)
                if _mode_is_directory(info[0]):
                    walk(path, relative, depth + 1)
                    continue
                if not _mode_is_regular(info[0]):
                    _error("SLOT_ENTRY_UNSUPPORTED")
                if relative not in expected:
                    _error("SLOT_FILE_SET_MISMATCH")
                item = expected[relative]
                if relative in found:
                    _error("DUPLICATE_SLOT_FILE")
                found.add(relative)
                if type(info[6]) is not int or info[6] != item["size"]:
                    _error("SLOT_FILE_SIZE_MISMATCH")
                try:
                    with open(path, "rb") as stream:
                        payload = stream.read(MAX_FILE_BYTES + 1)
                except Exception:
                    _error("SLOT_FILE_READ_FAILED")
                if type(payload) is not bytes or len(payload) != item["size"]:
                    _error("SLOT_FILE_SIZE_MISMATCH")
                if _digest_hex(payload) != item["sha256"]:
                    _error("SLOT_FILE_HASH_MISMATCH")

        slot_path = self._slot_path(slot)
        walk(slot_path)
        if metadata_count[0] != 1:
            _error("SLOT_MANIFEST_MISSING")
        if found != set(expected.keys()):
            _error("SLOT_FILE_SET_MISMATCH")
        return {
            "slot": slot,
            "version": manifest["version"],
            "package_sha256": manifest_sha256(manifest_raw),
            "manifest": manifest,
        }

    def verify_slot(self, slot, expected_version=None, expected_package_sha256=None):
        """Re-hash one slot against its persisted manifest and state identity."""
        manifest, raw, package_sha256 = self._verify_slot_metadata(
            slot,
            expected_version,
            expected_package_sha256,
        )
        return self._verify_package_directory(
            slot,
            manifest,
            package_sha256,
            manifest,
            raw,
        )

    def _verify_state_slots(self, state, include_previous=False, include_pending=True, full=True):
        references = (("active_slot", "active_version", "active_package_sha256"),)
        if include_pending:
            references += (
                (
                    "pending_slot",
                    "pending_version",
                    "pending_package_sha256",
                ),
            )
        if include_previous:
            references += (
                (
                    "previous_slot",
                    "previous_version",
                    "previous_package_sha256",
                ),
            )
        verified = set()
        for slot_field, version_field, hash_field in references:
            slot = state[slot_field]
            if slot is None or slot in verified:
                continue
            if full:
                self.verify_slot(slot, state[version_field], state[hash_field])
            else:
                self._verify_slot_metadata(
                    slot,
                    state[version_field],
                    state[hash_field],
                )
            verified.add(slot)

    def _read_state(self):
        self._check_root()
        try:
            record = self.state_store.load()
        except Exception:
            _error("NO_VALID_SLOT_STATE")
        if record is None:
            if (
                self._lstat_checked(self._slot_path("A")) is not None
                or self._lstat_checked(self._slot_path("B")) is not None
            ):
                _error("NO_VALID_SLOT_STATE")
            return _default_state()
        if record["epoch"] != 0:
            _error("INVALID_SLOT_STATE_EPOCH")
        state = _validate_state(_unique_json(record["payload"]))
        if record["seq"] != state["generation"]:
            _error("SLOT_STATE_GENERATION_MISMATCH")
        # State reads perform only the small per-slot manifest identity check;
        # hashing every application source file here would put flash/CPU work
        # on each hello, report, and local-trial tick.  The pending identity is
        # retained even if its metadata is torn so ``trial_boot`` can verify it
        # and durably revert to a valid active slot.  Previous is always
        # deferred until an explicit rollback operation.
        self._verify_state_slots(state, include_pending=False, full=False)
        if state["pending_slot"] is not None:
            try:  # noqa: SIM105 - MicroPython does not require contextlib
                self._verify_state_slots(state, include_pending=True, full=False)
            except AppSlotsError:
                pass
        return state

    def state(self):
        return dict(self._read_state())

    current_state = state

    def _write_state(self, value):
        value = _validate_state(value)
        self._verify_state_slots(value, include_previous=True)
        self._ensure_root()
        raw = _json_bytes(value, MAX_STATE_BYTES)
        self.state_store.commit(raw, epoch=0, seq=value["generation"])

    def _lstat_checked(self, path):
        info = _path_info(path)
        if info is None:
            return None
        if _mode_is_symlink(info[0]):
            _error("SLOT_SYMLINK_FORBIDDEN")
        return info

    def _mkdir_staging(self, path):
        if self._lstat_checked(path) is not None:
            _error("STAGING_ALREADY_EXISTS")
        self._ensure_directory(self.apps_dir)
        _mkdir_recursive(path)

    def _prepare_staging(self, path, manifest_raw):
        """Recover only a manager-marked, inactive staging directory.

        A leftover empty directory can be the result of a power cut between
        ``mkdir`` and the first marker write.  A non-empty directory is
        removable only when its exact manager marker matches this release;
        arbitrary hidden/user files are left untouched and rejected.
        """
        if type(manifest_raw) is not bytes or not 1 <= len(manifest_raw) <= MAX_MANIFEST_BYTES:
            _error("MANIFEST_RAW_REQUIRED")
        info = self._lstat_checked(path)
        if info is not None:
            if not _mode_is_directory(info[0]):
                _error("STAGING_PATH_UNTRUSTED")
            self._count_tree_entries(path, MAX_SLOT_SCAN_ENTRIES)
            names = os.listdir(path)
            if type(names) is not list or len(names) > MAX_SLOT_SCAN_ENTRIES:
                _error("STAGING_TREE_TOO_LARGE")
            marker = self._slot_manifest_path_from_staging(path)
            marker_info = self._lstat_checked(marker)
            if marker_info is None:
                if names:
                    _error("STAGING_UNTRUSTED")
            else:
                if not _mode_is_regular(marker_info[0]):
                    _error("STAGING_MARKER_INVALID")
                marker_raw = self._read_bounded_file(
                    marker,
                    MAX_MANIFEST_BYTES,
                    "STAGING_MARKER_INVALID",
                    "STAGING_MARKER_INVALID",
                )
                if marker_raw != manifest_raw:
                    _error("STAGING_MANIFEST_MISMATCH")
            self._remove_tree(path, [MAX_SLOT_SCAN_ENTRIES])
        self._ensure_directory(self.apps_dir)
        _mkdir_recursive(path)
        self._write_file(self._slot_manifest_path_from_staging(path), manifest_raw)

    def _slot_manifest_path_from_staging(self, path):
        return path + "/" + SLOT_MANIFEST_NAME

    def _safe_join(self, base, relative_path):
        validate_package_path(relative_path)
        return base + "/" + relative_path

    def _write_file(self, path, payload):
        parent = path.rsplit("/", 1)[0]
        self._ensure_directory(parent)
        if self._lstat_checked(path) is not None:
            _error("STAGING_PATH_COLLISION")
        with open(path, "wb") as stream:
            written = stream.write(payload)
            if type(written) is int and written != len(payload):
                _error("PARTIAL_PACKAGE_WRITE")
            stream.flush()
            fileno = getattr(stream, "fileno", None)
            fsync = getattr(os, "fsync", None)
            if callable(fileno) and callable(fsync):
                fsync(fileno())

    def _remove_tree(self, path, budget=None, depth=0):
        if budget is None:
            budget = [MAX_SLOT_SCAN_ENTRIES]
        if depth > MAX_FILES:
            _error("SLOT_TREE_TOO_DEEP")
        budget[0] -= 1
        if budget[0] < 0:
            _error("SLOT_TREE_TOO_LARGE")
        info = self._lstat_checked(path)
        if info is None:
            return
        if _mode_is_directory(info[0]):
            names = os.listdir(path)
            if type(names) is not list or len(names) > MAX_SLOT_SCAN_ENTRIES:
                _error("SLOT_TREE_TOO_LARGE")
            for name in names:
                if name in (".", ".."):
                    continue
                self._remove_tree(path + "/" + name, budget, depth + 1)
            os.rmdir(path)
        elif _mode_is_regular(info[0]):
            os.remove(path)
        else:
            _error("SLOT_ENTRY_UNSUPPORTED")

    def _require_slot_directory(self, slot, missing_reason):
        info = self._lstat_checked(self._slot_path(slot))
        if info is None:
            _error(missing_reason)
        if not _mode_is_directory(info[0]):
            _error("SLOT_PATH_NOT_DIRECTORY")

    def _require_slot_verified(self, slot, version, package_sha256, missing_reason="SLOT_DIRECTORY_MISSING"):
        info = self._lstat_checked(self._slot_path(slot))
        if info is None:
            _error(missing_reason)
        if not _mode_is_directory(info[0]):
            _error("SLOT_PATH_NOT_DIRECTORY")
        return self.verify_slot(slot, version, package_sha256)

    def _release_file_path(self, version, relative_path):
        validate_package_path(relative_path)
        if self.node_id is None:
            return relative_path
        _token(version, "INVALID_PACKAGE_VERSION", 128)
        return (
            _RELEASE_PATH_PREFIX + "/" + self.node_id + "/app-releases/" + version + "/files/" + relative_path
        )

    def _download(self, path, expected_size, expected_digest, grant=None, package_version=None):
        validate_package_path(path)
        request_path = self._release_file_path(package_version, path) if package_version is not None else path
        try:
            try:
                payload = self.transport.fetch(request_path, grant)
            except TypeError:
                payload = self.transport.fetch(request_path)
        except AppSlotsError:
            raise
        except Exception:
            _error("PACKAGE_DOWNLOAD_FAILED")
        if type(payload) is not bytes:
            _error("PACKAGE_DOWNLOAD_TYPE_INVALID")
        if len(payload) != expected_size:
            _error("PACKAGE_FILE_SIZE_MISMATCH")
        if _digest_hex(payload) != expected_digest:
            _error("PACKAGE_FILE_HASH_MISMATCH")
        return payload

    def install(self, manifest, target_slot=None, manifest_raw=None, download_grant=None):
        """Fetch and stage a validated package into the inactive slot.

        This method only changes ``apps/<inactive-slot>`` and the private slot
        state record.  The active slot and all root-level files remain outside
        the write set.
        """
        if type(manifest_raw) is not bytes or not 1 <= len(manifest_raw) <= MAX_MANIFEST_BYTES:
            _error("MANIFEST_RAW_REQUIRED")
        try:
            parsed_manifest = _unique_json(manifest_raw)
        except AppSlotsError:
            raise
        if parsed_manifest != manifest:
            _error("MANIFEST_RAW_MISMATCH")
        validate_manifest(
            manifest,
            hardware=self.hardware,
            vendor_firmware=self.vendor_firmware,
            config_schema=self.config_schema,
            launcher_version=self.launcher_version,
        )
        state = self._read_state()
        package_hash = manifest_sha256(manifest_raw)
        # Replaying an already staged/applied release is an idempotent control
        # operation.  In particular, do not re-download or reset its bounded
        # trial counter merely because the MQTT offer was duplicated.
        for slot_field, version_field, hash_field in (
            ("pending_slot", "pending_version", "pending_package_sha256"),
            ("active_slot", "active_version", "active_package_sha256"),
        ):
            slot = state[slot_field]
            if (
                slot is not None
                and state[version_field] == manifest["version"]
                and state[hash_field] == package_hash
                and (slot_field == "pending_slot" or state["pending_slot"] is None)
            ):
                if target_slot is not None and target_slot != slot:
                    _error("INVALID_TARGET_SLOT")
                return dict(state)
        if state["pending_slot"] is not None:
            # Never replace a candidate that is awaiting its trial result with
            # an unrelated offer, including one replayed after a reconnect.
            _error("PENDING_RELEASE_CONFLICT")
        self._require_space(manifest["total_size"])
        self._ensure_root()
        active = state["active_slot"]
        if target_slot is None:
            target_slot = "A" if active is None else ("B" if active == "A" else "A")
        if target_slot not in _SLOTS or target_slot == active:
            _error("INVALID_TARGET_SLOT")
        staging = self.apps_dir + "/." + target_slot + ".staging"
        self._prepare_staging(staging, manifest_raw)
        try:
            for item in manifest["files"]:
                payload = self._download(
                    item["path"],
                    item["size"],
                    item["sha256"],
                    download_grant,
                    package_version=manifest["version"],
                )
                self._write_file(self._safe_join(staging, item["path"]), payload)
            target = self._slot_path(target_slot)
            # The target is always inactive.  A power cut while replacing it
            # cannot change the active slot or the root launcher state.
            self._remove_tree(target)
            os.rename(staging, target)
        except Exception:
            try:  # noqa: SIM105 - best-effort cleanup must not mask install fault
                self._remove_tree(staging)
            except Exception:
                pass
            raise
        next_state = dict(state)
        next_state["generation"] = _next_generation(state)
        next_state["previous_slot"] = active
        next_state["previous_version"] = state["active_version"]
        next_state["previous_package_sha256"] = state["active_package_sha256"]
        next_state["pending_slot"] = target_slot
        next_state["pending_version"] = manifest["version"]
        next_state["pending_package_sha256"] = package_hash
        next_state["trial_attempts"] = 0
        next_state["max_trial_attempts"] = self.max_trial_attempts
        next_state["status"] = "TRIAL_READY"
        self._write_state(next_state)
        return dict(next_state)

    stage = install

    def bootstrap(self, source_dir, manifest, manifest_raw):
        """Initialize slot A from a locally copied, hash-verified bundle.

        This is the one-time manual installer path.  It reads only
        ``root/apps/candidate`` (never the root launcher or state records),
        verifies every listed file against the exact manifest bytes, and then
        records A as a pending trial slot.  It performs no network fetch and
        no vendor-firmware operation.
        """
        if type(source_dir) is not str or source_dir != self.apps_dir + "/candidate":
            _error("INVALID_BOOTSTRAP_SOURCE")
        state = self._read_state()
        if state["active_slot"] is not None or state["pending_slot"] is not None:
            _error("BOOTSTRAP_ALREADY_INITIALIZED")
        if type(manifest_raw) is not bytes or not 1 <= len(manifest_raw) <= MAX_MANIFEST_BYTES:
            _error("MANIFEST_RAW_REQUIRED")
        if _unique_json(manifest_raw) != manifest:
            _error("MANIFEST_RAW_MISMATCH")
        validate_manifest(
            manifest,
            hardware=self.hardware,
            vendor_firmware=self.vendor_firmware,
            config_schema=self.config_schema,
            launcher_version=self.launcher_version,
        )
        self._require_space(manifest["total_size"], manual=True)
        source_info = self._lstat_checked(source_dir)
        if source_info is None:
            _error("BOOTSTRAP_SOURCE_MISSING")
        if not _mode_is_directory(source_info[0]):
            _error("BOOTSTRAP_SOURCE_NOT_DIRECTORY")
        expected_paths = set(item["path"] for item in manifest["files"])
        found_paths = set()

        def walk(directory, prefix=""):
            for name in os.listdir(directory):
                if type(name) is not str or not name or name in (".", ".."):
                    _error("BOOTSTRAP_FILE_INVALID")
                path = directory + "/" + name
                relative = name if not prefix else prefix + "/" + name
                info = self._lstat_checked(path)
                if info is None:
                    _error("BOOTSTRAP_FILE_INVALID")
                if _mode_is_directory(info[0]):
                    walk(path, relative)
                elif _mode_is_regular(info[0]):
                    found_paths.add(relative)
                else:
                    _error("BOOTSTRAP_FILE_INVALID")

        walk(source_dir)
        if found_paths != expected_paths:
            _error("BOOTSTRAP_FILE_SET_MISMATCH")
        self._ensure_directory(self.apps_dir)
        staging = self.apps_dir + "/.A.bootstrap"
        self._prepare_staging(staging, manifest_raw)
        try:
            for item in manifest["files"]:
                source = self._safe_join(source_dir, item["path"])
                info = self._lstat_checked(source)
                if info is None or not _mode_is_regular(info[0]):
                    _error("BOOTSTRAP_FILE_INVALID")
                if info[6] != item["size"]:
                    _error("PACKAGE_FILE_SIZE_MISMATCH")
                with open(source, "rb") as stream:
                    payload = stream.read(MAX_FILE_BYTES + 1)
                if len(payload) != item["size"] or _digest_hex(payload) != item["sha256"]:
                    _error("PACKAGE_FILE_HASH_MISMATCH")
                self._write_file(self._safe_join(staging, item["path"]), payload)
            target = self._slot_path("A")
            self._remove_tree(target)
            os.rename(staging, target)
        except Exception:
            try:  # noqa: SIM105 - bootstrap cleanup must not mask source failure
                self._remove_tree(staging)
            except Exception:
                pass
            raise
        next_state = dict(state)
        next_state["generation"] = _next_generation(state)
        next_state["pending_slot"] = "A"
        next_state["pending_version"] = manifest["version"]
        next_state["pending_package_sha256"] = manifest_sha256(manifest_raw)
        next_state["trial_attempts"] = 0
        next_state["max_trial_attempts"] = self.max_trial_attempts
        next_state["status"] = "TRIAL_READY"
        self._write_state(next_state)
        return dict(next_state)

    def trial_boot(self):
        """Record one bounded candidate boot attempt; never reboot or import it."""
        state = self._read_state()
        if state["pending_slot"] is None:
            _error("NO_PENDING_SLOT")
        try:
            self._require_slot_verified(
                state["pending_slot"],
                state["pending_version"],
                state["pending_package_sha256"],
                "PENDING_SLOT_MISSING",
            )
        except AppSlotsError:
            # A torn/modified candidate must never be imported.  Preserve a
            # verified active slot when one exists, durably clear the pending
            # identity, and let the stable launcher boot that slot.  With no
            # active slot this records EMPTY; main.py will not bootstrap again
            # because generation is no longer pristine.
            return self.revert()
        if state["trial_attempts"] >= state["max_trial_attempts"]:
            return self.revert()
        next_state = dict(state)
        next_state["trial_attempts"] += 1
        next_state["status"] = "TRIAL_BOOT"
        next_state["generation"] = _next_generation(state)
        self._write_state(next_state)
        return dict(next_state)

    begin_trial = trial_boot

    def mark_healthy(self, slot=None):
        """Promote the pending slot after an external health check succeeds."""
        state = self._read_state()
        pending = state["pending_slot"]
        if pending is None:
            _error("NO_PENDING_SLOT")
        if slot is not None and slot != pending:
            _error("HEALTH_SLOT_MISMATCH")
        self._require_slot_verified(
            pending,
            state["pending_version"],
            state["pending_package_sha256"],
            "PENDING_SLOT_MISSING",
        )
        next_state = dict(state)
        old_active = state["active_slot"]
        next_state["active_slot"] = pending
        next_state["active_version"] = state["pending_version"]
        next_state["active_package_sha256"] = state["pending_package_sha256"]
        next_state["previous_slot"] = old_active
        next_state["previous_version"] = state["active_version"]
        next_state["previous_package_sha256"] = state["active_package_sha256"]
        next_state["pending_slot"] = None
        next_state["pending_version"] = None
        next_state["pending_package_sha256"] = None
        next_state["trial_attempts"] = 0
        next_state["status"] = "HEALTHY"
        next_state["generation"] = _next_generation(state)
        self._write_state(next_state)
        return dict(next_state)

    healthy = mark_healthy

    def trial_failure(self, reason=None):
        """Persist a bounded failed trial and revert at the attempt limit."""
        state = self._read_state()
        if state["pending_slot"] is None:
            _error("NO_PENDING_SLOT")
        if reason is not None:
            _token(reason, "INVALID_TRIAL_FAILURE_REASON", 128)
        try:
            self._require_slot_verified(
                state["pending_slot"],
                state["pending_version"],
                state["pending_package_sha256"],
                "PENDING_SLOT_MISSING",
            )
        except AppSlotsError:
            return self.revert()
        if state["trial_attempts"] >= state["max_trial_attempts"]:
            return self.revert()
        next_state = dict(state)
        # ``trial_boot`` counts a real candidate start.  A failure reported
        # immediately after staging (before the first boot marker) still
        # consumes one bounded attempt; a failure after TRIAL_BOOT does not
        # double-count that start.
        if state["status"] == "TRIAL_READY":
            next_state["trial_attempts"] += 1
        next_state["status"] = "TRIAL_READY"
        next_state["generation"] = _next_generation(state)
        self._write_state(next_state)
        return dict(next_state)

    def revert(self):
        """Drop the pending candidate and leave the prior active slot selected."""
        state = self._read_state()
        pending = state["pending_slot"]
        if pending is None:
            if state["active_slot"] is None:
                _error("NO_SLOT_TO_REVERT")
            return dict(state)
        # Revert is the recovery path for an invalid candidate, so it must not
        # require hashing the candidate again.  The next state write verifies
        # the retained active slot (and any other referenced slot) fully.
        if state["active_slot"] is not None:
            self._require_slot_verified(
                state["active_slot"],
                state["active_version"],
                state["active_package_sha256"],
                "ACTIVE_SLOT_MISSING",
            )
        next_state = dict(state)
        next_state["pending_slot"] = None
        next_state["pending_version"] = None
        next_state["pending_package_sha256"] = None
        next_state["previous_slot"] = None
        next_state["previous_version"] = None
        next_state["previous_package_sha256"] = None
        next_state["trial_attempts"] = 0
        next_state["status"] = "ROLLED_BACK" if state["active_slot"] is not None else "EMPTY"
        next_state["generation"] = _next_generation(state)
        self._write_state(next_state)
        return dict(next_state)

    def rollback(self):
        """Create a new controlled target pointing at the previous healthy slot."""
        state = self._read_state()
        if state["pending_slot"] is not None:
            _error("PENDING_SLOT_EXISTS")
        if state["active_slot"] is None or state["previous_slot"] is None:
            _error("NO_PREVIOUS_HEALTHY_SLOT")
        self._require_slot_verified(
            state["previous_slot"],
            state["previous_version"],
            state["previous_package_sha256"],
            "PREVIOUS_SLOT_MISSING",
        )
        next_state = dict(state)
        next_state["previous_slot"] = state["active_slot"]
        next_state["previous_version"] = state["active_version"]
        next_state["previous_package_sha256"] = state["active_package_sha256"]
        next_state["pending_slot"] = state["previous_slot"]
        next_state["pending_version"] = state["previous_version"]
        next_state["pending_package_sha256"] = state["previous_package_sha256"]
        next_state["trial_attempts"] = 0
        next_state["status"] = "TRIAL_READY"
        next_state["generation"] = _next_generation(state)
        self._write_state(next_state)
        return dict(next_state)


__all__ = (
    "AppSlots",
    "AppSlotsError",
    "FixedOriginTransport",
    "MAX_FILE_BYTES",
    "MAX_FILES",
    "MAX_MANIFEST_BYTES",
    "MAX_STATE_BYTES",
    "MAX_TOTAL_BYTES",
    "MAX_SLOT_SCAN_ENTRIES",
    "MAX_TRIAL_ATTEMPTS",
    "PACKAGE_SCHEMA",
    "SLOT_MANIFEST_NAME",
    "SPACE_RESERVE_BYTES",
    "STATE_SCHEMA",
    "SlotError",
    "canonical_manifest_bytes",
    "manifest_sha256",
    "package_limit",
    "validate_manifest",
    "validate_package_path",
    "release_ack_message",
    "derive_serial_timing",
)
