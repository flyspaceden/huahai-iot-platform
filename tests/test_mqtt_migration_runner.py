import hashlib
import importlib.util
import json
import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "mqtt_migration_runner", ROOT / "scripts/apply_mqtt_migrations.py"
)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


@pytest.fixture
def bundle(tmp_path):
    directory = ROOT / "sql/postgresql/mqtt"
    data = {name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in runner.FILES}
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(data))
    return runner.load_bundle(directory, manifest)


@pytest.fixture
def target(request):
    dsn = os.getenv("HUAI_MQTT_TEST_DSN")
    if not dsn:
        pytest.skip("requires isolated loopback HUAI_MQTT_TEST_DSN")
    assert conninfo_to_dict(dsn).get("host") in {"127.0.0.1", "localhost"}
    name = "mqtt_migration_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute(
            "DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_runtime') "
            "THEN CREATE ROLE huahai_runtime NOLOGIN; END IF; END $$"
        )
        c.execute(f"CREATE DATABASE {name}")

    def cleanup():
        with psycopg.connect(dsn, autocommit=True) as c:
            c.execute(f"DROP DATABASE {name} WITH (FORCE)")

    request.addfinalizer(cleanup)
    target_dsn = make_conninfo(dsn, dbname=name)
    files = [ROOT / "sql/postgresql/001_schema.sql", ROOT / "sql/postgresql/002_demo_seed.sql"]
    files += [
        p
        for p in sorted((ROOT / "sql/postgresql/migrations").glob("*.sql"))
        if not p.name.endswith("_rollback.sql")
    ]
    with psycopg.connect(target_dsn) as c:
        for path in files:
            c.execute(
                "\n".join(
                    line for line in path.read_text().splitlines() if not line.lstrip().startswith("\\")
                )
            )
    return target_dsn, name


def test_preflight_is_readonly_and_six_migrations_commit_together(target, bundle):
    dsn, name = target
    with psycopg.connect(dsn) as c:
        assert runner.migrate(c, bundle, name)["status"] == "READY_NOT_APPLIED"
        assert c.execute("SELECT to_regclass('iot.mqtt_identities')").fetchone()[0] is None
        c.commit()
        assert runner.migrate(c, bundle, name, apply=True)["status"] == "APPLIED"
        assert runner.migrate(c, bundle, name, apply=True)["status"] == "ALREADY_APPLIED"
        assert (
            c.execute(
                "SELECT count(*) FROM iam.schema_migrations WHERE migration_key LIKE 'mqtt_%'"
            ).fetchone()[0]
            == 6
        )


def test_late_failure_rolls_back_all_ddl_and_migration_records(target, bundle):
    dsn, name = target
    broken = list(bundle)
    filename, checksum, sql = broken[-1]
    broken[-1] = (filename, checksum, sql + "\nSELECT absent_function_for_fault_injection();")
    with psycopg.connect(dsn) as c:
        with pytest.raises(psycopg.errors.UndefinedFunction):
            runner.migrate(c, broken, name, apply=True)
        assert c.execute("SELECT to_regclass('iot.mqtt_identities')").fetchone()[0] is None
        assert (
            c.execute(
                "SELECT count(*) FROM iam.schema_migrations WHERE migration_key LIKE 'mqtt_%'"
            ).fetchone()[0]
            == 0
        )


def test_wrong_database_or_untracked_objects_fail_closed(target, bundle):
    dsn, name = target
    with psycopg.connect(dsn) as c:
        with pytest.raises(ValueError, match="UNEXPECTED_TARGET_DATABASE"):
            runner.migrate(c, bundle, "wrong", apply=True)
        c.execute("CREATE TABLE iot.mqtt_orphan(value integer)")
        c.commit()
        with pytest.raises(ValueError, match="OBJECTS_WITHOUT"):
            runner.migrate(c, bundle, name, apply=True)


def test_hash_drift_does_not_reapply(target, bundle):
    dsn, name = target
    with psycopg.connect(dsn) as c:
        runner.migrate(c, bundle, name, apply=True)
        c.execute(
            "UPDATE iam.schema_migrations SET contract_checksum=%s WHERE migration_key=%s",
            ("0" * 64, "mqtt_001_mqtt_ingress"),
        )
        c.commit()
        with pytest.raises(ValueError, match="DRIFT_OR_PARTIAL"):
            runner.migrate(c, bundle, name, apply=True)


def test_manifest_must_match_committed_sources(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({name: "0" * 64 for name in runner.FILES}))
    with pytest.raises(ValueError, match="HASH_MISMATCH"):
        runner.load_bundle(ROOT / "sql/postgresql/mqtt", manifest)
