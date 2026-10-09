import hashlib
import importlib.util
import json
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "sensor_runtime_release", ROOT / "scripts/install_sensor_runtime_release.py"
)
RELEASE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(RELEASE)


def test_document_profile_contains_every_new_local_parser_module():
    for name in (
        "local_template_mapper.py",
        "local_manual_fields.py",
        "local_manual_isolation.py",
        "local_manual_parser.py",
    ):
        assert "src/huahai_iot_admin/" + name in RELEASE.DOCUMENT_PATHS
    assert "src/huahai_iot/bailian_vision_provider.py" in RELEASE.DOCUMENT_PATHS
    assert all((ROOT / path).is_file() for path in RELEASE.DOCUMENT_PATHS)


def test_diagnostic_profile_contains_exact_new_boundary_and_preserves_runner_globals(monkeypatch, tmp_path):
    required = {
        "src/huahai_iot/config_control_service.py",
        "src/huahai_iot/sensor_diagnostic.py",
        "src/huahai_iot/sensor_diagnostic_service.py",
        "src/huahai_iot_admin/api.py",
        "src/huahai_iot_admin/sensor_diagnostic_api.py",
        "src/huahai_iot_admin/sensor_diagnostic_repository.py",
    }
    assert required <= RELEASE.DIAGNOSTIC_PATHS
    assert all((ROOT / path).is_file() for path in RELEASE.DIAGNOSTIC_PATHS)
    previous = RELEASE.SERVICES, RELEASE.TIMERS, RELEASE.ONESHOTS

    def install(config, *, apply):
        assert not apply
        assert config.required_paths == RELEASE.DIAGNOSTIC_PATHS
        assert "huahai-config-dispatch.service" in RELEASE.SERVICES
        assert RELEASE.TIMERS == RELEASE.ONESHOTS == ()
        return {"status": "DRY_RUN_READY"}

    monkeypatch.setattr(RELEASE, "install", install)
    assert RELEASE.main([
        "--manifest", str(tmp_path / "reviewed.json"), "--sha256", "a" * 64,
        "--diagnostic-profile",
    ]) == 0
    assert previous == (RELEASE.SERVICES, RELEASE.TIMERS, RELEASE.ONESHOTS)


def test_address_profile_is_eight_file_dry_run_with_dispatch_restart(monkeypatch, tmp_path):
    assert len(RELEASE.ADDRESS_PATHS) == 8
    assert all((ROOT / path).is_file() for path in RELEASE.ADDRESS_PATHS)
    previous = RELEASE.SERVICES, RELEASE.TIMERS, RELEASE.ONESHOTS

    def install(config, *, apply):
        assert not apply
        assert config.required_paths == RELEASE.ADDRESS_PATHS
        assert "huahai-config-dispatch.service" in RELEASE.SERVICES
        assert RELEASE.TIMERS == RELEASE.ONESHOTS == ()
        return {"status": "DRY_RUN_READY"}

    monkeypatch.setattr(RELEASE, "install", install)
    assert RELEASE.main([
        "--manifest", str(tmp_path / "reviewed.json"), "--sha256", "a" * 64,
        "--address-profile",
    ]) == 0
    assert previous == (RELEASE.SERVICES, RELEASE.TIMERS, RELEASE.ONESHOTS)


def test_document_profile_does_not_stop_mqtt_and_restores_runner_globals(monkeypatch, tmp_path):
    prior = RELEASE.SERVICES, RELEASE.TIMERS, RELEASE.ONESHOTS
    def install(config, *, apply):
        assert not apply
        assert config.required_paths == RELEASE.DOCUMENT_PATHS
        assert 'huahai-document-worker.service' in RELEASE.SERVICES
        assert not any('mqtt' in name for name in RELEASE.SERVICES)
        assert RELEASE.TIMERS == RELEASE.ONESHOTS == ()
        return {'status': 'DRY_RUN_READY'}
    monkeypatch.setattr(RELEASE, 'install', install)
    assert RELEASE.main([
        '--manifest', str(tmp_path / 'reviewed.json'), '--sha256', 'a' * 64,
        '--document-profile',
    ]) == 0
    assert prior == (RELEASE.SERVICES, RELEASE.TIMERS, RELEASE.ONESHOTS)


