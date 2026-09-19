import hashlib
import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "install_sensor_nginx_routes", ROOT / "scripts/install_sensor_nginx_routes.py"
)
INSTALL = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(INSTALL)

PATCH_SPEC = importlib.util.spec_from_file_location(
    "patch_sensor_nginx_routes", ROOT / "scripts/patch_sensor_nginx_routes.py"
)
PATCH = importlib.util.module_from_spec(PATCH_SPEC)
assert PATCH_SPEC.loader is not None
PATCH_SPEC.loader.exec_module(PATCH)


def _git(path):
    return subprocess.check_output(["git", "show", "aa418d9:" + path], cwd=ROOT)


class FakeCommands:
    def __init__(self):
        self.calls = []
        self.test_count = 0
        self.fail_test_at = None
        self.fail_reload = False
        self.on_after_test = None

    def __call__(self, argv, timeout=120):
        self.calls.append(tuple(argv))
        if argv[0] == "nginx" and argv[1] == "-t":
            self.test_count += 1
            if self.on_after_test:
                self.on_after_test(self.test_count)
            if self.fail_test_at == self.test_count:
                return 1
        if argv[0] == "nginx" and argv[1:3] == ["-s", "reload"] and self.fail_reload:
            if self.fail_reload == "once":
                self.fail_reload = False
            return 1
        return 0


def _fixture(tmp_path):
    uid, gid = os.getuid(), os.getgid()
    candidate = tmp_path / "candidate"
    candidate.mkdir(mode=0o700)
    (candidate / "route-map.conf").write_text(
        (ROOT / "deploy/nginx-admin-route-map.conf.example").read_text()
    )
    (candidate / "relay-vhost.conf").write_text(
        (ROOT / "deploy/nginx-admin-relay-vhost.conf.example").read_text()
    )
    (candidate / "public-api.conf").write_text((ROOT / "deploy/nginx-api-locations.conf.example").read_text())
    target_root = tmp_path / "targets"
    target_root.mkdir(mode=0o700)
    old = {
        "route_map": _git("deploy/nginx-admin-route-map.conf.example"),
        "vhost": _git("deploy/nginx-admin-relay-vhost.conf.example"),
        "public_api": _git("deploy/nginx-api-locations.conf.example"),
    }
    paths = {}
    for role, raw in old.items():
        path = target_root / (role + ".conf")
        path.write_bytes(raw)
        path.chmod(0o640)
        paths[role] = path
    targets = tuple(
        INSTALL.TargetSpec(role, paths[role], hashlib.sha256(raw).hexdigest()) for role, raw in old.items()
    )
    lock = tmp_path / "release.lock"
    lock.write_bytes(b"")
    lock.chmod(0o600)
    backup = tmp_path / "backup"
    commands = FakeCommands()
    bundle_sha = INSTALL.candidate_bundle_sha256(
        "iot", candidate, strict_paths=False, root_uid=uid, root_gid=gid
    )
    config = INSTALL.InstallConfig(
        host="iot",
        candidate_dir=candidate,
        candidate_sha256=bundle_sha,
        targets=targets,
        backup_dir=backup,
        lock_path=lock,
        nginx_binary="nginx",
        root_uid=uid,
        root_gid=gid,
        strict_platform=False,
        strict_paths=False,
        runner=commands,
    )
    return config, commands, old, paths


def test_host_targets_are_fixed_and_distinct():
    assert [str(item[1]) for item in INSTALL.HOST_TARGETS["iot"]] == [
        "/etc/nginx/conf.d/01-huahai-admin-route-map.conf",
        "/etc/nginx/conf.d/huahai-iot-admin-relay.conf",
        "/etc/nginx/conf.d/huahai-iot-private-relay.conf",
    ]
    assert [str(item[1]) for item in INSTALL.HOST_TARGETS["edge"]] == [
        "/www/server/panel/vhost/nginx/01-huahai-iot-admin-globals.conf",
        "/www/server/panel/vhost/nginx/iot-admin.huahainongke.com.conf",
        "/www/server/panel/vhost/nginx/extension/huahainongke.com/huahai-iot-api.conf",
    ]


def test_dry_run_is_read_only_and_reports_before_after(tmp_path):
    config, commands, old, paths = _fixture(tmp_path)
    before = {role: path.read_bytes() for role, path in paths.items()}
    result = INSTALL.install(config)
    assert result["status"] == "DRY_RUN_READY"
    assert all("before_sha256" in entry and "after_sha256" in entry for entry in result["files"])
    assert commands.calls == []
    assert all(path.read_bytes() == before[role] for role, path in paths.items())
    assert not config.backup_dir.exists()


def test_apply_runs_nginx_checks_reload_active_and_backups_three_files(tmp_path):
    config, commands, old, paths = _fixture(tmp_path)
    result = INSTALL.install(config, apply=True)
    assert result["status"] == "APPLIED"
    assert commands.calls.count(("nginx", "-t")) == 2
    assert ("nginx", "-s", "reload") in commands.calls
    assert ("systemctl", "is-active", "--quiet", "nginx") in commands.calls
    assert (config.backup_dir / "files" / "route_map.conf").read_bytes() == old["route_map"]
    assert (config.backup_dir / "files" / "vhost.conf").read_bytes() == old["vhost"]
    assert (config.backup_dir / "files" / "public_api.conf").read_bytes() == old["public_api"]
    metadata = (config.backup_dir / "metadata.json").read_text()
    assert all(role in metadata for role in ("route_map", "vhost", "public_api"))
    assert all(path.read_bytes() != old[role] for role, path in paths.items())
    assert all(
        path.stat().st_uid == os.getuid() and path.stat().st_mode & 0o777 == 0o640 for path in paths.values()
    )


