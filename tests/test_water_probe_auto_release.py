import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_sensor_runtime_release as runtime

SPEC = importlib.util.spec_from_file_location(
    "water_probe_release", Path(__file__).resolve().parents[1] / "scripts/build_water_probe_auto_release.py"
)
BUILD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BUILD)


@pytest.mark.parametrize("apply", [False, True])
def test_frozen_wrapper_keeps_required_readiness_units_and_creates_backup_parent_only_on_apply(
    monkeypatch, apply
):
    calls = []
    fake = SimpleNamespace(ReleaseConfig=SimpleNamespace, ReleaseError=runtime.RELEASE.ReleaseError)

    def install(config, *, apply):
        assert fake.SERVICES == ("huahai-iot.service", "huahai-iot-admin.service")
        assert fake.TIMERS == fake.ONESHOTS == ()
        assert config.required_paths == frozenset(BUILD.BEFORE)
        assert config.backup_dir == Path(BUILD.BACKUP) / "runtime"
        calls.append(("install", apply))
        return {"status": "APPLIED" if apply else "DRY_RUN_READY"}

    fake.install = install
    monkeypatch.setitem(sys.modules, "install_sensor_runtime_release", fake)
    monkeypatch.setattr(sys, "argv", ["apply_runtime.py", "--apply" if apply else "--check"])
    monkeypatch.setattr(Path, "mkdir", lambda path, **kwargs: calls.append((str(path), kwargs)))
    exec(compile(BUILD.runtime_wrapper("a" * 64), "frozen-wrapper", "exec"), {})
    assert calls[-1] == ("install", apply)
    assert calls[:-1] == ([(BUILD.BACKUP, {"mode": 0o700, "exist_ok": True})] if apply else [])


@pytest.mark.parametrize("fail_ready", [False, True])
def test_actual_installer_two_file_two_service_apply_and_failure_restore(monkeypatch, tmp_path, fail_ready):
    release = runtime.RELEASE
    paths = frozenset(BUILD.BEFORE)
    monkeypatch.setattr(release, "REVIEWED_PATHS", paths)
    monkeypatch.setattr(release, "SERVICES", ("huahai-iot.service", "huahai-iot-admin.service"))
    monkeypatch.setattr(release, "TIMERS", ())
    monkeypatch.setattr(release, "ONESHOTS", ())
    water = "src/huahai_iot_admin/local_water_register_mapper.py"
    config, _, _ = runtime._fixture(tmp_path)
    config.required_paths = paths
    old = config.runtime_root / "src/huahai_iot_admin/local_template_mapper.py"
    original = old.read_bytes()
    original_water = (config.runtime_root / water).read_bytes()
    systemd = runtime.FakeSystemd()
    attempts = []

    def ready(url, timeout):
        attempts.append(url)
        if fail_ready and len(attempts) == 1:
            raise OSError("TEST_ONLY readiness failure")
        return runtime.Ready([])

    arguments = dict(apply=True, runner=systemd, state_reader=runtime._state_reader(systemd), opener=ready)
    if fail_ready:
        with pytest.raises(release.ReleaseError) as raised:
            release.install(config, **arguments)
        assert raised.value.status == "ROLLED_BACK"
        assert old.read_bytes() == original
        assert (config.runtime_root / water).read_bytes() == original_water
        assert not (config.backup_dir / "quarantine").exists()
    else:
        assert release.install(config, **arguments)["status"] == "APPLIED"
        assert old.read_bytes() != original
        assert (config.runtime_root / water).is_file()
    assert all(systemd.active[unit] for unit in release.SERVICES)
    assert attempts and not any("mqtt" in unit for action, unit in systemd.calls if action == "stop")
