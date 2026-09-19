# ruff: noqa: E501,SIM115
import argparse
import fcntl
import hashlib
import json
import os
import pwd
import stat
import subprocess
import sys
import tarfile
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path

ARCHIVE = Path("/data/releases/sensor-service-assets-3ace401.tar.gz")
ARCHIVE_SHA256 = "32268a83a81b7a9acf3af747998342a256124cffc3510b076396ba42f35321c3"
SYSTEMD_DIR = Path("/etc/systemd/system")
CONFIG_DIR = Path("/etc/huahai-sensor-config")
STATE_ROOT = Path("/var/lib/huahai-sensor-config")
RELEASE_LOCK = Path("/run/huahai-aquaculture-release.lock")
CA_FILE = Path("/etc/ssl/certs/ca-certificates.crt")
POSTGRES_CONTAINER = "huahai-iot-postgres-1"
ROOT_UID = 0
ROOT_GID = 0
MAX_ASSET_BYTES = 131072
ASSET_PREFIX = "deploy/sensor-config/"

ARCHIVE_FILES = frozenset(
    ASSET_PREFIX + name
    for name in [
        "README.md",
        "channel-worker.env.example",
        "control.env.example",
        "document-worker.env.example",
        "huahai-channel-worker.service",
        "huahai-config-dispatch.service",
        "huahai-config-download.service",
        "huahai-document-worker.service",
        "reviewed-migrations-5a2951c.json",
    ]
)
ARCHIVE_DIRS = frozenset({"deploy", "deploy/sensor-config"})
UNIT_NAMES = (
    "huahai-config-dispatch.service",
    "huahai-config-download.service",
    "huahai-channel-worker.service",
    "huahai-document-worker.service",
)
USER_NAMES = {
    "control": "huahai-config-control",
    "channel": "huahai-channel-worker",
    "document": "huahai-document-worker",
}


class RuntimeConfigError(RuntimeError):
    def __init__(self, code, *, status="BLOCKED", completed=()):
        super().__init__(code)
        self.code = code
        self.status = status
        self.completed = tuple(completed)


class Identity:
    def __init__(self, name, uid, gid):
        self.name, self.uid, self.gid = name, uid, gid


class RuntimeConfig:
    def __init__(
        self,
        *,
        archive=ARCHIVE,
        archive_sha256=ARCHIVE_SHA256,
        systemd_dir=SYSTEMD_DIR,
        config_dir=CONFIG_DIR,
        state_root=STATE_ROOT,
        lock_path=RELEASE_LOCK,
        ca_file=CA_FILE,
        postgres_container=POSTGRES_CONTAINER,
        strict_platform=True,
        strict_paths=True,
        root_uid=ROOT_UID,
        root_gid=ROOT_GID,
        trusted_root=None,
        enforce_user_identity_distinct=True,
        user_lookup=None,
        docker_inspector=None,
        systemctl_runner=None,
    ):
        self.archive, self.archive_sha256 = Path(archive), archive_sha256
        self.systemd_dir, self.config_dir = Path(systemd_dir), Path(config_dir)
        self.state_root, self.lock_path = Path(state_root), Path(lock_path)
        self.ca_file, self.postgres_container = Path(ca_file), postgres_container
        self.strict_platform, self.strict_paths = strict_platform, strict_paths
        self.root_uid, self.root_gid = root_uid, root_gid
        self.trusted_root = Path(trusted_root) if trusted_root is not None else None
        self.enforce_user_identity_distinct = enforce_user_identity_distinct
        self.user_lookup, self.docker_inspector = user_lookup, docker_inspector
        self.systemctl_runner = systemctl_runner


class Plan:
    def __init__(self, assets, users, control_env, channel_env, changes, config_dir_exists, key_dir_exists):
        self.assets = assets
        self.users = users
        self.control_env = control_env
        self.channel_env = channel_env
        self.changes = tuple(changes)
        self.config_dir_exists = config_dir_exists
        self.key_dir_exists = key_dir_exists


def _fail(code, *, status="BLOCKED", completed=()):
    raise RuntimeConfigError(code, status=status, completed=completed)


