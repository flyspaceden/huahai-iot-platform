"""Dry-run-first, atomic Nginx route installation for the reviewed sensor bundle."""

import argparse
import contextlib
import fcntl
import hashlib
import importlib.util
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

try:
    from scripts.patch_sensor_nginx_routes import (
        PatchError,
        append_station_channels,
        patch_route_map,
        patch_vhost,
    )
except ImportError:  # direct execution from the scripts directory
    _patch_spec = importlib.util.spec_from_file_location(
        "patch_sensor_nginx_routes", Path(__file__).with_name("patch_sensor_nginx_routes.py")
    )
    _patch_module = importlib.util.module_from_spec(_patch_spec)
    _patch_spec.loader.exec_module(_patch_module)
    PatchError = _patch_module.PatchError
    append_station_channels = _patch_module.append_station_channels
    patch_route_map = _patch_module.patch_route_map
    patch_vhost = _patch_module.patch_vhost


ROOT_UID = 0
ROOT_GID = 0
MAX_BYTES = 2 * 1024 * 1024
RELEASE_LOCK = Path("/run/huahai-aquaculture-release.lock")
NGINX = "/usr/sbin/nginx"
BACKUPS = {
    "iot": Path("/data/backups/huahai-sensor-nginx-20260919-iot"),
    "edge": Path("/var/backups/huahai-sensor-nginx-20260919-edge"),
}
BACKUP_ROOTS = (Path("/data/backups"), Path("/var/backups"))
HOST_TARGETS = {
    "iot": (
        (
            "route_map",
            Path("/etc/nginx/conf.d/01-huahai-admin-route-map.conf"),
            "04e63a21a5da203970dd020f4434ea431be5c0b41f67de5c6f25e5757038056f",
        ),
        (
            "vhost",
            Path("/etc/nginx/conf.d/huahai-iot-admin-relay.conf"),
            "be0f6d9851a96b93e2e76e8fc8a22e3e2b1c2e01ede502d339b9385216690341",
        ),
        (
            "public_api",
            Path("/etc/nginx/conf.d/huahai-iot-private-relay.conf"),
            "5263c470ac2054cbb4741592817842cef0c793f52a9f7038ad625ed8b1199f61",
        ),
    ),
    "edge": (
        (
            "route_map",
            Path("/www/server/panel/vhost/nginx/01-huahai-iot-admin-globals.conf"),
            "1ce907f3e5e9663b3966298f7001b072fb0b4b2adf11b1268b0613113f575ba3",
        ),
        (
            "vhost",
            Path("/www/server/panel/vhost/nginx/iot-admin.huahainongke.com.conf"),
            "2ad19215f9d6816bcbb53bfcda1ee1f40832b76b765db219c60bfd6eab0064a1",
        ),
        (
            "public_api",
            Path("/www/server/panel/vhost/nginx/extension/huahainongke.com/huahai-iot-api.conf"),
            "97960b7655b898c3d9373f631dac85a60a024a2f7d5020570ba03dd150af8f5d",
        ),
    ),
}
ALIASES = {
    "route_map": (
        "route-map.conf",
        "01-huahai-admin-route-map.conf",
        "nginx-admin-route-map.conf.example",
        "deploy/nginx-admin-route-map.conf.example",
    ),
    "vhost_iot": (
        "relay-vhost.conf",
        "huahai-iot-admin-relay.conf",
        "nginx-admin-relay-vhost.conf.example",
        "deploy/nginx-admin-relay-vhost.conf.example",
    ),
    "vhost_edge": (
        "edge-vhost.conf",
        "iot-admin.huahainongke.com.conf",
        "nginx-admin-edge-vhost.conf.example",
        "deploy/nginx-admin-edge-vhost.conf.example",
    ),
    "public_api": (
        "public-api.conf",
        "huahai-iot-private-relay.conf",
        "huahai-iot-api.conf",
        "nginx-api-locations.conf.example",
        "deploy/nginx-api-locations.conf.example",
    ),
}


class InstallError(RuntimeError):
    def __init__(self, code, *, status="BLOCKED", rollback_errors=()):
        super().__init__(code)
        self.code = code
        self.status = status
        self.rollback_errors = tuple(rollback_errors)
        self.replaced = False


class TargetSpec:
    def __init__(self, role, path, before_sha256):
        self.role, self.path, self.before_sha256 = role, Path(path), before_sha256


class Snapshot:
    def __init__(self, raw, info):
        self.raw, self.info = raw, info
        self.sha256 = hashlib.sha256(raw).hexdigest()


