"""Enable the reviewed sensor-config feature through isolated systemd drop-ins."""

from __future__ import annotations

import argparse
import fcntl
import os
import stat
import subprocess
import sys
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

SYSTEMD_DIR = Path("/etc/systemd/system")
CONFIG_DIR = Path("/etc/huahai-sensor-config")
FEATURE_ENV = CONFIG_DIR / "feature.env"
RELEASE_LOCK = Path("/run/huahai-aquaculture-release.lock")
ROOT_UID = 0
ROOT_GID = 0
DROPIN_NAME = "zzzzzz-huahai-sensor-config.conf"
WAIT_SECONDS = 60.0
POLL_SECONDS = 0.25
BUSY_STATES = frozenset(("active", "activating", "deactivating", "reloading"))
ENABLED_STATES = frozenset(("enabled", "enabled-runtime", "indirect", "alias", "generated", "transient"))
FEATURE_BYTES = b"HUAI_SENSOR_CONFIG_ENABLED=true\n"
DROPIN_BYTES = (
    b"[Service]\n"
    b"EnvironmentFile=/etc/huahai-sensor-config/feature.env\n"
)

EXISTING_SERVICES = (
    "huahai-iot.service",
    "huahai-iot-admin.service",
    "huahai-mqtt-ingest.service",
    "huahai-mqtt-provision.service",
)
RESTART_SERVICES = EXISTING_SERVICES[:3]
PROVISION_TIMER = "huahai-mqtt-provision.timer"
PROVISION_ONESHOT = EXISTING_SERVICES[3]
NEW_SERVICES = (
    "huahai-config-dispatch.service",
    "huahai-config-download.service",
    "huahai-channel-worker.service",
)
ALL_UNITS = EXISTING_SERVICES + (PROVISION_TIMER,) + NEW_SERVICES


class EnableError(RuntimeError):
    def __init__(self, code, *, status="BLOCKED", completed=(), rollback_errors=()):
        super().__init__(code)
        self.code = code
        self.status = status
        self.completed = tuple(completed)
        self.rollback_errors = tuple(rollback_errors)


class EnableConfig:
    def __init__(
        self,
        *,
        systemd_dir=SYSTEMD_DIR,
        config_dir=CONFIG_DIR,
        lock_path=RELEASE_LOCK,
        strict_platform=True,
        strict_paths=True,
        root_uid=ROOT_UID,
        root_gid=ROOT_GID,
        trusted_root=None,
        wait_seconds=WAIT_SECONDS,
        poll_seconds=POLL_SECONDS,
        runner=None,
        state_reader=None,
        enabled_reader=None,
        opener=None,
        sleep=time.sleep,
        monotonic=time.monotonic,
    ):
        self.systemd_dir = Path(systemd_dir)
        self.config_dir = Path(config_dir)
        self.lock_path = Path(lock_path)
        self.strict_platform = strict_platform
        self.strict_paths = strict_paths
        self.root_uid, self.root_gid = root_uid, root_gid
        self.trusted_root = Path(trusted_root) if trusted_root is not None else None
        self.wait_seconds, self.poll_seconds = wait_seconds, poll_seconds
        self.runner, self.state_reader = runner, state_reader
        self.enabled_reader, self.opener = enabled_reader, opener
        self.sleep, self.monotonic = sleep, monotonic


class Plan:
    def __init__(self, states, enabled, dirs, files, changed, enable_changes):
        self.states = states
        self.enabled = enabled
        self.dirs = tuple(dirs)
        self.files = tuple(files)
        self.changed = tuple(changed)
        self.enable_changes = tuple(enable_changes)


class Created:
    def __init__(self, path, kind, raw=b"", mode=0, uid=0, gid=0, dev=None, ino=None):
        self.path, self.kind, self.raw = Path(path), kind, raw
        self.mode, self.uid, self.gid = mode, uid, gid
        self.dev, self.ino = dev, ino


def _fail(code, *, status="BLOCKED", completed=(), rollback_errors=()):
    raise EnableError(code, status=status, completed=completed, rollback_errors=rollback_errors)


def _lstat(path):
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise EnableError("TARGET_UNREADABLE") from exc


