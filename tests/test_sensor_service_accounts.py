from __future__ import annotations

import importlib.util
import os
import secrets
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "bootstrap_sensor_service_accounts",
    ROOT / "scripts" / "bootstrap_sensor_service_accounts.py",
)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


def _fixture():
    users = {}
    groups = {}
    calls = []
    numbers = {
        "huahai-config-control": 1201,
        "huahai-channel-worker": 1202,
        "huahai-document-worker": 1203,
    }

    def user_lookup(name):
        if name not in users:
            raise KeyError(name)
        return users[name]

    def group_lookup(name):
        if name not in groups:
            raise KeyError(name)
        return groups[name]

    def runner(argv):
        calls.append(tuple(argv))
        username = argv[-1]
        uid = numbers[username]
        users[username] = SimpleNamespace(
            pw_name=username,
            pw_uid=uid,
            pw_gid=uid,
            pw_dir="/nonexistent",
            pw_shell="/usr/sbin/nologin",
        )
        groups[username] = SimpleNamespace(gr_name=username, gr_gid=uid)
        return SimpleNamespace(returncode=0)

    return users, groups, calls, user_lookup, group_lookup, runner


def _tool_check(_path):
    return None


def _hooks(chown_calls):
    def fchown(_fd, uid, gid):
        chown_calls.append((uid, gid))

    return {
        "fchmod_fn": os.fchmod,
        "fchown_fn": fchown,
        "write_fn": os.write,
        "fsync_fn": os.fsync,
        "close_fn": os.close,
    }


def test_default_is_strict_read_only_preflight(tmp_path):
    root = tmp_path / "huahai-sensor-config"
    _, _, calls, user_lookup, group_lookup, runner = _fixture()

    result = MODULE.bootstrap_service_accounts(
        root=root,
        user_lookup=user_lookup,
        group_lookup=group_lookup,
        runner=runner,
        platform="linux",
        euid=0,
    )

    assert result == {
        "status": "READY_NOT_APPLIED",
        "users": [
            "huahai-config-control",
            "huahai-channel-worker",
            "huahai-document-worker",
        ],
        "directories": [
            str(root / "control"),
            str(root / "channel"),
            str(root / "document"),
            str(root / "release"),
        ],
        "secret_files": 5,
        "services_started": False,
    }
    assert calls == []
    assert not root.exists()


def test_apply_uses_exact_useradd_and_secure_layout(tmp_path):
    root = tmp_path / "huahai-sensor-config"
    _, _, calls, user_lookup, group_lookup, runner = _fixture()
    chown_calls = []
    token_sizes = []

    def token_factory(size):
        token_sizes.append(size)
        return secrets.token_urlsafe(size)

    result = MODULE.bootstrap_service_accounts(
        apply=True,
        root=root,
        user_lookup=user_lookup,
        group_lookup=group_lookup,
        runner=runner,
        token_factory=token_factory,
        executable_check=_tool_check,
        platform="linux",
        euid=0,
        **_hooks(chown_calls),
    )

    assert result["status"] == "CONFIGURED_NOT_STARTED"
    assert result["secret_files"] == 5
    assert result["services_started"] is False
    assert calls == [
        (
            "/usr/sbin/useradd",
            "--system",
            "--user-group",
            "--no-create-home",
            "--home-dir",
            "/nonexistent",
            "--shell",
            "/usr/sbin/nologin",
            username,
        )
        for username in (
            "huahai-config-control",
            "huahai-channel-worker",
            "huahai-document-worker",
        )
    ]
    assert token_sizes == [48] * 5

    assert root.stat().st_mode & 0o777 == 0o755
    for name in ("control", "channel", "document", "release"):
        assert (root / name).stat().st_mode & 0o777 == 0o700

    paths = [
        root / "control" / "postgres.password",
        root / "control" / "mqtt.password",
        root / "channel" / "postgres.password",
        root / "document" / "postgres.password",
        root / "release" / "postgres.password",
    ]
    values = []
    for path in paths:
        assert path.stat().st_mode & 0o777 == 0o600
        value = path.read_text(encoding="ascii")
        assert 43 <= len(value) <= 256
        assert all(33 <= ord(char) <= 126 for char in value)
        values.append(value)
    assert len(set(values)) == 5
    assert {(0, 0), (1201, 1201), (1202, 1202), (1203, 1203)} <= set(chown_calls)


@pytest.mark.parametrize("existing_kind", ["user", "group"])
def test_existing_identity_fails_before_any_mutation(tmp_path, existing_kind):
    root = tmp_path / "huahai-sensor-config"
    users, groups, calls, user_lookup, group_lookup, runner = _fixture()
    name = "huahai-config-control"
    if existing_kind == "user":
        users[name] = SimpleNamespace(
            pw_name=name,
            pw_uid=1201,
            pw_gid=1201,
            pw_dir="/nonexistent",
            pw_shell="/usr/sbin/nologin",
        )
    else:
        groups[name] = SimpleNamespace(gr_name=name, gr_gid=1201)

    with pytest.raises(MODULE.BootstrapError, match="TARGET_(ACCOUNT|GROUP)_EXISTS"):
        MODULE.bootstrap_service_accounts(
            apply=True,
            root=root,
            user_lookup=user_lookup,
            group_lookup=group_lookup,
            runner=runner,
            executable_check=_tool_check,
            platform="linux",
            euid=0,
        )
    assert calls == []
    assert not root.exists()


