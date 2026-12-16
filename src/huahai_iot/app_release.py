"""Controlled application-release registry and APP_RELEASE dispatch primitives.

The ED1 launcher accepts only the data-only package contract implemented by
``firmware/ed1_v2/app_slots.py``.  This host module is deliberately separate
from browser/API upload code: an operator CLI reads a reviewed manifest and
files from one fixed private artifact directory, verifies every hash and
compatibility bound, and only then hands the immutable record to a registry
repository.

Application offers use the same durable control epoch/sequence/boot nonce as
configuration offers, but they have a distinct ``APP_RELEASE`` HMAC purpose,
distinct offer schema, and distinct download paths.  No function here opens a
network connection, mutates a database, generates a key, or claims that an
offer was applied.  Those effects are injected through the repository, key
vault, publisher, and optional short-lived grant issuer.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import Final, Literal, Protocol

from .config_control import ControlEnvelope, ControlEnvelopeError, sign_control_envelope
from .config_dispatch import (
    ConfigDispatchError,
    ControlKeyVault,
    ControlState,
    DownloadGrant,
    GatewayHello,
    MqttPublisher,
    control_topic,
    parse_control_topic,
)

PACKAGE_SCHEMA: Final = "HH-APP-PACKAGE-v1"
RELEASE_OFFER_SCHEMA: Final = "HH-APP-RELEASE-OFFER-v1"
RELEASE_PATH_PREFIX: Final = "/api/iot/control/v1/devices"
ARTIFACT_MANIFEST_NAME: Final = "manifest.json"
ARTIFACT_EVIDENCE_NAME: Final = "test-evidence.sha256"
ARTIFACT_FILES_NAME: Final = "files"
MAX_FILES: Final = 32
MAX_FILE_BYTES: Final = 64 * 1024
MAX_TOTAL_BYTES: Final = 128 * 1024  # 没有单独列出的型号都用这个
PACKAGE_LIMITS: Final = {"ED2-V1": 256 * 1024}
MAX_PACKAGE_MANIFEST_BYTES: Final = 16 * 1024
MAX_OFFER_MANIFEST_BYTES: Final = 4 * 1024
MAX_TEST_EVIDENCE_BYTES: Final = 256
MAX_VERSION_LENGTH: Final = 32
MAX_TOKEN_LENGTH: Final = 128
MAX_COUNTER: Final = (1 << 63) - 1
MAX_ACK_ERROR_LENGTH: Final = 128

_PACKAGE_FIELDS = frozenset(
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
_PACKAGE_FILE_FIELDS = frozenset(("path", "size", "sha256"))
_RELEASE_OFFER_FIELDS = frozenset(
    (
        "schema",
        "node",
        "epoch",
        "nonce",
        "seq",
        "kind",
        "version",
        "package_sha256",
        "signature",
        "manifest_path",
    )
)
_ACK_REQUIRED_FIELDS = frozenset(
    (
        "node",
        "epoch",
        "seq",
        "ack_seq",
        "nonce",
        "boot_id",
        "version",
        "package_sha256",
        "destination_slot",
        "status",
        "local_health",
        "cloud_confirmation",
    )
)
_ACK_FIELDS = _ACK_REQUIRED_FIELDS | {"error_code"}
_ACK_STATUSES = frozenset(
    (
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
)
_LOCAL_HEALTH = frozenset(("UNKNOWN", "HEALTHY", "FAILED"))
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
_DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")
_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,31}\Z")
_ERROR_RE = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")


class AppReleaseError(ValueError):
    """Stable non-secret failure from package/release validation."""

    def __init__(self, reason_code: str):
        self.reason_code = reason_code
        super().__init__(reason_code)


def _error(reason: str) -> None:
    raise AppReleaseError(reason)


def _token(value: object, *, field: str, maximum: int = MAX_TOKEN_LENGTH) -> str:
    if type(value) is not str:
        _error(f"INVALID_{field.upper()}_TYPE")
    if not value:
        _error(f"EMPTY_{field.upper()}")
    if len(value) > maximum or not value.isascii() or not _TOKEN_RE.fullmatch(value):
        _error(f"INVALID_{field.upper()}")
    return value


def _node(value: object) -> str:
    """Control-topic node identifiers use the same 64-byte bound as 003."""

    return _token(value, field="node", maximum=64)


def _version(value: object) -> str:
    if type(value) is not str or not 1 <= len(value) <= MAX_VERSION_LENGTH:
        _error("INVALID_RELEASE_VERSION")
    if not value.isascii() or not _VERSION_RE.fullmatch(value):
        _error("INVALID_RELEASE_VERSION")
    return value


def _counter(value: object, *, field: str, minimum: int = 0, maximum: int = MAX_COUNTER) -> int:
    if type(value) is not int:
        _error(f"INVALID_{field.upper()}_TYPE")
    if not minimum <= value <= maximum:
        _error(f"INVALID_{field.upper()}")
    return value


def _digest(value: object, *, field: str = "sha256") -> str:
    if type(value) is not str or not _DIGEST_RE.fullmatch(value):
        _error(f"INVALID_{field.upper()}")
    return value


def _unique_json(raw: bytes, reason: str) -> object:
    def pairs(items: list[tuple[object, object]]) -> dict[object, object]:
        result: dict[object, object] = {}
        for key, value in items:
            if key in result:
                _error("DUPLICATE_JSON_KEY")
            result[key] = value
        return result

    try:
        return json.loads(
            raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=lambda _: _error(reason)
        )
    except AppReleaseError:
        raise
    except (UnicodeDecodeError, TypeError, ValueError, RecursionError) as exc:
        raise AppReleaseError(reason) from exc


def validate_package_path(path: object) -> str:
    """Validate a relative single-file Python path exactly as the launcher does."""

    if type(path) is not str or not 1 <= len(path) <= 160:
        _error("INVALID_PACKAGE_PATH")
    if path.startswith("/") or "\\" in path or "\x00" in path or ".." in path:
        _error("INVALID_PACKAGE_PATH")
    parts = path.split("/")
    for part in parts:
        if not part or part in (".", ".."):
            _error("INVALID_PACKAGE_PATH")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*\Z", part):
            _error("INVALID_PACKAGE_PATH")
    if not path.endswith(".py"):
        _error("PACKAGE_FILE_TYPE_FORBIDDEN")
    if parts[-1] in _PROTECTED_BASENAMES:
        _error("PROTECTED_FILE_FORBIDDEN")
    return path


def _numeric_version(value: object, field: str) -> tuple[int, int, int, int]:
    if type(value) is not str or not 1 <= len(value) <= MAX_VERSION_LENGTH:
        _error(field)
    parts = value.split(".")
    if not 1 <= len(parts) <= 4 or any(not part.isdigit() for part in parts):
        _error(field)
    numbers = [int(part) for part in parts]
    numbers.extend([0] * (4 - len(numbers)))
    if any(number > MAX_COUNTER for number in numbers):
        _error(field)
    return tuple(numbers[:4])  # type: ignore[return-value]


def package_limit(hardware: object) -> int:
    """这个型号的程序包总字节上限，和盒子上的 app_slots.py 一致。"""

    return PACKAGE_LIMITS.get(hardware, MAX_TOTAL_BYTES) if type(hardware) is str else MAX_TOTAL_BYTES


def validate_package_manifest(manifest: object) -> dict[str, object]:
    """Validate structure, paths, bounds, and compatibility ranges offline."""

    if type(manifest) is not dict or set(manifest) != _PACKAGE_FIELDS:
        _error("INVALID_PACKAGE_MANIFEST_FIELDS")
    if manifest["schema"] != PACKAGE_SCHEMA:
        _error("INVALID_PACKAGE_SCHEMA")
    version = _version(manifest["version"])
    files = manifest["files"]
    if type(files) is not list or not 1 <= len(files) <= MAX_FILES:
        _error("INVALID_PACKAGE_FILE_COUNT")
    limit = package_limit(manifest["target_hardware"])
    total_size = _counter(manifest["total_size"], field="total_size", minimum=1, maximum=limit)
    measured = 0
    seen: set[str] = set()
    copied_files: list[dict[str, object]] = []
    for item in files:
        if type(item) is not dict or set(item) != _PACKAGE_FILE_FIELDS:
            _error("INVALID_PACKAGE_FILE_FIELDS")
        path = validate_package_path(item["path"])
        if path in seen:
            _error("DUPLICATE_PACKAGE_FILE")
        seen.add(path)
        size = _counter(item["size"], field="package_file_size", minimum=0, maximum=MAX_FILE_BYTES)
        digest = _digest(item["sha256"], field="package_file_sha256")
        measured += size
        if measured > limit:
            _error("PACKAGE_TOTAL_TOO_LARGE")
        copied_files.append({"path": path, "size": size, "sha256": digest})
    if measured != total_size:
        _error("PACKAGE_TOTAL_MISMATCH")
    target_hardware = _token(manifest["target_hardware"], field="target_hardware")
    firmware_min = _token(manifest["vendor_firmware_min"], field="vendor_firmware_min")
    firmware_max = _token(manifest["vendor_firmware_max"], field="vendor_firmware_max")
    launcher_min = _token(manifest["min_launcher_version"], field="min_launcher_version")
    config_min = _token(manifest["config_schema_min"], field="config_schema_min")
    config_max = _token(manifest["config_schema_max"], field="config_schema_max")
    if _numeric_version(firmware_min, "INVALID_VENDOR_FIRMWARE_MIN") > _numeric_version(
        firmware_max, "INVALID_VENDOR_FIRMWARE_MAX"
    ):
        _error("INVALID_VENDOR_FIRMWARE_RANGE")
    if config_min != config_max:
        _error("INVALID_CONFIG_SCHEMA_RANGE")
    return {
        "schema": PACKAGE_SCHEMA,
        "version": version,
        "files": copied_files,
        "total_size": total_size,
        "target_hardware": target_hardware,
        "vendor_firmware_min": firmware_min,
        "vendor_firmware_max": firmware_max,
        "config_schema_min": config_min,
        "config_schema_max": config_max,
        "min_launcher_version": launcher_min,
    }


def _read_bounded(path: str, maximum: int, reason: str) -> bytes:
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        raise AppReleaseError(reason) from exc
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            _error(reason)
        raw = os.read(descriptor, maximum + 1)
    except AppReleaseError:
        raise
    except OSError as exc:
        raise AppReleaseError(reason) from exc
    finally:
        os.close(descriptor)
    if len(raw) > maximum:
        _error(reason)
    return raw


def _private_directory(path: object) -> str:
    if not isinstance(path, (str, os.PathLike)):
        _error("INVALID_ARTIFACT_DIRECTORY")
    raw = os.fspath(path)
    if type(raw) is not str or not os.path.isabs(raw) or "\x00" in raw:
        _error("INVALID_ARTIFACT_DIRECTORY")
    try:
        info = os.lstat(raw)
    except OSError as exc:
        raise AppReleaseError("INVALID_ARTIFACT_DIRECTORY") from exc
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        _error("INVALID_ARTIFACT_DIRECTORY")
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        _error("PRIVATE_ARTIFACT_DIRECTORY_REQUIRED")
    return raw.rstrip("/")


def _artifact_file(root: str, relative: str, reason: str) -> str:
    # The three fixed top-level names are not caller-selected.  Nested package
    # paths are validated separately before this path is joined.
    candidate = os.path.join(root, relative)
    try:
        root_real = os.path.realpath(root)
        candidate_real = os.path.realpath(candidate)
    except OSError as exc:
        raise AppReleaseError(reason) from exc
    if candidate_real != root_real and not candidate_real.startswith(root_real + os.sep):
        _error(reason)
    return candidate


@dataclass(frozen=True, slots=True)
class ReviewedRelease:
    """Verified local artifact package handed from the operator CLI to a registry."""

    version: str
    manifest: Mapping[str, object]
    manifest_raw: bytes = field(repr=False)
    package_sha256: str
    test_evidence_sha256: str
    files: Mapping[str, bytes] = field(repr=False)
    artifact_directory: str = field(repr=False)

    def __post_init__(self) -> None:
        manifest = validate_package_manifest(dict(self.manifest))
        if manifest["version"] != _version(self.version):
            _error("RELEASE_VERSION_MISMATCH")
        if (
            type(self.manifest_raw) is not bytes
            or not 1 <= len(self.manifest_raw) <= MAX_PACKAGE_MANIFEST_BYTES
        ):
            _error("PACKAGE_MANIFEST_RAW_INVALID")
        parsed = _unique_json(self.manifest_raw, "INVALID_PACKAGE_MANIFEST")
        if parsed != manifest:
            _error("PACKAGE_MANIFEST_BINDING_MISMATCH")
        if hashlib.sha256(self.manifest_raw).hexdigest() != _digest(
            self.package_sha256, field="package_sha256"
        ):
            _error("PACKAGE_MANIFEST_HASH_MISMATCH")
        _digest(self.test_evidence_sha256, field="test_evidence_sha256")
        if not isinstance(self.files, Mapping):
            _error("PACKAGE_FILES_INVALID")
        expected = {item["path"]: item for item in manifest["files"]}
        if set(self.files) != set(expected):
            _error("PACKAGE_FILES_INVALID")
        for path, payload in self.files.items():
            if type(path) is not str or type(payload) is not bytes:
                _error("PACKAGE_FILES_INVALID")
            entry = expected[path]
            if len(payload) != entry["size"] or hashlib.sha256(payload).hexdigest() != entry["sha256"]:
                _error("PACKAGE_FILE_HASH_MISMATCH")
        object.__setattr__(self, "manifest", MappingProxyType(manifest))
        object.__setattr__(self, "files", MappingProxyType(dict(self.files)))


def load_reviewed_release(artifact_directory: str | os.PathLike[str]) -> ReviewedRelease:
    """Read one fixed private artifact directory; never accepts an HTTP upload."""

    root = _private_directory(artifact_directory)
    manifest_raw = _read_bounded(
        _artifact_file(root, ARTIFACT_MANIFEST_NAME, "PACKAGE_MANIFEST_UNAVAILABLE"),
        MAX_PACKAGE_MANIFEST_BYTES,
        "PACKAGE_MANIFEST_TOO_LARGE",
    )
    value = _unique_json(manifest_raw, "INVALID_PACKAGE_MANIFEST")
    manifest = validate_package_manifest(value)
    evidence_raw = _read_bounded(
        _artifact_file(root, ARTIFACT_EVIDENCE_NAME, "TEST_EVIDENCE_UNAVAILABLE"),
        MAX_TEST_EVIDENCE_BYTES,
        "TEST_EVIDENCE_TOO_LARGE",
    )
    try:
        evidence_text = evidence_raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise AppReleaseError("TEST_EVIDENCE_INVALID") from exc
    if evidence_text.endswith("\n"):
        evidence_text = evidence_text[:-1]
    if not _DIGEST_RE.fullmatch(evidence_text):
        _error("TEST_EVIDENCE_INVALID")
    files_root = _artifact_file(root, ARTIFACT_FILES_NAME, "PACKAGE_FILES_UNAVAILABLE")
    try:
        info = os.lstat(files_root)
    except OSError as exc:
        raise AppReleaseError("PACKAGE_FILES_UNAVAILABLE") from exc
    if (
        not stat.S_ISDIR(info.st_mode)
        or stat.S_ISLNK(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
    ):
        _error("PACKAGE_FILES_UNAVAILABLE")
    expected_paths = {str(item["path"]) for item in manifest["files"]}
    discovered_paths: set[str] = set()
    try:
        for directory, directories, filenames in os.walk(files_root, topdown=True, followlinks=False):
            directory_info = os.lstat(directory)
            if (
                not stat.S_ISDIR(directory_info.st_mode)
                or stat.S_ISLNK(directory_info.st_mode)
                or directory_info.st_uid != os.geteuid()
                or directory_info.st_mode & 0o077
            ):
                _error("PACKAGE_FILES_UNAVAILABLE")
            for name in directories:
                nested = os.path.join(directory, name)
                nested_info = os.lstat(nested)
                if (
                    not stat.S_ISDIR(nested_info.st_mode)
                    or stat.S_ISLNK(nested_info.st_mode)
                    or nested_info.st_uid != os.geteuid()
                    or nested_info.st_mode & 0o077
                ):
                    _error("PACKAGE_FILES_UNAVAILABLE")
            for name in filenames:
                nested = os.path.join(directory, name)
                nested_info = os.lstat(nested)
                if (
                    not stat.S_ISREG(nested_info.st_mode)
                    or nested_info.st_uid != os.geteuid()
                    or nested_info.st_mode & 0o077
                ):
                    _error("PACKAGE_FILES_UNAVAILABLE")
                relative = os.path.relpath(nested, files_root).replace(os.sep, "/")
                if relative not in expected_paths:
                    _error("UNREVIEWED_PACKAGE_FILE")
                discovered_paths.add(relative)
    except AppReleaseError:
        raise
    except OSError as exc:
        raise AppReleaseError("PACKAGE_FILES_UNAVAILABLE") from exc
    if discovered_paths != expected_paths:
        _error("PACKAGE_FILES_UNAVAILABLE")
    files: dict[str, bytes] = {}
    for item in manifest["files"]:
        path = item["path"]
        local = _artifact_file(files_root, validate_package_path(path), "PACKAGE_FILE_UNAVAILABLE")
        payload = _read_bounded(local, MAX_FILE_BYTES, "PACKAGE_FILE_UNAVAILABLE")
        if len(payload) != item["size"]:
            _error("PACKAGE_FILE_SIZE_MISMATCH")
        if hashlib.sha256(payload).hexdigest() != item["sha256"]:
            _error("PACKAGE_FILE_HASH_MISMATCH")
        files[path] = payload
    return ReviewedRelease(
        version=manifest["version"],
        manifest=manifest,
        manifest_raw=manifest_raw,
        package_sha256=hashlib.sha256(manifest_raw).hexdigest(),
        test_evidence_sha256=evidence_text,
        files=files,
        artifact_directory=root,
    )


@dataclass(frozen=True, slots=True)
class ReleaseRecord:
    release_id: str
    version: str
    manifest: Mapping[str, object]
    manifest_raw: bytes = field(repr=False)
    package_sha256: str
    test_evidence_sha256: str
    registered_at: datetime | None = None

    def __post_init__(self) -> None:
        value = validate_package_manifest(dict(self.manifest))
        if value["version"] != _version(self.version):
            _error("RELEASE_VERSION_MISMATCH")
        if (
            type(self.manifest_raw) is not bytes
            or not 1 <= len(self.manifest_raw) <= MAX_PACKAGE_MANIFEST_BYTES
        ):
            _error("PACKAGE_MANIFEST_RAW_INVALID")
        parsed = _unique_json(self.manifest_raw, "INVALID_PACKAGE_MANIFEST")
        if parsed != value:
            _error("PACKAGE_MANIFEST_BINDING_MISMATCH")
        if hashlib.sha256(self.manifest_raw).hexdigest() != _digest(
            self.package_sha256, field="package_sha256"
        ):
            _error("PACKAGE_MANIFEST_HASH_MISMATCH")
        _digest(self.test_evidence_sha256, field="test_evidence_sha256")
        _token(self.release_id, field="release_id")
        object.__setattr__(self, "manifest", MappingProxyType(value))


@dataclass(frozen=True, slots=True)
class GatewayReleaseContext:
    gateway_id: str
    node: str
    hardware: str
    vendor_firmware: str
    config_schema: str
    launcher_version: str

    def __post_init__(self) -> None:
        _token(self.gateway_id, field="gateway_id")
        _node(self.node)
        _token(self.hardware, field="hardware")
        _token(self.vendor_firmware, field="vendor_firmware")
        _token(self.config_schema, field="config_schema")
        _token(self.launcher_version, field="launcher_version")


def validate_release_compatibility(release: ReleaseRecord, context: GatewayReleaseContext) -> None:
    """Fail closed unless a registered release matches the gateway profile."""

    _token(context.gateway_id, field="gateway_id")
    node = _node(context.node)
    if node != context.node:
        _error("INVALID_NODE")
    hardware = _token(context.hardware, field="hardware")
    firmware = _token(context.vendor_firmware, field="vendor_firmware")
    config_schema = _token(context.config_schema, field="config_schema")
    launcher = _token(context.launcher_version, field="launcher_version")
    manifest = release.manifest
    if hardware != manifest["target_hardware"]:
        _error("TARGET_HARDWARE_MISMATCH")
    if not (
        _numeric_version(manifest["vendor_firmware_min"], "INVALID_VENDOR_FIRMWARE_MIN")
        <= _numeric_version(firmware, "INVALID_VENDOR_FIRMWARE")
        <= _numeric_version(manifest["vendor_firmware_max"], "INVALID_VENDOR_FIRMWARE_MAX")
    ):
        _error("VENDOR_FIRMWARE_INCOMPATIBLE")
    if (
        config_schema != manifest["config_schema_min"]
        or manifest["config_schema_min"] != manifest["config_schema_max"]
    ):
        _error("CONFIG_SCHEMA_INCOMPATIBLE")
    if _numeric_version(launcher, "INVALID_LAUNCHER_VERSION") < _numeric_version(
        manifest["min_launcher_version"], "INVALID_MIN_LAUNCHER_VERSION"
    ):
        _error("LAUNCHER_VERSION_INCOMPATIBLE")


def fixed_release_manifest_path(node: str, version: str) -> str:
    _node(node)
    checked_version = _version(version)
    return f"{RELEASE_PATH_PREFIX}/{node}/app-releases/{checked_version}/manifest"


def fixed_release_file_path(node: str, version: str, relative_path: str) -> str:
    base = fixed_release_manifest_path(node, version).removesuffix("/manifest")
    return f"{base}/files/{validate_package_path(relative_path)}"


@dataclass(frozen=True, slots=True)
class AppReleaseOffer:
    node: str
    control_epoch: int
    nonce: str
    seq: int
    version: str
    package_sha256: str
    signature: str
    manifest_path: str
    raw: bytes

    def __post_init__(self) -> None:
        checked_node = _node(self.node)
        checked_epoch = _counter(self.control_epoch, field="epoch")
        checked_nonce = _token(self.nonce, field="nonce")
        checked_seq = _counter(self.seq, field="seq")
        checked_version = _version(self.version)
        checked_hash = _digest(self.package_sha256, field="package_sha256")
        checked_signature = _digest(self.signature, field="signature")
        expected_path = fixed_release_manifest_path(checked_node, checked_version)
        if self.manifest_path != expected_path:
            _error("INVALID_RELEASE_MANIFEST_PATH")
        if type(self.raw) is not bytes or not 1 <= len(self.raw) <= MAX_OFFER_MANIFEST_BYTES:
            _error("RELEASE_OFFER_TOO_LARGE")
        body = _unique_json(self.raw, "INVALID_RELEASE_OFFER")
        expected = {
            "schema": RELEASE_OFFER_SCHEMA,
            "node": checked_node,
            "epoch": checked_epoch,
            "nonce": checked_nonce,
            "seq": checked_seq,
            "kind": "APP_RELEASE",
            "version": checked_version,
            "package_sha256": checked_hash,
            "signature": checked_signature,
            "manifest_path": expected_path,
        }
        if body != expected:
            _error("INVALID_RELEASE_OFFER_FIELDS")

    @classmethod
    def from_raw(
        cls,
        raw: bytes,
        *,
        expected_node: str | None = None,
        expected_version: str | None = None,
    ) -> AppReleaseOffer:
        """Parse one exact APP_RELEASE offer body without reserializing it."""

        if type(raw) is not bytes or not 1 <= len(raw) <= MAX_OFFER_MANIFEST_BYTES:
            _error("RELEASE_OFFER_TOO_LARGE")
        body = _unique_json(raw, "INVALID_RELEASE_OFFER")
        if not isinstance(body, dict) or set(body) != _RELEASE_OFFER_FIELDS:
            _error("INVALID_RELEASE_OFFER_FIELDS")
        offer = cls(
            node=body["node"],
            control_epoch=body["epoch"],
            nonce=body["nonce"],
            seq=body["seq"],
            version=body["version"],
            package_sha256=body["package_sha256"],
            signature=body["signature"],
            manifest_path=body["manifest_path"],
            raw=raw,
        )
        if expected_node is not None and offer.node != _node(expected_node):
            _error("RELEASE_OFFER_NODE_MISMATCH")
        if expected_version is not None and offer.version != _version(expected_version):
            _error("RELEASE_OFFER_VERSION_MISMATCH")
        return offer

    def envelope(self) -> ControlEnvelope:
        return ControlEnvelope(
            node=self.node,
            epoch=self.control_epoch,
            nonce=self.nonce,
            seq=self.seq,
            kind="APP_RELEASE",
            payload_sha256=self.package_sha256,
            signature=self.signature,
        )

    def to_mapping(self) -> dict[str, object]:
        body = _unique_json(self.raw, "INVALID_RELEASE_OFFER")
        if not isinstance(body, dict):
            _error("INVALID_RELEASE_OFFER")
        return dict(body)


def build_release_offer(
    *,
    control_key: bytes,
    node: str,
    control_epoch: int,
    nonce: str,
    seq: int,
    release: ReleaseRecord,
) -> AppReleaseOffer:
    """Build a signed APP_RELEASE offer without package code or arbitrary URLs."""

    if not isinstance(release, ReleaseRecord):
        _error("RELEASE_RECORD_REQUIRED")
    checked_node = _node(node)
    checked_epoch = _counter(control_epoch, field="epoch")
    checked_nonce = _token(nonce, field="nonce")
    checked_seq = _counter(seq, field="seq")
    checked_version = _version(release.version)
    checked_hash = _digest(release.package_sha256, field="package_sha256")
    envelope = sign_control_envelope(
        control_key=control_key,
        node=checked_node,
        epoch=checked_epoch,
        nonce=checked_nonce,
        seq=checked_seq,
        kind="APP_RELEASE",
        payload_sha256=checked_hash,
    )
    body = {
        "schema": RELEASE_OFFER_SCHEMA,
        "node": checked_node,
        "epoch": checked_epoch,
        "nonce": checked_nonce,
        "seq": checked_seq,
        "kind": "APP_RELEASE",
        "version": checked_version,
        "package_sha256": checked_hash,
        "signature": envelope.signature,
        "manifest_path": fixed_release_manifest_path(checked_node, checked_version),
    }
    raw = json.dumps(body, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    if len(raw) > MAX_OFFER_MANIFEST_BYTES:
        _error("RELEASE_OFFER_TOO_LARGE")
    return AppReleaseOffer(
        node=checked_node,
        control_epoch=checked_epoch,
        nonce=checked_nonce,
        seq=checked_seq,
        version=checked_version,
        package_sha256=checked_hash,
        signature=envelope.signature,
        manifest_path=fixed_release_manifest_path(checked_node, checked_version),
        raw=raw,
    )


def release_offer_with_grant(offer: AppReleaseOffer, grant: DownloadGrant | None) -> bytes:
    if not isinstance(offer, AppReleaseOffer):
        _error("RELEASE_OFFER_REQUIRED")
    if grant is None:
        return offer.raw
    if not isinstance(grant, DownloadGrant):
        _error("INVALID_DOWNLOAD_GRANT")
    body = {"manifest": offer.to_mapping(), "download_grant": grant.token}
    raw = json.dumps(body, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    if len(raw) > MAX_OFFER_MANIFEST_BYTES:
        _error("RELEASE_OFFER_TOO_LARGE")
    return raw


@dataclass(frozen=True, slots=True)
class AppReleaseAck:
    node: str
    control_epoch: int
    offer_seq: int
    ack_seq: int
    nonce: str
    boot_id: str
    version: str
    package_sha256: str
    destination_slot: Literal["A", "B"]
    status: str
    local_health: Literal["UNKNOWN", "HEALTHY", "FAILED"]
    cloud_confirmation: bool | None
    error_code: str | None = None

    def __post_init__(self) -> None:
        _node(self.node)
        _counter(self.control_epoch, field="epoch")
        _counter(self.offer_seq, field="seq")
        _counter(self.ack_seq, field="ack_seq")
        _token(self.nonce, field="nonce")
        _token(self.boot_id, field="boot_id")
        _version(self.version)
        _digest(self.package_sha256, field="package_sha256")
        if self.destination_slot not in ("A", "B"):
            _error("INVALID_DESTINATION_SLOT")
        if self.status not in _ACK_STATUSES:
            _error("INVALID_RELEASE_ACK_STATUS")
        if self.local_health not in _LOCAL_HEALTH:
            _error("INVALID_LOCAL_HEALTH")
        if self.cloud_confirmation is not None and type(self.cloud_confirmation) is not bool:
            _error("INVALID_CLOUD_CONFIRMATION")
        if self.status == "HEALTHY" and self.local_health != "HEALTHY":
            _error("HEALTHY_REQUIRES_LOCAL_HEALTH")
        if self.error_code is not None and (
            type(self.error_code) is not str
            or not 1 <= len(self.error_code) <= MAX_ACK_ERROR_LENGTH
            or not _ERROR_RE.fullmatch(self.error_code)
        ):
            _error("INVALID_ACK_ERROR_CODE")

    @classmethod
    def from_mapping(
        cls, value: Mapping[str, object], *, expected_node: str | None = None
    ) -> AppReleaseAck:
        if not isinstance(value, Mapping):
            _error("INVALID_RELEASE_ACK_FIELDS")
        try:
            keys = frozenset(value.keys())
        except (AttributeError, TypeError):
            _error("INVALID_RELEASE_ACK_FIELDS")
        if keys not in {_ACK_REQUIRED_FIELDS, _ACK_FIELDS}:
            _error("INVALID_RELEASE_ACK_FIELDS")
        node = _node(value["node"])
        if expected_node is not None and node != _node(expected_node):
            _error("RELEASE_ACK_NODE_MISMATCH")
        slot = value["destination_slot"]
        if type(slot) is not str or slot not in ("A", "B"):
            _error("INVALID_DESTINATION_SLOT")
        status = value["status"]
        if type(status) is not str or status not in _ACK_STATUSES:
            _error("INVALID_RELEASE_ACK_STATUS")
        local_health = value["local_health"]
        if type(local_health) is not str or local_health not in _LOCAL_HEALTH:
            _error("INVALID_LOCAL_HEALTH")
        cloud = value["cloud_confirmation"]
        if cloud is not None and type(cloud) is not bool:
            _error("INVALID_CLOUD_CONFIRMATION")
        if status == "HEALTHY" and local_health != "HEALTHY":
            _error("HEALTHY_REQUIRES_LOCAL_HEALTH")
        error_code = value.get("error_code")
        if error_code is not None and (
            type(error_code) is not str
            or not 1 <= len(error_code) <= MAX_ACK_ERROR_LENGTH
            or not _ERROR_RE.fullmatch(error_code)
        ):
            _error("INVALID_ACK_ERROR_CODE")
        return cls(
            node=node,
            control_epoch=_counter(value["epoch"], field="epoch"),
            offer_seq=_counter(value["seq"], field="seq"),
            ack_seq=_counter(value["ack_seq"], field="ack_seq"),
            nonce=_token(value["nonce"], field="nonce"),
            boot_id=_token(value["boot_id"], field="boot_id"),
            version=_version(value["version"]),
            package_sha256=_digest(value["package_sha256"], field="package_sha256"),
            destination_slot=slot,  # type: ignore[arg-type]
            status=status,
            local_health=local_health,  # type: ignore[arg-type]
            cloud_confirmation=cloud,
            error_code=error_code,
        )


@dataclass(frozen=True, slots=True)
class ReleaseAckResult:
    accepted: bool
    advanced: bool
    reason_code: str
    duplicate: bool = False


@dataclass(frozen=True, slots=True)
class PendingRelease:
    deployment_id: str
    gateway_id: str
    node: str
    release: ReleaseRecord
    context: GatewayReleaseContext


@dataclass(frozen=True, slots=True)
class AppReleaseOfferReservation:
    deployment_id: str
    gateway_id: str
    node: str
    control_epoch: int
    nonce: str
    seq: int
    release_id: str
    version: str
    package_sha256: str
    offer_id: str | None = None
    offer: AppReleaseOffer | None = None

    def __post_init__(self) -> None:
        _token(self.deployment_id, field="deployment_id")
        _token(self.gateway_id, field="gateway_id")
        _node(self.node)
        _counter(self.control_epoch, field="epoch")
        _token(self.nonce, field="nonce")
        _counter(self.seq, field="seq")
        _token(self.release_id, field="release_id")
        checked_version = _version(self.version)
        checked_hash = _digest(self.package_sha256, field="package_sha256")
        if self.offer_id is not None:
            _token(self.offer_id, field="offer_id")
        if self.offer is not None and (
            self.offer.node,
            self.offer.control_epoch,
            self.offer.nonce,
            self.offer.seq,
            self.offer.version,
            self.offer.package_sha256,
        ) != (
            self.node,
            self.control_epoch,
            self.nonce,
            self.seq,
            checked_version,
            checked_hash,
        ):
            _error("RELEASE_OFFER_BINDING_MISMATCH")


@dataclass(frozen=True, slots=True)
class AppHelloResult:
    state: ControlState
    offer: AppReleaseOffer | None
    published: bool
    reason_code: str


class AppReleaseRepository(Protocol):
    def register_hello(self, hello: GatewayHello) -> ControlState: ...

    def pending_release(self, node: str) -> PendingRelease | None: ...

    def reserve_release_offer(
        self,
        *,
        deployment_id: str,
        gateway_id: str,
        node: str,
        control_epoch: int,
        nonce: str,
        release_id: str,
        version: str,
        package_sha256: str,
    ) -> AppReleaseOfferReservation: ...

    def store_release_offer(
        self, reservation: AppReleaseOfferReservation, offer: AppReleaseOffer
    ) -> AppReleaseOfferReservation: ...

    def store_release_grant(self, offer_id: str, token_hash: str, expires_at: datetime) -> None: ...

    def mark_release_offer_published(self, offer_id: str) -> None: ...

    def mark_release_offer_failed(self, offer_id: str, reason_code: str) -> None: ...

    def record_release_ack(self, ack: AppReleaseAck) -> ReleaseAckResult: ...


class AppDownloadGrantIssuer(Protocol):
    """Issue a short-lived grant bound to a release version and package hash."""

    def issue(self, *, node: str, revision: str, payload_sha256: str) -> DownloadGrant: ...


def _publisher_succeeded(result: object) -> bool:
    if result is True:
        return True
    if result is False or result is None:
        return False
    if hasattr(result, "rc") and result.rc != 0:
        return False
    is_published = getattr(result, "is_published", None)
    if callable(is_published):
        if is_published() is True:
            return True
        wait_for_publish = getattr(result, "wait_for_publish", None)
        if callable(wait_for_publish):
            wait_for_publish(timeout=5)
            return is_published() is True
        return False
    if is_published is True:
        return True
    wait = getattr(result, "wait", None)
    if callable(wait):
        return wait(timeout=5) is True
    return False


class AppReleaseService:
    """Prepare/publish APP_RELEASE offers and consume repository ACK decisions."""

    def __init__(
        self,
        repository: AppReleaseRepository,
        *,
        key_vault: ControlKeyVault,
        publisher: MqttPublisher,
        download_grant_issuer: AppDownloadGrantIssuer | None = None,
    ) -> None:
        self.repository = repository
        self.key_vault = key_vault
        self.publisher = publisher
        self.download_grant_issuer = download_grant_issuer

    def handle_hello(
        self, topic: str, message: Mapping[str, object], *, state: ControlState | None = None
    ) -> AppHelloResult:
        parsed = parse_control_topic(topic)
        if parsed.channel != "hello":
            raise ConfigDispatchError("HELLO_TOPIC_REQUIRED")
        hello = GatewayHello.from_mapping(message, expected_node=parsed.node)
        state = state or self.repository.register_hello(hello)
        if (
            state.node != hello.node
            or state.control_epoch != hello.control_epoch
            or state.current_boot_nonce != hello.boot_nonce
            or state.boot_id != hello.boot_id
        ):
            raise ConfigDispatchError("HELLO_STATE_BINDING_MISMATCH")
        target = self.repository.pending_release(hello.node)
        if target is None:
            return AppHelloResult(state, None, False, "NO_PENDING_RELEASE")
        if (
            target.gateway_id != state.gateway_id
            or target.node != state.node
            or target.context.gateway_id != target.gateway_id
            or target.context.node != target.node
        ):
            raise ConfigDispatchError("RELEASE_TARGET_BINDING_MISMATCH")
        validate_release_compatibility(target.release, target.context)
        reservation = self.repository.reserve_release_offer(
            deployment_id=target.deployment_id,
            gateway_id=target.gateway_id,
            node=target.node,
            control_epoch=state.control_epoch,
            nonce=state.current_boot_nonce,
            release_id=target.release.release_id,
            version=target.release.version,
            package_sha256=target.release.package_sha256,
        )
        if reservation.offer is None:
            try:
                key = self.key_vault.get_control_key(state.node)
                offer = build_release_offer(
                    control_key=key,
                    node=state.node,
                    control_epoch=state.control_epoch,
                    nonce=state.current_boot_nonce,
                    seq=reservation.seq,
                    release=target.release,
                )
            except (ConfigDispatchError, AppReleaseError):
                raise
            except ControlEnvelopeError as error:
                raise ConfigDispatchError("CONTROL_KEY_UNAVAILABLE") from error
            except Exception as error:
                raise ConfigDispatchError("CONTROL_KEY_UNAVAILABLE") from error
            reservation = self.repository.store_release_offer(reservation, offer)
            offer = reservation.offer
            if offer is None:
                raise ConfigDispatchError("RELEASE_OFFER_RECORD_INVALID")
        else:
            offer = reservation.offer
        if offer is None or not reservation.offer_id:
            raise ConfigDispatchError("RELEASE_OFFER_RECORD_INVALID")
        if (
            offer.node,
            offer.control_epoch,
            offer.nonce,
            offer.seq,
            offer.version,
            offer.package_sha256,
        ) != (
            target.node,
            state.control_epoch,
            state.current_boot_nonce,
            reservation.seq,
            target.release.version,
            target.release.package_sha256,
        ):
            raise ConfigDispatchError("RELEASE_OFFER_BINDING_MISMATCH")
        grant = None
        if self.download_grant_issuer is not None:
            try:
                grant = self.download_grant_issuer.issue(
                    node=offer.node, revision=offer.version, payload_sha256=offer.package_sha256
                )
                if not isinstance(grant, DownloadGrant):
                    raise ConfigDispatchError("INVALID_DOWNLOAD_GRANT")
                self.repository.store_release_grant(reservation.offer_id, grant.token_hash, grant.expires_at)
            except ConfigDispatchError:
                raise
            except Exception as error:
                raise ConfigDispatchError("DOWNLOAD_GRANT_UNAVAILABLE") from error
        payload = release_offer_with_grant(offer, grant)
        try:
            published = self.publisher.publish(
                control_topic(offer.node, "desired"), payload, qos=1, retain=False
            )
            if not _publisher_succeeded(published):
                raise RuntimeError("release offer not confirmed")
            self.repository.mark_release_offer_published(reservation.offer_id)
        except Exception:
            with suppress(Exception):
                self.repository.mark_release_offer_failed(reservation.offer_id, "PUBLISH_FAILED")
            return AppHelloResult(state, offer, False, "PUBLISH_FAILED")
        return AppHelloResult(state, offer, True, "RELEASE_OFFER_PUBLISHED")

    def handle_ack(self, topic: str, message: Mapping[str, object]) -> ReleaseAckResult:
        parsed = parse_control_topic(topic)
        if parsed.channel != "ack":
            raise ConfigDispatchError("ACK_TOPIC_REQUIRED")
        ack = AppReleaseAck.from_mapping(message, expected_node=parsed.node)
        result = self.repository.record_release_ack(ack)
        if not isinstance(result, ReleaseAckResult):
            raise ConfigDispatchError("RELEASE_ACK_RESULT_INVALID")
        return result


__all__ = [
    "AppHelloResult",
    "AppDownloadGrantIssuer",
    "AppReleaseAck",
    "AppReleaseError",
    "AppReleaseOffer",
    "AppReleaseOfferReservation",
    "AppReleaseRepository",
    "AppReleaseService",
    "ARTIFACT_EVIDENCE_NAME",
    "ARTIFACT_FILES_NAME",
    "ARTIFACT_MANIFEST_NAME",
    "GatewayReleaseContext",
    "MAX_FILE_BYTES",
    "MAX_FILES",
    "MAX_OFFER_MANIFEST_BYTES",
    "MAX_PACKAGE_MANIFEST_BYTES",
    "MAX_TOTAL_BYTES",
    "PendingRelease",
    "ReleaseAckResult",
    "ReleaseRecord",
    "RELEASE_OFFER_SCHEMA",
    "ReviewedRelease",
    "build_release_offer",
    "fixed_release_file_path",
    "fixed_release_manifest_path",
    "load_reviewed_release",
    "package_limit",
    "release_offer_with_grant",
    "validate_package_manifest",
    "validate_package_path",
    "validate_release_compatibility",
]
