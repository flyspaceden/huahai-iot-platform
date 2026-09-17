#!/usr/bin/env python3
"""Create the isolated sensor service identities and their private secrets.

The default invocation is a read-only preflight.  ``--apply`` is the only
mutation switch and is intended for a reviewed Linux ECS command run as root.
This helper deliberately does not connect to PostgreSQL or MQTT, alter an
existing identity, install a unit, or start a service.  A failed apply keeps
all files and accounts already created so the operator can inspect the exact
partial state; it never deletes or retries automatically.
"""

from __future__ import annotations

import argparse
import fcntl
import grp
import json
import os
import pwd
import secrets
import stat
import subprocess
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

STATE_ROOT = Path("/var/lib/huahai-sensor-config")
RELEASE_LOCK = Path("/run/huahai-aquaculture-release.lock")
USERADD_BINARY = Path("/usr/sbin/useradd")
NOLOGIN_SHELL = Path("/usr/sbin/nologin")
ROOT_UID = 0
ROOT_GID = 0
ROOT_MODE = 0o755
PRIVATE_MODE = 0o700
SECRET_MODE = 0o600
TOKEN_BYTES = 48

SERVICE_USERS = (
    ("control", "huahai-config-control"),
    ("channel", "huahai-channel-worker"),
    ("document", "huahai-document-worker"),
)
RELEASE_NAME = "release"


@dataclass(frozen=True, slots=True)
class SecretTarget:
    directory: str
    filename: str
    uid: int
    gid: int


@dataclass(frozen=True, slots=True)
class ServiceIdentity:
    name: str
    username: str
    uid: int
    gid: int


class BootstrapError(RuntimeError):
    """Only a fixed, non-secret reason code leaves the helper."""

    def __init__(self, code: str, *, completed: Iterable[str] = ()) -> None:
        super().__init__(code)
        self.code = code
        self.completed = tuple(completed)


def _useradd(argv: Sequence[str]) -> None:
    """Run the one fixed account-creation command without exposing output."""

    try:
        result = subprocess.run(
            list(argv),
            check=False,
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BootstrapError("USERADD_FAILED") from exc
    if result.returncode != 0:
        raise BootstrapError("USERADD_FAILED")


def _verify_executable(path: Path) -> None:
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise BootstrapError("ACCOUNT_TOOL_UNAVAILABLE") from exc
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != ROOT_UID
        or stat.S_IMODE(info.st_mode) & 0o022
        or not info.st_mode & stat.S_IXUSR
    ):
        raise BootstrapError("ACCOUNT_TOOL_UNAVAILABLE")


def _acquire_release_lock() -> int:
    descriptor = None
    locked = False
    try:
        descriptor = os.open(
            RELEASE_LOCK,
            os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != ROOT_UID
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) & 0o077
        ):
            raise BootstrapError("UNSAFE_RELEASE_LOCK")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise BootstrapError("RELEASE_LOCK_BUSY") from exc
        locked = True
        return descriptor
    except BootstrapError:
        raise
    except OSError as exc:
        raise BootstrapError("RELEASE_LOCK_UNAVAILABLE") from exc
    except Exception as exc:  # pragma: no cover - defensive around platform flock
        raise BootstrapError("RELEASE_LOCK_UNAVAILABLE") from exc
    finally:
        if descriptor is not None and not locked:
            os.close(descriptor)


def _lstat(path: Path) -> os.stat_result:
    try:
        return os.lstat(path)
    except OSError as exc:
        raise BootstrapError("TARGET_PARENT_UNAVAILABLE") from exc


def _ensure_parent(path: Path, *, strict_root: bool) -> None:
    """Reject a missing/symlink/writable parent before the first mutation."""

    parent = path.parent
    info = _lstat(parent)
    if not stat.S_ISDIR(info.st_mode) or parent.is_symlink():
        raise BootstrapError("TARGET_PARENT_UNAVAILABLE")
    if strict_root:
        current = parent
        while True:
            info = _lstat(current)
            if (
                not stat.S_ISDIR(info.st_mode)
                or current.is_symlink()
                or info.st_uid != ROOT_UID
                or stat.S_IMODE(info.st_mode) & 0o022
            ):
                raise BootstrapError("UNTRUSTED_TARGET_PARENT")
            if current == Path("/"):
                break
            current = current.parent


