from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "enable_sensor_service_runtime", ROOT / "scripts/enable_sensor_service_runtime.py"
)
RUNTIME = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(RUNTIME)


class Response:
    status = 200

    def __init__(self, url):
        self.url = url

    def geturl(self):
        return self.url

    def close(self):
        return None


class FakeHost:
    def __init__(self):
        self.states = {unit: "active" for unit in RUNTIME.ALL_UNITS}
        self.states[RUNTIME.PROVISION_ONESHOT] = "inactive"
        self.enabled = {unit: "disabled" for unit in RUNTIME.NEW_SERVICES}
        self.calls = []
        self.ready_urls = []
        self.fail_enable = None
        self.oneshot_polls = 0
        self._oneshot_reads = 0

    def state_reader(self, unit):
        if unit == RUNTIME.PROVISION_ONESHOT and self._oneshot_reads < self.oneshot_polls:
            self._oneshot_reads += 1
            return "active"
        if unit == RUNTIME.PROVISION_ONESHOT and self.oneshot_polls:
            self.states[unit] = "inactive"
        return self.states[unit]

    def enabled_reader(self, unit):
        return self.enabled[unit]

    def runner(self, argv, timeout=120):
        self.calls.append(tuple(argv))
        action = argv[1]
        unit = argv[2] if len(argv) > 2 else None
        if action == "stop" and unit == RUNTIME.PROVISION_TIMER:
            self.states[unit] = "inactive"
        elif action == "start" and unit == RUNTIME.PROVISION_TIMER or action == "restart":
            self.states[unit] = "active"
        elif action == "enable":
            if unit == self.fail_enable:
                return 1
            self.enabled[unit] = "enabled"
        elif action == "disable":
            self.enabled[unit] = "disabled"
        return 0

    def opener(self, url, timeout=2):
        self.ready_urls.append(url)
        return Response(url)


@pytest.fixture
def fixture(tmp_path):
    uid, gid = os.getuid(), os.getgid()
    systemd = tmp_path / "systemd"
    systemd.mkdir(mode=0o755)
    config_dir = tmp_path / "sensor-config"
    config_dir.mkdir(mode=0o700)
    for unit in RUNTIME.ALL_UNITS:
        path = systemd / unit
        path.write_bytes(("[Unit]\nDescription=old " + unit + "\n").encode())
        path.chmod(0o644)
    lock = tmp_path / "release.lock"
    lock.write_bytes(b"")
    lock.chmod(0o600)
    host = FakeHost()
    config = RUNTIME.EnableConfig(
        systemd_dir=systemd,
        config_dir=config_dir,
        lock_path=lock,
        strict_platform=False,
        strict_paths=False,
        root_uid=uid,
        root_gid=gid,
        wait_seconds=1,
        poll_seconds=0,
        runner=host.runner,
        state_reader=host.state_reader,
        enabled_reader=host.enabled_reader,
        opener=host.opener,
        sleep=lambda _: None,
    )
    return config, host


def test_dry_run_is_read_only(fixture):
    config, host = fixture
    result = RUNTIME.configure(config)
    assert result["status"] == "DRY_RUN_READY"
    assert result["changes"]
    assert host.calls == []
    assert not (config.config_dir / "feature.env").exists()
    assert not any(config.systemd_dir.glob("*.service.d"))


def test_existing_private_ingest_dropin_directory_is_preserved(fixture):
    config, host = fixture
    directory = config.systemd_dir / "huahai-mqtt-ingest.service.d"
    directory.mkdir(mode=0o700)
    prior = directory / "zzzzz-simple-management.conf"
    prior.write_bytes(b"[Service]\nEnvironment=UNCHANGED=true\n")
    prior.chmod(0o600)
    result = RUNTIME.configure(config, apply=True)
    assert result["status"] == "APPLIED"
    assert directory.stat().st_mode & 0o777 == 0o700
    assert prior.stat().st_mode & 0o777 == 0o600
    assert prior.read_bytes() == b"[Service]\nEnvironment=UNCHANGED=true\n"


def test_apply_uses_late_dropins_restarts_only_old_services_and_enables_new_boot_units(fixture):
    config, host = fixture
    host.oneshot_polls = 2
    result = RUNTIME.configure(config, apply=True)
    assert result["status"] == "APPLIED"
    assert host.calls[0:2] == [
        ("systemctl", "stop", RUNTIME.PROVISION_TIMER),
        ("systemctl", "daemon-reload"),
    ]
    assert ("systemctl", "restart", "huahai-iot.service") in host.calls
    assert ("systemctl", "restart", "huahai-iot-admin.service") in host.calls
    assert ("systemctl", "restart", "huahai-mqtt-ingest.service") in host.calls
    assert ("systemctl", "start", RUNTIME.PROVISION_ONESHOT) not in host.calls
    for unit in RUNTIME.NEW_SERVICES:
        assert ("systemctl", "enable", unit) in host.calls
        assert not any(call[:3] == ("systemctl", "start", unit) for call in host.calls)
    assert host.calls[-1] == ("systemctl", "start", RUNTIME.PROVISION_TIMER)
    assert (config.config_dir / "feature.env").read_bytes() == RUNTIME.FEATURE_BYTES
    assert (config.config_dir / "feature.env").stat().st_mode & 0o777 == 0o600
    for unit in RUNTIME.EXISTING_SERVICES:
        target = config.systemd_dir / (unit + ".d") / RUNTIME.DROPIN_NAME
        assert target.read_bytes() == RUNTIME._dropin_bytes(config)
        assert target.stat().st_mode & 0o777 == 0o644
    assert all((config.systemd_dir / unit).read_text().startswith("[Unit]") for unit in RUNTIME.ALL_UNITS)


