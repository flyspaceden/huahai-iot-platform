import hashlib
import importlib.util
import json
from pathlib import Path

import psycopg
import pytest
from test_mqtt_migration_runner import bundle as old_bundle  # noqa: F401
from test_mqtt_migration_runner import runner as old_runner
from test_mqtt_migration_runner import target  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "device_upgrade", ROOT / "scripts/upgrade_mqtt_device_schema.py"
)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


@pytest.fixture
def bundle(tmp_path):
    directory = ROOT / "sql/postgresql/mqtt"
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in runner.FILES}
        )
    )
    return runner.load_bundle(directory, manifest)


def test_upgrade_is_additive_idempotent_and_dryrun_readonly(target, old_bundle, bundle):  # noqa: F811
    dsn, name = target
    with psycopg.connect(dsn) as connection:
        old_runner.migrate(connection, old_bundle, name, apply=True)
        assert runner.upgrade(connection, bundle, name)["status"] == "READY_NOT_APPLIED"
        assert connection.execute("SELECT to_regclass('iot.mqtt_device_admissions')").fetchone()[0] is None
        assert runner.upgrade(connection, bundle, name, apply=True)["status"] == "UPGRADED"
        assert runner.upgrade(connection, bundle, name, apply=True)["status"] == "ALREADY_UPGRADED"
        assert (
            connection.execute(
                "SELECT count(*) FROM iam.schema_migrations WHERE migration_key LIKE 'mqtt_%'"
            ).fetchone()[0]
            == 9
        )


def test_failed_upgrade_preserves_six_baseline_records(target, old_bundle, bundle):  # noqa: F811
    dsn, name = target
    with psycopg.connect(dsn) as connection:
        old_runner.migrate(connection, old_bundle, name, apply=True)
        broken = list(bundle)
        filename, digest, body = broken[-1]
        broken[-1] = (filename, digest, body + "\nSELECT device_upgrade_fault_injection();")
        with pytest.raises(psycopg.errors.UndefinedFunction):
            runner.upgrade(connection, broken, name, apply=True)
        assert connection.execute("SELECT to_regclass('iot.mqtt_device_admissions')").fetchone()[0] is None
        assert (
            connection.execute(
                "SELECT count(*) FROM iam.schema_migrations WHERE migration_key LIKE 'mqtt_%'"
            ).fetchone()[0]
            == 6
        )


def test_fresh_or_wrong_database_is_not_silently_upgraded(target, bundle):  # noqa: F811
    dsn, name = target
    with psycopg.connect(dsn) as connection:
        with pytest.raises(ValueError, match="UNEXPECTED_TARGET_DATABASE"):
            runner.upgrade(connection, bundle, "wrong")
        with pytest.raises(ValueError, match="BASELINE_DRIFT"):
            runner.upgrade(connection, bundle, name)
