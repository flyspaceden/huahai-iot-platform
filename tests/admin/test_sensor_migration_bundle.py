"""Exercise the exact operator migration runner on a disposable baseline."""

# ruff: noqa: F401,F811 -- shared database fixture
import hashlib
import importlib.util
import json
from pathlib import Path

import psycopg
import pytest
from test_mqtt_admin_postgres import db

from huahai_iot_admin.postgres_repository import PostgresAdminRepository


def test_full_bundle_dry_run_apply_replay_and_drift_fail_closed(db, tmp_path):
    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "sensor_bundle_admin", root / "scripts/apply_sensor_config_migrations.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    directory = root / "sql/postgresql/sensor_config"
    manifest = tmp_path / "reviewed.json"
    manifest.write_text(
        json.dumps(
            {name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in module.FILES}
        )
    )
    bundle = module.load_bundle(directory, manifest)
    repository = PostgresAdminRepository(connect_factory=lambda: psycopg.connect(db[1]))
    with pytest.raises(RuntimeError, match="SCHEMA_NOT_READY"):
        repository.validate_sensor_configuration_contract()
    with psycopg.connect(db[0]) as connection:
        database = connection.execute("SELECT current_database()").fetchone()[0]
        connection.commit()
        with pytest.raises(ValueError, match="UNEXPECTED_TARGET_DATABASE"):
            module.migrate(connection, bundle, "wrong-database")
        result = module.migrate(connection, bundle, database)
        assert result["status"] == "READY_NOT_APPLIED"
        assert (
            connection.execute("SELECT to_regclass('iot.sensor_configuration_versions')").fetchone()[0]
            is None
        )
        connection.commit()
        assert module.migrate(connection, bundle, database, apply=True)["status"] == "APPLIED"
        repository.validate_sensor_configuration_contract()
        assert module.migrate(connection, bundle, database, apply=True)["status"] == "ALREADY_APPLIED"
        connection.execute(
            "UPDATE iam.schema_migrations SET contract_checksum=%s WHERE migration_key=%s",
            ("0" * 64, "sensor_cfg_" + Path(module.FILES[0]).stem),
        )
        connection.commit()
        with pytest.raises(ValueError, match="DRIFT_OR_PARTIAL"):
            module.migrate(connection, bundle, database, apply=True)


def test_installed_twelve_upgrade_only_pending_reviewed_migrations(db, tmp_path):
    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "incremental_bundle", root / "scripts/apply_sensor_config_migrations.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    directory = root / "sql/postgresql/sensor_config"
    manifest = tmp_path / "all-reviewed.json"
    manifest.write_text(
        json.dumps(
            {name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in module.FILES}
        )
    )
    full = module.load_bundle(directory, manifest)
    with psycopg.connect(db[0]) as connection:
        database = connection.execute("SELECT current_database()").fetchone()[0]
        connection.commit()
        module.migrate(connection, full[:12], database, apply=True)
        preflight = module.migrate(connection, full, database)
        assert preflight["status"] == "READY_NOT_APPLIED"
        assert len(preflight["migrations"]) == 3
        module.migrate(connection, full, database, apply=True)
        assert module.migrate(connection, full, database)["status"] == "ALREADY_APPLIED"