def _optional_lstat(path):
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise RuntimeConfigError("TARGET_UNREADABLE") from exc


def _trusted_parents(path, config, allowed=None):
    if not path.is_absolute():
        _fail("PATH_MUST_BE_ABSOLUTE")
    current = path.parent
    while True:
        info = _optional_lstat(current)
        if info is None or not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
            _fail("TARGET_PARENT_UNAVAILABLE")
        if config.strict_paths:
            owner = allowed.get(current) if allowed else None
            if owner is None and (
                info.st_uid != config.root_uid
                or info.st_gid != config.root_gid
                or stat.S_IMODE(info.st_mode) & 0o022
            ):
                _fail("UNTRUSTED_TARGET_PARENT")
            if owner is not None and (
                info.st_uid != owner.uid or info.st_gid != owner.gid or stat.S_IMODE(info.st_mode) != 0o700
            ):
                _fail("UNTRUSTED_TARGET_PARENT")
        if config.trusted_root is not None and current == config.trusted_root:
            return
        if current == current.parent:
            return
        current = current.parent


def _verify_platform(config):
    if not config.strict_platform:
        return
    if sys.platform != "linux":
        _fail("LINUX_REQUIRED")
    if not hasattr(os, "geteuid") or os.geteuid() != config.root_uid:
        _fail("ROOT_REQUIRED")


def _verify_regular(path, *, uid, gid, mode, code):
    info = _optional_lstat(path)
    if info is None or stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        _fail(code)
    if info.st_uid != uid or info.st_gid != gid or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != mode:
        _fail(code)
    return info


def _verify_directory(path, *, uid, gid, mode, code):
    info = _optional_lstat(path)
    if info is None:
        return False
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        _fail(code)
    if info.st_uid != uid or info.st_gid != gid or stat.S_IMODE(info.st_mode) != mode:
        _fail(code)
    return True


def _read_public(path, *, expected, mode, uid, gid):
    info = _optional_lstat(path)
    if info is None:
        return False
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        _fail("TARGET_MISMATCH")
    if info.st_uid != uid or info.st_gid != gid or stat.S_IMODE(info.st_mode) != mode:
        _fail("TARGET_MISMATCH")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
        try:
            opened = os.fstat(fd)
            raw = os.read(fd, len(expected) + 1)
        finally:
            os.close(fd)
    except OSError as exc:
        raise RuntimeConfigError("TARGET_UNREADABLE") from exc
    if opened.st_ino != info.st_ino or opened.st_dev != info.st_dev or raw != expected:
        _fail("TARGET_MISMATCH")
    return True


def _resolve_users(config):
    lookup = config.user_lookup or pwd.getpwnam
    result = {}
    for role, name in USER_NAMES.items():
        try:
            record = lookup(name)
        except (KeyError, LookupError) as exc:
            raise RuntimeConfigError("SERVICE_USER_MISSING") from exc
        except Exception as exc:
            raise RuntimeConfigError("SERVICE_USER_LOOKUP_FAILED") from exc
        uid, gid = getattr(record, "pw_uid", None), getattr(record, "pw_gid", None)
        if (
            getattr(record, "pw_name", name) != name
            or type(uid) is not int
            or type(gid) is not int
            or uid <= 0
            or gid <= 0
        ):
            _fail("SERVICE_USER_INVALID")
        result[role] = Identity(name, uid, gid)
    if config.enforce_user_identity_distinct and len({identity.uid for identity in result.values()}) != len(
        result
    ):
        _fail("SERVICE_USER_IDENTITY_COLLISION")
    return result


def _check_lock(path, config):
    _trusted_parents(path, config)
    info = _optional_lstat(path)
    if info is None:
        return
    if (
        stat.S_ISLNK(info.st_mode)
        or not stat.S_ISREG(info.st_mode)
        or info.st_uid != config.root_uid
        or info.st_gid != config.root_gid
        or info.st_nlink != 1
        or stat.S_IMODE(info.st_mode) != 0o600
    ):
        _fail("UNSAFE_RELEASE_LOCK")


