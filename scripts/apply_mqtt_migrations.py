"""Explicit MQTT-only migration runner: exact hashes, single transaction, no drops."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from huahai_iot.runtime import postgres_connection_factory

FILES = (
    "001_mqtt_ingress.sql",
    "002_rate_limit.sql",
    "003_identity_lifecycle.sql",
    "004_receipt_delivery.sql",
    "005_admin_requests.sql",
    "006_request_approval.sql",
)
TABLES = {
    "mqtt_identities",
    "mqtt_bindings",
    "mqtt_received",
    "mqtt_receipts",
    "mqtt_rejections",
    "mqtt_rate_buckets",
    "mqtt_admin_requests",
    "mqtt_request_decisions",
}


def load_bundle(directory, manifest):
    expected = json.loads(Path(manifest).read_text())
    if set(expected) != set(FILES):
        raise ValueError("MQTT_MIGRATION_MANIFEST_MEMBERS")
    bundle = []
    for name in FILES:
        raw = (Path(directory) / name).read_bytes()
        checksum = hashlib.sha256(raw).hexdigest()
        if checksum != expected[name]:
            raise ValueError("MQTT_MIGRATION_HASH_MISMATCH")
        lines = raw.decode().splitlines()
        markers = [line.strip() for line in lines if line.strip() in {"BEGIN;", "COMMIT;"}]
        if markers != ["BEGIN;", "COMMIT;"]:
            raise ValueError("MQTT_MIGRATION_TRANSACTION_MARKERS")
        # These reviewed scripts have exactly one outer BEGIN/COMMIT each.
        # Remove only those exact standalone markers to commit all six together.
        body = "\n".join(line for line in lines if line.strip() not in {"BEGIN;", "COMMIT;"})
        bundle.append((name, checksum, body))
    return bundle


def migrate(connection, bundle, expected_database, *, apply=False):
    if tuple(item[0] for item in bundle) != FILES:
        raise ValueError("MQTT_MIGRATION_ORDER")
    with connection.transaction():
        if connection.execute("SELECT current_database()").fetchone()[0] != expected_database:
            raise ValueError("UNEXPECTED_TARGET_DATABASE")
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended('huahai-mqtt-schema-v1',73215))")
        rows = connection.execute(
            "SELECT migration_key,status FROM iam.schema_migrations "
            "WHERE migration_key IN ('020_admin_advice_ingest_visibility','021_aquaculture_alerts')"
        ).fetchall()
        if dict(rows) != {
            "020_admin_advice_ingest_visibility": "APPLIED",
            "021_aquaculture_alerts": "APPLIED",
        }:
            raise ValueError("DEPLOYED_BASELINE_NOT_READY")
        for role in ("huahai_mqtt", "huahai_mqtt_provisioner"):
            attributes = connection.execute(
                "SELECT rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolreplication,"
                "rolbypassrls FROM pg_roles WHERE rolname=%s",
                (role,),
            ).fetchone()
            if attributes and any(attributes):
                raise ValueError("UNSAFE_EXISTING_MQTT_GROUP_ROLE")
            if connection.execute(
                "SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.member "
                "WHERE r.rolname=%s LIMIT 1",
                (role,),
            ).fetchone():
                raise ValueError("UNSAFE_MQTT_GROUP_INHERITANCE")
        keys = ["mqtt_" + Path(name).stem for name, _, _ in bundle]
        installed = connection.execute(
            "SELECT migration_key,contract_checksum,status FROM iam.schema_migrations "
            "WHERE migration_key LIKE 'mqtt\\_%' ESCAPE '\\'",
        ).fetchall()
        objects = {
            row[0]
            for row in connection.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname='iot' "
                "AND tablename LIKE 'mqtt\\_%' ESCAPE '\\'"
            ).fetchall()
        }
        if installed:
            actual = {key: (checksum, status) for key, checksum, status in installed}
            desired = {key: (item[1], "APPLIED") for key, item in zip(keys, bundle, strict=True)}
            if actual != desired or objects != TABLES:
                raise ValueError("MQTT_MIGRATION_DRIFT_OR_PARTIAL")
            return {"status": "ALREADY_APPLIED", "migrations": keys}
        if objects:
            raise ValueError("MQTT_OBJECTS_WITHOUT_MIGRATION_RECORD")
        if not apply:
            return {"status": "READY_NOT_APPLIED", "migrations": keys}
        for key, (name, checksum, body) in zip(keys, bundle, strict=True):
            connection.execute(body)
            connection.execute(
                "INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,details) "
                "VALUES(%s,%s,'APPLIED',jsonb_build_object('source',%s::text,'scope','mqtt-step1'))",
                (key, checksum, name),
            )
        actual_tables = {
            row[0]
            for row in connection.execute("SELECT tablename FROM pg_tables WHERE schemaname='iot'").fetchall()
        }
        if not actual_tables >= TABLES:
            raise ValueError("MQTT_POST_MIGRATION_SCHEMA_INCOMPLETE")
        return {"status": "APPLIED", "migrations": keys}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", required=True)
    parser.add_argument("--password-file", required=True)
    parser.add_argument("--expected-database", required=True)
    parser.add_argument("--sql-directory", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        bundle = load_bundle(args.sql_directory, args.manifest)
        connect = postgres_connection_factory(args.dsn, args.password_file)
        with connect() as connection:
            result = migrate(connection, bundle, args.expected_database, apply=args.apply)
        print(json.dumps(result))
        return 0
    except Exception:
        print(json.dumps({"status": "FAILED", "reason": "MQTT_MIGRATION_PREFLIGHT_OR_APPLY_FAILED"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