def _trusted_parents(path, config):
    if not path.is_absolute():
        _fail("PATH_MUST_BE_ABSOLUTE")
    current = path.parent
    while True:
        info = _lstat(current)
        if info is None or stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            _fail("TARGET_PARENT_UNAVAILABLE")
        if config.strict_paths and (
            info.st_uid != config.root_uid
            or info.st_gid != config.root_gid
            or stat.S_IMODE(info.st_mode) & 0o022
        ):
            _fail("UNTRUSTED_TARGET_PARENT")
        if config.trusted_root is not None and current == config.trusted_root:
            return
        if current == current.parent:
            return
        current = current.parent


def _verify_platform(config):
    if config.strict_platform and sys.platform != "linux":
        _fail("LINUX_REQUIRED")
    if config.strict_platform and (not hasattr(os, "geteuid") or os.geteuid() != config.root_uid):
        _fail("ROOT_REQUIRED")


def _verify_dir(path, *, uid, gid, mode, missing_code):
    info = _lstat(path)
    if info is None:
        _fail(missing_code)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        _fail(missing_code)
    if info.st_uid != uid or info.st_gid != gid or stat.S_IMODE(info.st_mode) != mode:
        _fail(missing_code)
    return info


def _verify_file(path, *, uid, gid, mode, code):
    info = _lstat(path)
    if info is None:
        return None
    if (
        stat.S_ISLNK(info.st_mode)
        or not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_uid != uid
        or info.st_gid != gid
        or stat.S_IMODE(info.st_mode) != mode
    ):
        _fail(code)
    return info


def _read_exact(path, expected, *, uid, gid, mode, code):
    info = _verify_file(path, uid=uid, gid=gid, mode=mode, code=code)
    if info is None:
        return False
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            opened = os.fstat(fd)
            raw = os.read(fd, len(expected) + 1)
        finally:
            os.close(fd)
    except OSError as exc:
        raise EnableError("TARGET_UNREADABLE") from exc
    if opened.st_dev != info.st_dev or opened.st_ino != info.st_ino or raw != expected:
        _fail(code)
    return True


def _scan_dropin_dir(path, config):
    info = _lstat(path)
    if info is None:
        return False
    # Existing production ingest drop-ins are deliberately private (0700).
    # Accept that stricter mode without changing it to the new-dir default.
    existing_mode = stat.S_IMODE(info.st_mode)
    if existing_mode not in (0o700, 0o755):
        _fail("DROPIN_DIRECTORY_UNSAFE")
    _verify_dir(
        path,
        uid=config.root_uid,
        gid=config.root_gid,
        mode=existing_mode,
        missing_code="DROPIN_DIRECTORY_UNSAFE",
    )
    try:
        entries = list(os.scandir(path))
    except OSError as exc:
        raise EnableError("DROPIN_DIRECTORY_UNREADABLE") from exc
    for entry in entries:
        current = Path(entry.path)
        item = _lstat(current)
        if (
            item is None
            or stat.S_ISLNK(item.st_mode)
            or not stat.S_ISREG(item.st_mode)
            or item.st_nlink != 1
            or item.st_uid != config.root_uid
            or item.st_gid != config.root_gid
            or stat.S_IMODE(item.st_mode) & 0o022
        ):
            _fail("FOREIGN_DROPIN_ENTRY")
    return True


def _dropin_bytes(config):
    feature = config.config_dir / "feature.env"
    return b"[Service]\nEnvironmentFile=" + str(feature).encode() + b"\n"


def _default_runner(argv, timeout):
    try:
        return subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        ).returncode
    except (OSError, subprocess.TimeoutExpired):
        return 125


def _command(config, *args):
    runner = config.runner or _default_runner
    argv = ["systemctl", *args]
    try:
        try:
            result = runner(argv, 120)
        except TypeError:
            result = runner(argv)
    except Exception as exc:
        raise EnableError("SYSTEMCTL_UNAVAILABLE") from exc
    if result != 0:
        _fail("SYSTEMCTL_" + str(args[0]).upper() + "_FAILED")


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
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EnableError("SYSTEMCTL_STATE_FAILED") from exc
    if result.returncode != 0:
        raise EnableError("SYSTEMCTL_STATE_FAILED")
    return result.stdout.decode("ascii", "replace").strip() or "inactive"


