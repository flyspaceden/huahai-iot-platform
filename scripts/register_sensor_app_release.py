"""Dry-run-first operator CLI for reviewed APP_RELEASE registration/commissioning.

``register`` calls the existing operator-only
``AppReleaseRepository.register_reviewed_release`` after the local artifact
loader has verified the private fixed bundle.  ``commission`` records the
known-good application already installed in slot A through the additive
011 operator RPC.  Neither command talks to a broker, device, HTTPS artifact
server, or key vault.  ``--apply`` and an exact printed confirmation are both
required before a write.

The CLI never prints or sends artifact paths, manifest/file bodies, passwords,
control keys, or download tokens.  PostgreSQL passwords are accepted only via
the existing protected password-file connection helper.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import stat
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from uuid import UUID

from huahai_iot.app_release import ReviewedRelease, load_reviewed_release
from huahai_iot.runtime import postgres_connection_factory
from huahai_iot_admin.app_release_repository import AppReleaseRepository

PREVIEW_SQL = (
    "SELECT operator_rpc.sensor_app_gateway_commission_preview("
    "%s::uuid,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
)
COMMISSION_SQL = (
    "SELECT operator_rpc.sensor_app_gateway_commission_baseline("
    "%s::uuid,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
)
MAX_DATABASE_NAME_LENGTH = 63
# Production uses the same root-controlled lock as the other release tools.
# macOS development hosts do not mount /run, so keep the lock equally fixed
# and private under /tmp for offline/unit execution rather than silently
# disabling serialization.
RELEASE_LOCK_PATH = (
    "/run/huahai-aquaculture-release.lock"
    if os.path.isdir("/run")
    else "/tmp/huahai-aquaculture-release.lock"
)
_NODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")
_PROFILE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_SEMVER_RE = re.compile(r"[0-9]+(?:\.[0-9]+){0,3}\Z")


class CommissionCLIError(ValueError):
    """Stable local CLI failure without database/credential detail."""

    def __init__(self, reason_code: str):
        self.reason_code = reason_code
        super().__init__(reason_code)


@contextlib.contextmanager
def _release_lock():
    """Serialize operator release writes under the shared deployment lock."""

    try:
        descriptor = os.open(
            RELEASE_LOCK_PATH,
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
            0o600,
        )
    except OSError as error:
        raise CommissionCLIError("RELEASE_LOCK_UNAVAILABLE") from error
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
        ):
            raise CommissionCLIError("UNSAFE_RELEASE_LOCK")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError) as error:
            raise CommissionCLIError("RELEASE_LOCK_BUSY") from error
        yield
    finally:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


def _guarded_factory(
    connect_factory: Callable[[], Any], expected_database: str
) -> Callable[[], Any]:
    """Check the actual database on every newly opened connection."""

    @contextlib.contextmanager
    def _open():
        try:
            with connect_factory() as connection:
                _database_guard(connection, expected_database)
                yield connection
        except CommissionCLIError:
            raise
        except Exception as error:
            raise CommissionCLIError("DATABASE_PREFLIGHT_FAILED") from error

    return _open


def _profile_text(value: object, reason: str, *, semver: bool = False) -> str:
    if type(value) is not str:
        raise CommissionCLIError(reason)
    pattern = _SEMVER_RE if semver else _PROFILE_RE
    if not pattern.fullmatch(value):
        raise CommissionCLIError(reason)
    return value


def _profile_limit(value: object, reason: str, maximum: int) -> int:
    if type(value) is not int or not 1 <= value <= maximum:
        raise CommissionCLIError(reason)
    return value


def _uuid(value: object, reason: str) -> UUID:
    if isinstance(value, UUID):
        return value
    if type(value) is not str:
        raise CommissionCLIError(reason)
    try:
        return UUID(value)
    except (TypeError, ValueError) as error:
        raise CommissionCLIError(reason) from error


def _safe_database(value: object) -> str:
    if type(value) is not str or not 1 <= len(value) <= MAX_DATABASE_NAME_LENGTH:
        raise CommissionCLIError("EXPECTED_DATABASE_INVALID")
    if not value[0].isalnum() or any(not (char.isalnum() or char == "_") for char in value):
        raise CommissionCLIError("EXPECTED_DATABASE_INVALID")
    return value


def _mapping(value: object, reason: str = "RPC_RESPONSE_INVALID") -> Mapping[str, object]:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError) as error:
            raise CommissionCLIError(reason) from error
        if isinstance(parsed, Mapping):
            return parsed
    raise CommissionCLIError(reason)


def _required(value: Mapping[str, object], key: str) -> object:
    if key not in value:
        raise CommissionCLIError("RPC_RESPONSE_INVALID")
    return value[key]


def _text(value: object, key: str) -> str:
    result = _required(_mapping(value) if not isinstance(value, Mapping) else value, key)
    if type(result) is not str or not result:
        raise CommissionCLIError("RPC_RESPONSE_INVALID")
    return result


def _release_confirmation(release: ReviewedRelease) -> str:
    """Return the exact non-secret registration confirmation string."""
    manifest = release.manifest
    return "\n".join(
        (
            "HUAI-SENSOR-APP-REGISTER-v1",
            "version=" + release.version,
            "package_sha256=" + release.package_sha256,
            "test_evidence_sha256=" + release.test_evidence_sha256,
            "files=" + str(len(release.files)),
            "total_size=" + str(manifest["total_size"]),
        )
    )


def _commission_confirmation(preview: Mapping[str, object]) -> str:
    """Use the server-preflight canonical confirmation without secrets."""
    confirmation = _required(preview, "confirmation")
    if type(confirmation) is not str or not confirmation:
        raise CommissionCLIError("RPC_RESPONSE_INVALID")
    if not confirmation.startswith("HUAI-SENSOR-APP-COMMISSION-v1\n"):
        raise CommissionCLIError("RPC_RESPONSE_INVALID")
    # The SQL RPC rechecks every field.  This local check prevents accidentally
    # displaying a response that omitted one of the exact operator-confirmed
    # identity/runtime fields.
    required_lines = (
        "gateway=",
        "station=",
        "organization=",
        "node=",
        "source_policy=DEVICE",
        "credential_version=",
        "approval_id=",
        "baseline_slot=A",
        "version=",
        "package_sha256=",
        "hardware=",
        "vendor_firmware=",
        "config_schema=",
        "launcher_version=",
        "max_devices=",
        "max_channels=",
        "local_health=HEALTHY",
        "health_evidence=RUNTIME_REPORT",
    )
    lines = confirmation.split("\n")
    if len(lines) != len(required_lines) + 1 or any(
        (line.startswith(expected) if expected.endswith("=") else line == expected)
        is not True
        for line, expected in zip(lines[1:], required_lines, strict=True)
    ):
        raise CommissionCLIError("RPC_RESPONSE_INVALID")
    return confirmation


def _summary_release(release: ReviewedRelease) -> dict[str, object]:
    return {
        "version": release.version,
        "package_sha256": release.package_sha256,
        "test_evidence_sha256": release.test_evidence_sha256,
        "files": len(release.files),
        "total_size": release.manifest["total_size"],
    }


def _database_guard(connection: Any, expected_database: str) -> None:
    try:
        row = connection.execute("SELECT current_database()").fetchone()
    except Exception as error:
        raise CommissionCLIError("DATABASE_PREFLIGHT_FAILED") from error
    if not row or str(row[0]) != expected_database:
        raise CommissionCLIError("UNEXPECTED_TARGET_DATABASE")


def _call_rpc(
    connect_factory: Callable[[], Any],
    statement: str,
    params: tuple[object, ...],
) -> Mapping[str, object]:
    try:
        with connect_factory() as connection:
            row = connection.execute(statement, params).fetchone()
    except CommissionCLIError:
        raise
    except Exception as error:
        raise CommissionCLIError("COMMISSION_RPC_UNAVAILABLE") from error
    if not row:
        raise CommissionCLIError("RPC_RESPONSE_INVALID")
    return _mapping(row[0])


def register_artifact(
    artifact_directory: str | Path,
    *,
    dsn: str,
    password_file: str,
    expected_database: str,
    apply: bool = False,
    confirmation: str | None = None,
    connect_factory: Callable[[], Any] | None = None,
    loader: Callable[[str | Path], ReviewedRelease] = load_reviewed_release,
    repository_factory: Callable[..., AppReleaseRepository] = AppReleaseRepository,
) -> dict[str, object]:
    """Preview or explicitly register one verified private artifact bundle."""
    release = loader(artifact_directory)
    if not isinstance(release, ReviewedRelease):
        raise CommissionCLIError("REVIEWED_RELEASE_REQUIRED")
    expected_database = _safe_database(expected_database)
    factory = connect_factory or postgres_connection_factory(dsn, password_file)
    guarded_factory = _guarded_factory(factory, expected_database)
    # Guard the target before constructing the operator repository.  The
    # repository itself forwards only manifest/hash/evidence/file bytes, never
    # the local artifact path.
    with guarded_factory():
        pass
    expected_confirmation = _release_confirmation(release)
    if not apply:
        return {
            "status": "DRY_RUN",
            "operation": "REGISTER_RELEASE",
            **_summary_release(release),
            "confirmation": expected_confirmation,
            "confirmation_sha256": hashlib.sha256(expected_confirmation.encode("utf-8")).hexdigest(),
        }
    if confirmation != expected_confirmation:
        raise CommissionCLIError("REGISTRATION_CONFIRMATION_MISMATCH")
    try:
        repository = repository_factory(operator_connect_factory=guarded_factory)
        # Use the already verified immutable in-memory release.  Reloading the
        # directory here would create a TOCTOU window between confirmation and
        # the operator RPC.
        with _release_lock():
            registered = repository.register_reviewed_release(release)
    except CommissionCLIError:
        raise
    except Exception as error:
        raise CommissionCLIError("APP_RELEASE_REGISTRATION_FAILED") from error
    if (
        getattr(registered, "version", None) != release.version
        or getattr(registered, "package_sha256", None) != release.package_sha256
    ):
        raise CommissionCLIError("REGISTERED_RELEASE_BINDING_MISMATCH")
    return {
        "status": "REGISTERED",
        "operation": "REGISTER_RELEASE",
        **_summary_release(release),
        "release_id": str(getattr(registered, "release_id", "")),
    }


def commission_baseline(
    artifact_directory: str | Path,
    *,
    gateway_id: str,
    node: str,
    hardware: str,
    vendor_firmware: str,
    config_schema: str,
    launcher_version: str,
    max_devices: int,
    max_channels: int,
    dsn: str,
    password_file: str,
    expected_database: str,
    apply: bool = False,
    confirmation: str | None = None,
    connect_factory: Callable[[], Any] | None = None,
    loader: Callable[[str | Path], ReviewedRelease] = load_reviewed_release,
) -> dict[str, object]:
    """Preview or explicitly record a known-good A-slot baseline."""
    release = loader(artifact_directory)
    if not isinstance(release, ReviewedRelease):
        raise CommissionCLIError("REVIEWED_RELEASE_REQUIRED")
    gateway_uuid = _uuid(gateway_id, "GATEWAY_ID_INVALID")
    node = _profile_text(node, "NODE_ID_INVALID")
    hardware = _profile_text(hardware, "HARDWARE_PROFILE_INVALID")
    vendor_firmware = _profile_text(
        vendor_firmware, "VENDOR_FIRMWARE_PROFILE_INVALID", semver=True
    )
    config_schema = _profile_text(config_schema, "CONFIG_SCHEMA_PROFILE_INVALID")
    launcher_version = _profile_text(
        launcher_version, "LAUNCHER_PROFILE_INVALID", semver=True
    )
    max_devices = _profile_limit(max_devices, "MAX_DEVICES_INVALID", 16)
    max_channels = _profile_limit(max_channels, "MAX_CHANNELS_INVALID", 64)
    expected_database = _safe_database(expected_database)
    factory = connect_factory or postgres_connection_factory(dsn, password_file)
    guarded_factory = _guarded_factory(factory, expected_database)
    preview = _call_rpc(
        guarded_factory,
        PREVIEW_SQL,
        (
            str(gateway_uuid),
            node,
            release.version,
            release.package_sha256,
            hardware,
            vendor_firmware,
            config_schema,
            launcher_version,
            max_devices,
            max_channels,
        ),
    )
    expected_confirmation = _commission_confirmation(preview)
    if not apply:
        return {
            "status": "DRY_RUN",
            "operation": "COMMISSION_BASELINE_A",
            "gateway_id": str(gateway_uuid),
            "node": node,
            "version": release.version,
            "package_sha256": release.package_sha256,
            "hardware": _text(preview, "hardware"),
            "vendor_firmware": _text(preview, "vendor_firmware"),
            "config_schema": _text(preview, "config_schema"),
            "launcher_version": _text(preview, "launcher_version"),
            "max_devices": _required(preview, "max_devices"),
            "max_channels": _required(preview, "max_channels"),
            "source_policy": _text(preview, "source_policy"),
            "baseline_slot": _text(preview, "baseline_slot"),
            "confirmation": expected_confirmation,
            "confirmation_sha256": hashlib.sha256(expected_confirmation.encode("utf-8")).hexdigest(),
        }
    if confirmation != expected_confirmation:
        raise CommissionCLIError("COMMISSION_CONFIRMATION_MISMATCH")
    with _release_lock():
        result = _call_rpc(
            guarded_factory,
            COMMISSION_SQL,
            (
                str(gateway_uuid),
                node,
                release.version,
                release.package_sha256,
                hardware,
                vendor_firmware,
                config_schema,
                launcher_version,
                max_devices,
                max_channels,
                expected_confirmation,
            ),
        )
    if (
        _text(result, "gateway_id") != str(gateway_uuid)
        or _text(result, "node_id") != node
        or _text(result, "version") != release.version
        or _text(result, "package_sha256") != release.package_sha256
        or _text(result, "baseline_slot") != "A"
        or _text(result, "status") != "COMMISSIONED"
    ):
        raise CommissionCLIError("COMMISSION_RESULT_BINDING_MISMATCH")
    return {
        "status": "COMMISSIONED",
        "operation": "COMMISSION_BASELINE_A",
        "gateway_id": str(gateway_uuid),
        "node": node,
        "version": release.version,
        "package_sha256": release.package_sha256,
        "baseline_id": _text(result, "baseline_id"),
        "replayed": result.get("replayed") is True,
    }


def _common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dsn", required=True, help="PostgreSQL DSN without a password")
    parser.add_argument("--password-file", required=True)
    parser.add_argument("--expected-database", required=True)
    parser.add_argument("--artifact-dir", required=True)
    parser.add_argument("--apply", action="store_true", help="perform the explicitly confirmed write")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="validate and print the confirmation only (default)",
    )
    parser.add_argument("--confirm", help="exact confirmation text printed by the preceding dry run")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    register = commands.add_parser("register", help="register a reviewed private artifact directory")
    _common_arguments(register)
    commission = commands.add_parser("commission", help="record the known-good application in slot A")
    _common_arguments(commission)
    commission.add_argument("--gateway-id", required=True)
    commission.add_argument("--node", required=True)
    commission.add_argument("--hardware", required=True)
    commission.add_argument("--vendor-firmware", required=True)
    commission.add_argument("--config-schema", required=True)
    commission.add_argument("--launcher-version", required=True)
    commission.add_argument("--max-devices", required=True, type=int)
    commission.add_argument("--max-channels", required=True, type=int)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.apply and args.dry_run:
            raise CommissionCLIError("APPLY_AND_DRY_RUN_CONFLICT")
        apply = args.apply and not args.dry_run
        if args.command == "register":
            result = register_artifact(
                args.artifact_dir,
                dsn=args.dsn,
                password_file=args.password_file,
                expected_database=args.expected_database,
                apply=apply,
                confirmation=args.confirm,
            )
        else:
            result = commission_baseline(
                args.artifact_dir,
                gateway_id=args.gateway_id,
                node=args.node,
                hardware=args.hardware,
                vendor_firmware=args.vendor_firmware,
                config_schema=args.config_schema,
                launcher_version=args.launcher_version,
                max_devices=args.max_devices,
                max_channels=args.max_channels,
                dsn=args.dsn,
                password_file=args.password_file,
                expected_database=args.expected_database,
                apply=apply,
                confirmation=args.confirm,
            )
        print(json.dumps(result, ensure_ascii=True, sort_keys=True))
        return 0
    except Exception:
        print(json.dumps({"status": "FAILED", "reason": "APP_COMMISSIONING_FAILED"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
