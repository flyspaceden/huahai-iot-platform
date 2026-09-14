"""Explicit additive 006 -> 009 upgrade; never replay baseline SQL or drop data."""

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path

from huahai_iot.runtime import postgres_connection_factory

spec = importlib.util.spec_from_file_location(
    "mqtt_baseline", Path(__file__).with_name("apply_mqtt_migrations.py")
)
baseline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(baseline)
ADDITIONS = ("007_device_admission_records.sql", "008_device_requests.sql", "009_device_execution.sql")
FILES = baseline.FILES + ADDITIONS
TABLES = baseline.TABLES | {"mqtt_device_admissions"}


def load_bundle(directory, manifest):
    hashes = json.loads(Path(manifest).read_text())
    if set(hashes) != set(FILES):
        raise ValueError("DEVICE_MANIFEST_MEMBERS")
    bundle = []
    for name in FILES:
        raw = (Path(directory) / name).read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest != hashes[name]:
            raise ValueError("DEVICE_SQL_HASH_MISMATCH")
        lines = raw.decode().splitlines()
        if [line.strip() for line in lines if line.strip() in ("BEGIN;", "COMMIT;")] != ["BEGIN;", "COMMIT;"]:
            raise ValueError("DEVICE_SQL_TRANSACTION_MARKERS")
        body = "\n".join(line for line in lines if line.strip() not in ("BEGIN;", "COMMIT;"))
        bundle.append((name, digest, body))
    return bundle


def upgrade(connection, bundle, expected_database, *, apply=False):
    if tuple(item[0] for item in bundle) != FILES:
        raise ValueError("DEVICE_MIGRATION_ORDER")
    expected = {"mqtt_" + Path(name).stem: (digest, "APPLIED") for name, digest, _ in bundle}
    old = {key: expected[key] for key in list(expected)[: len(baseline.FILES)]}
    with connection.transaction():
        connection.execute("SET LOCAL lock_timeout='5s'")
        connection.execute("SET LOCAL statement_timeout='120s'")
        if connection.execute("SELECT current_database()").fetchone()[0] != expected_database:
            raise ValueError("UNEXPECTED_TARGET_DATABASE")
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended('huahai-mqtt-schema-v1',73215))")
        actual = {
            row[0]: (row[1], row[2])
            for row in connection.execute(
                "SELECT migration_key,contract_checksum,status FROM iam.schema_migrations "
                "WHERE migration_key LIKE 'mqtt\\_%' ESCAPE '\\'"
            ).fetchall()
        }
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname='iot' "
                "AND tablename LIKE 'mqtt\\_%' ESCAPE '\\'"
            ).fetchall()
        }
        if actual == expected and tables == TABLES:
            return {"status": "ALREADY_UPGRADED"}
        if actual != old or tables != baseline.TABLES:
            raise ValueError("DEVICE_BASELINE_DRIFT_OR_PARTIAL")
        baseline.migrate(connection, bundle[: len(baseline.FILES)], expected_database)
        if not apply:
            return {"status": "READY_NOT_APPLIED", "additions": list(ADDITIONS)}
        for name, digest, body in bundle[len(baseline.FILES) :]:
            connection.execute(body)
            connection.execute(
                """INSERT INTO iam.schema_migrations
                (migration_key,contract_checksum,status,details)
                VALUES(%s,%s,'APPLIED',jsonb_build_object('source',%s::text,'scope','mqtt-device'))""",
                ("mqtt_" + Path(name).stem, digest, name),
            )
        if connection.execute("SELECT to_regclass('iot.mqtt_device_admissions')").fetchone()[0] is None:
            raise ValueError("DEVICE_SCHEMA_INCOMPLETE")
        return {"status": "UPGRADED", "additions": list(ADDITIONS)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", required=True)
    parser.add_argument("--password-file", required=True)
    parser.add_argument("--expected-database", required=True)
    parser.add_argument("--sql-directory", required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        bundle = load_bundle(args.sql_directory, args.manifest)
        connect = postgres_connection_factory(args.dsn, args.password_file)
        with connect() as connection:
            print(json.dumps(upgrade(connection, bundle, args.expected_database, apply=args.apply)))
    except Exception:
        print(json.dumps({"status": "FAILED", "reason": "DEVICE_UPGRADE_FAILED"}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
