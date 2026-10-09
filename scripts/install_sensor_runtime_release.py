"""Dry-run-first reversible install of the reviewed sensor Python overlay."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import stat
import subprocess
import sys
import time
import urllib.request
from pathlib import Path, PurePosixPath

RUNTIME_ROOT = Path("/opt/huahai-iot-platform")
STAGE_SRC = Path("/data/releases/huahai-sensor-runtime-bc1779a/src")
BACKUP_DIR = Path("/data/backups/huahai-sensor-runtime-bc1779a")
RELEASE_LOCK = Path("/run/huahai-aquaculture-release.lock")
SCHEMA = "HUAI-SENSOR-RUNTIME-RELEASE-v1"
CANDIDATE_REF = "bc1779a"
BASELINE_REF = "aa418d9"
MAX_MANIFEST_BYTES = 256 * 1024
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 32 * 1024 * 1024
MAX_STAGE_ENTRIES = 128
POLL_SECONDS = 0.25
WAIT_SECONDS = 60.0
ROOT_UID = 0
ROOT_GID = 0
TIMERS = ("huahai-mqtt-provision.timer", "huahai-mqtt-expiry.timer")
ONESHOTS = ("huahai-mqtt-provision.service", "huahai-mqtt-expiry.service")
SERVICES = (
    "huahai-iot.service",
    "huahai-iot-admin.service",
    "huahai-mqtt-ingest.service",
    "huahai-tcp-pilot.service",
)
BUSY_STATES = frozenset(("active", "activating", "deactivating", "reloading"))

_IOT = [
    "api.py",
    "app_release.py",
    "aquaculture_real_engine.py",
    "channel_read.py",
    "channel_worker.py",
    "config_control.py",
    "config_control_service.py",
    "config_dispatch.py",
    "config_reports.py",
    "control_acl.py",
    "mqtt_identity.py",
    "mqtt_ingest.py",
    "mqtt_provision_worker.py",
    "mqtt_rate_limit.py",
    "mqtt_storage.py",
    "mqtt_v2.py",
    "mqtt_v2_storage.py",
    "mqtt_versioned_store.py",
    "sensor_configuration.py",
    "vision_provider.py",
]
_ADMIN = [
    "api.py",
    "app_release_api.py",
    "app_release_repository.py",
    "aquaculture_real.py",
    "config_dispatch_repository.py",
    "postgres_repository.py",
    "production.py",
    "sensor_catalog.py",
    "sensor_catalog_api.py",
    "sensor_catalog_repository.py",
    "sensor_config_api.py",
    "sensor_config_repository.py",
    "sensor_document_api.py",
    "sensor_document_repository.py",
    "sensor_document_worker.py",
    "sensor_documents.py",
    "sensor_report_repository.py",
    "sensor_workspace_api.py",
]
REVIEWED_PATHS = frozenset("src/huahai_iot/" + p for p in _IOT) | frozenset(
    "src/huahai_iot_admin/" + p for p in _ADMIN
)
DOCUMENT_PATHS = frozenset(
    ["src/huahai_iot/" + name for name in ("vision_provider.py", "bailian_vision_provider.py")]
    + [
        "src/huahai_iot_admin/" + name
        for name in (
            "production.py",
            "sensor_document_api.py",
            "sensor_document_repository.py",
            "sensor_document_worker.py",
            "sensor_documents.py",
            "sensor_catalog_api.py",
            "sensor_catalog_repository.py",
            "local_manual_parser.py",
            "local_manual_isolation.py",
            "local_manual_fields.py",
            "local_template_mapper.py",
        )
    ]
)
DIAGNOSTIC_PATHS = frozenset(
    "src/huahai_iot/" + name for name in (
        "config_control.py", "config_control_service.py", "config_dispatch.py",
        "sensor_diagnostic.py", "sensor_diagnostic_service.py",
    )
) | frozenset(
    "src/huahai_iot_admin/" + name for name in (
        "api.py", "production.py", "sensor_diagnostic_api.py",
        "sensor_diagnostic_repository.py",
    )
)
ADDRESS_PATHS = frozenset(
    "src/huahai_iot/" + name for name in (
        "config_control.py", "config_control_service.py",
        "sensor_address_maintenance.py", "sensor_address_service.py",
    )
) | frozenset(
    "src/huahai_iot_admin/" + name for name in (
        "api.py", "production.py", "sensor_address_api.py", "sensor_address_repository.py",
    )
)


class ReleaseError(RuntimeError):
    def __init__(self, code, *, status="BLOCKED"):
        self.code = code
        self.status = status
        super().__init__(code)


class ReleaseConfig:
    runtime_root, stage_src, backup_dir, lock_path = RUNTIME_ROOT, STAGE_SRC, BACKUP_DIR, RELEASE_LOCK
    manifest = manifest_sha256 = None
    owner_uid, owner_gid, required_paths = ROOT_UID, ROOT_GID, REVIEWED_PATHS
    max_file_bytes, max_total_bytes = MAX_FILE_BYTES, MAX_TOTAL_BYTES
    wait_seconds, poll_seconds = WAIT_SECONDS, POLL_SECONDS

    def __init__(self, **kwargs):
        for key, value in kwargs.items():
            if (
                key in {"runtime_root", "stage_src", "backup_dir", "lock_path", "manifest"}
                and value is not None
            ):
                value = Path(value)
            setattr(self, key, value)


def _fail(code):
    raise ReleaseError(code)


def _hex(value, code="HASH_INVALID"):
    if type(value) is not str or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        _fail(code)
    return value


def _path(value):
    if (
        type(value) is not str
        or not value
        or "\\" in value
        or "\x00" in value
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        _fail("MANIFEST_PATH_INVALID")
    parts = value.split("/")
    if any(not part or part in {".", ".."} for part in parts):
        _fail("MANIFEST_PATH_INVALID")
    if value.startswith("src/"):
        canonical = value
    elif value.startswith("huahai_iot/") or value.startswith("huahai_iot_admin/"):
        canonical = "src/" + value
    else:
        _fail("MANIFEST_PATH_OUT_OF_SCOPE")
    pp = PurePosixPath(canonical)
    if pp.is_absolute() or canonical.count("/") < 2 or not canonical.endswith(".py"):
        _fail("MANIFEST_PATH_OUT_OF_SCOPE")
    if not (canonical.startswith("src/huahai_iot/") or canonical.startswith("src/huahai_iot_admin/")):
        _fail("MANIFEST_PATH_OUT_OF_SCOPE")
    return canonical


def _unique_pairs(pairs):
    output = {}
    for key, value in pairs:
        if key in output:
            _fail("MANIFEST_DUPLICATE_KEY")
        output[key] = value
    return output


def _lstat(path, code):
    try:
        return os.lstat(path)
    except OSError as exc:
        raise ReleaseError(code) from exc


def _trusted_tree(path, owner_uid, *, include_leaf=True):
    allowed_owners = {owner_uid} if owner_uid == ROOT_UID else {ROOT_UID, owner_uid}
    current = path if include_leaf else path.parent
    chain = []
    while True:
        chain.append(current)
        if current == current.parent:
            break
        current = current.parent
    for item in reversed(chain):
        info = _lstat(item, "TRUSTED_PATH_UNAVAILABLE")
        if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_uid not in allowed_owners:
            _fail("UNTRUSTED_PATH")
        if owner_uid == ROOT_UID and stat.S_IMODE(info.st_mode) & 0o022:
            _fail("UNTRUSTED_PATH")


def _read_file(path, *, owner_uid, maximum):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        _fail("FILE_MISSING")
    except OSError as exc:
        raise ReleaseError("FILE_UNREADABLE") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        _fail("FILE_NOT_REGULAR")
    if info.st_uid != owner_uid or info.st_nlink != 1 or info.st_size > maximum:
        _fail("FILE_TRUST_FAILED")
    try:
        with path.open("rb") as stream:
            value = stream.read(maximum + 1)
    except OSError as exc:
        raise ReleaseError("FILE_UNREADABLE") from exc
    if len(value) > maximum:
        _fail("FILE_TOO_LARGE")
    return value


def load_manifest(path, expected_sha256, *, owner_uid=ROOT_UID, required_paths=REVIEWED_PATHS):
    expected = _hex(expected_sha256, "MANIFEST_SHA256_INVALID")
    manifest_path = Path(path).absolute()
    _trusted_tree(manifest_path, owner_uid, include_leaf=False)
    raw = _read_file(manifest_path, owner_uid=owner_uid, maximum=MAX_MANIFEST_BYTES)
    assert raw is not None
    actual = hashlib.sha256(raw).hexdigest()
    if actual != expected:
        _fail("MANIFEST_SHA256_MISMATCH")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReleaseError("MANIFEST_INVALID") from exc
    if not isinstance(value, dict):
        _fail("MANIFEST_INVALID")
    if "files" in value:
        records = value.get("files")
        candidate_ref = value.get("candidate_ref")
        baseline_ref = value.get("baseline_ref")
        if candidate_ref not in (None, CANDIDATE_REF) and not str(candidate_ref).startswith(CANDIDATE_REF):
            _fail("MANIFEST_CANDIDATE_MISMATCH")
        if baseline_ref not in (None, BASELINE_REF) and not str(baseline_ref).startswith(BASELINE_REF):
            _fail("MANIFEST_BASELINE_MISMATCH")
    else:
        records = value
    if not isinstance(records, dict) or len(records) != len(required_paths):
        _fail("MANIFEST_PATH_COUNT_MISMATCH")
    output: dict[str, dict[str, str | None]] = {}
    for raw_path, record in records.items():
        canonical = _path(raw_path)
        if canonical in output or canonical not in required_paths:
            _fail("MANIFEST_PATH_SET_MISMATCH")
        if not isinstance(record, dict) or set(record) != {"candidate_sha256", "expected_before"}:
            _fail("MANIFEST_RECORD_INVALID")
        candidate = _hex(record["candidate_sha256"], "CANDIDATE_HASH_INVALID")
        before = record["expected_before"]
        if before is not None:
            before = _hex(before, "EXPECTED_BEFORE_INVALID")
        output[canonical] = {"candidate_sha256": candidate, "expected_before": before}
    if set(output) != set(required_paths):
        _fail("MANIFEST_PATH_SET_MISMATCH")
    return output, actual


def _runtime_path(runtime, canonical):
    return runtime / PurePosixPath(canonical)


def _same_metadata(first, second):
    if (first is None) != (second is None):
        return False
    return first is None or (first.st_uid, first.st_gid, stat.S_IMODE(first.st_mode), first.st_nlink) == (
        second.st_uid,
        second.st_gid,
        stat.S_IMODE(second.st_mode),
        second.st_nlink,
    )


def _validate_stage(config, records):
    _trusted_tree(config.stage_src, config.owner_uid)
    total = 0
    data = {}
    selected = {p[4:] for p in records}
    for canonical, record in records.items():
        target = config.stage_src / PurePosixPath(canonical).relative_to("src")
        _trusted_tree(target, config.owner_uid, include_leaf=False)
        raw = _read_file(target, owner_uid=config.owner_uid, maximum=config.max_file_bytes)
        assert raw is not None
        if hashlib.sha256(raw).hexdigest() != record["candidate_sha256"]:
            _fail("CANDIDATE_HASH_MISMATCH")
        try:
            compile(raw, canonical, "exec")
        except (SyntaxError, ValueError, TypeError):
            _fail("PYTHON_COMPILE_FAILED")
        total += len(raw)
        if total > config.max_total_bytes:
            _fail("CANDIDATE_TOTAL_TOO_LARGE")
        data[canonical] = raw
    entries = 0
    try:
        for root, directories, files in os.walk(config.stage_src, followlinks=False):
            entries += len(directories) + len(files)
            if entries > MAX_STAGE_ENTRIES:
                _fail("STAGE_TOO_MANY_ENTRIES")
            for name in directories + files:
                item = Path(root) / name
                info = _lstat(item, "STAGE_ENTRY_UNREADABLE")
                if stat.S_ISLNK(info.st_mode):
                    _fail("STAGE_SYMLINK")
                if info.st_uid != config.owner_uid:
                    _fail("STAGE_OWNER_INVALID")
                if stat.S_ISREG(info.st_mode):
                    relative = item.relative_to(config.stage_src).as_posix()
                    if info.st_nlink != 1 or info.st_size > config.max_file_bytes:
                        _fail("STAGE_EXTRA_FILE")
                    if relative not in selected:
                        total += info.st_size
                        if total > config.max_total_bytes:
                            _fail("CANDIDATE_TOTAL_TOO_LARGE")
                elif not stat.S_ISDIR(info.st_mode):
                    _fail("STAGE_ENTRY_NOT_REGULAR")
    except OSError as exc:
        raise ReleaseError("STAGE_SCAN_FAILED") from exc
    return data


def _validate_runtime(config, records):
    _trusted_tree(config.runtime_root, config.owner_uid)
    metadata = {}
    for canonical, record in records.items():
        target = _runtime_path(config.runtime_root, canonical)
        _trusted_tree(target, config.owner_uid, include_leaf=False)
        expected = record["expected_before"]
        try:
            info = os.lstat(target)
        except FileNotFoundError:
            info = None
        except OSError as exc:
            raise ReleaseError("RUNTIME_PATH_UNREADABLE") from exc
        if expected is None:
            if info is not None:
                _fail("EXPECTED_MISSING_BUT_PRESENT")
        else:
            if info is None or stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                _fail("RUNTIME_PATH_NOT_REGULAR")
            if (
                info.st_uid != config.owner_uid
                or info.st_nlink != 1
                or hashlib.sha256(
                    _read_file(target, owner_uid=info.st_uid, maximum=config.max_file_bytes) or b""
                ).hexdigest()
                != expected
            ):
                _fail("RUNTIME_BASELINE_MISMATCH")
            metadata[canonical] = info
            continue
        metadata[canonical] = None
    return metadata


def _default_state_reader(unit):
    try:
        result = subprocess.run(
            ["systemctl", "show", unit, "-p", "ActiveState", "--value"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except Exception as exc:
        raise ReleaseError("SYSTEMCTL_UNAVAILABLE") from exc
    if result.returncode not in (0, 1):
        raise ReleaseError("SYSTEMCTL_STATE_FAILED")
    return result.stdout.decode("ascii", "replace").strip() or "inactive"


def _command(runner, action, unit):
    try:
        result = runner(["systemctl", action, unit], 120)
    except Exception as exc:
        raise ReleaseError("SYSTEMCTL_UNAVAILABLE") from exc
    if result != 0:
        _fail("SYSTEMCTL_" + action.upper() + "_FAILED")


def _states(reader):
    states = {}
    for unit in (*TIMERS, *ONESHOTS, *SERVICES):
        try:
            states[unit] = reader(unit)
        except ReleaseError:
            raise
        except Exception as exc:
            raise ReleaseError("SYSTEMCTL_STATE_FAILED") from exc
    return states


def _stop_and_wait(runner, reader, states, config, sleep, stopped):
    for unit in TIMERS:
        if states[unit] in BUSY_STATES:
            _command(runner, "stop", unit)
            stopped.append(unit)
    deadline = time.monotonic() + config.wait_seconds
    while any(reader(unit) in BUSY_STATES for unit in ONESHOTS):
        if time.monotonic() >= deadline:
            _fail("PROVISION_EXPIRY_STILL_RUNNING")
        sleep(config.poll_seconds)
    for unit in SERVICES:
        if states[unit] in BUSY_STATES:
            _command(runner, "stop", unit)
            stopped.append(unit)
    deadline = time.monotonic() + config.wait_seconds
    while any(reader(unit) in BUSY_STATES for unit in (*ONESHOTS, *stopped)):
        if time.monotonic() >= deadline:
            _fail("SERVICES_STILL_RUNNING")
        sleep(config.poll_seconds)


def _ready(opener, config, sleep):
    deadline = time.monotonic() + config.wait_seconds
    while True:
        try:
            response = opener("http://127.0.0.1:8080/readyz", timeout=2)
            try:
                status = getattr(response, "status", None)
                geturl = getattr(response, "geturl", None)
                if callable(geturl) and geturl() != "http://127.0.0.1:8080/readyz":
                    status = None
            finally:
                close = getattr(response, "close", None)
                if close:
                    close()
            if status == 200:
                return
        except Exception:
            pass
        if time.monotonic() >= deadline:
            _fail("READYZ_FAILED")
        sleep(config.poll_seconds)


def _mkdir(path, owner_uid, owner_gid):
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        _fail("BACKUP_ALREADY_EXISTS")
    except OSError as exc:
        raise ReleaseError("BACKUP_CREATE_FAILED") from exc
    info = _lstat(path, "BACKUP_CREATE_FAILED")
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != owner_uid:
        _fail("BACKUP_CREATE_FAILED")
    try:
        os.chmod(path, 0o700)
        os.chown(path, owner_uid, owner_gid)
    except OSError as exc:
        raise ReleaseError("BACKUP_CREATE_FAILED") from exc


def _write_new(path, raw, mode, uid, gid):
    temp = path.with_name("." + path.name + ".sensor-new")
    owned_temp = False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        owned_temp = True
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp, stat.S_IMODE(mode))
        os.chown(temp, uid, gid)
        os.replace(temp, path)
        owned_temp = False
        try:
            descriptor = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except OSError:
            pass
    except FileExistsError as exc:
        raise ReleaseError("TEMP_FILE_COLLISION") from exc
    except OSError as exc:
        raise ReleaseError("ATOMIC_REPLACE_FAILED") from exc
    finally:
        try:
            if owned_temp:
                temp.unlink()
        except OSError:
            pass


def _backup_files(config, records, metadata, manifest_sha, states, owned) -> None:
    _trusted_tree(config.backup_dir.parent, config.owner_uid)
    _mkdir(config.backup_dir, config.owner_uid, config.owner_gid)
    owned.append(config.backup_dir)
    files_dir = config.backup_dir / "files"
    files_dir.mkdir(mode=0o700)
    state: dict[str, object] = {
        "schema": SCHEMA,
        "manifest_sha256": manifest_sha,
        "records": records,
        "files": {},
        "services_before": states,
    }
    for canonical, info in metadata.items():
        if info is None:
            continue
        source = _runtime_path(config.runtime_root, canonical)
        destination = files_dir / canonical
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        raw = _read_file(source, owner_uid=info.st_uid, maximum=config.max_file_bytes)
        assert raw is not None
        if hashlib.sha256(raw).hexdigest() != records[canonical]["expected_before"]:
            _fail("RUNTIME_BASELINE_MISMATCH")
        _write_new(destination, raw, 0o600, config.owner_uid, config.owner_gid)
        state["files"][canonical] = {
            "sha256": hashlib.sha256(raw).hexdigest(),
            "uid": info.st_uid,
            "gid": info.st_gid,
            "mode": stat.S_IMODE(info.st_mode),
        }  # type: ignore[index]
    _write_new(
        config.backup_dir / "state.json",
        json.dumps(state, sort_keys=True).encode(),
        0o600,
        config.owner_uid,
        config.owner_gid,
    )


def _quarantine(config, canonical, candidate_sha):
    source = _runtime_path(config.runtime_root, canonical)
    try:
        info = os.lstat(source)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        _fail("QUARANTINE_SOURCE_UNSAFE")
    raw = _read_file(source, owner_uid=config.owner_uid, maximum=config.max_file_bytes)
    if raw is None or hashlib.sha256(raw).hexdigest() != candidate_sha:
        _fail("QUARANTINE_SOURCE_DRIFT")
    target = config.backup_dir / "quarantine" / canonical
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.replace(source, target)


def _restore(config, records, metadata, installed):
    errors = []
    for canonical in installed:
        info = metadata[canonical]
        target = _runtime_path(config.runtime_root, canonical)
        try:
            current = _read_file(
                target,
                owner_uid=info.st_uid if info is not None else config.owner_uid,
                maximum=config.max_file_bytes,
            )
            if (
                current is None
                or hashlib.sha256(current).hexdigest() != records[canonical]["candidate_sha256"]
            ):
                raise ReleaseError("ROLLBACK_TARGET_DRIFT")
            if info is None:
                _quarantine(config, canonical, records[canonical]["candidate_sha256"])
                continue
            backup = config.backup_dir / "files" / canonical
            raw = _read_file(backup, owner_uid=config.owner_uid, maximum=config.max_file_bytes)
            if raw is None or hashlib.sha256(raw).hexdigest() != records[canonical]["expected_before"]:
                raise ReleaseError("BACKUP_HASH_MISMATCH")
            _write_new(target, raw, info.st_mode, info.st_uid, info.st_gid)
        except Exception:
            errors.append(canonical)
    return errors


def _start_previous(runner, states, units):
    errors = []
    for unit in units:
        if states[unit] == "active":
            try:
                _command(runner, "start", unit)
            except ReleaseError:
                errors.append(unit)
    return errors


def _stop_current(runner, reader, states, config, sleep):
    errors = []
    stopped = []
    for unit in (*TIMERS, *SERVICES):
        if states[unit] == "active" and reader(unit) in BUSY_STATES:
            try:
                _command(runner, "stop", unit)
                stopped.append(unit)
            except ReleaseError:
                errors.append(unit)
    deadline = time.monotonic() + config.wait_seconds
    while not errors and any(reader(unit) in BUSY_STATES for unit in (*stopped, *ONESHOTS)):
        if time.monotonic() >= deadline:
            errors.append("rollback-stop-timeout")
            break
        sleep(config.poll_seconds)
    return errors


def _verify_active(reader, units, config=None, sleep=time.sleep):
    units = tuple(units)
    deadline = time.monotonic() + (config.wait_seconds if config else WAIT_SECONDS)
    while True:
        missing = [unit for unit in units if reader(unit) != "active"]
        if not missing or not any(reader(unit) in BUSY_STATES for unit in missing):
            return missing
        if time.monotonic() >= deadline:
            return missing
        sleep(config.poll_seconds if config else POLL_SECONDS)


def _start_units(runner, units):
    errors = []
    for unit in units:
        try:
            _command(runner, "start", unit)
        except ReleaseError:
            errors.append(unit)
    return errors


def _rollback(runner, reader, states, config, records, metadata, installed, opener, sleep):
    errors = _stop_current(runner, reader, states, config, sleep)
    if errors:
        return errors
    errors.extend(_restore(config, records, metadata, installed))
    try:
        _validate_runtime(config, records)
    except ReleaseError:
        errors.append("runtime")
    if errors:
        return errors
    errors.extend(_start_previous(runner, states, SERVICES))
    if not errors:
        errors.extend(_verify_active(reader, [u for u in SERVICES if states[u] == "active"], config, sleep))
        if states.get("huahai-iot.service") == "active":
            try:
                _ready(opener, config, sleep)
            except ReleaseError:
                errors.append("readyz")
    if errors:
        return errors
    errors.extend(_start_previous(runner, states, TIMERS))
    if not errors:
        errors.extend(_verify_active(reader, [u for u in TIMERS if states[u] == "active"], config, sleep))
    return errors


def _default_runner(argv, timeout):
    try:
        result = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 125
    return result.returncode


def _check_lock(path, owner_uid):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise ReleaseError("RELEASE_LOCK_UNAVAILABLE") from exc
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != owner_uid
        or info.st_nlink != 1
        or stat.S_IMODE(info.st_mode) & 0o077
    ):
        _fail("UNSAFE_RELEASE_LOCK")


def install(
    config,
    *,
    apply=False,
    runner=_default_runner,
    opener=urllib.request.urlopen,
    state_reader=None,
    sleep=time.sleep,
):
    if config.manifest is None or config.manifest_sha256 is None:
        _fail("MANIFEST_ARGUMENTS_REQUIRED")
    records, manifest_sha = load_manifest(
        config.manifest,
        config.manifest_sha256,
        owner_uid=config.owner_uid,
        required_paths=config.required_paths,
    )
    data = _validate_stage(config, records)
    reader = state_reader or _default_state_reader
    if config.backup_dir.exists() or config.backup_dir.is_symlink():
        _fail("BACKUP_ALREADY_EXISTS")
    _trusted_tree(config.lock_path.parent, config.owner_uid)
    _check_lock(config.lock_path, config.owner_uid)
    if not apply:
        _validate_runtime(config, records)
        _states(reader)
        return {"status": "DRY_RUN_READY", "manifest_sha256": manifest_sha, "files": len(data)}
    lock_fd = None
    quiesced = False
    stopped, installed, owned_backups = [], [], []
    try:
        _trusted_tree(config.lock_path.parent, config.owner_uid)
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        try:
            lock_fd = os.open(config.lock_path, flags, 0o600)
        except OSError as exc:
            raise ReleaseError("RELEASE_LOCK_UNAVAILABLE") from exc
        info = os.fstat(lock_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != config.owner_uid or info.st_nlink != 1:
            _fail("UNSAFE_RELEASE_LOCK")
        if stat.S_IMODE(info.st_mode) & 0o077:
            _fail("UNSAFE_RELEASE_LOCK")
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ReleaseError("RELEASE_LOCK_BUSY") from exc
        if config.backup_dir.exists() or config.backup_dir.is_symlink():
            _fail("BACKUP_ALREADY_EXISTS")
        metadata = _validate_runtime(config, records)
        states = _states(reader)
        _backup_files(config, records, metadata, manifest_sha, states, owned_backups)
        _stop_and_wait(runner, reader, states, config, sleep, stopped)
        quiesced = True
        after_metadata = _validate_runtime(config, records)
        after_states = _states(reader)
        if any(after_states[unit] in BUSY_STATES for unit in (*TIMERS, *ONESHOTS, *SERVICES)):
            _fail("STATE_CHANGED_AFTER_QUIESCE")
        if any(not _same_metadata(metadata[path], after_metadata[path]) for path in records):
            _fail("RUNTIME_METADATA_CHANGED")
        for canonical, raw in data.items():
            target = _runtime_path(config.runtime_root, canonical)
            info = metadata[canonical]
            mode = stat.S_IMODE(info.st_mode) if info is not None else 0o644
            uid = info.st_uid if info is not None else config.owner_uid
            gid = info.st_gid if info is not None else config.owner_gid
            _write_new(target, raw, mode, uid, gid)
            installed.append(canonical)
        start_errors = _start_previous(runner, states, SERVICES)
        if start_errors:
            _fail("SERVICE_RESTART_FAILED")
        if _verify_active(reader, [unit for unit in SERVICES if states[unit] == "active"], config, sleep):
            _fail("SERVICE_RESTART_FAILED")
        if states.get("huahai-iot.service") == "active":
            _ready(opener, config, sleep)
        timer_errors = _start_previous(runner, states, TIMERS)
        if timer_errors or _verify_active(
            reader, [unit for unit in TIMERS if states[unit] == "active"], config, sleep
        ):
            _fail("TIMER_RESTART_FAILED")
        result = {
            "status": "APPLIED",
            "manifest_sha256": manifest_sha,
            "backup": str(config.backup_dir),
            "files": len(data),
        }
        _write_new(
            config.backup_dir / "result.json",
            json.dumps(result, sort_keys=True).encode(),
            0o600,
            config.owner_uid,
            config.owner_gid,
        )
        return result
    except Exception as caught:
        error = caught if isinstance(caught, ReleaseError) else ReleaseError("UNEXPECTED_RELEASE_ERROR")
        if not quiesced:
            restart_errors = _start_units(runner, stopped)
            if stopped:
                error = ReleaseError(
                    error.code, status="REQUIRES_ATTENTION" if restart_errors else "ROLLED_BACK"
                )
        else:
            rollback_errors = _rollback(
                runner, reader, states, config, records, metadata, installed, opener, sleep
            )
            if rollback_errors:
                error = ReleaseError(error.code, status="REQUIRES_ATTENTION")
            else:
                error = ReleaseError(error.code, status="ROLLED_BACK")
        result = {"status": error.status, "reason": error.code, "backup": str(config.backup_dir)}
        if owned_backups and config.backup_dir.exists() and not config.backup_dir.is_symlink():
            try:
                _write_new(
                    config.backup_dir / "result.json",
                    json.dumps(result, sort_keys=True).encode(),
                    0o600,
                    config.owner_uid,
                    config.owner_gid,
                )
            except Exception:
                result["status"] = "REQUIRES_ATTENTION"
        raise ReleaseError(error.code, status=str(result["status"])) from caught
    finally:
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(lock_fd)


def main(argv=None):
    global SERVICES, TIMERS, ONESHOTS
    prior_units = SERVICES, TIMERS, ONESHOTS
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--sha256", "--manifest-sha256", dest="manifest_sha256", required=True)
    parser.add_argument("--apply", action="store_true", help="apply")
    parser.add_argument(
        "--document-profile",
        action="store_true",
        help="bounded manual-recognition overlay; requires fresh online hashes",
    )
    parser.add_argument(
        "--diagnostic-profile",
        action="store_true",
        help="bounded read-only sensor diagnostic overlay; requires fresh online hashes",
    )
    parser.add_argument(
        "--address-profile",
        action="store_true",
        help="bounded single-probe address overlay; requires fresh online hashes",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    if sum((args.document_profile, args.diagnostic_profile, args.address_profile)) > 1:
        parser.error("select one release profile")
    config = ReleaseConfig(manifest=args.manifest, manifest_sha256=args.manifest_sha256)
    if args.document_profile:
        config.required_paths = DOCUMENT_PATHS
        config.stage_src = Path("/data/releases/huahai-documents-20260921/src")
        config.backup_dir = Path("/data/backups/huahai-documents-20260921")
        SERVICES = ("huahai-iot.service", "huahai-iot-admin.service", "huahai-document-worker.service")
        TIMERS = ()
        ONESHOTS = ()
    if args.diagnostic_profile:
        config.required_paths = DIAGNOSTIC_PATHS
        config.stage_src = Path("/data/releases/huahai-sensor-diagnostic-20260926/src")
        config.backup_dir = Path("/data/backups/huahai-sensor-diagnostic-20260926")
        SERVICES = (
            "huahai-iot.service", "huahai-iot-admin.service", "huahai-config-dispatch.service"
        )
        TIMERS = ()
        ONESHOTS = ()
    if args.address_profile:
        config.required_paths = ADDRESS_PATHS
        config.stage_src = Path("/data/releases/huahai-sensor-address-20260927/src")
        config.backup_dir = Path("/data/backups/huahai-sensor-address-20260927")
        SERVICES = (
            "huahai-iot.service", "huahai-iot-admin.service", "huahai-config-dispatch.service"
        )
        TIMERS = ()
        ONESHOTS = ()
    try:
        print(json.dumps(install(config, apply=args.apply), sort_keys=True))
        return 0
    except ReleaseError as error:
        print(json.dumps({"status": error.status, "reason": error.code}, sort_keys=True))
        return 3 if error.status == "REQUIRES_ATTENTION" else 2
    finally:
        SERVICES, TIMERS, ONESHOTS = prior_units


if __name__ == "__main__":
    sys.exit(main())