def _lookup_absent(
    lookup: Callable[[str], Any],
    name: str,
    *,
    reason: str,
) -> None:
    try:
        value = lookup(name)
    except (KeyError, LookupError):
        return
    except Exception as exc:  # pragma: no cover - defensive around NSS
        raise BootstrapError("IDENTITY_LOOKUP_FAILED") from exc
    if value is not None:
        raise BootstrapError(reason)


def _identity_after_useradd(
    name: str,
    username: str,
    *,
    user_lookup: Callable[[str], Any],
    group_lookup: Callable[[str], Any],
    completed: Sequence[str],
) -> ServiceIdentity:
    try:
        user = user_lookup(username)
        group = group_lookup(username)
    except Exception as exc:
        raise BootstrapError("ACCOUNT_CREATE_NOT_VERIFIED", completed=completed) from exc
    uid = getattr(user, "pw_uid", None)
    primary_gid = getattr(user, "pw_gid", None)
    gid = getattr(group, "gr_gid", None)
    if (
        getattr(user, "pw_name", username) != username
        or getattr(user, "pw_dir", None) != "/nonexistent"
        or getattr(user, "pw_shell", None) != "/usr/sbin/nologin"
        or getattr(group, "gr_name", username) != username
        or type(uid) is not int
        or type(primary_gid) is not int
        or type(gid) is not int
        or uid <= 0
        or gid <= 0
        or primary_gid != gid
    ):
        raise BootstrapError("ACCOUNT_CREATE_NOT_VERIFIED", completed=completed)
    return ServiceIdentity(name, username, uid, gid)


def _mkdir_owned(
    path: Path,
    *,
    mode: int,
    uid: int,
    gid: int,
    open_fn: Callable[..., int],
    fchmod_fn: Callable[[int, int], None],
    fchown_fn: Callable[[int, int, int], None],
    fsync_fn: Callable[[int], None],
    close_fn: Callable[[int], None],
) -> None:
    try:
        os.mkdir(path, mode)
    except OSError as exc:
        raise BootstrapError("DIRECTORY_CREATE_FAILED") from exc
    descriptor = None
    try:
        descriptor = open_fn(
            path,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
        )
        fchown_fn(descriptor, uid, gid)
        fchmod_fn(descriptor, mode)
        fsync_fn(descriptor)
    except OSError as exc:
        raise BootstrapError("DIRECTORY_HARDEN_FAILED") from exc
    finally:
        if descriptor is not None:
            close_fn(descriptor)


def _write_secret(
    path: Path,
    value: str,
    *,
    uid: int,
    gid: int,
    open_fn: Callable[..., int],
    fchmod_fn: Callable[[int, int], None],
    fchown_fn: Callable[[int, int, int], None],
    write_fn: Callable[[int, bytes], int],
    fsync_fn: Callable[[int], None],
    close_fn: Callable[[int], None],
) -> None:
    raw = value.encode("ascii")
    descriptor = None
    try:
        descriptor = open_fn(
            path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
            SECRET_MODE,
        )
        fchown_fn(descriptor, uid, gid)
        fchmod_fn(descriptor, SECRET_MODE)
        written = 0
        while written < len(raw):
            count = write_fn(descriptor, raw[written:])
            if count <= 0:
                raise OSError("secret write made no progress")
            written += count
        fsync_fn(descriptor)
    except OSError as exc:
        raise BootstrapError("SECRET_WRITE_FAILED") from exc
    finally:
        if descriptor is not None:
            close_fn(descriptor)


