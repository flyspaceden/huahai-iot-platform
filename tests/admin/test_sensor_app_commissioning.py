"""Bounded operator CLI and SQL contract tests for APP baseline commissioning."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from huahai_iot.app_release import ReviewedRelease
from scripts.register_sensor_app_release import (
    COMMISSION_SQL,
    PREVIEW_SQL,
    CommissionCLIError,
    _commission_confirmation,
    _release_confirmation,
    commission_baseline,
    register_artifact,
)

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "sql/postgresql/sensor_config/011_app_commissioning.sql"
GATEWAY = "10000000-0000-0000-0000-000000000101"
STATION = "20000000-0000-0000-0000-000000000101"
ORGANIZATION = "30000000-0000-0000-0000-000000000101"
APPROVAL = "40000000-0000-0000-0000-000000000101"
RELEASE_ID = "50000000-0000-0000-0000-000000000101"
NODE = "ed1-commission-01"
HARDWARE = "ED1-V1"
VENDOR_FIRMWARE = "1.5.0"
CONFIG_SCHEMA = "HH-CONFIG-v1"
LAUNCHER_VERSION = "1.0.0"
MAX_DEVICES = 8
MAX_CHANNELS = 32


@pytest.fixture(autouse=True)
def private_release_lock(tmp_path, monkeypatch):
    # 生产锁 /run/... 在 Linux 普通用户下不可写；测试改用本用例私有的锁文件，串行化逻辑照常执行
    import scripts.register_sensor_app_release as release

    monkeypatch.setattr(release, "RELEASE_LOCK_PATH", str(tmp_path / "release.lock"))


def reviewed_release() -> ReviewedRelease:
    body = b"print('known-good')\n"
    entry = {"path": "application.py", "size": len(body), "sha256": hashlib.sha256(body).hexdigest()}
    manifest = {
        "schema": "HH-APP-PACKAGE-v1",
        "version": "1.0.0",
        "files": [entry],
        "total_size": len(body),
        "target_hardware": "ED1-V1",
        "vendor_firmware_min": "1.0.0",
        "vendor_firmware_max": "2.0.0",
        "config_schema_min": "HH-CONFIG-v1",
        "config_schema_max": "HH-CONFIG-v1",
        "min_launcher_version": "1.0.0",
    }
    raw = json.dumps(manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    return ReviewedRelease(
        version="1.0.0",
        manifest=manifest,
        manifest_raw=raw,
        package_sha256=hashlib.sha256(raw).hexdigest(),
        test_evidence_sha256="a" * 64,
        files={"application.py": body},
        artifact_directory="/private/operator/reviewed",
    )


class Cursor:
    def __init__(self, value):
        self.value = value

    def fetchone(self):
        return None if self.value is None else (self.value,)


class Connection:
    def __init__(self, values=()):
        self.values = iter(values)
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, statement, params=()):
        self.calls.append((statement, params))
        if statement == "SELECT current_database()":
            return Cursor("sensor_config_test")
        return Cursor(next(self.values))


def preview_value(release: ReviewedRelease) -> dict[str, object]:
    confirmation = "\n".join(
        (
            "HUAI-SENSOR-APP-COMMISSION-v1",
            f"gateway={GATEWAY}",
            f"station={STATION}",
            f"organization={ORGANIZATION}",
            f"node={NODE}",
            "source_policy=DEVICE",
            "credential_version=1",
            f"approval_id={APPROVAL}",
            "baseline_slot=A",
            f"version={release.version}",
            f"package_sha256={release.package_sha256}",
            f"hardware={HARDWARE}",
            f"vendor_firmware={VENDOR_FIRMWARE}",
            f"config_schema={CONFIG_SCHEMA}",
            f"launcher_version={LAUNCHER_VERSION}",
            f"max_devices={MAX_DEVICES}",
            f"max_channels={MAX_CHANNELS}",
            "local_health=HEALTHY",
            "health_evidence=RUNTIME_REPORT",
        )
    )
    return {
        "gateway_id": GATEWAY,
        "station_id": STATION,
        "organization_id": ORGANIZATION,
        "node_id": NODE,
        "source_policy": "DEVICE",
        "credential_version": 1,
        "approval_id": APPROVAL,
        "baseline_slot": "A",
        "release_id": RELEASE_ID,
        "version": release.version,
        "package_sha256": release.package_sha256,
        "hardware": HARDWARE,
        "vendor_firmware": VENDOR_FIRMWARE,
        "config_schema": CONFIG_SCHEMA,
        "launcher_version": LAUNCHER_VERSION,
        "max_devices": MAX_DEVICES,
        "max_channels": MAX_CHANNELS,
        "runtime_capabilities_sha256": "b" * 64,
        "local_health": "HEALTHY",
        "health_evidence": "RUNTIME_REPORT",
        "confirmation": confirmation,
        "confirmation_sha256": hashlib.sha256(confirmation.encode()).hexdigest(),
        "status": "READY",
    }


def test_migration_is_additive_and_exposes_only_fixed_commissioning_rpcs():
    source = MIGRATION.read_text()
    assert "011_app_commissioning requires 003 and 007" in source
    assert "CREATE TABLE IF NOT EXISTS iot.sensor_app_gateway_baselines" in source
    assert "CHECK (baseline_slot='A')" in source
    assert "CHECK (source_policy='DEVICE')" in source
    assert "operator_rpc.sensor_app_gateway_commission_preview" in source
    assert "operator_rpc.sensor_app_gateway_commission_baseline" in source
    assert "service_rpc.sensor_app_gateway_baseline" in source
    assert "admin_rpc.sensor_app_gateway_baseline_get" in source
    operator_grant = source.split(
        "GRANT EXECUTE ON FUNCTION operator_rpc.", 1
    )[1].split("GRANT EXECUTE ON FUNCTION service_rpc.", 1)[0]
    assert "huahai_admin_login" not in operator_grant
    preview_source = source.split(
        "CREATE OR REPLACE FUNCTION operator_rpc.sensor_app_gateway_commission_preview", 1
    )[1]
    preview_source = preview_source.split(
        "CREATE OR REPLACE FUNCTION operator_rpc.sensor_app_gateway_commission_baseline", 1
    )[0]
    assert "manifest_raw" not in preview_source


def test_release_registration_is_dry_run_by_default_and_never_calls_repository(tmp_path):
    release = reviewed_release()
    connection = Connection()
    calls = []

    def repository_factory(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(register_reviewed_release=lambda _: pytest.fail("dry run wrote release"))

    result = register_artifact(
        tmp_path,
        dsn="unused",
        password_file="unused",
        expected_database="sensor_config_test",
        loader=lambda _: release,
        connect_factory=lambda: connection,
        repository_factory=repository_factory,
    )
    assert result["status"] == "DRY_RUN"
    assert result["confirmation"] == _release_confirmation(release)
    assert calls == []
    assert len(connection.calls) == 1 and connection.calls[0][0] == "SELECT current_database()"


def test_release_registration_requires_exact_confirmation_before_existing_rpc(tmp_path):
    release = reviewed_release()
    connection = Connection()
    calls = []

    class Repository:
        def __init__(self, **kwargs):
            calls.append(kwargs)

        def register_reviewed_release(self, value):
            assert value.version == release.version
            assert value.package_sha256 == release.package_sha256
            return SimpleNamespace(
                version=release.version,
                package_sha256=release.package_sha256,
                release_id=RELEASE_ID,
            )

    with pytest.raises(CommissionCLIError, match="REGISTRATION_CONFIRMATION_MISMATCH"):
        register_artifact(
            tmp_path,
            dsn="unused",
            password_file="unused",
            expected_database="sensor_config_test",
            apply=True,
            confirmation="wrong",
            loader=lambda _: release,
            connect_factory=lambda: connection,
            repository_factory=Repository,
        )
    assert calls == []

    result = register_artifact(
        tmp_path,
        dsn="unused",
        password_file="unused",
        expected_database="sensor_config_test",
        apply=True,
        confirmation=_release_confirmation(release),
        loader=lambda _: release,
        connect_factory=lambda: connection,
        repository_factory=Repository,
    )
    assert result["status"] == "REGISTERED" and result["release_id"] == RELEASE_ID
    assert len(calls) == 1


def test_commission_preview_is_dry_run_and_prints_only_exact_runtime_binding(tmp_path):
    release = reviewed_release()
    preview = preview_value(release)
    connection = Connection([preview])
    result = commission_baseline(
        tmp_path,
        gateway_id=GATEWAY,
        node=NODE,
        hardware=HARDWARE,
        vendor_firmware=VENDOR_FIRMWARE,
        config_schema=CONFIG_SCHEMA,
        launcher_version=LAUNCHER_VERSION,
        max_devices=MAX_DEVICES,
        max_channels=MAX_CHANNELS,
        dsn="unused",
        password_file="unused",
        expected_database="sensor_config_test",
        loader=lambda _: release,
        connect_factory=lambda: connection,
    )
    assert result["status"] == "DRY_RUN"
    assert result["operation"] == "COMMISSION_BASELINE_A"
    assert result["source_policy"] == "DEVICE" and result["baseline_slot"] == "A"
    assert result["confirmation"] == _commission_confirmation(preview)
    assert all("print('known-good')" not in repr(call) for call in connection.calls)
    assert len(connection.calls) == 2
    assert connection.calls[1][0] == PREVIEW_SQL


def test_commission_requires_exact_confirmation_and_calls_fixed_rpc_without_artifact_path(tmp_path):
    release = reviewed_release()
    preview = preview_value(release)
    result_value = {
        **preview,
        "baseline_id": "60000000-0000-0000-0000-000000000101",
        "status": "COMMISSIONED",
        "replayed": False,
    }
    connection = Connection([preview, result_value])
    with pytest.raises(CommissionCLIError, match="COMMISSION_CONFIRMATION_MISMATCH"):
        commission_baseline(
            tmp_path,
            gateway_id=GATEWAY,
            node=NODE,
            hardware=HARDWARE,
            vendor_firmware=VENDOR_FIRMWARE,
            config_schema=CONFIG_SCHEMA,
            launcher_version=LAUNCHER_VERSION,
            max_devices=MAX_DEVICES,
            max_channels=MAX_CHANNELS,
            dsn="unused",
            password_file="unused",
            expected_database="sensor_config_test",
            apply=True,
            confirmation="wrong",
            loader=lambda _: release,
            connect_factory=lambda: connection,
        )
    assert not any(statement == COMMISSION_SQL for statement, _ in connection.calls)

    connection = Connection([preview, result_value])
    result = commission_baseline(
        tmp_path,
        gateway_id=GATEWAY,
        node=NODE,
        hardware=HARDWARE,
        vendor_firmware=VENDOR_FIRMWARE,
        config_schema=CONFIG_SCHEMA,
        launcher_version=LAUNCHER_VERSION,
        max_devices=MAX_DEVICES,
        max_channels=MAX_CHANNELS,
        dsn="unused",
        password_file="unused",
        expected_database="sensor_config_test",
        apply=True,
        confirmation=_commission_confirmation(preview),
        loader=lambda _: release,
        connect_factory=lambda: connection,
    )
    assert result["status"] == "COMMISSIONED"
    write_calls = [params for statement, params in connection.calls if statement == COMMISSION_SQL]
    assert len(write_calls) == 1
    assert all(str(tmp_path) not in repr(params) for params in write_calls)


def test_cli_confirmation_does_not_accept_extra_or_missing_lines():
    preview = preview_value(reviewed_release())
    expected = _commission_confirmation(preview)
    with pytest.raises(CommissionCLIError, match="RPC_RESPONSE_INVALID"):
        _commission_confirmation({"confirmation": expected + "\nextra"})