def test_existing_state_root_fails_closed_before_identity_lookup(tmp_path):
    root = tmp_path / "huahai-sensor-config"
    root.mkdir()
    calls = []

    def unexpected_lookup(_name):
        raise AssertionError("identity lookup must not run after root conflict")

    with pytest.raises(MODULE.BootstrapError, match="TARGET_STATE_ROOT_EXISTS"):
        MODULE.bootstrap_service_accounts(
            apply=True,
            root=root,
            user_lookup=unexpected_lookup,
            group_lookup=unexpected_lookup,
            runner=lambda argv: calls.append(argv),
            executable_check=_tool_check,
            platform="linux",
            euid=0,
        )
    assert calls == []


def test_partial_useradd_failure_preserves_created_account_and_never_retries(tmp_path):
    root = tmp_path / "huahai-sensor-config"
    users, groups, calls, user_lookup, group_lookup, _ = _fixture()

    def fail_second(argv):
        calls.append(tuple(argv))
        username = argv[-1]
        if username == "huahai-channel-worker":
            raise RuntimeError("useradd failed")
        users[username] = SimpleNamespace(
            pw_name=username,
            pw_uid=1201,
            pw_gid=1201,
            pw_dir="/nonexistent",
            pw_shell="/usr/sbin/nologin",
        )
        groups[username] = SimpleNamespace(gr_name=username, gr_gid=1201)

    with pytest.raises(MODULE.BootstrapError) as error:
        MODULE.bootstrap_service_accounts(
            apply=True,
            root=root,
            user_lookup=user_lookup,
            group_lookup=group_lookup,
            runner=fail_second,
            executable_check=_tool_check,
            platform="linux",
            euid=0,
        )
    assert error.value.code == "USERADD_FAILED"
    assert error.value.completed == ("user:huahai-config-control",)
    assert "huahai-config-control" in users
    assert not root.exists()

    # A later invocation sees the preserved first account and stops at preflight;
    # it cannot silently retry or delete the partial state.
    with pytest.raises(MODULE.BootstrapError, match="TARGET_ACCOUNT_EXISTS"):
        MODULE.bootstrap_service_accounts(
            apply=True,
            root=root,
            user_lookup=user_lookup,
            group_lookup=group_lookup,
            runner=fail_second,
            executable_check=_tool_check,
            platform="linux",
            euid=0,
        )
    assert len(calls) == 2


def test_partial_secret_failure_keeps_files_and_directories_without_cleanup(tmp_path):
    root = tmp_path / "huahai-sensor-config"
    users, groups, calls, user_lookup, group_lookup, runner = _fixture()
    writes = 0

    def fail_second_write(fd, data):
        nonlocal writes
        writes += 1
        if writes == 2:
            raise OSError("simulated short write")
        return os.write(fd, data)

    hooks = _hooks([])
    hooks["write_fn"] = fail_second_write
    with pytest.raises(MODULE.BootstrapError) as error:
        MODULE.bootstrap_service_accounts(
            apply=True,
            root=root,
            user_lookup=user_lookup,
            group_lookup=group_lookup,
            runner=runner,
            executable_check=_tool_check,
            platform="linux",
            euid=0,
            **hooks,
        )
    assert error.value.code == "SECRET_WRITE_FAILED"
    assert root.is_dir()
    assert (root / "control" / "postgres.password").is_file()
    assert (root / "control" / "mqtt.password").is_file()
    assert calls and len(calls) == 3

    # A retry stops at the preserved root; no account/file cleanup or implicit
    # second attempt is performed.
    with pytest.raises(MODULE.BootstrapError, match="TARGET_STATE_ROOT_EXISTS"):
        MODULE.bootstrap_service_accounts(
            apply=True,
            root=root,
            user_lookup=user_lookup,
            group_lookup=group_lookup,
            runner=runner,
            executable_check=_tool_check,
            platform="linux",
            euid=0,
        )
    assert len(calls) == 3


def test_cli_surface_has_only_apply_and_never_contains_mutation_adapters():
    text = (ROOT / "scripts" / "bootstrap_sensor_service_accounts.py").read_text(encoding="utf-8")
    assert 'parser.add_argument("--apply"' in text
    assert 'parser.add_argument("--root"' not in text
    assert 'parser.add_argument("--password' not in text
    assert "psycopg" not in text
    assert "systemctl" not in text
    assert "userdel" not in text
    assert "usermod" not in text
    assert "chpasswd" not in text