class Entry:
    def __init__(self, spec, before, after):
        self.spec, self.before, self.after = spec, before, after
        self.after_sha256 = hashlib.sha256(after).hexdigest()


class InstallConfig:
    def __init__(
        self,
        *,
        host,
        candidate_dir,
        candidate_sha256,
        targets=None,
        backup_dir=None,
        lock_path=RELEASE_LOCK,
        nginx_binary=NGINX,
        root_uid=ROOT_UID,
        root_gid=ROOT_GID,
        strict_platform=True,
        strict_paths=True,
        runner=None,
        sleep=time.sleep,
        monotonic=time.monotonic,
    ):
        if host not in HOST_TARGETS:
            raise ValueError("HOST_INVALID")
        self.host = host
        self.candidate_dir = Path(candidate_dir).absolute()
        self.candidate_sha256 = candidate_sha256
        self.targets = tuple(targets or (TargetSpec(*item) for item in HOST_TARGETS[host]))
        self.backup_dir = Path(backup_dir or BACKUPS[host]).absolute()
        self.lock_path, self.nginx_binary = Path(lock_path).absolute(), nginx_binary
        self.root_uid, self.root_gid = root_uid, root_gid
        self.strict_platform, self.strict_paths = strict_platform, strict_paths
        self.runner, self.sleep, self.monotonic = runner, sleep, monotonic


def _fail(code, *, status="BLOCKED", rollback_errors=()):
    raise InstallError(code, status=status, rollback_errors=rollback_errors)


def _hex(value, code):
    if type(value) is not str or len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        _fail(code)
    return value


def _lstat(path):
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise InstallError("PATH_UNREADABLE") from exc


def _trusted_parents(path, config):
    if not Path(path).is_absolute():
        _fail("PATH_MUST_BE_ABSOLUTE")
    if not config.strict_paths:
        return
    current = Path(path).parent
    while True:
        info = _lstat(current)
        if info is None or stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            _fail("UNTRUSTED_PARENT")
        if (
            info.st_uid != config.root_uid
            or info.st_gid != config.root_gid
            or stat.S_IMODE(info.st_mode) & 0o022
        ):
            _fail("UNTRUSTED_PARENT")
        if current == current.parent:
            return
        current = current.parent


def _verify_platform(config):
    if config.strict_platform and sys.platform != "linux":
        _fail("LINUX_REQUIRED")
    if config.strict_platform and (not hasattr(os, "geteuid") or os.geteuid() != config.root_uid):
        _fail("ROOT_REQUIRED")


def _verify_backup_scope(config):
    if not config.strict_paths:
        return
    try:
        path = str(config.backup_dir)
        if not any(os.path.commonpath((path, str(root))) == str(root) for root in BACKUP_ROOTS):
            _fail("BACKUP_PATH_OUT_OF_SCOPE")
    except ValueError:
        _fail("BACKUP_PATH_OUT_OF_SCOPE")


def _read_regular(path, config, *, code="TARGET_UNSAFE"):
    path = Path(path)
    _trusted_parents(path, config)
    info = _lstat(path)
    if info is None or stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        _fail(code)
    if config.strict_paths and (info.st_uid != config.root_uid or info.st_gid != config.root_gid):
        _fail(code)
    if info.st_size > MAX_BYTES:
        _fail("FILE_TOO_LARGE")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
        try:
            opened = os.fstat(fd)
            raw = os.read(fd, MAX_BYTES + 1)
        finally:
            os.close(fd)
    except OSError as exc:
        raise InstallError("FILE_UNREADABLE") from exc
    if (opened.st_dev, opened.st_ino, opened.st_uid, opened.st_gid, opened.st_nlink) != (
        info.st_dev,
        info.st_ino,
        info.st_uid,
        info.st_gid,
        info.st_nlink,
    ):
        _fail("FILE_CHANGED_DURING_READ")
    if len(raw) > MAX_BYTES:
        _fail("FILE_TOO_LARGE")
    return Snapshot(raw, info)


def _candidate_path(config, role):
    key = (
        "vhost_iot"
        if role == "vhost" and config.host == "iot"
        else ("vhost_edge" if role == "vhost" else role)
    )
    candidates = [
        config.candidate_dir / name for name in ALIASES[key] if (config.candidate_dir / name).exists()
    ]
    if len(candidates) != 1:
        _fail("CANDIDATE_PATH_AMBIGUOUS" if candidates else "CANDIDATE_PATH_MISSING")
    return candidates[0]