class FakeSystemd:
    def __init__(self, *, oneshot=False, fail_starts=()):
        self.active = {unit: True for unit in RELEASE.TIMERS + RELEASE.SERVICES}
        self.active.update({unit: oneshot for unit in RELEASE.ONESHOTS})
        self.fail_starts = set(fail_starts)
        self.calls = []

    def __call__(self, argv, timeout):
        assert argv[0] == "systemctl"
        action, unit = argv[1], argv[-1]
        self.calls.append((action, unit))
        if action == "is-active":
            return 0 if self.active[unit] else 3
        if action == "stop":
            self.active[unit] = False
        elif action == "start":
            if unit in self.fail_starts:
                return 1
            self.active[unit] = True
        return 0


class Ready:
    status = 200

    def __init__(self, calls):
        self.calls = calls

    def close(self):
        self.calls.append("closed")


def _state_reader(systemd):
    return lambda unit: "active" if systemd.active[unit] else "inactive"


def _fixture(tmp_path, *, missing=None, old_mode=0o640, wait_seconds=0):
    owner, group = os.getuid(), os.getgid()
    runtime = tmp_path / "runtime"
    stage = tmp_path / "release" / "src"
    run = tmp_path / "run"
    manifest = tmp_path / "manifest.json"
    runtime.mkdir()
    stage.mkdir(parents=True)
    run.mkdir()
    records = {}
    for index, canonical in enumerate(sorted(RELEASE.REVIEWED_PATHS)):
        relative = Path(canonical[4:])
        staged = stage / relative
        staged.parent.mkdir(parents=True, exist_ok=True)
        candidate = (f"value = {index}\n").encode()
        staged.write_bytes(candidate)
        old = runtime / Path(canonical)
        old.parent.mkdir(parents=True, exist_ok=True)
        if canonical != missing:
            old.write_bytes((f"value = {index - 1}\n").encode())
            old.chmod(old_mode)
            before = hashlib.sha256(old.read_bytes()).hexdigest()
        else:
            before = None
        records[canonical] = {
            "candidate_sha256": hashlib.sha256(candidate).hexdigest(),
            "expected_before": before,
        }
    raw = json.dumps(records, sort_keys=True, separators=(",", ":")).encode()
    manifest.write_bytes(raw)
    config = RELEASE.ReleaseConfig(
        runtime_root=runtime,
        stage_src=stage,
        backup_dir=tmp_path / "backup",
        lock_path=run / "release.lock",
        manifest=manifest,
        manifest_sha256=hashlib.sha256(raw).hexdigest(),
        owner_uid=owner,
        owner_gid=group,
        wait_seconds=wait_seconds,
        poll_seconds=0,
    )
    return config, records, owner


@pytest.mark.parametrize("restart_fails_once", [False, True])
def test_bounded_service_subset_without_main_iot_has_complete_apply_and_rollback(
    monkeypatch, tmp_path, restart_fails_once
):
    monkeypatch.setattr(RELEASE, "SERVICES", ("huahai-iot-admin.service", "huahai-config-dispatch.service"))
    monkeypatch.setattr(RELEASE, "TIMERS", ())
    monkeypatch.setattr(RELEASE, "ONESHOTS", ())
    config, records, _ = _fixture(tmp_path)

    class OnceSystemd(FakeSystemd):
        failed = False

        def __call__(self, argv, timeout):
            if (restart_fails_once and not self.failed and argv[1] == "start"
                    and argv[-1] == "huahai-iot-admin.service"):
                self.failed = True
                self.calls.append(("start", argv[-1]))
                return 1
            return super().__call__(argv, timeout)

    systemd = OnceSystemd()

    def no_unrelated_main_health(*_args, **_kwargs):
        raise AssertionError("unselected main IoT service must not be stopped or health-probed")

    if restart_fails_once:
        with pytest.raises(RELEASE.ReleaseError) as error:
            RELEASE.install(config, apply=True, runner=systemd, state_reader=_state_reader(systemd),
                            opener=no_unrelated_main_health)
        assert error.value.status == "ROLLED_BACK"
        for canonical, record in records.items():
            digest = hashlib.sha256((config.runtime_root / canonical).read_bytes()).hexdigest()
            assert digest == record["expected_before"]
    else:
        result = RELEASE.install(config, apply=True, runner=systemd, state_reader=_state_reader(systemd),
                                 opener=no_unrelated_main_health)
        assert result["status"] == "APPLIED"
    assert all(systemd.active.values())
    assert all(unit in RELEASE.SERVICES for _, unit in systemd.calls)