def test_apply_waits_for_active_oneshot_without_stopping_it(fixture):
    config, host = fixture
    host.states[RUNTIME.PROVISION_ONESHOT] = "active"
    host.oneshot_polls = 3
    result = RUNTIME.configure(config, apply=True)
    assert result["status"] == "APPLIED"
    assert ("systemctl", "stop", RUNTIME.PROVISION_ONESHOT) not in host.calls


def test_identical_state_is_noop(fixture):
    config, host = fixture
    RUNTIME.configure(config, apply=True)
    host.calls.clear()
    host.ready_urls.clear()
    result = RUNTIME.configure(config, apply=True)
    assert result == {"status": "ALREADY_CONFIGURED", "changes": ()}
    assert host.calls == []
    assert host.ready_urls == [
        "http://127.0.0.1:8080/readyz",
        "http://127.0.0.1:8081/readyz",
    ]


def test_ready_failure_rolls_back_only_owned_files_and_preserves_main_units(fixture):
    config, host = fixture
    old_units = {unit: (config.systemd_dir / unit).read_bytes() for unit in RUNTIME.ALL_UNITS}

    def unavailable(url, timeout=2):
        raise OSError("test readiness failure")

    config.opener = unavailable
    config.wait_seconds = 0
    with pytest.raises(RUNTIME.EnableError) as raised:
        RUNTIME.configure(config, apply=True)
    assert raised.value.status == "ROLLED_BACK"
    assert raised.value.code == "READYZ_FAILED"
    assert not (config.config_dir / "feature.env").exists()
    assert not any(config.systemd_dir.glob("*.service.d"))
    assert all((config.systemd_dir / unit).read_bytes() == raw for unit, raw in old_units.items())
    assert ("systemctl", "start", RUNTIME.PROVISION_TIMER) in host.calls


def test_rollback_drift_fails_closed_without_restarting_uncertain_services(fixture):
    config, host = fixture

    def drift_then_fail(url, timeout=2):
        target = config.systemd_dir / "huahai-iot.service.d" / RUNTIME.DROPIN_NAME
        target.write_bytes(b"foreign-after-write\n")
        target.chmod(0o644)
        raise OSError("test drift")

    config.opener = drift_then_fail
    config.wait_seconds = 0
    with pytest.raises(RUNTIME.EnableError) as raised:
        RUNTIME.configure(config, apply=True)
    assert raised.value.status == "REQUIRES_ATTENTION"
    assert "ROLLBACK_FILE_DRIFT" in raised.value.rollback_errors
    assert sum(call[:2] == ("systemctl", "restart") for call in host.calls) == 3
    assert ("systemctl", "start", RUNTIME.PROVISION_TIMER) not in host.calls


def test_enable_failure_disables_only_new_unit_already_enabled_by_helper(fixture):
    config, host = fixture
    host.fail_enable = RUNTIME.NEW_SERVICES[1]
    with pytest.raises(RUNTIME.EnableError) as raised:
        RUNTIME.configure(config, apply=True)
    assert raised.value.status == "ROLLED_BACK"
    assert ("systemctl", "enable", RUNTIME.NEW_SERVICES[0]) in host.calls
    assert ("systemctl", "disable", RUNTIME.NEW_SERVICES[0]) in host.calls
    assert not (config.config_dir / "feature.env").exists()
    assert not any(config.systemd_dir.glob("*.service.d"))


def test_inactive_old_service_is_not_restarted(fixture):
    config, host = fixture
    host.states["huahai-iot.service"] = "inactive"
    host.states["huahai-mqtt-ingest.service"] = "failed"
    RUNTIME.configure(config, apply=True)
    assert ("systemctl", "restart", "huahai-iot-admin.service") in host.calls
    assert ("systemctl", "restart", "huahai-iot.service") not in host.calls
    assert ("systemctl", "restart", "huahai-mqtt-ingest.service") not in host.calls
    assert "http://127.0.0.1:8080/readyz" not in host.ready_urls
    assert "http://127.0.0.1:8081/readyz" in host.ready_urls


def test_existing_foreign_dropin_is_preserved(fixture):
    config, host = fixture
    directory = config.systemd_dir / "huahai-iot.service.d"
    directory.mkdir(mode=0o755)
    foreign = directory / "zzzzz-existing.conf"
    foreign.write_bytes(b"[Service]\nEnvironment=OLD=1\n")
    foreign.chmod(0o644)
    RUNTIME.configure(config, apply=True)
    assert foreign.read_bytes() == b"[Service]\nEnvironment=OLD=1\n"


def test_feature_env_mismatch_blocks_before_systemctl(fixture):
    config, host = fixture
    target = config.config_dir / "feature.env"
    target.write_bytes(b"HUAI_SENSOR_CONFIG_ENABLED=false\n")
    target.chmod(0o600)
    with pytest.raises(RUNTIME.EnableError, match="FEATURE_ENV_MISMATCH"):
        RUNTIME.configure(config, apply=True)
    assert host.calls == []


def test_symlink_dropin_blocks_before_mutation(fixture):
    config, host = fixture
    directory = config.systemd_dir / "huahai-iot.service.d"
    directory.mkdir(mode=0o755)
    target = directory / RUNTIME.DROPIN_NAME
    target.symlink_to(config.systemd_dir / "huahai-iot.service")
    with pytest.raises(RUNTIME.EnableError, match="FOREIGN_DROPIN_ENTRY"):
        RUNTIME.configure(config)
    assert host.calls == []


def test_strict_parent_checks_can_be_exercised_with_injected_temp_root(fixture):
    config, host = fixture
    config.strict_paths = True
    config.trusted_root = config.systemd_dir.parent
    result = RUNTIME.configure(config)
    assert result["status"] == "DRY_RUN_READY"
    assert host.calls == []