def _new_token(token_factory: Callable[[int], str]) -> str:
    try:
        value = token_factory(TOKEN_BYTES)
        raw = value.encode("ascii")
    except (AttributeError, UnicodeError, TypeError, ValueError) as exc:
        raise BootstrapError("GENERATED_SECRET_INVALID") from exc
    if not 43 <= len(value) <= 256 or any(byte < 33 or byte > 126 for byte in raw):
        raise BootstrapError("GENERATED_SECRET_INVALID")
    return value


def bootstrap_service_accounts(
    *,
    apply: bool = False,
    root: Path = STATE_ROOT,
    runner: Callable[[Sequence[str]], Any] = _useradd,
    user_lookup: Callable[[str], Any] = pwd.getpwnam,
    group_lookup: Callable[[str], Any] = grp.getgrnam,
    token_factory: Callable[[int], str] = secrets.token_urlsafe,
    executable_check: Callable[[Path], None] = _verify_executable,
    platform: str = sys.platform,
    euid: int | None = None,
    open_fn: Callable[..., int] = os.open,
    fchmod_fn: Callable[[int, int], None] = os.fchmod,
    fchown_fn: Callable[[int, int, int], None] = os.fchown,
    write_fn: Callable[[int, bytes], int] = os.write,
    fsync_fn: Callable[[int], None] = os.fsync,
    close_fn: Callable[[int], None] = os.close,
) -> dict[str, Any]:
    """Preflight or create the fixed sensor service account layout.

    ``root`` and the system-call hooks exist for isolated tests only; the CLI
    never exposes a path override.  The production root is checked for a
    trusted root-owned parent chain before any account or file mutation.
    """

    root = Path(root)
    if not root.is_absolute() or root.name != STATE_ROOT.name:
        raise BootstrapError("FIXED_STATE_ROOT_REQUIRED")
    if euid is None:
        euid = os.geteuid()
    if apply and (platform != "linux" or euid != ROOT_UID):
        raise BootstrapError("LINUX_ROOT_REQUIRED")
    strict_root = root == STATE_ROOT
    _ensure_parent(root, strict_root=strict_root)
    if os.path.lexists(root):
        raise BootstrapError("TARGET_STATE_ROOT_EXISTS")

    for _, username in SERVICE_USERS:
        _lookup_absent(user_lookup, username, reason="TARGET_ACCOUNT_EXISTS")
        _lookup_absent(group_lookup, username, reason="TARGET_GROUP_EXISTS")

    targets_preview = [str(root / name) for name, _ in SERVICE_USERS] + [str(root / RELEASE_NAME)]
    secret_preview = [
        str(root / "control" / "postgres.password"),
        str(root / "control" / "mqtt.password"),
        str(root / "channel" / "postgres.password"),
        str(root / "document" / "postgres.password"),
        str(root / "release" / "postgres.password"),
    ]
    if not apply:
        return {
            "status": "READY_NOT_APPLIED",
            "users": [username for _, username in SERVICE_USERS],
            "directories": targets_preview,
            "secret_files": len(secret_preview),
            "services_started": False,
        }

    try:
        executable_check(USERADD_BINARY)
        executable_check(NOLOGIN_SHELL)
    except BootstrapError:
        raise
    except Exception as exc:
        raise BootstrapError("ACCOUNT_TOOL_UNAVAILABLE") from exc
    completed: list[str] = []
    identities: dict[str, ServiceIdentity] = {}
    useradd_prefix = (
        str(USERADD_BINARY),
        "--system",
        "--user-group",
        "--no-create-home",
        "--home-dir",
        "/nonexistent",
        "--shell",
        str(NOLOGIN_SHELL),
    )
    for name, username in SERVICE_USERS:
        try:
            result = runner((*useradd_prefix, username))
            if getattr(result, "returncode", 0):
                raise BootstrapError("USERADD_FAILED", completed=completed)
        except BootstrapError as exc:
            if exc.completed:
                raise
            raise BootstrapError(exc.code, completed=completed) from exc
        except Exception as exc:
            raise BootstrapError("USERADD_FAILED", completed=completed) from exc
        completed.append("user:" + username)
        identities[name] = _identity_after_useradd(
            name,
            username,
            user_lookup=user_lookup,
            group_lookup=group_lookup,
            completed=completed,
        )

    old_umask = os.umask(0o077)
    try:
        try:
            _mkdir_owned(
                root,
                mode=ROOT_MODE,
                uid=ROOT_UID,
                gid=ROOT_GID,
                open_fn=open_fn,
                fchmod_fn=fchmod_fn,
                fchown_fn=fchown_fn,
                fsync_fn=fsync_fn,
                close_fn=close_fn,
            )
            completed.append("directory:" + str(root))
            for name, _ in SERVICE_USERS:
                identity = identities[name]
                _mkdir_owned(
                    root / name,
                    mode=PRIVATE_MODE,
                    uid=identity.uid,
                    gid=identity.gid,
                    open_fn=open_fn,
                    fchmod_fn=fchmod_fn,
                    fchown_fn=fchown_fn,
                    fsync_fn=fsync_fn,
                    close_fn=close_fn,
                )
                completed.append("directory:" + str(root / name))
            _mkdir_owned(
                root / RELEASE_NAME,
                mode=PRIVATE_MODE,
                uid=ROOT_UID,
                gid=ROOT_GID,
                open_fn=open_fn,
                fchmod_fn=fchmod_fn,
                fchown_fn=fchown_fn,
                fsync_fn=fsync_fn,
                close_fn=close_fn,
            )
            completed.append("directory:" + str(root / RELEASE_NAME))
        except BootstrapError as exc:
            raise BootstrapError(exc.code, completed=completed) from exc

        secret_targets = (
            SecretTarget(
                "control", "postgres.password", identities["control"].uid, identities["control"].gid
            ),
            SecretTarget("control", "mqtt.password", identities["control"].uid, identities["control"].gid),
            SecretTarget(
                "channel", "postgres.password", identities["channel"].uid, identities["channel"].gid
            ),
            SecretTarget(
                "document", "postgres.password", identities["document"].uid, identities["document"].gid
            ),
            SecretTarget("release", "postgres.password", ROOT_UID, ROOT_GID),
        )
        generated: set[str] = set()
        for target in secret_targets:
            value = _new_token(token_factory)
            if value in generated:
                raise BootstrapError("GENERATED_SECRET_DUPLICATE", completed=completed)
            generated.add(value)
            try:
                _write_secret(
                    root / target.directory / target.filename,
                    value,
                    uid=target.uid,
                    gid=target.gid,
                    open_fn=open_fn,
                    fchmod_fn=fchmod_fn,
                    fchown_fn=fchown_fn,
                    write_fn=write_fn,
                    fsync_fn=fsync_fn,
                    close_fn=close_fn,
                )
            except BootstrapError as exc:
                raise BootstrapError(exc.code, completed=completed) from exc
            completed.append("secret:" + target.directory + "/" + target.filename)
    finally:
        os.umask(old_umask)

    return {
        "status": "CONFIGURED_NOT_STARTED",
        "users": [username for _, username in SERVICE_USERS],
        "directories": targets_preview,
        "secret_files": len(secret_targets),
        "services_started": False,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="perform the explicit account/file creation")
    args = parser.parse_args(argv)
    lock = None
    try:
        if args.apply:
            lock = _acquire_release_lock()
        result = bootstrap_service_accounts(apply=args.apply)
    except BootstrapError as exc:
        result = {
            "status": "PARTIAL_FAILED" if exc.completed else "FAILED",
            "reason": exc.code,
        }
        if exc.completed:
            result["completed"] = list(exc.completed)
        print(json.dumps(result, separators=(",", ":")))
        return 1
    except Exception:
        print(json.dumps({"status": "FAILED", "reason": "SERVICE_ACCOUNT_PREFLIGHT_OR_APPLY_FAILED"}))
        return 1
    finally:
        if lock is not None:
            os.close(lock)
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