def test_root_manifest_is_accepted_and_has_38_exact_records():
    path = ROOT / "release/sensor-runtime-manifest-bc1779a.json"
    if not path.exists():
        pytest.skip("local reviewed release manifest is not present")
    expected = "619456b18bc28133273289f15b820a9844ee6acc55bde1d8cc1790968247170d"
    records, actual = RELEASE.load_manifest(path, expected, owner_uid=path.stat().st_uid)
    assert len(records) == 38
    assert set(records) == RELEASE.REVIEWED_PATHS
    assert actual == expected


def test_dry_run_reads_only_and_does_not_create_lock_or_backup(tmp_path):
    config, records, _ = _fixture(tmp_path, missing=sorted(RELEASE.REVIEWED_PATHS)[0])
    systemd = FakeSystemd()
    result = RELEASE.install(config, runner=systemd, state_reader=_state_reader(systemd))
    assert result["status"] == "DRY_RUN_READY"
    assert not config.backup_dir.exists()
    assert not config.lock_path.exists()
    assert all(action == "is-active" for action, _ in systemd.calls)
    assert records


def test_apply_is_atomic_and_restarts_only_prior_active_units(tmp_path):
    missing = sorted(RELEASE.REVIEWED_PATHS)[0]
    config, _, owner = _fixture(tmp_path, missing=missing)
    systemd = FakeSystemd()
    ready_calls = []
    result = RELEASE.install(
        config,
        apply=True,
        runner=systemd,
        state_reader=_state_reader(systemd),
        opener=lambda url, timeout: ready_calls.append((url, timeout)) or Ready(ready_calls),
    )
    assert result["status"] == "APPLIED"
    assert (config.runtime_root / missing).exists()
    assert (config.runtime_root / missing).stat().st_uid == owner
    assert (config.runtime_root / missing).stat().st_mode & 0o777 == 0o644
    replaced = config.runtime_root / sorted(RELEASE.REVIEWED_PATHS)[1]
    assert replaced.read_text() == "value = 1\n"
    backup = config.backup_dir / "files" / replaced.relative_to(config.runtime_root)
    assert backup.read_text() == "value = 0\n"
    state = json.loads((config.backup_dir / "state.json").read_text())
    assert state["services_before"]["huahai-iot.service"] == "active"
    stops = [unit for action, unit in systemd.calls if action == "stop"]
    assert stops[:2] == list(RELEASE.TIMERS)
    assert not set(stops) & set(RELEASE.ONESHOTS)
    assert ready_calls[0] == ("http://127.0.0.1:8080/readyz", 2)


def test_apply_does_not_start_previously_inactive_tcp_pilot(tmp_path):
    config, _, _ = _fixture(tmp_path)
    systemd = FakeSystemd()
    systemd.active["huahai-tcp-pilot.service"] = False
    result = RELEASE.install(
        config,
        apply=True,
        runner=systemd,
        state_reader=_state_reader(systemd),
        opener=lambda url, timeout: Ready([]),
    )
    assert result["status"] == "APPLIED"
    assert ("start", "huahai-tcp-pilot.service") not in systemd.calls


def test_inflight_oneshot_is_never_stopped_and_timers_are_restored(tmp_path):
    config, _, _ = _fixture(tmp_path, wait_seconds=0)
    systemd = FakeSystemd(oneshot=True)
    with pytest.raises(RELEASE.ReleaseError) as raised:
        RELEASE.install(config, apply=True, runner=systemd, state_reader=_state_reader(systemd))
    assert raised.value.status == "ROLLED_BACK"
    stops = [unit for action, unit in systemd.calls if action == "stop"]
    assert stops == list(RELEASE.TIMERS)
    assert not set(stops) & set(RELEASE.ONESHOTS)
    assert any(action == "start" and unit in RELEASE.TIMERS for action, unit in systemd.calls)