def _state(config, unit):
    try:
        value = (config.state_reader or _default_state_reader)(unit)
    except EnableError:
        raise
    except Exception as exc:
        raise EnableError("SYSTEMCTL_STATE_FAILED") from exc
    value = str(value).strip()
    if not value:
        _fail("SYSTEMCTL_STATE_INVALID")
    return value


def _default_enabled_reader(unit):
    try:
        result = subprocess.run(
            ["systemctl", "is-enabled", unit],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EnableError("SYSTEMCTL_ENABLED_FAILED") from exc
    value = result.stdout.decode("ascii", "replace").strip()
    if result.returncode not in (0, 1):
        raise EnableError("SYSTEMCTL_ENABLED_FAILED")
    return value or ("enabled" if result.returncode == 0 else "disabled")


def _enabled(config, unit):
    try:
        value = (config.enabled_reader or _default_enabled_reader)(unit)
    except EnableError:
        raise
    except Exception as exc:
        raise EnableError("SYSTEMCTL_ENABLED_FAILED") from exc
    value = str(value).strip()
    if not value:
        _fail("SYSTEMCTL_ENABLED_INVALID")
    return value


def _check_lock(path, config):
    _trusted_parents(path, config)
    info = _lstat(path)
    if info is not None and (
        stat.S_ISLNK(info.st_mode)
        or not stat.S_ISREG(info.st_mode)
        or info.st_uid != config.root_uid
        or info.st_gid != config.root_gid
        or info.st_nlink != 1
        or stat.S_IMODE(info.st_mode) != 0o600
    ):
        _fail("UNSAFE_RELEASE_LOCK")


def _open_lock(config, *, create):
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | (os.O_CREAT if create else 0)
    try:
        fd = os.open(config.lock_path, flags, 0o600)
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != config.root_uid
            or info.st_gid != config.root_gid
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            os.close(fd)
            _fail("UNSAFE_RELEASE_LOCK")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(fd)
            raise EnableError("RELEASE_LOCK_BUSY") from exc
        return fd
    except EnableError:
        raise
    except FileNotFoundError as exc:
        raise EnableError("RELEASE_LOCK_MISSING") from exc
    except OSError as exc:
        raise EnableError("RELEASE_LOCK_UNAVAILABLE") from exc


@contextmanager
def _held_lock(config, *, create):
    fd = _open_lock(config, create=create)
    try:
        yield
    finally:
        os.close(fd)


def _fsync_parent(path):
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
        os.fsync(fd)
    except OSError as exc:
        raise EnableError("DIRECTORY_FSYNC_FAILED") from exc
    finally:
        if fd is not None:
            os.close(fd)


def _mkdir_new(path, config):
    try:
        os.mkdir(path, 0o755)
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
        try:
            os.fchown(fd, config.root_uid, config.root_gid)
            os.fchmod(fd, 0o755)
            os.fsync(fd)
        finally:
            os.close(fd)
        _fsync_parent(path.parent)
    except FileExistsError as exc:
        raise EnableError("TARGET_RACE") from exc
    except OSError as exc:
        raise EnableError("DIRECTORY_CREATE_FAILED") from exc
    info = _lstat(path)
    if info is None:
        _fail("DIRECTORY_CREATE_FAILED")
    return Created(
        path,
        "dir",
        mode=0o755,
        uid=config.root_uid,
        gid=config.root_gid,
        dev=info.st_dev,
        ino=info.st_ino,
    )


def _write_new(path, raw, mode, config):
    fd = None
    try:
        fd = os.open(
            path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
            mode,
        )
        os.fchown(fd, config.root_uid, config.root_gid)
        os.fchmod(fd, mode)
        view = memoryview(raw)
        while view:
            count = os.write(fd, view)
            if count <= 0:
                raise OSError("write made no progress")
            view = view[count:]
        os.fsync(fd)
    except FileExistsError as exc:
        raise EnableError("TARGET_RACE") from exc
    except OSError as exc:
        raise EnableError("FILE_WRITE_FAILED") from exc
    finally:
        if fd is not None:
            os.close(fd)
    _fsync_parent(path.parent)
    info = _lstat(path)
    if info is None:
        _fail("FILE_WRITE_FAILED")
    return Created(path, "file", raw, mode, config.root_uid, config.root_gid, info.st_dev, info.st_ino)


def _wait_for(config, predicate, code):
    deadline = config.monotonic() + config.wait_seconds
    while True:
        if predicate():
            return
        if config.monotonic() >= deadline:
            _fail(code)
        config.sleep(config.poll_seconds)


def _wait_state(config, unit, expected="active"):
    _wait_for(config, lambda: _state(config, unit) == expected, "SERVICE_STATE_TIMEOUT")


def _wait_not_busy(config, unit):
    _wait_for(config, lambda: _state(config, unit) not in BUSY_STATES, "SERVICE_BUSY_TIMEOUT")


def _ready_opener(config):
    return config.opener or urllib.request.urlopen


def _wait_ready(config, port):
    url = f"http://127.0.0.1:{port}/readyz"

    def healthy():
        try:
            response = _ready_opener(config)(url, timeout=2)
            try:
                status = getattr(response, "status", None)
                geturl = getattr(response, "geturl", None)
                if callable(geturl) and geturl() != url:
                    status = None
            finally:
                close = getattr(response, "close", None)
                if close:
                    close()
            return status == 200
        except Exception:
            return False

    _wait_for(config, healthy, "READYZ_FAILED")


def _health(config, plan):
    if plan.states.get("huahai-iot.service") == "active":
        _wait_ready(config, 8080)
    if plan.states.get("huahai-iot-admin.service") == "active":
        _wait_ready(config, 8081)
    for unit in NEW_SERVICES:
        _wait_state(config, unit)


def preflight(config, *, read_services=True):
    _verify_platform(config)
    _check_lock(config.lock_path, config)
    _trusted_parents(config.systemd_dir, config)
    _trusted_parents(config.config_dir, config)
    _verify_dir(
        config.systemd_dir,
        uid=config.root_uid,
        gid=config.root_gid,
        mode=0o755,
        missing_code="SYSTEMD_DIRECTORY_MISSING",
    )
    _verify_dir(
        config.config_dir,
        uid=config.root_uid,
        gid=config.root_gid,
        mode=0o700,
        missing_code="CONFIG_DIRECTORY_MISSING",
    )
    for unit in ALL_UNITS:
        _trusted_parents(config.systemd_dir / unit, config)
        if _verify_file(
            config.systemd_dir / unit,
            uid=config.root_uid,
            gid=config.root_gid,
            mode=0o644,
            code="UNIT_FILE_UNSAFE",
        ) is None:
            _fail("UNIT_FILE_MISSING")
    if read_services:
        states = {unit: _state(config, unit) for unit in ALL_UNITS}
        enabled = {unit: _enabled(config, unit) for unit in NEW_SERVICES}
        for unit in NEW_SERVICES:
            if enabled[unit] in ("masked", "not-found", "static"):
                _fail("NEW_SERVICE_NOT_ENABLEABLE")
            if states[unit] != "active":
                _fail("NEW_SERVICE_NOT_HEALTHY")
    else:
        states, enabled = {}, {}
    feature_env = config.config_dir / "feature.env"
    dropin_bytes = _dropin_bytes(config)
    _trusted_parents(feature_env, config)
    files = []
    changed = []
    if not _read_exact(
        feature_env,
        FEATURE_BYTES,
        uid=config.root_uid,
        gid=config.root_gid,
        mode=0o600,
        code="FEATURE_ENV_MISMATCH",
    ):
        files.append((feature_env, FEATURE_BYTES, 0o600))
        changed.append(str(feature_env))
    dirs = []
    for unit in EXISTING_SERVICES:
        directory = config.systemd_dir / (unit + ".d")
        _trusted_parents(directory, config)
        if not _scan_dropin_dir(directory, config):
            dirs.append(directory)
        target = directory / DROPIN_NAME
        if not _read_exact(
            target,
            dropin_bytes,
            uid=config.root_uid,
            gid=config.root_gid,
            mode=0o644,
            code="DROPIN_MISMATCH",
        ):
            files.append((target, dropin_bytes, 0o644))
            changed.append(str(target))
    enable_changes = (
        [unit for unit in NEW_SERVICES if enabled[unit] not in ENABLED_STATES] if read_services else []
    )
    return Plan(states, enabled, dirs, files, changed, enable_changes)


def _record_partial_file(path, raw, mode, config, created):
    info = _lstat(path)
    if info is None:
        return
    if (
        stat.S_ISREG(info.st_mode)
        and info.st_uid == config.root_uid
        and info.st_gid == config.root_gid
        and info.st_nlink == 1
        and stat.S_IMODE(info.st_mode) == mode
    ):
        try:
            if _read_exact(
                path,
                raw,
                uid=config.root_uid,
                gid=config.root_gid,
                mode=mode,
                code="ROLLBACK_FILE_DRIFT",
            ):
                created.append(
                    Created(
                        path,
                        "file",
                        raw,
                        mode,
                        config.root_uid,
                        config.root_gid,
                        info.st_dev,
                        info.st_ino,
                    )
                )
                return
        except EnableError:
            pass
    created.append(Created(path, "unknown", dev=info.st_dev, ino=info.st_ino))


def _record_partial_dir(path, config, created):
    info = _lstat(path)
    if info is None:
        return
    if (
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == config.root_uid
        and info.st_gid == config.root_gid
        and stat.S_IMODE(info.st_mode) == 0o755
    ):
        try:
            with os.scandir(path) as entries:
                if next(entries, None) is None:
                    created.append(
                        Created(
                            path,
                            "dir",
                            mode=0o755,
                            uid=config.root_uid,
                            gid=config.root_gid,
                            dev=info.st_dev,
                            ino=info.st_ino,
                        )
                    )
                    return
        except OSError:
            pass
    created.append(Created(path, "unknown", dev=info.st_dev, ino=info.st_ino))


def _remove_created(record, config):
    info = _lstat(record.path)
    if info is None:
        return
    if record.kind == "unknown":
        _fail("ROLLBACK_UNKNOWN_CREATED")
    if record.kind == "file":
        if (
            stat.S_ISLNK(info.st_mode)
            or not stat.S_ISREG(info.st_mode)
            or info.st_dev != record.dev
            or info.st_ino != record.ino
            or info.st_uid != record.uid
            or info.st_gid != record.gid
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != record.mode
        ):
            _fail("ROLLBACK_FOREIGN_FILE")
        if not _read_exact(
            record.path,
            record.raw,
            uid=record.uid,
            gid=record.gid,
            mode=record.mode,
            code="ROLLBACK_FILE_DRIFT",
        ):
            _fail("ROLLBACK_FILE_DRIFT")
        os.unlink(record.path)
    elif record.kind == "dir":
        if (
            stat.S_ISLNK(info.st_mode)
            or not stat.S_ISDIR(info.st_mode)
            or info.st_dev != record.dev
            or info.st_ino != record.ino
            or info.st_uid != record.uid
            or info.st_gid != record.gid
            or stat.S_IMODE(info.st_mode) != record.mode
        ):
            _fail("ROLLBACK_FOREIGN_DIRECTORY")
        with os.scandir(record.path) as entries:
            if next(entries, None) is not None:
                _fail("ROLLBACK_DIRECTORY_NOT_EMPTY")
        os.rmdir(record.path)
    _fsync_parent(record.path.parent)


def _rollback(config, plan, created, reload_attempted, restarted, enabled_new, timer_stopped):
    errors = []
    try:
        current_timer = _state(config, PROVISION_TIMER)
        if current_timer in BUSY_STATES:
            _command(config, "stop", PROVISION_TIMER)
            _wait_not_busy(config, PROVISION_TIMER)
        if _state(config, PROVISION_ONESHOT) in BUSY_STATES:
            _wait_not_busy(config, PROVISION_ONESHOT)
    except EnableError as exc:
        return [exc.code]
    for unit in reversed(enabled_new):
        try:
            _command(config, "disable", unit)
        except EnableError as exc:
            errors.append(exc.code)
    restore_errors = []
    for record in reversed(created):
        try:
            _remove_created(record, config)
        except EnableError as exc:
            restore_errors.append(exc.code)
    errors.extend(restore_errors)
    if restore_errors:
        return errors
    if reload_attempted or created:
        try:
            _command(config, "daemon-reload")
        except EnableError as exc:
            errors.append(exc.code)
            return errors
    for unit in restarted:
        try:
            _command(config, "restart", unit)
            _wait_state(config, unit)
        except EnableError as exc:
            errors.append(exc.code)
            return errors
    if plan.states.get(PROVISION_TIMER) in BUSY_STATES:
        try:
            _command(config, "start", PROVISION_TIMER)
            _wait_state(config, PROVISION_TIMER)
        except EnableError as exc:
            errors.append(exc.code)
    return errors


def _apply(config, plan):
    if not plan.changed and not plan.enable_changes:
        _health(config, plan)
        return {"status": "ALREADY_CONFIGURED", "changes": ()}
    created = []
    restarted = []
    enabled_new = []
    timer_stopped = False
    reload_attempted = False
    try:
        if plan.changed:
            if plan.states.get(PROVISION_TIMER) in BUSY_STATES:
                _command(config, "stop", PROVISION_TIMER)
                timer_stopped = True
                _wait_not_busy(config, PROVISION_TIMER)
            if timer_stopped or plan.states.get(PROVISION_ONESHOT) in BUSY_STATES:
                _wait_not_busy(config, PROVISION_ONESHOT)
            fresh = preflight(config, read_services=False)
            if fresh.changed != plan.changed or fresh.dirs != plan.dirs:
                _fail("FILESYSTEM_DRIFT")
            for directory in plan.dirs:
                try:
                    created.append(_mkdir_new(directory, config))
                except EnableError as exc:
                    if exc.code != "TARGET_RACE":
                        _record_partial_dir(directory, config, created)
                    raise
            for path, raw, mode in plan.files:
                try:
                    created.append(_write_new(path, raw, mode, config))
                except EnableError as exc:
                    if exc.code != "TARGET_RACE":
                        _record_partial_file(path, raw, mode, config, created)
                    raise
            reload_attempted = True
            _command(config, "daemon-reload")
            for unit in RESTART_SERVICES:
                if plan.states[unit] == "active":
                    restarted.append(unit)
                    _command(config, "restart", unit)
                    _wait_state(config, unit)
        _health(config, plan)
        for unit in plan.enable_changes:
            enabled_new.append(unit)
            _command(config, "enable", unit)
            _wait_for(
                config,
                lambda unit=unit: _enabled(config, unit) in ENABLED_STATES,
                "ENABLE_VERIFY_FAILED",
            )
        if timer_stopped:
            _command(config, "start", PROVISION_TIMER)
            _wait_state(config, PROVISION_TIMER)
        return {
            "status": "APPLIED",
            "changes": tuple(plan.changed) + tuple(plan.enable_changes),
            "restarted": tuple(restarted),
            "enabled": tuple(plan.enable_changes),
        }
    except EnableError as exc:
        rollback_errors = _rollback(
            config,
            plan,
            created,
            reload_attempted,
            restarted,
            enabled_new,
            timer_stopped,
        )
        status = "REQUIRES_ATTENTION" if rollback_errors else "ROLLED_BACK"
        raise EnableError(
            exc.code,
            status=status,
            completed=tuple(record.path.as_posix() for record in created),
            rollback_errors=rollback_errors,
        ) from exc
    except Exception as exc:
        rollback_errors = _rollback(
            config,
            plan,
            created,
            reload_attempted,
            restarted,
            enabled_new,
            timer_stopped,
        )
        status = "REQUIRES_ATTENTION" if rollback_errors else "ROLLED_BACK"
        raise EnableError(
            "UNEXPECTED_ENABLE_ERROR",
            status=status,
            completed=tuple(record.path.as_posix() for record in created),
            rollback_errors=rollback_errors,
        ) from exc


def configure(config=None, *, apply=False):
    config = config or EnableConfig()
    _verify_platform(config)
    _check_lock(config.lock_path, config)
    if not apply:
        plan = preflight(config)
        return {"status": "DRY_RUN_READY", "changes": plan.changed + plan.enable_changes}
    with _held_lock(config, create=True):
        plan = preflight(config)
        return _apply(config, plan)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = configure(apply=args.apply)
    except EnableError as exc:
        print(f"status={exc.status}")
        print(f"reason={exc.code}")
        if exc.completed:
            print("completed=" + ",".join(exc.completed))
        if exc.rollback_errors:
            print("rollback_errors=" + ",".join(exc.rollback_errors))
        return 3 if exc.status == "REQUIRES_ATTENTION" else 2
    except Exception:
        print("status=BLOCKED")
        print("reason=UNEXPECTED_ENABLE_ERROR")
        return 2
    print("status=" + result["status"])
    print("changes=" + ",".join(result.get("changes", ())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
