"""Explicit reviewed-hash sensor migration bundle; dry-run is the default.

Shares the existing Huahai release lock and MQTT schema advisory lock. No
legacy table drops, data rewrites, credential creation or service restart.
"""

import argparse
import fcntl
import hashlib
import json
import os
import stat
from pathlib import Path

from huahai_iot.runtime import postgres_connection_factory

LEGACY_FILES = (
    "001_configuration_journal.sql",
    "002_template_catalog.sql",
    "003_control_dispatch.sql",
    "004_channel_telemetry.sql",
    "005_measurement_points.sql",
    "006_sensor_documents.sql",
    "007_app_releases.sql",
    "008_runtime_reports.sql",
    "009_channel_public_read.sql",
    "010_channel_rate_limits.sql",
    "011_app_commissioning.sql",
    "012_sensor_document_batches.sql",
)
PRE_DIAGNOSTIC_FILES = LEGACY_FILES + (
    "013_local_document_fallback.sql",
    "014_extraction_reuse.sql",
    "015_draft_discard.sql",
)
DIAGNOSTIC_FILES = PRE_DIAGNOSTIC_FILES + ("016_diagnostic_reads.sql",)
ADDRESS_FILES = DIAGNOSTIC_FILES + ("017_address_maintenance.sql",)
FILES = ADDRESS_FILES + ("018_ld764c_address_profile_v2.sql",)
ALLOWED_BUNDLES = (FILES, ADDRESS_FILES, DIAGNOSTIC_FILES, PRE_DIAGNOSTIC_FILES, LEGACY_FILES)


def load_bundle(directory, manifest):
    expected = json.loads(Path(manifest).read_text())
    if not isinstance(expected, dict) or set(expected) not in (set(item) for item in ALLOWED_BUNDLES):
        raise ValueError("SENSOR_MANIFEST_MEMBERS_INVALID")
    files = next(item for item in ALLOWED_BUNDLES if set(expected) == set(item))
    bundle = []
    for name in files:
        path = Path(directory) / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("SENSOR_MIGRATION_NOT_REGULAR")
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest != expected[name]:
            raise ValueError("SENSOR_MIGRATION_HASH_MISMATCH")
        lines = raw.decode().splitlines()
        if [s.strip() for s in lines if s.strip() in {"BEGIN;", "COMMIT;"}] != ["BEGIN;", "COMMIT;"]:
            raise ValueError("SENSOR_MIGRATION_TRANSACTION_MARKERS")
        if any(s.lstrip().startswith("\\") and s.strip() != "\\set ON_ERROR_STOP on" for s in lines):
            raise ValueError("SENSOR_MIGRATION_META_COMMAND")
        body = "\n".join(s for s in lines if s.strip() not in {"BEGIN;", "COMMIT;", "\\set ON_ERROR_STOP on"})
        bundle.append((name, digest, body))
    return bundle


def migrate(connection, bundle, expected_database, *, apply=False):
    if tuple(item[0] for item in bundle) not in ALLOWED_BUNDLES:
        raise ValueError("SENSOR_MIGRATION_ORDER")
    with connection.transaction():
        if connection.execute("SELECT current_database()").fetchone()[0] != expected_database:
            raise ValueError("UNEXPECTED_TARGET_DATABASE")
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended('huahai-mqtt-schema-v1',73215))")
        for table in (
            "iam.schema_migrations",
            "iot.mqtt_identities",
            "iot.mqtt_device_admissions",
            "iot.simple_device_management",
        ):
            if connection.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0] is None:
                raise ValueError("SENSOR_BASELINE_NOT_READY")
        schema = connection.execute(
            "SELECT r.rolname FROM pg_namespace n JOIN pg_roles r ON r.oid=n.nspowner "
            "WHERE n.nspname='service_rpc'"
        ).fetchone()
        if schema and schema[0] != "huahai_schema_owner":
            raise ValueError("SERVICE_SCHEMA_OWNER_CONFLICT")
        desired = {"sensor_cfg_" + Path(name).stem: (digest, "APPLIED") for name, digest, _ in bundle}
        installed = connection.execute(
            "SELECT migration_key,contract_checksum,status FROM iam.schema_migrations "
            "WHERE migration_key LIKE 'sensor\\_cfg\\_%' ESCAPE '\\'"
        ).fetchall()
        if installed:
            actual = {key: (digest, status) for key, digest, status in installed}
            prefix = dict(list(desired.items())[: len(actual)])
            if len(actual) < len(LEGACY_FILES) or len(actual) > len(desired) or actual != prefix:
                raise ValueError("SENSOR_MIGRATION_DRIFT_OR_PARTIAL")
            if actual == desired:
                return {"status": "ALREADY_APPLIED", "migrations": list(desired)}
        elif connection.execute("SELECT to_regclass('iot.sensor_configuration_versions')").fetchone()[0]:
            raise ValueError("SENSOR_OBJECTS_WITHOUT_MIGRATION_RECORD")
        pending = bundle[len(installed) :]
        if not apply:
            return {
                "status": "READY_NOT_APPLIED",
                "migrations": ["sensor_cfg_" + Path(name).stem for name, _, _ in pending],
            }
        for name, digest, body in pending:
            connection.execute(body)
            connection.execute(
                "INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,details) "
                "VALUES(%s,%s,'APPLIED',jsonb_build_object('source',%s::text,'scope','sensor-config-v1'))",
                ("sensor_cfg_" + Path(name).stem, digest, name),
            )
        return {"status": "APPLIED", "migrations": list(desired)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("dsn", "password-file", "expected-database", "sql-directory", "manifest"):
        parser.add_argument("--" + arg, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    lock = None
    try:
        bundle = load_bundle(args.sql_directory, args.manifest)
        if args.apply:
            lock = os.open(
                "/run/huahai-aquaculture-release.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
            )
            info = os.fstat(lock)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
                raise ValueError("UNSAFE_RELEASE_LOCK")
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        factory = postgres_connection_factory(args.dsn, args.password_file)
        with factory() as connection:
            result = migrate(connection, bundle, args.expected_database, apply=args.apply)
        print(json.dumps(result))
        return 0
    except Exception:
        print(json.dumps({"status": "FAILED", "reason": "SENSOR_MIGRATION_PREFLIGHT_OR_APPLY_FAILED"}))
        return 1
    finally:
        if lock is not None:
            os.close(lock)


if __name__ == "__main__":
    raise SystemExit(main())