def test_ready_failure_restores_old_bytes_and_quarantines_new_files(tmp_path):
    missing = sorted(RELEASE.REVIEWED_PATHS)[0]
    config, _, _ = _fixture(tmp_path, missing=missing, wait_seconds=0)
    systemd = FakeSystemd()

    ready_attempts = []

    def unavailable(url, timeout):
        ready_attempts.append(url)
        if len(ready_attempts) == 1:
            raise OSError("test-only unavailable")
        return Ready(ready_attempts)

    with pytest.raises(RELEASE.ReleaseError) as raised:
        RELEASE.install(
            config, apply=True, runner=systemd, state_reader=_state_reader(systemd), opener=unavailable
        )
    assert raised.value.status == "ROLLED_BACK"
    assert not (config.runtime_root / missing).exists()
    quarantine = config.backup_dir / "quarantine" / missing
    assert quarantine.read_text() == "value = 0\n"
    replaced = config.runtime_root / sorted(RELEASE.REVIEWED_PATHS)[1]
    assert replaced.read_text() == "value = 0\n"
    assert json.loads((config.backup_dir / "result.json").read_text())["status"] == "ROLLED_BACK"


def test_candidate_or_manifest_tampering_is_blocked_before_stop(tmp_path):
    config, _, _ = _fixture(tmp_path)
    systemd = FakeSystemd()
    target = config.stage_src / "huahai_iot" / "api.py"
    target.write_text("not valid candidate hash\n")
    with pytest.raises(RELEASE.ReleaseError, match="CANDIDATE_HASH_MISMATCH"):
        RELEASE.install(config, runner=systemd, state_reader=_state_reader(systemd))
    assert not any(action == "stop" for action, _ in systemd.calls)
    assert not config.backup_dir.exists()


def test_bounded_overlay_extras_are_validated_but_never_installed(tmp_path):
    config, _, _ = _fixture(tmp_path)
    metadata = config.stage_src / "huahai_iot_platform.egg-info"
    metadata.mkdir()
    (metadata / "PKG-INFO").write_text("metadata only")
    systemd = FakeSystemd()
    result = RELEASE.install(config, runner=systemd, state_reader=_state_reader(systemd))
    assert result["status"] == "DRY_RUN_READY"
    assert not (config.runtime_root / "huahai_iot_platform.egg-info").exists()


def test_active_state_variants_keep_oneshot_busy_without_stop(tmp_path):
    config, _, _ = _fixture(tmp_path, wait_seconds=0)
    systemd = FakeSystemd()
    states = {
        unit: ("active" if systemd.active[unit] else "inactive")
        for unit in RELEASE.TIMERS + RELEASE.ONESHOTS + RELEASE.SERVICES
    }
    states[RELEASE.ONESHOTS[0]] = "reloading"
    with pytest.raises(RELEASE.ReleaseError) as raised:
        RELEASE.install(config, apply=True, runner=systemd, state_reader=lambda unit: states[unit])
    assert raised.value.status == "ROLLED_BACK"
    assert not {unit for action, unit in systemd.calls if action == "stop"} & set(RELEASE.ONESHOTS)


def test_runtime_drift_after_quiescence_blocks_before_any_write(tmp_path):
    config, _, _ = _fixture(tmp_path)
    systemd = FakeSystemd()
    drifted = config.runtime_root / sorted(RELEASE.REVIEWED_PATHS)[0]

    def runner(argv, timeout):
        result = systemd(argv, timeout)
        if argv[1] == "stop" and argv[-1] == RELEASE.SERVICES[0]:
            drifted.write_text("operator drift\n")
        return result

    with pytest.raises(RELEASE.ReleaseError) as raised:
        RELEASE.install(config, apply=True, runner=runner, state_reader=_state_reader(systemd))
    assert raised.value.status == "REQUIRES_ATTENTION"
    assert drifted.read_text() == "operator drift\n"


