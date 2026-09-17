"""Disposable PostgreSQL proof of fixed-role login provisioning."""

# ruff: noqa: F401,F811 -- shared disposable database fixture
import hashlib
import importlib.util
import json
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from test_mqtt_admin_postgres import db


def module(name):
    path = Path(__file__).resolve().parents[2] / "scripts" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def test_fixed_operator_login_is_dry_run_first_nonprivileged_and_never_rotated(db, tmp_path, monkeypatch):
    migrations = module("apply_sensor_config_migrations")
    root = Path(__file__).resolve().parents[2] / "sql/postgresql/sensor_config"
    manifest = tmp_path / "hashes.json"
    manifest.write_text(
        json.dumps(
            {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in migrations.FILES}
        )
    )
    provisioner = module("provision_sensor_database_login")
    login = "sensor_role_test_" + uuid4().hex
    monkeypatch.setitem(provisioner.IDENTITIES, "release", (login, "huahai_release_operator"))
    created = False
    try:
        with psycopg.connect(db[0]) as connection:
            database = connection.execute("SELECT current_database()").fetchone()[0]
            connection.commit()
            migrations.migrate(connection, migrations.load_bundle(root, manifest), database, apply=True)
            assert provisioner.provision(connection, "release", database)["status"] == "READY_NOT_APPLIED"
            assert connection.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (login,)).fetchone() is None
            connection.commit()
            with pytest.raises(ValueError, match="UNEXPECTED_TARGET_DATABASE"):
                provisioner.provision(connection, "release", "wrong-db", "x" * 43, apply=True)
            result = provisioner.provision(connection, "release", database, "x" * 43, apply=True)
            created = True
            assert result["status"] == "CONFIGURED_NOT_STARTED"
            original = connection.execute(
                "SELECT rolpassword FROM pg_authid WHERE rolname=%s", (login,)
            ).fetchone()[0]
            connection.commit()
            assert original.startswith("SCRAM-SHA-256$")
            assert (
                provisioner.provision(connection, "release", database, "y" * 43, apply=True)["status"]
                == "ALREADY_CONFIGURED"
            )
            assert (
                connection.execute("SELECT rolpassword FROM pg_authid WHERE rolname=%s", (login,)).fetchone()[
                    0
                ]
                == original
            )
            flags = connection.execute(
                "SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls "
                "FROM pg_roles WHERE rolname=%s",
                (login,),
            ).fetchone()
            assert not any(flags)
    finally:
        if created:
            with psycopg.connect(db[0]) as connection:
                connection.execute(
                    psycopg.sql.SQL("REVOKE CONNECT ON DATABASE {} FROM {}").format(
                        psycopg.sql.Identifier(database), psycopg.sql.Identifier(login)
                    )
                )
                connection.execute(psycopg.sql.SQL("DROP ROLE {}").format(psycopg.sql.Identifier(login)))