def test_candidate_sha_mismatch_and_live_drift_block_before_nginx(tmp_path):
    config, commands, old, paths = _fixture(tmp_path)
    config.candidate_sha256 = "0" * 64
    with pytest.raises(INSTALL.InstallError, match="CANDIDATE_SHA256_MISMATCH"):
        INSTALL.install(config, apply=True)
    assert commands.calls == []
    drift_root = tmp_path / "drift"
    drift_root.mkdir()
    config, commands, old, paths = _fixture(drift_root)
    paths["route_map"].write_bytes(b"foreign baseline\n")
    with pytest.raises(INSTALL.InstallError, match="LIVE_BASELINE_MISMATCH"):
        INSTALL.install(config, apply=True)
    assert commands.calls == []


def test_nginx_test_failure_before_write_leaves_no_backup_or_changes(tmp_path):
    config, commands, old, paths = _fixture(tmp_path)
    commands.fail_test_at = 1
    with pytest.raises(INSTALL.InstallError, match="NGINX_TEST_FAILED"):
        INSTALL.install(config, apply=True)
    assert not config.backup_dir.exists()
    assert all(path.read_bytes() == old[role] for role, path in paths.items())


def test_post_write_failure_rolls_back_and_retains_backup(tmp_path):
    config, commands, old, paths = _fixture(tmp_path)
    commands.fail_test_at = 2
    with pytest.raises(INSTALL.InstallError) as raised:
        INSTALL.install(config, apply=True)
    assert raised.value.status == "ROLLED_BACK"
    assert all(path.read_bytes() == old[role] for role, path in paths.items())
    assert config.backup_dir.exists()
    assert commands.calls.count(("nginx", "-t")) == 3
    assert commands.calls.count(("nginx", "-s", "reload")) == 1


def test_foreign_drift_during_failure_is_preserved_and_requires_attention(tmp_path):
    config, commands, old, paths = _fixture(tmp_path)
    foreign = b"foreign operator edit\n"

    def drift_after_new_test(number):
        if number == 2:
            paths["route_map"].write_bytes(foreign)

    commands.fail_test_at = 2
    commands.on_after_test = drift_after_new_test
    with pytest.raises(INSTALL.InstallError) as raised:
        INSTALL.install(config, apply=True)
    assert raised.value.status == "REQUIRES_ATTENTION"
    assert paths["route_map"].read_bytes() == foreign
    assert paths["vhost"].read_bytes() == old["vhost"]
    assert paths["public_api"].read_bytes() == old["public_api"]
    assert config.backup_dir.exists()


def test_reload_failure_rolls_back_old_configuration(tmp_path):
    config, commands, old, paths = _fixture(tmp_path)
    commands.fail_reload = "once"
    with pytest.raises(INSTALL.InstallError) as raised:
        INSTALL.install(config, apply=True)
    assert raised.value.status == "ROLLED_BACK"
    assert all(path.read_bytes() == old[role] for role, path in paths.items())


def test_post_rename_parent_fsync_failure_is_rolled_back(tmp_path, monkeypatch):
    config, commands, old, paths = _fixture(tmp_path)
    real_fsync_parent = INSTALL._fsync_parent
    failed = [False]

    def fail_once(path):
        if Path(path) == paths["route_map"] and not failed[0]:
            failed[0] = True
            raise INSTALL.InstallError("PARENT_FSYNC_FAILED")
        return real_fsync_parent(path)

    monkeypatch.setattr(INSTALL, "_fsync_parent", fail_once)
    with pytest.raises(INSTALL.InstallError) as raised:
        INSTALL.install(config, apply=True)
    assert raised.value.status == "ROLLED_BACK"
    assert all(path.read_bytes() == old[role] for role, path in paths.items())


def test_foreign_temp_after_replace_is_not_unlinked(tmp_path, monkeypatch):
    config, commands, old, paths = _fixture(tmp_path)
    target = paths["route_map"]
    temp = target.with_name("." + target.name + ".sensor-nginx-new")
    real_replace = INSTALL.os.replace
    injected = [False]

    def replace_then_raise(source, destination):
        if Path(destination) == target and not injected[0]:
            injected[0] = True
            real_replace(source, destination)
            Path(source).write_bytes(b"foreign temp replacement\n")
            raise OSError("post-rename test failure")
        return real_replace(source, destination)

    monkeypatch.setattr(INSTALL.os, "replace", replace_then_raise)
    with pytest.raises(INSTALL.InstallError):
        INSTALL.install(config, apply=True)
    assert target.read_bytes() != old["route_map"]
    assert temp.read_bytes() == b"foreign temp replacement\n"


def test_unexpected_post_write_exception_enters_rollback(tmp_path, monkeypatch):
    config, commands, old, paths = _fixture(tmp_path)
    real_test = INSTALL._nginx_test
    calls = [0]

    def unexpected(config_arg):
        calls[0] += 1
        if calls[0] == 2:
            raise RuntimeError("unexpected post-write failure")
        return real_test(config_arg)

    monkeypatch.setattr(INSTALL, "_nginx_test", unexpected)
    with pytest.raises(INSTALL.InstallError) as raised:
        INSTALL.install(config, apply=True)
    assert raised.value.status == "ROLLED_BACK"
    assert all(path.read_bytes() == old[role] for role, path in paths.items())