def _open_lock(config, *, create):
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    if create:
        flags |= os.O_CREAT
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
            raise RuntimeConfigError("RELEASE_LOCK_BUSY") from exc
        return fd
    except RuntimeConfigError:
        raise
    except FileNotFoundError as exc:
        raise RuntimeConfigError("RELEASE_LOCK_MISSING") from exc
    except OSError as exc:
        raise RuntimeConfigError("RELEASE_LOCK_UNAVAILABLE") from exc


def _hash_file(path, config):
    _trusted_parents(path, config)
    info = _optional_lstat(path)
    if info is None:
        _fail("ARCHIVE_UNSAFE")
    _verify_regular(
        path, uid=config.root_uid, gid=config.root_gid, mode=stat.S_IMODE(info.st_mode), code="ARCHIVE_UNSAFE"
    )
    if config.strict_paths and stat.S_IMODE(info.st_mode) & 0o022:
        _fail("ARCHIVE_UNSAFE")
    if info.st_size > 16777216:
        _fail("ARCHIVE_TOO_LARGE")
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
    except OSError as exc:
        raise RuntimeConfigError("ARCHIVE_UNREADABLE") from exc
    return digest.hexdigest()


def _load_assets(config):
    if len(config.archive_sha256) != 64 or any(c not in "0123456789abcdef" for c in config.archive_sha256):
        _fail("ARCHIVE_HASH_INVALID")
    if _hash_file(config.archive, config) != config.archive_sha256:
        _fail("ARCHIVE_HASH_MISMATCH")
    try:
        archive = tarfile.open(config.archive, mode="r:gz")
    except (OSError, tarfile.TarError) as exc:
        raise RuntimeConfigError("ARCHIVE_INVALID") from exc
    try:
        members = archive.getmembers()
        names = [member.name for member in members]
        if len(names) != len(set(names)) or set(names) != ARCHIVE_FILES | ARCHIVE_DIRS:
            _fail("ARCHIVE_MEMBER_SET_INVALID")
        files = {}
        for member in members:
            if member.name in ARCHIVE_DIRS:
                if not member.isdir():
                    _fail("ARCHIVE_MEMBER_TYPE_INVALID")
                continue
            if member.name not in ARCHIVE_FILES or not member.isfile() or member.size > MAX_ASSET_BYTES:
                _fail("ARCHIVE_MEMBER_TYPE_INVALID")
            stream = archive.extractfile(member)
            if stream is None:
                _fail("ARCHIVE_MEMBER_UNREADABLE")
            raw = stream.read(member.size + 1)
            if len(raw) != member.size:
                _fail("ARCHIVE_MEMBER_UNREADABLE")
            files[member.name] = raw
        if set(files) != ARCHIVE_FILES:
            _fail("ARCHIVE_MEMBER_SET_INVALID")
        return files
    except RuntimeConfigError:
        raise
    except (OSError, tarfile.TarError) as exc:
        raise RuntimeConfigError("ARCHIVE_INVALID") from exc
    finally:
        archive.close()


def _envs():
    control = (
        b"HUAI_SENSOR_CONFIG_ENABLED=true\n"
        b'HUAI_CONFIG_POSTGRES_DSN="host=127.0.0.1 port=5432 dbname=huahai_iot user=huahai_sensor_control_login"\n'
        b"HUAI_CONFIG_POSTGRES_PASSWORD_FILE=/var/lib/huahai-sensor-config/control/postgres.password\n"
        b"HUAI_CONTROL_KEY_DIRECTORY=/var/lib/huahai-sensor-config/control/keys\n"
        b"HUAI_MQTT_HOST=iot-admin.huahainongke.com\n"
        b"HUAI_MQTT_CA_FILE=/etc/ssl/certs/ca-certificates.crt\n"
        b"HUAI_SENSOR_CONTROL_MQTT_PASSWORD_FILE=/var/lib/huahai-sensor-config/control/mqtt.password\n"
    )
    channel = (
        b"HUAI_SENSOR_CONFIG_ENABLED=true\n"
        b"HUAI_ENV=production\n"
        b"HUAI_ALLOW_TEST_SOURCE=false\n"
        b"HUAI_DEMO_GENERATOR_ENABLED=false\n"
        b"HUAI_STORAGE_BACKEND=database\n"
        b'HUAI_POSTGRES_DSN="host=127.0.0.1 port=5432 dbname=huahai_iot user=huahai_sensor_channel_login"\n'
        b"HUAI_POSTGRES_PASSWORD_FILE=/var/lib/huahai-sensor-config/channel/postgres.password\n"
        b"HUAI_TDENGINE_URL=http://127.0.0.1:6041\n"
        b"HUAI_TDENGINE_DATABASE=huahai_telemetry\n"
        b"HUAI_TDENGINE_USERNAME=huahai_sensor_writer\n"
        b"HUAI_TDENGINE_PASSWORD_FILE=/var/lib/huahai-sensor-config/channel/tdengine.password\n"
    )
    return control, channel