def test_preexisting_temp_collision_is_preserved(tmp_path):
    config, _, _ = _fixture(tmp_path)
    first = config.runtime_root / sorted(RELEASE.REVIEWED_PATHS)[0]
    temp = first.with_name("." + first.name + ".sensor-new")
    temp.write_text("operator-owned temp\n")
    systemd = FakeSystemd()
    with pytest.raises(RELEASE.ReleaseError):
        RELEASE.install(config, apply=True, runner=systemd, state_reader=_state_reader(systemd))
    assert temp.read_text() == "operator-owned temp\n"


def test_rollback_does_not_quarantine_or_overwrite_candidate_drift(tmp_path):
    missing = sorted(RELEASE.REVIEWED_PATHS)[0]
    config, _, _ = _fixture(tmp_path, missing=missing, wait_seconds=0)
    systemd = FakeSystemd()
    first = True

    def opener(url, timeout):
        nonlocal first
        if first:
            first = False
            (config.runtime_root / missing).write_text("operator drift\n")
            raise OSError("test-only ready failure")
        return Ready([])

    with pytest.raises(RELEASE.ReleaseError) as raised:
        RELEASE.install(
            config, apply=True, runner=systemd, state_reader=_state_reader(systemd), opener=opener
        )
    assert raised.value.status == "REQUIRES_ATTENTION"
    assert (config.runtime_root / missing).read_text() == "operator drift\n"
    assert not (config.backup_dir / "quarantine" / missing).exists()
    assert not any(systemd.active[unit] for unit in RELEASE.TIMERS)
    assert not any(systemd.active[unit] for unit in RELEASE.SERVICES)


def test_rollback_waits_newly_triggered_oneshot_before_restoring(tmp_path):
    config, _, _ = _fixture(tmp_path, wait_seconds=0)
    systemd = FakeSystemd()

    def runner(argv, timeout):
        if argv[1] == "start" and argv[-1] == RELEASE.TIMERS[1]:
            return 1
        result = systemd(argv, timeout)
        if argv[1] == "start" and argv[-1] == RELEASE.TIMERS[0]:
            systemd.active[RELEASE.ONESHOTS[0]] = True
        return result

    with pytest.raises(RELEASE.ReleaseError) as raised:
        RELEASE.install(
            config,
            apply=True,
            runner=runner,
            state_reader=_state_reader(systemd),
            opener=lambda url, timeout: Ready([]),
        )
    assert raised.value.status == "REQUIRES_ATTENTION"
    assert systemd.active[RELEASE.ONESHOTS[0]]
    assert not any(systemd.active[unit] for unit in RELEASE.TIMERS)
    assert not any(unit in RELEASE.ONESHOTS for action, unit in systemd.calls if action == "stop")
    assert (config.runtime_root / sorted(RELEASE.REVIEWED_PATHS)[0]).read_text() == "value = 0\n"


def test_readiness_redirect_is_not_accepted(tmp_path):
    config, _, _ = _fixture(tmp_path, wait_seconds=0)

    class Redirected(Ready):
        def geturl(self):
            return "https://example.invalid/"

    with pytest.raises(RELEASE.ReleaseError, match="READYZ_FAILED"):
        RELEASE._ready(lambda url, timeout: Redirected([]), config, lambda _: None)


def test_backup_appearing_before_lock_is_not_overwritten(tmp_path, monkeypatch):
    config, _, _ = _fixture(tmp_path)
    systemd = FakeSystemd()
    original_flock = RELEASE.fcntl.flock

    def race(descriptor, operation):
        original_flock(descriptor, operation)
        if operation == (RELEASE.fcntl.LOCK_EX | RELEASE.fcntl.LOCK_NB):
            config.backup_dir.mkdir()
            (config.backup_dir / "result.json").write_text("another completed release")

    monkeypatch.setattr(RELEASE.fcntl, "flock", race)
    with pytest.raises(RELEASE.ReleaseError, match="BACKUP_ALREADY_EXISTS"):
        RELEASE.install(config, apply=True, runner=systemd, state_reader=_state_reader(systemd))
    assert (config.backup_dir / "result.json").read_text() == "another completed release"
    assert not systemd.calls
