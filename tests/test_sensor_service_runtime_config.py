from __future__ import annotations

import hashlib
import importlib.util
import io
import os
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "sensor_service_runtime_config", ROOT / "scripts/configure_sensor_service_runtime.py"
)
RUNTIME = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(RUNTIME)


@pytest.fixture
def fixture(tmp_path):
    uid, gid = os.getuid(), os.getgid()
    archive = tmp_path / "sensor-service-assets.tar.gz"
    assets = {name: (f"asset:{name}\n").encode() for name in RUNTIME.ARCHIVE_FILES}
    with tarfile.open(archive, "w:gz") as stream:
        for name in sorted(RUNTIME.ARCHIVE_DIRS):
            info = tarfile.TarInfo(name)
            info.type = tarfile.DIRTYPE
            stream.addfile(info)
        for name, raw in sorted(assets.items()):
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            stream.addfile(info, io.BytesIO(raw))

    systemd = tmp_path / "etc" / "systemd" / "system"
    systemd.mkdir(parents=True)
    systemd.chmod(0o755)
    state = tmp_path / "var" / "lib" / "huahai-sensor-config"
    control = state / "control"
    channel = state / "channel"
    control.mkdir(parents=True)
    channel.mkdir()
    state.chmod(0o755)
    control.chmod(0o700)
    channel.chmod(0o700)
    for path, raw in (
        (control / "postgres.password", b"control-postgres\n"),
        (control / "mqtt.password", b"control-mqtt\n"),
        (channel / "postgres.password", b"channel-postgres\n"),
    ):
        path.write_bytes(raw)
        path.chmod(0o600)
    (channel / "tdengine.password").write_bytes(b"tdengine\n")
    (channel / "tdengine.password").chmod(0o400)
    ca = tmp_path / "ca.pem"
    ca.write_bytes(b"public CA\n")
    lock = tmp_path / "run" / "release.lock"
    lock.parent.mkdir()
    lock.write_bytes(b"")
    lock.chmod(0o600)
    users = {
        "huahai-config-control": SimpleNamespace(pw_name="huahai-config-control", pw_uid=uid, pw_gid=gid),
        "huahai-channel-worker": SimpleNamespace(pw_name="huahai-channel-worker", pw_uid=uid, pw_gid=gid),
        "huahai-document-worker": SimpleNamespace(pw_name="huahai-document-worker", pw_uid=uid, pw_gid=gid),
    }

    # Tests validate resolved NSS values without changing the host account database.
    def lookup(name):
        return users[name]

    calls = []

    def runner(argv, timeout=30):
        calls.append((tuple(argv), timeout))
        return 0

    config = RUNTIME.RuntimeConfig(
        archive=archive,
        archive_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
        systemd_dir=systemd,
        config_dir=tmp_path / "etc" / "huahai-sensor-config",
        state_root=state,
        lock_path=lock,
        ca_file=ca,
        strict_platform=False,
        strict_paths=False,
        root_uid=uid,
        root_gid=gid,
        enforce_user_identity_distinct=False,
        user_lookup=lookup,
        docker_inspector=lambda _: {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5432"}]},
        systemctl_runner=runner,
    )
    return config, calls, assets


def test_default_dry_run_is_read_only_and_uses_exact_archive(fixture):
    config, calls, assets = fixture
    result = RUNTIME.configure(config)
    assert result["status"] == "DRY_RUN_READY"
    assert result["changes"]
    assert not config.config_dir.exists()
    assert not any(config.systemd_dir.glob("*.service"))
    assert calls == []
    assert RUNTIME._load_assets(config) == assets


def test_strict_paths_accept_validated_service_owned_parent_and_real_env_paths(fixture):
    config, calls, _ = fixture
    config.strict_paths = True
    config.trusted_root = config.archive.parent
    result = RUNTIME.configure(config)
    assert result["status"] == "DRY_RUN_READY"
    assert calls == []
    control_env, channel_env = RUNTIME._envs()
    assert b"/var/lib/huahai-sensor-config/control/keys" in control_env
    assert b"huahai_sensor_writer" in channel_env


def test_apply_creates_only_units_env_and_empty_key_directory(fixture):
    config, calls, assets = fixture
    result = RUNTIME.configure(config, apply=True)
    assert result["status"] == "APPLIED"
    assert calls == [(("systemctl", "daemon-reload"), 30)]
    assert config.config_dir.stat().st_mode & 0o777 == 0o700
    key_dir = config.state_root / "control" / "keys"
    assert key_dir.stat().st_mode & 0o777 == 0o700
    assert list(key_dir.iterdir()) == []
    assert (config.config_dir / "control.env").stat().st_mode & 0o777 == 0o600
    assert (config.config_dir / "channel-worker.env").stat().st_mode & 0o777 == 0o600
    control = (config.config_dir / "control.env").read_text()
    channel = (config.config_dir / "channel-worker.env").read_text()
    assert "HUAI_SENSOR_CONFIG_ENABLED=true" in control
    assert "HUAI_MQTT_HOST=iot-admin.huahainongke.com" in control
    assert "HUAI_SENSOR_CONFIG_ENABLED=true" in channel
    assert "HUAI_ALLOW_TEST_SOURCE=false" in channel
    assert "HUAI_DEMO_GENERATOR_ENABLED=false" in channel
    assert "HUAI_TDENGINE_USERNAME=huahai_sensor_writer" in channel
    assert not (config.config_dir / "document-worker.env").exists()
    assert "HUAI_CONTROL_KEY_DIRECTORY=/var/lib/huahai-sensor-config/control/keys" in control
    for name in RUNTIME.UNIT_NAMES:
        target = config.systemd_dir / name
        assert target.read_bytes() == assets["deploy/sensor-config/" + name]
        assert target.stat().st_mode & 0o777 == 0o644
    assert not any("start" in call[0] or "enable" in call[0] for call in calls)


def test_identical_apply_preserves_files_and_reloads_manager(fixture):
    config, calls, _ = fixture
    RUNTIME.configure(config, apply=True)
    calls.clear()
    result = RUNTIME.configure(config, apply=True)
    assert result == {"status": "ALREADY_CONFIGURED", "changes": (), "daemon_reloaded": True}
    assert calls == [(("systemctl", "daemon-reload"), 30)]


def test_existing_mismatch_blocks_before_any_mutation(fixture):
    config, calls, _ = fixture
    config.config_dir.mkdir(mode=0o700)
    (config.config_dir / "control.env").write_bytes(b"wrong\n")
    with pytest.raises(RUNTIME.RuntimeConfigError, match="TARGET_MISMATCH"):
        RUNTIME.configure(config, apply=True)
    assert calls == []
    assert not any(config.systemd_dir.glob("*.service"))


def test_private_secret_mode_is_verified_without_reading_or_replacing_it(fixture):
    config, calls, _ = fixture
    secret = config.state_root / "channel" / "tdengine.password"
    before = secret.read_bytes()
    secret.chmod(0o600)
    with pytest.raises(RUNTIME.RuntimeConfigError, match="SECRET_FILE_UNSAFE"):
        RUNTIME.configure(config)
    assert secret.read_bytes() == before
    assert calls == []


def test_provider_absence_keeps_document_env_absent(fixture):
    config, calls, _ = fixture
    config.config_dir.mkdir(mode=0o700)
    (config.config_dir / "document-worker.env").write_bytes(b"provider-not-configured\n")
    with pytest.raises(RUNTIME.RuntimeConfigError, match="DOCUMENT_ENV_MUST_BE_ABSENT"):
        RUNTIME.configure(config)
    assert calls == []


def test_existing_device_keys_are_preserved_and_do_not_block(fixture):
    config, calls, _ = fixture
    key_dir = config.state_root / "control" / "keys"
    key_dir.mkdir(mode=0o700)
    device_key = key_dir / "node-a.key"
    device_key.write_bytes(b"existing-key-material")
    device_key.chmod(0o600)
    result = RUNTIME.configure(config, apply=True)
    assert result["status"] == "APPLIED"
    assert device_key.read_bytes() == b"existing-key-material"
    assert calls == [(("systemctl", "daemon-reload"), 30)]


def test_wrong_database_mapping_blocks_before_install(fixture):
    config, calls, _ = fixture
    config.docker_inspector = lambda _: {"5432/tcp": [{"HostIp": "0.0.0.0", "HostPort": "5432"}]}
    with pytest.raises(RUNTIME.RuntimeConfigError, match="DB_PORT_MAPPING_INVALID"):
        RUNTIME.configure(config)
    assert calls == []


def test_archive_extra_member_is_rejected(fixture, tmp_path):
    config, calls, _ = fixture
    broken = tmp_path / "broken.tar.gz"
    with tarfile.open(config.archive, "r:gz") as source, tarfile.open(broken, "w:gz") as target:
        for member in source.getmembers():
            raw = source.extractfile(member).read() if member.isfile() else None
            target.addfile(member, io.BytesIO(raw) if raw is not None else None)
        extra = tarfile.TarInfo("deploy/sensor-config/extra.txt")
        extra.size = 1
        target.addfile(extra, io.BytesIO(b"x"))
    config.archive = broken
    config.archive_sha256 = hashlib.sha256(broken.read_bytes()).hexdigest()
    with pytest.raises(RUNTIME.RuntimeConfigError, match="ARCHIVE_MEMBER_SET_INVALID"):
        RUNTIME.configure(config)
    assert calls == []


def test_daemon_reload_failure_reports_partial_without_rollback(fixture):
    config, calls, _ = fixture
    config.systemctl_runner = lambda argv, timeout=30: calls.append((tuple(argv), timeout)) or 1
    with pytest.raises(RUNTIME.RuntimeConfigError) as raised:
        RUNTIME.configure(config, apply=True)
    assert raised.value.code == "DAEMON_RELOAD_FAILED"
    assert raised.value.status == "PARTIAL_APPLY"
    assert (config.config_dir / "control.env").exists()
    assert calls == [(("systemctl", "daemon-reload"), 30)]
    before = (config.config_dir / "control.env").read_bytes()
    config.systemctl_runner = lambda argv, timeout=30: calls.append((tuple(argv), timeout)) or 0
    recovered = RUNTIME.configure(config, apply=True)
    assert recovered["status"] == "ALREADY_CONFIGURED"
    assert recovered["daemon_reloaded"] is True
    assert (config.config_dir / "control.env").read_bytes() == before