def _candidate_files(config):
    return {role: _candidate_path(config, role) for role in ("route_map", "vhost", "public_api")}


def candidate_bundle_sha256(host, candidate_dir, *, strict_paths=False, root_uid=ROOT_UID, root_gid=ROOT_GID):
    config = InstallConfig(
        host=host,
        candidate_dir=candidate_dir,
        candidate_sha256="0" * 64,
        strict_platform=False,
        strict_paths=strict_paths,
        root_uid=root_uid,
        root_gid=root_gid,
    )
    files = _candidate_files(config)
    records = []
    for role in ("route_map", "vhost", "public_api"):
        path = files[role]
        snap = _read_regular(path, config, code="CANDIDATE_UNSAFE")
        rel = path.relative_to(config.candidate_dir).as_posix()
        records.append({"role": role, "path": rel, "sha256": snap.sha256, "bytes": len(snap.raw)})
    canonical = (json.dumps(records, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _load_candidate(config):
    files = _candidate_files(config)
    texts = {}
    for role, path in files.items():
        snap = _read_regular(path, config, code="CANDIDATE_UNSAFE")
        try:
            texts[role] = snap.raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise InstallError("CANDIDATE_NOT_UTF8") from exc
    actual = candidate_bundle_sha256(
        config.host,
        config.candidate_dir,
        strict_paths=config.strict_paths,
        root_uid=config.root_uid,
        root_gid=config.root_gid,
    )
    if actual != _hex(config.candidate_sha256, "CANDIDATE_SHA256_INVALID"):
        _fail("CANDIDATE_SHA256_MISMATCH")
    return texts, actual


def _read_targets(config):
    snapshots = {}
    for spec in config.targets:
        snap = _read_regular(spec.path, config)
        if snap.sha256 != spec.before_sha256:
            _fail("LIVE_BASELINE_MISMATCH")
        snapshots[spec.role] = snap
    return snapshots


def _transform(role, before, candidate):
    try:
        if role == "route_map":
            return patch_route_map(before, candidate).encode("utf-8")
        if role == "vhost":
            return patch_vhost(before, candidate).encode("utf-8")
        return append_station_channels(before).encode("utf-8")
    except PatchError as exc:
        raise InstallError("TRANSFORM_" + exc.code) from exc


def _plan(config):
    candidates, candidate_sha = _load_candidate(config)
    before = _read_targets(config)
    entries = []
    for spec in config.targets:
        after = _transform(
            spec.role,
            before[spec.role].raw.decode("utf-8"),
            candidates["vhost" if spec.role == "vhost" else spec.role],
        )
        entries.append(Entry(spec, before[spec.role], after))
    return entries, candidate_sha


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


def _run(config, argv, timeout=120):
    try:
        result = (config.runner or _default_runner)(argv, timeout)
    except Exception as exc:
        raise InstallError("COMMAND_UNAVAILABLE") from exc
    return result


def _command(config, argv, code):
    if _run(config, argv) != 0:
        _fail(code)


def _nginx_test(config):
    _command(config, [config.nginx_binary, "-t"], "NGINX_TEST_FAILED")


def _nginx_reload(config):
    _command(config, [config.nginx_binary, "-s", "reload"], "NGINX_RELOAD_FAILED")


def _nginx_active(config):
    if _run(config, ["systemctl", "is-active", "--quiet", "nginx"], 30) != 0:
        _fail("NGINX_NOT_ACTIVE")


def _check_lock(config):
    _trusted_parents(config.lock_path, config)
    info = _lstat(config.lock_path)
    if info is not None and (
        stat.S_ISLNK(info.st_mode)
        or not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_uid != config.root_uid
        or info.st_gid != config.root_gid
        or stat.S_IMODE(info.st_mode) != 0o600
    ):
        _fail("UNSAFE_RELEASE_LOCK")


def _open_lock(config):
    try:
        fd = os.open(config.lock_path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != config.root_uid
            or info.st_gid != config.root_gid
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            os.close(fd)
            _fail("UNSAFE_RELEASE_LOCK")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(fd)
            raise InstallError("RELEASE_LOCK_BUSY") from exc
        return fd
    except InstallError:
        raise
    except OSError as exc:
        with contextlib.suppress(NameError, OSError):
            os.close(fd)
        raise InstallError("RELEASE_LOCK_UNAVAILABLE") from exc


def _metadata(info):
    return {
        "uid": info.st_uid,
        "gid": info.st_gid,
        "mode": stat.S_IMODE(info.st_mode),
        "nlink": info.st_nlink,
    }


def _metadata_same(info, metadata):
    return (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode), info.st_nlink) == (
        metadata["uid"],
        metadata["gid"],
        metadata["mode"],
        metadata["nlink"],
    )


def _write_new(path, raw, *, mode, uid, gid):
    path = Path(path)
    temp = path.with_name("." + path.name + ".sensor-nginx-new")
    owned = False
    replaced = False
    temp_identity = None
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        owned = True
        temp_info = os.fstat(fd)
        temp_identity = (temp_info.st_dev, temp_info.st_ino)
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp, mode)
        os.chown(temp, uid, gid)
        os.replace(temp, path)
        replaced = True
        owned = False
        try:
            _fsync_parent(path)
        except InstallError as exc:
            exc.replaced = True
            raise
    except FileExistsError as exc:
        error = InstallError("TEMP_COLLISION")
        error.replaced = replaced
        raise error from exc
    except OSError as exc:
        try:
            current = os.lstat(path)
            if temp_identity is not None and (current.st_dev, current.st_ino) == temp_identity:
                replaced = True
        except OSError:
            pass
        error = InstallError("ATOMIC_REPLACE_FAILED")
        error.replaced = replaced
        raise error from exc
    finally:
        if owned and temp_identity is not None:
            try:
                current = os.lstat(temp)
                if (current.st_dev, current.st_ino) == temp_identity:
                    os.unlink(temp)
            except OSError:
                pass


def _fsync_parent(path):
    parent = Path(path).parent
    try:
        fd = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as exc:
        raise InstallError("PARENT_FSYNC_FAILED") from exc


def _create_backup(config, entries, candidate_sha):
    _verify_backup_scope(config)
    _trusted_parents(config.backup_dir, config)
    if config.backup_dir.exists() or config.backup_dir.is_symlink():
        _fail("BACKUP_ALREADY_EXISTS")
    try:
        os.mkdir(config.backup_dir, 0o700)
        os.chown(config.backup_dir, config.root_uid, config.root_gid)
        os.chmod(config.backup_dir, 0o700)
        _fsync_parent(config.backup_dir)
        files_dir = config.backup_dir / "files"
        os.mkdir(files_dir, 0o700)
        os.chown(files_dir, config.root_uid, config.root_gid)
        _fsync_parent(files_dir)
    except OSError as exc:
        raise InstallError("BACKUP_CREATE_FAILED") from exc
    metadata = {"host": config.host, "candidate_sha256": candidate_sha, "files": {}}
    for entry in entries:
        name = entry.spec.role + ".conf"
        destination = files_dir / name
        _write_new(destination, entry.before.raw, mode=0o600, uid=config.root_uid, gid=config.root_gid)
        metadata["files"][entry.spec.role] = {
            "target": str(entry.spec.path),
            "before_sha256": entry.before.sha256,
            "after_sha256": entry.after_sha256,
            "metadata": _metadata(entry.before.info),
        }
    state = json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode("utf-8")
    _write_new(
        config.backup_dir / "metadata.json", state, mode=0o600, uid=config.root_uid, gid=config.root_gid
    )


def _revalidate(entries, config, *, expected="before"):
    for entry in entries:
        snap = _read_regular(entry.spec.path, config)
        wanted = entry.before.sha256 if expected == "before" else entry.after_sha256
        if snap.sha256 != wanted or not _metadata_same(snap.info, _metadata(entry.before.info)):
            _fail("FOREIGN_TARGET_DRIFT")


def _replace_entry(entry, config, *, restoring=False):
    current = _read_regular(entry.spec.path, config)
    expected = entry.after_sha256 if restoring else entry.before.sha256
    if current.sha256 != expected or not _metadata_same(current.info, _metadata(entry.before.info)):
        _fail("FOREIGN_TARGET_DRIFT")
    raw = entry.before.raw if restoring else entry.after
    _write_new(
        entry.spec.path,
        raw,
        mode=stat.S_IMODE(entry.before.info.st_mode),
        uid=entry.before.info.st_uid,
        gid=entry.before.info.st_gid,
    )


def _rollback(config, entries, written):
    errors = []
    for entry in reversed(written):
        try:
            _replace_entry(entry, config, restoring=True)
        except InstallError as exc:
            errors.append(exc.code)
    if errors:
        return errors
    try:
        _nginx_test(config)
        _nginx_reload(config)
        _nginx_active(config)
    except InstallError as exc:
        errors.append(exc.code)
    return errors


def _safe_rollback(config, entries, written):
    try:
        return _rollback(config, entries, written)
    except Exception:
        return ["ROLLBACK_UNEXPECTED"]


def _summary(config, entries, candidate_sha, status):
    files = [
        {
            "role": entry.spec.role,
            "path": str(entry.spec.path),
            "before_sha256": entry.before.sha256,
            "after_sha256": entry.after_sha256,
        }
        for entry in entries
    ]
    result = {"status": status, "host": config.host, "files": files}
    if status != "DRY_RUN_READY":
        result["candidate_sha256"] = candidate_sha
    return result


def install(config, *, apply=False):
    _verify_platform(config)
    _verify_backup_scope(config)
    _check_lock(config)
    entries, candidate_sha = _plan(config)
    if not apply:
        return _summary(config, entries, candidate_sha, "DRY_RUN_READY")
    lock_fd = _open_lock(config)
    written = []
    backup_created = False
    try:
        entries, candidate_sha = _plan(config)
        _nginx_test(config)
        if all(entry.before.sha256 == entry.after_sha256 for entry in entries):
            return _summary(config, entries, candidate_sha, "ALREADY_APPLIED")
        _create_backup(config, entries, candidate_sha)
        backup_created = True
        _revalidate(entries, config)
        for entry in entries:
            if entry.before.sha256 == entry.after_sha256:
                continue
            try:
                _replace_entry(entry, config)
            except InstallError as exc:
                if exc.replaced:
                    written.append(entry)
                raise
            written.append(entry)
        _nginx_test(config)
        _nginx_reload(config)
        _nginx_active(config)
        result = _summary(config, entries, candidate_sha, "APPLIED")
        _write_new(
            config.backup_dir / "result.json",
            json.dumps(result, sort_keys=True).encode("utf-8"),
            mode=0o600,
            uid=config.root_uid,
            gid=config.root_gid,
        )
        return result
    except InstallError as exc:
        if written:
            rollback_errors = _safe_rollback(config, entries, written)
            status = "REQUIRES_ATTENTION" if rollback_errors else "ROLLED_BACK"
            result = {
                "status": status,
                "host": config.host,
                "reason": exc.code,
                "rollback_errors": rollback_errors,
                "backup": str(config.backup_dir),
            }
            if backup_created:
                try:
                    _write_new(
                        config.backup_dir / "result.json",
                        json.dumps(result, sort_keys=True).encode("utf-8"),
                        mode=0o600,
                        uid=config.root_uid,
                        gid=config.root_gid,
                    )
                except InstallError:
                    status = "REQUIRES_ATTENTION"
            raise InstallError(exc.code, status=status, rollback_errors=rollback_errors) from None
        raise
    except Exception as exc:
        if written:
            rollback_errors = _safe_rollback(config, entries, written)
            status = "REQUIRES_ATTENTION" if rollback_errors else "ROLLED_BACK"
            result = {
                "status": status,
                "host": config.host,
                "reason": "APPLY_UNEXPECTED",
                "rollback_errors": rollback_errors,
                "backup": str(config.backup_dir),
            }
            if backup_created:
                try:
                    _write_new(
                        config.backup_dir / "result.json",
                        json.dumps(result, sort_keys=True).encode("utf-8"),
                        mode=0o600,
                        uid=config.root_uid,
                        gid=config.root_gid,
                    )
                except InstallError:
                    status = "REQUIRES_ATTENTION"
            raise InstallError("APPLY_UNEXPECTED", status=status, rollback_errors=rollback_errors) from exc
        raise InstallError("APPLY_UNEXPECTED") from exc
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", choices=sorted(HOST_TARGETS), required=True)
    parser.add_argument(
        "--candidate-dir", "--candidate-stage", "--bundle-dir", dest="candidate_dir", type=Path, required=True
    )
    parser.add_argument("--candidate-sha256", "--bundle-sha256", dest="candidate_sha256", required=True)
    parser.add_argument("--nginx", default=NGINX)
    parser.add_argument("--backup", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    config = InstallConfig(
        host=args.host,
        candidate_dir=args.candidate_dir,
        candidate_sha256=args.candidate_sha256,
        nginx_binary=args.nginx,
        backup_dir=args.backup,
    )
    try:
        print(json.dumps(install(config, apply=args.apply), sort_keys=True))
        return 0
    except InstallError as exc:
        print(
            json.dumps(
                {"status": exc.status, "reason": exc.code, "rollback_errors": list(exc.rollback_errors)},
                sort_keys=True,
            )
        )
        return 3 if exc.status == "REQUIRES_ATTENTION" else 2


if __name__ == "__main__":
    sys.exit(main())