def _inspect_port(config):
    if config.docker_inspector is not None:
        try:
            try:
                return config.docker_inspector(config.postgres_container)
            except TypeError:
                return config.docker_inspector()
        except RuntimeConfigError:
            raise
        except Exception as exc:
            raise RuntimeConfigError("DB_PORT_INSPECT_FAILED") from exc
    try:
        result = subprocess.run(
            ["docker", "inspect", "--format", "{{json .NetworkSettings.Ports}}", config.postgres_container],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeConfigError("DB_PORT_INSPECT_FAILED") from exc
    if result.returncode != 0:
        _fail("DB_PORT_INSPECT_FAILED")
    return result.stdout


def _verify_db_port(config):
    value = _inspect_port(config)
    if hasattr(value, "stdout"):
        if getattr(value, "returncode", 1) != 0:
            _fail("DB_PORT_INSPECT_FAILED")
        value = value.stdout
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RuntimeConfigError("DB_PORT_METADATA_INVALID") from exc
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise RuntimeConfigError("DB_PORT_METADATA_INVALID") from exc
    if isinstance(value, Mapping) and "NetworkSettings" in value:
        value = value["NetworkSettings"]
    if isinstance(value, Mapping) and "Ports" in value:
        value = value["Ports"]
    mappings = value.get("5432/tcp") if isinstance(value, Mapping) else None
    if not isinstance(mappings, list):
        _fail("DB_PORT_MAPPING_INVALID")
    if len(mappings) != 1 or not (
        isinstance(mappings[0], Mapping)
        and str(mappings[0].get("HostIp", "")) == "127.0.0.1"
        and str(mappings[0].get("HostPort", "")) == "5432"
    ):
        _fail("DB_PORT_MAPPING_INVALID")


def _verify_secret(path, identity, mode, config):
    _trusted_parents(path, config, {path.parent: identity})
    _verify_regular(path, uid=identity.uid, gid=identity.gid, mode=mode, code="SECRET_FILE_UNSAFE")


def _check_key_dir(path, control, config):
    if _optional_lstat(path) is not None:
        _trusted_parents(path, config, {path.parent: control})
    exists = _verify_directory(
        path, uid=control.uid, gid=control.gid, mode=0o700, code="KEY_DIRECTORY_UNSAFE"
    )
    return exists


def _check_document_env(path, config):
    if _optional_lstat(path) is not None:
        _trusted_parents(path, config)
        _fail("DOCUMENT_ENV_MUST_BE_ABSENT")


def preflight(config):
    _verify_platform(config)
    users = _resolve_users(config)
    assets = _load_assets(config)
    _verify_db_port(config)
    _trusted_parents(config.ca_file, config)
    ca_info = _optional_lstat(config.ca_file)
    if ca_info is None:
        _fail("CA_FILE_UNSAFE")
    _verify_regular(
        config.ca_file,
        uid=config.root_uid,
        gid=config.root_gid,
        mode=stat.S_IMODE(ca_info.st_mode),
        code="CA_FILE_UNSAFE",
    )
    if config.strict_paths and stat.S_IMODE(ca_info.st_mode) & 0o022:
        _fail("CA_FILE_UNSAFE")
    _check_lock(config.lock_path, config)
    _trusted_parents(config.systemd_dir / UNIT_NAMES[0], config)
    if not _verify_directory(
        config.systemd_dir,
        uid=config.root_uid,
        gid=config.root_gid,
        mode=0o755,
        code="SYSTEMD_DIRECTORY_UNSAFE",
    ):
        _fail("SYSTEMD_DIRECTORY_MISSING")
    _trusted_parents(config.state_root, config)
    if not _verify_directory(
        config.state_root, uid=config.root_uid, gid=config.root_gid, mode=0o755, code="STATE_ROOT_UNSAFE"
    ):
        _fail("STATE_ROOT_MISSING")
    control_dir = config.state_root / "control"
    channel_dir = config.state_root / "channel"
    if not _verify_directory(
        control_dir,
        uid=users["control"].uid,
        gid=users["control"].gid,
        mode=0o700,
        code="CONTROL_DIRECTORY_UNSAFE",
    ):
        _fail("CONTROL_DIRECTORY_MISSING")
    if not _verify_directory(
        channel_dir,
        uid=users["channel"].uid,
        gid=users["channel"].gid,
        mode=0o700,
        code="CHANNEL_DIRECTORY_UNSAFE",
    ):
        _fail("CHANNEL_DIRECTORY_MISSING")
    _verify_secret(control_dir / "postgres.password", users["control"], 0o600, config)
    _verify_secret(control_dir / "mqtt.password", users["control"], 0o600, config)
    _verify_secret(channel_dir / "postgres.password", users["channel"], 0o600, config)
    _verify_secret(channel_dir / "tdengine.password", users["channel"], 0o400, config)
    control_env, channel_env = _envs()
    _trusted_parents(config.config_dir, config)
    config_exists = _verify_directory(
        config.config_dir,
        uid=config.root_uid,
        gid=config.root_gid,
        mode=0o700,
        code="CONFIG_DIRECTORY_UNSAFE",
    )
    key_dir = config.state_root / "control" / "keys"
    key_exists = _check_key_dir(key_dir, users["control"], config)
    _check_document_env(config.config_dir / "document-worker.env", config)
    changes = []
    if not config_exists:
        changes.append(str(config.config_dir))
    if not key_exists:
        changes.append(str(key_dir))
    if not _read_public(
        config.config_dir / "control.env",
        expected=control_env,
        mode=0o600,
        uid=config.root_uid,
        gid=config.root_gid,
    ):
        changes.append("control.env")
    if not _read_public(
        config.config_dir / "channel-worker.env",
        expected=channel_env,
        mode=0o600,
        uid=config.root_uid,
        gid=config.root_gid,
    ):
        changes.append("channel-worker.env")
    for name in UNIT_NAMES:
        target = config.systemd_dir / name
        source = ASSET_PREFIX + name
        if not _read_public(
            target, expected=assets[source], mode=0o644, uid=config.root_uid, gid=config.root_gid
        ):
            changes.append(name)
    return Plan(assets, users, control_env, channel_env, tuple(changes), config_exists, key_exists)


def _fsync_parent(path):
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
        os.fsync(fd)
    except OSError as exc:
        raise RuntimeConfigError("DIRECTORY_FSYNC_FAILED") from exc
    finally:
        if fd is not None:
            os.close(fd)


def _mkdir(path, *, uid, gid, mode):
    try:
        os.mkdir(path, mode)
    except FileExistsError as exc:
        raise RuntimeConfigError("TARGET_RACE") from exc
    except OSError as exc:
        raise RuntimeConfigError("DIRECTORY_CREATE_FAILED") from exc
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
        os.fchown(fd, uid, gid)
        os.fchmod(fd, mode)
        os.fsync(fd)
    except OSError as exc:
        raise RuntimeConfigError("DIRECTORY_HARDEN_FAILED") from exc
    finally:
        if fd is not None:
            os.close(fd)
    _fsync_parent(path.parent)


def _write_new(path, raw, *, uid, gid, mode):
    fd = None
    try:
        fd = os.open(
            path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
            mode,
        )
        os.fchown(fd, uid, gid)
        os.fchmod(fd, mode)
        view = memoryview(raw)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("write made no progress")
            view = view[written:]
        os.fsync(fd)
    except FileExistsError as exc:
        raise RuntimeConfigError("TARGET_RACE") from exc
    except OSError as exc:
        raise RuntimeConfigError("FILE_WRITE_FAILED") from exc
    finally:
        if fd is not None:
            os.close(fd)
    _fsync_parent(path.parent)


def _systemctl(runner, argv):
    try:
        try:
            return int(runner(argv, 30))
        except TypeError:
            return int(runner(argv))
    except Exception:
        return 125


def apply_plan(config, plan):
    completed = []
    attempted = False
    try:
        if not plan.config_dir_exists:
            attempted = True
            _mkdir(config.config_dir, uid=config.root_uid, gid=config.root_gid, mode=0o700)
            completed.append(str(config.config_dir))
        if not plan.key_dir_exists:
            attempted = True
            key_dir = config.state_root / "control" / "keys"
            _mkdir(key_dir, uid=plan.users["control"].uid, gid=plan.users["control"].gid, mode=0o700)
            completed.append(str(key_dir))
        for name, raw in (
            ("control.env", plan.control_env),
            ("channel-worker.env", plan.channel_env),
        ):
            target = config.config_dir / name
            if name in plan.changes:
                attempted = True
                _write_new(target, raw, uid=config.root_uid, gid=config.root_gid, mode=0o600)
                completed.append(name)
        for name in UNIT_NAMES:
            if name in plan.changes:
                attempted = True
                _write_new(
                    config.systemd_dir / name,
                    plan.assets[ASSET_PREFIX + name],
                    uid=config.root_uid,
                    gid=config.root_gid,
                    mode=0o644,
                )
                completed.append(name)
    except RuntimeConfigError as exc:
        if attempted:
            raise RuntimeConfigError("PARTIAL_APPLY", status="PARTIAL_APPLY", completed=completed) from exc
        raise
    except Exception as exc:
        if attempted:
            raise RuntimeConfigError("PARTIAL_APPLY", status="PARTIAL_APPLY", completed=completed) from exc
        raise RuntimeConfigError("APPLY_FAILED") from exc
    if not attempted:
        runner = config.systemctl_runner or _default_systemctl
        if _systemctl(runner, ["systemctl", "daemon-reload"]) != 0:
            raise RuntimeConfigError("DAEMON_RELOAD_FAILED", status="PARTIAL_APPLY", completed=completed)
        return {"status": "ALREADY_CONFIGURED", "changes": (), "daemon_reloaded": True}
    runner = config.systemctl_runner or _default_systemctl
    if _systemctl(runner, ["systemctl", "daemon-reload"]) != 0:
        raise RuntimeConfigError("DAEMON_RELOAD_FAILED", status="PARTIAL_APPLY", completed=completed)
    return {"status": "APPLIED", "changes": tuple(completed), "daemon_reloaded": True}


def _default_systemctl(argv, timeout=30):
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


@contextmanager
def _held_lock(config, *, create):
    fd = _open_lock(config, create=create)
    try:
        yield
    finally:
        os.close(fd)


def configure(config=None, *, apply=False):
    config = config or RuntimeConfig()
    _verify_platform(config)
    _check_lock(config.lock_path, config)
    if not apply:
        plan = preflight(config)
        return {"status": "DRY_RUN_READY", "changes": plan.changes}
    with _held_lock(config, create=apply):
        plan = preflight(config)
        return apply_plan(config, plan)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = configure(apply=args.apply)
    except RuntimeConfigError as exc:
        print(f"status={exc.status}")
        print(f"reason={exc.code}")
        if exc.completed:
            print("completed=" + ",".join(exc.completed))
        return 3 if exc.status == "PARTIAL_APPLY" else 2
    except Exception:
        print("status=BLOCKED")
        print("reason=UNEXPECTED_FAILURE")
        return 2
    print("status=" + str(result["status"]))
    changes = result.get("changes", ())
    print("changes=" + ",".join(str(item) for item in changes))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
