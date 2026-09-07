from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BASE_SCHEMA_PATH = ROOT / "sql" / "postgresql" / "001_schema.sql"
MIGRATION_PATH = (
    ROOT / "sql" / "postgresql" / "migrations" / "004_admin_foundation.sql"
)
ROLLBACK_PATH = (
    ROOT
    / "sql"
    / "postgresql"
    / "migrations"
    / "004_admin_foundation_rollback.sql"
)

MIGRATION = MIGRATION_PATH.read_text(encoding="utf-8")
ROLLBACK = ROLLBACK_PATH.read_text(encoding="utf-8")


def _assert_tables(sql: str, schema: str, table_names: set[str]) -> None:
    for table_name in table_names:
        pattern = (
            rf"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+"
            rf"{re.escape(schema)}\.{re.escape(table_name)}\s*\("
        )
        assert re.search(pattern, sql, flags=re.IGNORECASE), table_name


def _without_psql_meta(sql: str) -> str:
    return "\n".join(
        line for line in sql.splitlines() if not line.lstrip().startswith("\\")
    )


def test_phase0_is_transactional_versioned_and_reentrant() -> None:
    assert "\\set ON_ERROR_STOP on" in MIGRATION
    assert re.search(r"\bBEGIN\s*;", MIGRATION)
    assert MIGRATION.rstrip().endswith("COMMIT;")
    assert "iam.schema_migrations" in MIGRATION
    assert "004_admin_foundation:v4:2026-09-02-default-privilege-remediation" in MIGRATION
    assert "ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_rpc_owner\n  REVOKE EXECUTE" in MIGRATION
    assert "ALTER DEFAULT PRIVILEGES FOR ROLE huahai_schema_owner\n  REVOKE EXECUTE" in MIGRATION
    assert "checksum mismatch" in MIGRATION
    assert "ON CONFLICT (migration_key) DO UPDATE" in MIGRATION
    assert MIGRATION.count("CREATE TABLE IF NOT EXISTS") >= 22
    assert "ADD COLUMN IF NOT EXISTS" in MIGRATION


def test_iam_contract_contains_fixed_rbac_sessions_mfa_and_scopes() -> None:
    _assert_tables(
        MIGRATION,
        "iam",
        {
            "schema_migrations",
            "admin_users",
            "admin_mfa_credentials",
            "admin_recovery_codes",
            "roles",
            "permissions",
            "user_roles",
            "role_permissions",
            "user_organization_scopes",
            "user_station_scopes",
            "admin_sessions",
            "login_events",
            "change_requests",
            "change_request_reviews",
            "change_request_applications",
            "idempotency_requests",
            "security_audit_events",
        },
    )
    fixed_roles = {
        "PLATFORM_SUPER_ADMIN",
        "ORG_ADMIN",
        "STATION_OPERATOR",
        "INSPECTOR",
        "AI_ANALYST",
        "REVIEWER",
        "CONTROL_OPERATOR",
        "AUDITOR",
        "VIEWER",
    }
    for role_code in fixed_roles:
        assert f"('{role_code}'," in MIGRATION
    assert "CHECK (password_hash LIKE '$argon2id$%')" in MIGRATION
    assert "secret_ciphertext BYTEA" in MIGRATION
    assert "last_accepted_counter" in MIGRATION
    assert "session_family_id" in MIGRATION
    assert "rotated_from_hash" in MIGRATION
    assert "reuse_detected_at" in MIGRATION
    assert "maker cannot review own request" in MIGRATION
    assert "review binding does not exactly match submitted request" in MIGRATION
    assert "high-privilege role requires enrolled TOTP MFA" in MIGRATION
    assert "idempotency identity and request hash are immutable" in MIGRATION


def test_business_foundation_has_all_typed_evidence_and_safety_tables() -> None:
    _assert_tables(
        MIGRATION,
        "iot",
        {
            "gateway_credentials",
            "sensor_calibrations",
            "inspection_revisions",
            "metric_definition_versions",
            "telemetry_corrections",
            "decision_evidence_items",
            "advice_feedback_events",
            "admin_jobs",
            "feeding_daily_ledgers",
            "feeding_reservations",
            "feeder_safety_states",
            "feeding_evidence_snapshots",
        },
    )
    assert "credential_hash CHAR(64)" in MIGRATION
    assert "credential_secret" not in MIGRATION.lower()
    assert "source_type TEXT NOT NULL DEFAULT 'MANUAL'" in MIGRATION
    assert "'LEGACY_IMPORT'" in MIGRATION
    assert "evidence_type IN ('OBSERVATION', 'INSPECTION', 'CALIBRATION', 'BATCH')" in MIGRATION
    assert "num_nonnulls(observation_event_id, inspection_id, calibration_id, batch_id) = 1" in MIGRATION
    assert "reserved_kg + executed_kg <= daily_limit_kg" in MIGRATION
    assert "Local command-preparation lock; not a remote emergency-stop receipt" in MIGRATION


def test_defaults_versions_state_machines_and_facts_fail_closed() -> None:
    for table_name, default_status in (
        ("organizations", "INACTIVE"),
        ("stations", "INACTIVE"),
        ("sensors", "INACTIVE"),
        ("production_batches", "PLANNED"),
    ):
        assert (
            f"ALTER TABLE iot.{table_name} ALTER COLUMN status SET DEFAULT "
            f"'{default_status}'"
        ) in MIGRATION
    for guarded_object in (
        "organizations_no_delete",
        "stations_no_delete",
        "gateways_no_delete",
        "sensors_no_delete",
        "production_batches_no_delete",
        "inspection_records_no_delete",
        "observation_events_immutable",
        "inspection_assets_immutable",
        "ingest_messages_no_delete",
    ):
        assert guarded_object in MIGRATION
    assert "terminal inbox record is immutable" in MIGRATION
    assert "finalized inspection is immutable; create an inspection revision" in MIGRATION
    assert "ACTIVE gateway requires active station, serial number, and valid credential" in MIGRATION
    assert "ACTIVE sensor requires a current calibration version" in MIGRATION
    assert "metric current row must match its EFFECTIVE immutable version" in MIGRATION
    assert "new approved correction must extend the current leaf" in MIGRATION
    assert "approved correction chain cannot fork" in MIGRATION


def test_ai_and_feeding_gates_exclude_test_data_and_freeze_evidence() -> None:
    assert "event.source_type IN ('TEST_GENERATOR', 'AI_DERIVED')" in MIGRATION
    assert "approved advice requires typed evidence items" in MIGRATION
    assert "exact IAM review, request, scope, version, and evidence binding" in MIGRATION
    assert "decision evidence set is frozen after review" in MIGRATION
    assert "feeding approval requires six GOOD typed evidence classes" in MIGRATION
    assert "feeding plan cannot use generated, invalidated, or poor-quality observations" in MIGRATION
    assert "local feeder safety lock blocks command preparation" in MIGRATION
    assert "feeding command requires a locked current daily reservation" in MIGRATION
    assert "feeding command requires current approved feeder calibration" in MIGRATION
    assert "feeding command payload must exactly match v2.1 30212 envelope" in MIGRATION
    assert "/dispatch" not in MIGRATION
    assert "POST /feeding/emergency-stop" not in MIGRATION


def test_broad_legacy_privileges_are_revoked_and_admin_has_no_table_grants() -> None:
    assert "REVOKE UPDATE ON TABLE iot.ingest_messages FROM huahai_worker" in MIGRATION
    assert "GRANT UPDATE (status, attempts, next_attempt_at, processed_at, last_error)" in MIGRATION
    assert "REVOKE SELECT ON TABLE iot.ingest_messages FROM huahai_ai" in MIGRATION
    assert "raw_json" not in re.search(
        r"GRANT SELECT \((.*?)\) ON TABLE iot\.ingest_messages TO huahai_ai",
        MIGRATION,
        flags=re.DOTALL,
    ).group(1)
    assert "REVOKE UPDATE ON TABLE iot.inspection_records FROM huahai_inspection" in MIGRATION
    assert "REVOKE UPDATE ON TABLE iot.feeding_plans FROM huahai_control" in MIGRATION
    assert "REVOKE ALL ON ALL TABLES IN SCHEMA iam FROM PUBLIC" in MIGRATION
    assert "REVOKE ALL ON ALL TABLES IN SCHEMA iam FROM huahai_admin_login" in MIGRATION
    assert not re.search(r"\bGRANT\b[^;]*\bTO\s+huahai_admin_login\b", MIGRATION, re.DOTALL)
    assert "PASSWORD '" not in MIGRATION


def test_rollback_is_explicitly_non_destructive_and_keeps_hardening() -> None:
    assert "ROLLED_BACK_PRESERVED" in ROLLBACK
    assert "ADMIN_FOUNDATION_DISABLED_EVIDENCE_PRESERVED" in ROLLBACK
    assert "ALTER ROLE huahai_admin_login NOLOGIN" in ROLLBACK
    assert "broad_legacy_grants_restored', false" in ROLLBACK
    assert "physical_schema_removed', false" in ROLLBACK
    destructive = r"\b(?:DROP\s+(?:TABLE|SCHEMA)|TRUNCATE(?:\s+TABLE)?|DELETE\s+FROM)\b"
    assert not re.search(destructive, ROLLBACK, flags=re.IGNORECASE)
    assert "GRANT UPDATE ON TABLE iot.ingest_messages" not in ROLLBACK
    assert "GRANT SELECT ON TABLE iot.ingest_messages" not in ROLLBACK


def test_isolated_postgresql_apply_reapply_and_preserving_rollback() -> None:
    dsn = os.getenv("HUAI_PHASE0_TEST_DSN")
    if not dsn:
        pytest.skip("set HUAI_PHASE0_TEST_DSN to an explicitly isolated PostgreSQL database")

    psycopg = pytest.importorskip("psycopg")
    with psycopg.connect(dsn, autocommit=True) as connection:
        database_name = connection.info.dbname or ""
        if not database_name.startswith("huahai_phase0_test_"):
            pytest.fail(
                "HUAI_PHASE0_TEST_DSN database name must start with huahai_phase0_test_"
            )
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regclass('iot.organizations')")
            if cursor.fetchone()[0] is not None:
                pytest.fail("isolated Phase 0 database must start without the iot schema")

            cursor.execute(_without_psql_meta(BASE_SCHEMA_PATH.read_text(encoding="utf-8")))
            cursor.execute("CREATE ROLE phase0_dirty_parent NOLOGIN")
            cursor.execute("CREATE ROLE phase0_dirty_member NOLOGIN")
            cursor.execute("GRANT phase0_dirty_parent TO huahai_ai")
            cursor.execute("GRANT huahai_control TO phase0_dirty_member")
            # A pre-existing runtime value must be labelled as a runtime snapshot,
            # never falsely promoted to the frozen 001 source baseline.
            cursor.execute(
                "UPDATE iot.metric_definitions SET name = 'runtime-dirty-name' WHERE code = 40105"
            )
            cursor.execute(_without_psql_meta(MIGRATION))
            cursor.execute("SET search_path = iot, iam, public")
            cursor.execute(_without_psql_meta(MIGRATION))
            cursor.execute("RESET search_path")
            cursor.execute(
                """
                SELECT status,
                       to_regclass('iam.admin_users') IS NOT NULL,
                       to_regclass('iot.telemetry_corrections') IS NOT NULL,
                       has_column_privilege(
                         'huahai_ai', 'iot.ingest_messages', 'raw_json', 'SELECT'
                       )
                FROM iam.schema_migrations
                WHERE migration_key = '004_admin_foundation'
                """
            )
            assert cursor.fetchone() == ("APPLIED", True, True, False)

            cursor.execute(
                """
                SELECT name, source_document_ref
                FROM iot.metric_definition_versions
                WHERE code = 40105 AND version_no = 1
                """
            )
            assert cursor.fetchone() == (
                "runtime-dirty-name",
                "pre-004 runtime snapshot; requires source reconciliation",
            )

            # Reapplying from another search_path leaves exactly one stable
            # version trigger and a normal update increments exactly once.
            cursor.execute(
                """
                INSERT INTO iot.organizations (name) VALUES ('behavior-org')
                RETURNING organization_id, version, status
                """
            )
            organization_id, version, status = cursor.fetchone()
            assert (version, status) == (1, "INACTIVE")
            cursor.execute(
                "UPDATE iot.organizations SET name = 'behavior-org-2' "
                "WHERE organization_id = %s RETURNING version",
                (organization_id,),
            )
            assert cursor.fetchone()[0] == 2
            cursor.execute(
                """
                SELECT count(*)
                FROM pg_trigger
                WHERE tgrelid = 'iot.organizations'::regclass
                  AND tgname LIKE '%version_guard' AND NOT tgisinternal
                """
            )
            assert cursor.fetchone()[0] == 1

            cursor.execute(
                """
                SELECT count(*)
                FROM pg_roles
                WHERE rolname = ANY (ARRAY[
                  'huahai_ingest', 'huahai_worker', 'huahai_api', 'huahai_ai',
                  'huahai_inspection', 'huahai_control', 'huahai_backup'
                ])
                  AND NOT rolcanlogin AND NOT rolinherit AND NOT rolbypassrls
                """
            )
            assert cursor.fetchone()[0] == 7
            cursor.execute(
                """
                SELECT count(*)
                FROM pg_auth_members membership
                JOIN pg_roles member ON member.oid = membership.member
                WHERE member.rolname = 'huahai_admin_login'
                """
            )
            assert cursor.fetchone()[0] == 0
            cursor.execute(
                """
                SELECT count(*) FROM pg_auth_members membership
                JOIN pg_roles parent ON parent.oid = membership.roleid
                JOIN pg_roles member ON member.oid = membership.member
                WHERE parent.rolname IN ('phase0_dirty_parent', 'huahai_control')
                   OR member.rolname IN ('huahai_ai', 'phase0_dirty_member')
                """
            )
            assert cursor.fetchone()[0] == 0
            cursor.execute(
                """
                SELECT array_agg(namespace.nspname ORDER BY namespace.nspname)
                FROM pg_namespace namespace
                JOIN pg_roles owner_role ON owner_role.oid = namespace.nspowner
                WHERE namespace.nspname IN ('iam', 'iot')
                  AND owner_role.rolname = 'huahai_schema_owner'
                  AND NOT owner_role.rolcanlogin
                """
            )
            assert cursor.fetchone()[0] == ["iam", "iot"]
            cursor.execute(
                """
                SELECT count(*)
                FROM pg_constraint
                WHERE conrelid = 'iot.organizations'::regclass
                  AND conname = 'phase0_organizations_version_positive_ck'
                """
            )
            assert cursor.fetchone()[0] == 1

            # Maker-checker reviews bind every security-relevant dimension and
            # an APPLIED request/result can be consumed only once.
            user_ids: dict[str, object] = {}
            for login_name in ("maker", "reviewer", "applier", "other"):
                cursor.execute(
                    """
                    INSERT INTO iam.admin_users (
                      login_name, display_name, password_hash, status
                    ) VALUES (%s, %s, '$argon2id$behavior-only', 'ACTIVE')
                    RETURNING user_id
                    """,
                    (login_name, login_name),
                )
                user_ids[login_name] = cursor.fetchone()[0]
            payload_hash = "a" * 64
            scope_hash = "b" * 64
            evidence_hash = "c" * 64
            plan_hash = "d" * 64
            result_hash = "e" * 64
            cursor.execute(
                """
                INSERT INTO iam.change_requests (
                  action, object_type, object_id, payload, payload_hash,
                  base_version, scope_hash, evidence_hash, plan_hash,
                  approval_policy, expires_at, created_by, intended_applier_id
                ) VALUES (
                  'test:apply', 'test_object', 'object-1', '{}'::jsonb, %s,
                  1, %s, %s, %s, '{"required_approvals":1}'::jsonb,
                  now() + interval '1 hour', %s, %s
                ) RETURNING request_id
                """,
                (
                    payload_hash,
                    scope_hash,
                    evidence_hash,
                    plan_hash,
                    user_ids["maker"],
                    user_ids["applier"],
                ),
            )
            request_id = cursor.fetchone()[0]
            cursor.execute(
                """
                UPDATE iam.change_requests
                SET status = 'PENDING_REVIEW', submitted_by = %s, submitted_at = now()
                WHERE request_id = %s
                """,
                (user_ids["maker"], request_id),
            )
            with pytest.raises(psycopg.errors.RaiseException):
                cursor.execute(
                    """
                    INSERT INTO iam.change_request_reviews (
                      request_id, reviewer_id, sequence_no, decision,
                      action, object_type, object_id, base_version,
                      payload_hash, scope_hash, evidence_hash, plan_hash,
                      intended_applier_id
                    ) VALUES (
                      %s, %s, 1, 'APPROVE', 'wrong:action', 'test_object',
                      'object-1', 1, %s, %s, %s, %s, %s
                    )
                    """,
                    (
                        request_id,
                        user_ids["reviewer"],
                        payload_hash,
                        scope_hash,
                        evidence_hash,
                        plan_hash,
                        user_ids["applier"],
                    ),
                )
            cursor.execute(
                """
                INSERT INTO iam.change_request_reviews (
                  request_id, reviewer_id, sequence_no, decision,
                  action, object_type, object_id, base_version,
                  payload_hash, scope_hash, evidence_hash, plan_hash,
                  intended_applier_id
                ) VALUES (
                  %s, %s, 1, 'APPROVE', 'test:apply', 'test_object',
                  'object-1', 1, %s, %s, %s, %s, %s
                )
                """,
                (
                    request_id,
                    user_ids["reviewer"],
                    payload_hash,
                    scope_hash,
                    evidence_hash,
                    plan_hash,
                    user_ids["applier"],
                ),
            )
            cursor.execute(
                "UPDATE iam.change_requests SET status = 'APPROVED' WHERE request_id = %s",
                (request_id,),
            )
            with pytest.raises(psycopg.errors.RaiseException):
                cursor.execute(
                    """
                    UPDATE iam.change_requests
                    SET status = 'APPLIED', applied_by = %s, applied_at = now(),
                        application_result_hash = %s
                    WHERE request_id = %s
                    """,
                    (user_ids["other"], result_hash, request_id),
                )
            cursor.execute(
                """
                UPDATE iam.change_requests
                SET status = 'APPLIED', applied_by = %s, applied_at = now(),
                    application_result_hash = %s
                WHERE request_id = %s
                """,
                (user_ids["applier"], result_hash, request_id),
            )
            with pytest.raises(psycopg.errors.RaiseException):
                cursor.execute(
                    "UPDATE iam.change_requests SET apply_result_ref = 'rewritten' "
                    "WHERE request_id = %s",
                    (request_id,),
                )
            consume_params = (
                request_id,
                "test:apply",
                "test_object",
                "object-1",
                None,
                None,
                1,
                payload_hash,
                scope_hash,
                evidence_hash,
                user_ids["applier"],
                result_hash,
            )
            cursor.execute(
                "SELECT iam.consume_applied_change_request(" + ",".join(["%s"] * 12) + ")",
                consume_params,
            )
            with pytest.raises(psycopg.errors.RaiseException):
                cursor.execute(
                    "SELECT iam.consume_applied_change_request("
                    + ",".join(["%s"] * 12)
                    + ")",
                    consume_params,
                )

            # Strongly typed feeding evidence rejects a batch masquerading as
            # any measurement and computes the accepted snapshot hash in DB.
            cursor.execute(
                "UPDATE iot.organizations SET status = 'ACTIVE' WHERE organization_id = %s",
                (organization_id,),
            )
            cursor.execute(
                """
                INSERT INTO iot.stations (
                  organization_id, station_code, name, station_type
                ) VALUES (%s, 'behavior-station', 'Behavior Station', 'AQUACULTURE')
                RETURNING station_id
                """,
                (organization_id,),
            )
            station_id = cursor.fetchone()[0]
            cursor.execute(
                "UPDATE iot.stations SET status = 'ACTIVE' WHERE station_id = %s",
                (station_id,),
            )
            cursor.execute(
                """
                INSERT INTO iot.production_batches (
                  station_id, batch_code, species, start_date
                ) VALUES (%s, 'behavior-batch', 'fish', current_date)
                RETURNING batch_id
                """,
                (station_id,),
            )
            batch_id = cursor.fetchone()[0]
            cursor.execute(
                """
                INSERT INTO iot.feeding_plans (
                  plan_id, batch_id, submitted_by, target_kg,
                  planned_windows, factors, calibration_version, expires_at
                ) VALUES (
                  'behavior-plan', %s, 'maker', 10,
                  '{}'::jsonb, '{}'::jsonb, 'feed-v1', now() + interval '1 day'
                )
                """,
                (batch_id,),
            )
            cursor.execute(
                """
                INSERT INTO iot.ingest_messages (
                  fingerprint, observation_key, node_id, metric_code,
                  source_type, quality, time_source, raw_json
                ) VALUES (%s, %s, 'behavior-node', 42403,
                  'DEVICE', 'GOOD', 'SERVER_RECEIVE', '{}'::jsonb)
                RETURNING message_id
                """,
                ("1" * 64, "2" * 64),
            )
            ingest_id = cursor.fetchone()[0]
            cursor.execute(
                """
                INSERT INTO iot.observation_events (
                  ingest_message_id, station_id, batch_id, metric_code,
                  value_text, observed_at, source_type, quality, time_source
                ) VALUES (%s, %s, %s, 42403, '100', now(),
                  'DEVICE', 'GOOD', 'SERVER_RECEIVE')
                RETURNING event_id, observed_at
                """,
                (ingest_id, station_id, batch_id),
            )
            event_id, observed_at = cursor.fetchone()
            with pytest.raises(psycopg.errors.RaiseException):
                cursor.execute(
                    """
                    INSERT INTO iot.feeding_evidence_snapshots (
                      plan_id, evidence_type, batch_id, value_numeric, unit,
                      source_type, quality, observed_at, snapshot_hash
                    ) VALUES (
                      'behavior-plan', 'FISH_QUANTITY', %s, 100, '尾',
                      'MANUAL', 'GOOD', now(), %s
                    )
                    """,
                    (batch_id, "f" * 64),
                )
            cursor.execute(
                """
                INSERT INTO iot.feeding_evidence_snapshots (
                  plan_id, evidence_type, observation_event_id,
                  value_numeric, unit, source_type, quality,
                  observed_at, snapshot_hash
                ) VALUES (
                  'behavior-plan', 'FISH_QUANTITY', %s,
                  100, '尾', 'DEVICE', 'GOOD', %s, %s
                ) RETURNING snapshot_hash
                """,
                (event_id, observed_at, "f" * 64),
            )
            stored_hash = cursor.fetchone()[0]
            assert len(stored_hash) == 64 and stored_hash != "f" * 64
            with pytest.raises(psycopg.errors.RaiseException):
                cursor.execute(
                    """
                    INSERT INTO iot.feeding_evidence_snapshots (
                      plan_id, evidence_type, observation_event_id,
                      value_numeric, unit, source_type, quality,
                      observed_at, snapshot_hash
                    ) VALUES (
                      'behavior-plan', 'CLIMATE', %s,
                      100, '尾', 'DEVICE', 'GOOD', %s, %s
                    )
                    """,
                    (event_id, observed_at, "0" * 64),
                )

            # LEGACY_IMPORT is historical evidence only: it cannot reactivate
            # a sensor or support production feeding/AI approval.
            cursor.execute(
                """
                INSERT INTO iot.gateways (
                  station_id, gateway_code, node_id, serial_no
                ) VALUES (
                  %s, 'behavior-gateway', 'behavior-gateway-node', 'legacy-serial'
                ) RETURNING gateway_id
                """,
                (station_id,),
            )
            gateway_id = cursor.fetchone()[0]
            cursor.execute(
                """
                INSERT INTO iot.sensors (
                  gateway_id, sensor_code, metric_code
                ) VALUES (%s, 'behavior-do-sensor', 41206)
                RETURNING sensor_id
                """,
                (gateway_id,),
            )
            sensor_id = cursor.fetchone()[0]
            cursor.execute(
                """
                INSERT INTO iot.sensor_calibrations (
                  sensor_id, version_no, version_label, parameters,
                  calibrated_by, calibrated_at, valid_from, due_at,
                  source_type, evidence_hash
                ) VALUES (
                  %s, 1, 'legacy-v1', '{}'::jsonb, 'legacy-import',
                  now(), now(), now() + interval '1 day',
                  'LEGACY_IMPORT', %s
                ) RETURNING calibration_id, calibrated_at
                """,
                (sensor_id, "8" * 64),
            )
            legacy_calibration_id, calibration_time = cursor.fetchone()
            with pytest.raises(psycopg.errors.RaiseException):
                cursor.execute(
                    "UPDATE iot.sensors SET status = 'ACTIVE' WHERE sensor_id = %s",
                    (sensor_id,),
                )
            with pytest.raises(psycopg.errors.RaiseException):
                cursor.execute(
                    """
                    INSERT INTO iot.feeding_evidence_snapshots (
                      plan_id, evidence_type, calibration_id,
                      value_numeric, unit, source_type, quality,
                      observed_at, snapshot_hash
                    ) VALUES (
                      'behavior-plan', 'CALIBRATION', %s,
                      1, 'kg/s', 'MANUAL', 'GOOD', %s, %s
                    )
                    """,
                    (legacy_calibration_id, calibration_time, "7" * 64),
                )
            cursor.execute(
                """
                INSERT INTO iot.ingest_messages (
                  fingerprint, observation_key, gateway_id, node_id, metric_code,
                  source_type, quality, time_source, raw_json
                ) VALUES (%s, %s, %s, 'behavior-gateway-node', 41206,
                  'DEVICE', 'GOOD', 'SERVER_RECEIVE', '{}'::jsonb)
                RETURNING message_id
                """,
                ("3" * 64, "4" * 64, gateway_id),
            )
            water_ingest_id = cursor.fetchone()[0]
            cursor.execute(
                """
                INSERT INTO iot.observation_events (
                  ingest_message_id, station_id, batch_id, metric_code,
                  value_text, observed_at, source_type, quality, time_source
                ) VALUES (%s, %s, %s, 41206, '6.8', now(),
                  'DEVICE', 'GOOD', 'SERVER_RECEIVE')
                RETURNING event_id, observed_at
                """,
                (water_ingest_id, station_id, batch_id),
            )
            water_event_id, water_observed_at = cursor.fetchone()
            cursor.execute(
                """
                INSERT INTO iot.decision_advice (
                  advice_id, station_id, batch_id, advice_type, severity,
                  title, content, snapshot_hash, generated_by, valid_until
                ) VALUES (
                  'behavior-advice', %s, %s, 'WATER_QUALITY', 'WARNING',
                  'behavior', 'behavior', %s, 'behavior-model',
                  now() + interval '1 hour'
                )
                """,
                (station_id, batch_id, "6" * 64),
            )
            cursor.execute(
                """
                INSERT INTO iot.decision_evidence_items (
                  advice_id, evidence_type, ingest_message_id,
                  observation_event_id, source_type, quality,
                  observed_at, snapshot_hash, generated_by
                ) VALUES (
                  'behavior-advice', 'OBSERVATION', %s, %s,
                  'DEVICE', 'GOOD', %s, %s, 'behavior-model'
                )
                """,
                (water_ingest_id, water_event_id, water_observed_at, "5" * 64),
            )
            cursor.execute(
                """
                INSERT INTO iot.decision_evidence_items (
                  advice_id, evidence_type, calibration_id,
                  source_type, quality, observed_at, snapshot_hash, generated_by
                ) VALUES (
                  'behavior-advice', 'CALIBRATION', %s,
                  'MANUAL', 'GOOD', %s, %s, 'behavior-model'
                )
                """,
                (legacy_calibration_id, calibration_time, "4" * 64),
            )
            cursor.execute(
                "SELECT iot.compute_decision_evidence_set_hash('behavior-advice')"
            )
            advice_evidence_hash = cursor.fetchone()[0]
            cursor.execute(
                "UPDATE iam.admin_users SET mfa_status = 'ENROLLED' WHERE user_id = %s",
                (user_ids["reviewer"],),
            )
            cursor.execute(
                """
                INSERT INTO iam.admin_mfa_credentials (
                  user_id, secret_ciphertext, key_version, confirmed_at
                ) VALUES (%s, decode(repeat('ab', 32), 'hex'), 'behavior-key', now())
                """,
                (user_ids["reviewer"],),
            )
            cursor.execute(
                """
                INSERT INTO iam.user_roles (user_id, role_id, granted_by)
                SELECT %s, role_id, %s FROM iam.roles WHERE role_code = 'REVIEWER'
                """,
                (user_ids["reviewer"], user_ids["maker"]),
            )
            cursor.execute(
                """
                INSERT INTO iam.user_organization_scopes (
                  user_id, organization_id, granted_by
                ) VALUES (%s, %s, %s)
                """,
                (user_ids["reviewer"], organization_id, user_ids["maker"]),
            )
            cursor.execute(
                """
                INSERT INTO iam.user_station_scopes (user_id, station_id, granted_by)
                VALUES (%s, %s, %s)
                """,
                (user_ids["reviewer"], station_id, user_ids["maker"]),
            )
            cursor.execute(
                """
                SELECT
                  iot.compute_advice_review_payload_hash(
                    'behavior-advice', 'APPROVED', NULL, %s
                  ),
                  iot.compute_advice_review_scope_hash(%s, %s),
                  iot.compute_advice_review_result_hash(
                    'behavior-advice', 'APPROVED', %s, %s
                  ),
                  version
                FROM iot.decision_advice WHERE advice_id = 'behavior-advice'
                """,
                (
                    user_ids["reviewer"],
                    organization_id,
                    station_id,
                    advice_evidence_hash,
                    user_ids["reviewer"],
                ),
            )
            (
                advice_payload_hash,
                advice_scope_hash,
                advice_result_hash,
                advice_base_version,
            ) = cursor.fetchone()
            cursor.execute(
                """
                INSERT INTO iam.change_requests (
                  action, object_type, object_id, organization_id, station_id,
                  payload, payload_hash, base_version, scope_hash, evidence_hash,
                  approval_policy, expires_at, created_by, intended_applier_id
                ) VALUES (
                  'advice:review', 'decision_advice', 'behavior-advice', %s, %s,
                  '{}'::jsonb, %s, %s, %s, %s,
                  '{"required_approvals":1}'::jsonb, now() + interval '1 hour',
                  %s, %s
                ) RETURNING request_id
                """,
                (
                    organization_id,
                    station_id,
                    advice_payload_hash,
                    advice_base_version,
                    advice_scope_hash,
                    advice_evidence_hash,
                    user_ids["maker"],
                    user_ids["reviewer"],
                ),
            )
            advice_request_id = cursor.fetchone()[0]
            cursor.execute(
                """
                UPDATE iam.change_requests
                SET status = 'PENDING_REVIEW', submitted_by = %s, submitted_at = now()
                WHERE request_id = %s
                """,
                (user_ids["maker"], advice_request_id),
            )
            cursor.execute(
                """
                INSERT INTO iam.change_request_reviews (
                  request_id, reviewer_id, sequence_no, decision,
                  action, object_type, object_id, organization_id, station_id,
                  base_version, payload_hash, scope_hash, evidence_hash,
                  intended_applier_id
                ) VALUES (
                  %s, %s, 1, 'APPROVE', 'advice:review', 'decision_advice',
                  'behavior-advice', %s, %s, %s, %s, %s, %s, %s
                )
                """,
                (
                    advice_request_id,
                    user_ids["other"],
                    organization_id,
                    station_id,
                    advice_base_version,
                    advice_payload_hash,
                    advice_scope_hash,
                    advice_evidence_hash,
                    user_ids["reviewer"],
                ),
            )
            cursor.execute(
                "UPDATE iam.change_requests SET status = 'APPROVED' WHERE request_id = %s",
                (advice_request_id,),
            )
            cursor.execute(
                """
                INSERT INTO iot.advice_reviews (
                  advice_id, reviewer, reviewer_user_id, decision, change_request_id
                ) VALUES ('behavior-advice', 'ignored-free-text', %s, 'APPROVED', %s)
                RETURNING reviewer, evidence_set_hash
                """,
                (user_ids["reviewer"], advice_request_id),
            )
            stored_reviewer, stored_review_evidence = cursor.fetchone()
            assert stored_reviewer == str(user_ids["reviewer"])
            assert stored_review_evidence == advice_evidence_hash
            cursor.execute(
                """
                UPDATE iam.change_requests
                SET status = 'APPLIED', applied_by = %s, applied_at = now(),
                    application_result_hash = %s
                WHERE request_id = %s
                """,
                (user_ids["reviewer"], advice_result_hash, advice_request_id),
            )
            cursor.execute("SET ROLE huahai_admin_rpc_owner")
            with pytest.raises(psycopg.errors.RaiseException):
                cursor.execute(
                    """
                    UPDATE iot.decision_advice
                    SET review_status = 'APPROVED', evidence_set_hash = %s
                    WHERE advice_id = 'behavior-advice'
                    """,
                    (advice_evidence_hash,),
                )
            cursor.execute("RESET ROLE")
            cursor.execute("SET ROLE huahai_control")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cursor.execute(
                    """
                    INSERT INTO iot.advice_reviews (
                      advice_id, reviewer, reviewer_user_id, decision, change_request_id
                    ) VALUES ('behavior-advice', 'control', %s, 'APPROVED', %s)
                    """,
                    (user_ids["reviewer"], advice_request_id),
                )
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cursor.execute(
                    "UPDATE iot.decision_advice SET review_status = 'APPROVED' "
                    "WHERE advice_id = 'behavior-advice'"
                )
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cursor.execute(
                    "UPDATE iot.decision_advice SET feedback = '{\"bad\":true}' "
                    "WHERE advice_id = 'behavior-advice'"
                )
            cursor.execute("RESET ROLE")
            cursor.execute("SET session_replication_role = 'replica'")
            cursor.execute(
                "UPDATE iot.decision_advice SET review_status = 'REJECTED' "
                "WHERE advice_id = 'behavior-advice'"
            )
            cursor.execute("SET session_replication_role = 'origin'")
            cursor.execute(
                """
                INSERT INTO iot.advice_feedback_events (
                  advice_id, actor_user_id, feedback, feedback_hash
                ) VALUES (
                  'behavior-advice', %s, '{"accepted":false}'::jsonb, %s
                ) RETURNING feedback_event_id, feedback_hash
                """,
                (user_ids["reviewer"], "00" * 32),
            )
            feedback_event_id, stored_feedback_hash = cursor.fetchone()
            assert stored_feedback_hash != "00" * 32
            with pytest.raises(psycopg.errors.RaiseException):
                cursor.execute(
                    "UPDATE iot.advice_feedback_events "
                    "SET feedback = '{\"rewritten\":true}' WHERE feedback_event_id = %s",
                    (feedback_event_id,),
                )
            cursor.execute("SET ROLE huahai_control")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cursor.execute(
                    """
                    INSERT INTO iot.advice_feedback_events (
                      advice_id, actor_user_id, feedback, feedback_hash
                    ) VALUES (
                      'behavior-advice', %s, '{}'::jsonb, %s
                    )
                    """,
                    (user_ids["reviewer"], "11" * 32),
                )
            cursor.execute("RESET ROLE")

            # Build an approved plan through its real state trigger. Fixture-only
            # setup bypasses just the still-future Phase 1 RPC around calibration
            # and the already-APPLIED feeding review request.
            cursor.execute(
                """
                INSERT INTO iot.gateway_credentials (
                  gateway_id, version_no, credential_hash, hash_key_version
                ) VALUES (%s, 1, %s, 'behavior-key')
                """,
                (gateway_id, "a1" * 32),
            )
            cursor.execute(
                "UPDATE iot.gateways SET auth_status = 'ACTIVE' WHERE gateway_id = %s",
                (gateway_id,),
            )
            cursor.execute(
                "UPDATE iot.production_batches SET status = 'ACTIVE' WHERE batch_id = %s",
                (batch_id,),
            )
            cursor.execute(
                """
                INSERT INTO iot.sensors (gateway_id, sensor_code, metric_code)
                VALUES (%s, 'behavior-feeder-sensor', 42410)
                RETURNING sensor_id
                """,
                (gateway_id,),
            )
            feeder_sensor_id = cursor.fetchone()[0]
            cursor.execute("SET session_replication_role = 'replica'")
            cursor.execute(
                """
                INSERT INTO iot.sensor_calibrations (
                  sensor_id, version_no, version_label, parameters,
                  calibrated_by, calibrated_at, valid_from, due_at,
                  source_type, calibration_purpose, quality_status, evidence_hash
                ) VALUES (
                  %s, 1, 'feed-v1', '{"kg_per_second":1}'::jsonb,
                  'fixture', now(), now(), now() + interval '1 day',
                  'MANUAL', 'FEEDER_DURATION_TO_KG', 'VERIFIED', %s
                ) RETURNING calibration_id, calibrated_at
                """,
                (feeder_sensor_id, "a2" * 32),
            )
            feeder_calibration_id, feeder_calibrated_at = cursor.fetchone()
            cursor.execute("SET session_replication_role = 'origin'")

            feeding_observations = {
                "WATER_QUALITY": (water_event_id, water_observed_at, 6.8, "mg/L"),
            }
            for evidence_type, code, value, unit in (
                ("FISH_WEIGHT", 42404, 1.5, "kg"),
                ("AGE", 42402, 30, "d"),
                ("CLIMATE", 41101, 25, "℃"),
            ):
                fingerprint = f"{code:064x}"[-64:]
                observation_key = f"{code + 1:064x}"[-64:]
                cursor.execute(
                    """
                    INSERT INTO iot.ingest_messages (
                      fingerprint, observation_key, gateway_id, node_id, metric_code,
                      source_type, quality, time_source, raw_json
                    ) VALUES (%s, %s, %s, 'behavior-gateway-node', %s,
                      'DEVICE', 'GOOD', 'SERVER_RECEIVE', '{}'::jsonb)
                    RETURNING message_id
                    """,
                    (fingerprint, observation_key, gateway_id, code),
                )
                metric_ingest_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO iot.observation_events (
                      ingest_message_id, station_id, batch_id, metric_code,
                      value_text, observed_at, source_type, quality, time_source
                    ) VALUES (%s, %s, %s, %s, %s, now(),
                      'DEVICE', 'GOOD', 'SERVER_RECEIVE')
                    RETURNING event_id, observed_at
                    """,
                    (metric_ingest_id, station_id, batch_id, code, str(value)),
                )
                metric_event_id, metric_observed_at = cursor.fetchone()
                feeding_observations[evidence_type] = (
                    metric_event_id,
                    metric_observed_at,
                    value,
                    unit,
                )
            for evidence_type, (
                metric_event_id,
                metric_observed_at,
                value,
                unit,
            ) in feeding_observations.items():
                cursor.execute(
                    """
                    INSERT INTO iot.feeding_evidence_snapshots (
                      plan_id, evidence_type, observation_event_id,
                      value_numeric, unit, source_type, quality,
                      observed_at, snapshot_hash
                    ) VALUES (
                      'behavior-plan', %s, %s, %s, %s,
                      'DEVICE', 'GOOD', %s, %s
                    )
                    """,
                    (
                        evidence_type,
                        metric_event_id,
                        value,
                        unit,
                        metric_observed_at,
                        "a3" * 32,
                    ),
                )
            cursor.execute(
                """
                INSERT INTO iot.feeding_evidence_snapshots (
                  plan_id, evidence_type, calibration_id,
                  value_numeric, unit, source_type, quality,
                  observed_at, snapshot_hash
                ) VALUES (
                  'behavior-plan', 'CALIBRATION', %s,
                  1, 'kg/s', 'MANUAL', 'GOOD', %s, %s
                )
                """,
                (feeder_calibration_id, feeder_calibrated_at, "a4" * 32),
            )
            cursor.execute(
                "SELECT iot.compute_feeding_evidence_set_hash('behavior-plan')"
            )
            feeding_evidence_hash = cursor.fetchone()[0]
            cursor.execute("SET session_replication_role = 'replica'")
            cursor.execute(
                """
                INSERT INTO iam.change_requests (
                  action, object_type, object_id, organization_id, station_id,
                  payload, payload_hash, scope_hash, evidence_hash,
                  approval_policy, status, expires_at, created_by,
                  intended_applier_id, submitted_by, submitted_at,
                  applied_by, applied_at, application_result_hash
                ) VALUES (
                  'feeding:review', 'feeding_plan', 'behavior-plan', %s, %s,
                  '{}'::jsonb, %s, %s, %s, '{"required_approvals":1}'::jsonb,
                  'APPLIED', now() + interval '1 hour', %s, %s, %s, now(),
                  %s, now(), %s
                ) RETURNING request_id
                """,
                (
                    organization_id,
                    station_id,
                    "a5" * 32,
                    "a6" * 32,
                    feeding_evidence_hash,
                    user_ids["maker"],
                    user_ids["reviewer"],
                    user_ids["maker"],
                    user_ids["reviewer"],
                    "a7" * 32,
                ),
            )
            feeding_review_request_id = cursor.fetchone()[0]
            cursor.execute("SET session_replication_role = 'origin'")
            cursor.execute(
                "UPDATE iot.feeding_plans SET status = 'PENDING_REVIEW' "
                "WHERE plan_id = 'behavior-plan'"
            )
            cursor.execute("SET ROLE huahai_admin_rpc_owner")
            cursor.execute(
                """
                UPDATE iot.feeding_plans
                SET status = 'APPROVED', approved_by = 'reviewer',
                    approved_at = now(),
                    review_change_request_id = %s, evidence_set_hash = %s
                WHERE plan_id = 'behavior-plan'
                """,
                (feeding_review_request_id, feeding_evidence_hash),
            )
            cursor.execute("RESET ROLE")
            cursor.execute("SET ROLE huahai_control")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cursor.execute(
                    "UPDATE iot.feeding_plans SET evidence_set_hash = %s "
                    "WHERE plan_id = 'behavior-plan'",
                    ("ff" * 32,),
                )
            cursor.execute("RESET ROLE")
            cursor.execute(
                """
                INSERT INTO iot.feeding_daily_ledgers (
                  station_id, batch_id, ledger_date, daily_limit_kg, evidence_hash
                ) VALUES (%s, %s, current_date, 100, %s)
                RETURNING ledger_id
                """,
                (station_id, batch_id, "a8" * 32),
            )
            ledger_id = cursor.fetchone()[0]
            cursor.execute(
                """
                INSERT INTO iot.feeding_reservations (
                  plan_id, ledger_id, reserved_kg, expires_at, created_by
                ) VALUES (
                  'behavior-plan', %s, 10, now() + interval '1 hour', %s
                ) RETURNING reservation_id
                """,
                (ledger_id, user_ids["maker"]),
            )
            reservation_id = cursor.fetchone()[0]

            # The real safety-lock trigger and real command-prepare trigger
            # contend on the same station/batch advisory lock.
            command_payload = (
                '{"code":30212,"type":"json","data":'
                '{"node_id":"behavior-gateway-node","duration_sec":10}}'
            )
            with (
                psycopg.connect(dsn) as locking_connection,
                locking_connection.cursor() as locking_cursor,
                psycopg.connect(dsn, autocommit=True) as competing_connection,
                competing_connection.cursor() as competing_cursor,
            ):
                locking_cursor.execute(
                    """
                    INSERT INTO iot.feeder_safety_states (
                      station_id, batch_id, reason, evidence_hash, locked_by
                    ) VALUES (%s, %s, 'concurrency fixture', %s, %s)
                    """,
                    (station_id, batch_id, "a9" * 32, user_ids["maker"]),
                )
                competing_cursor.execute("SET lock_timeout = '250ms'")
                with pytest.raises(psycopg.errors.LockNotAvailable):
                    competing_cursor.execute(
                        """
                        INSERT INTO iot.feeding_commands (
                          command_id, plan_id, code, node_id, duration_sec,
                          payload, idempotency_key, expires_at
                        ) VALUES (
                          'concurrent-command', 'behavior-plan', 30212,
                          'behavior-gateway-node', 10, %s::jsonb,
                          'concurrent-command-key', now() + interval '30 minutes'
                        )
                        """,
                        (command_payload,),
                    )
                locking_connection.rollback()

            cursor.execute(
                """
                INSERT INTO iot.feeding_commands (
                  command_id, plan_id, code, node_id, duration_sec,
                  payload, idempotency_key, expires_at
                ) VALUES (
                  'prepared-command', 'behavior-plan', 30212,
                  'behavior-gateway-node', 10, %s::jsonb,
                  'prepared-command-key', now() + interval '30 minutes'
                )
                """,
                (command_payload,),
            )
            cursor.execute(
                """
                INSERT INTO iot.feeder_safety_states (
                  station_id, batch_id, reason, evidence_hash, locked_by
                ) VALUES (%s, %s, 'post-prepare lock', %s, %s)
                RETURNING safety_state_id, evidence_hash
                """,
                (station_id, batch_id, "b1" * 32, user_ids["maker"]),
            )
            safety_state_id, safety_evidence_hash = cursor.fetchone()
            cursor.execute(
                """
                UPDATE iot.feeding_reservations
                SET status = 'RELEASED', released_at = now(),
                    release_reason = 'post-prepare release'
                WHERE reservation_id = %s
                """,
                (reservation_id,),
            )
            cursor.execute("SET ROLE huahai_control")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cursor.execute(
                    "UPDATE iot.feeding_commands SET status = 'DISPATCHED', "
                    "dispatched_at = now() WHERE command_id = 'prepared-command'"
                )
            cursor.execute("RESET ROLE")
            with pytest.raises(psycopg.errors.RaiseException):
                cursor.execute(
                    "UPDATE iot.feeding_commands SET status = 'DISPATCHED', "
                    "dispatched_at = now() WHERE command_id = 'prepared-command'"
                )

            # Safety release consumes its exact request through the real trigger;
            # the same APPLIED request cannot release a second lock.
            cursor.execute("SELECT clock_timestamp()")
            safety_released_at = cursor.fetchone()[0]
            cursor.execute(
                """
                SELECT
                  encode(public.digest(jsonb_build_object(
                    'safety_state_id', %s::uuid, 'from_state', 'LOCKED',
                    'to_state', 'RELEASED', 'released_by', %s::uuid
                  )::text, 'sha256'), 'hex'),
                  encode(public.digest(jsonb_build_object(
                    'organization_id', %s::uuid, 'station_id', %s::uuid,
                    'batch_id', %s::uuid
                  )::text, 'sha256'), 'hex'),
                  encode(public.digest(jsonb_build_object(
                    'safety_state_id', %s::uuid, 'state', 'RELEASED',
                    'released_by', %s::uuid, 'released_at', %s::timestamptz
                  )::text, 'sha256'), 'hex')
                """,
                (
                    safety_state_id,
                    user_ids["reviewer"],
                    organization_id,
                    station_id,
                    batch_id,
                    safety_state_id,
                    user_ids["reviewer"],
                    safety_released_at,
                ),
            )
            safety_payload_hash, safety_scope_hash, safety_result_hash = cursor.fetchone()
            cursor.execute(
                """
                INSERT INTO iam.change_requests (
                  action, object_type, object_id, organization_id, station_id,
                  payload, payload_hash, scope_hash, evidence_hash,
                  approval_policy, expires_at, created_by, intended_applier_id
                ) VALUES (
                  'feeding:safety_release', 'feeder_safety_state', %s, %s, %s,
                  '{}'::jsonb, %s, %s, %s, '{"required_approvals":1}'::jsonb,
                  now() + interval '1 hour', %s, %s
                ) RETURNING request_id
                """,
                (
                    str(safety_state_id),
                    organization_id,
                    station_id,
                    safety_payload_hash,
                    safety_scope_hash,
                    safety_evidence_hash,
                    user_ids["maker"],
                    user_ids["reviewer"],
                ),
            )
            safety_request_id = cursor.fetchone()[0]
            cursor.execute(
                """
                UPDATE iam.change_requests
                SET status = 'PENDING_REVIEW', submitted_by = %s, submitted_at = now()
                WHERE request_id = %s
                """,
                (user_ids["maker"], safety_request_id),
            )
            cursor.execute(
                """
                INSERT INTO iam.change_request_reviews (
                  request_id, reviewer_id, sequence_no, decision,
                  action, object_type, object_id, organization_id, station_id,
                  payload_hash, scope_hash, evidence_hash, intended_applier_id
                ) VALUES (
                  %s, %s, 1, 'APPROVE', 'feeding:safety_release',
                  'feeder_safety_state', %s, %s, %s, %s, %s, %s, %s
                )
                """,
                (
                    safety_request_id,
                    user_ids["other"],
                    str(safety_state_id),
                    organization_id,
                    station_id,
                    safety_payload_hash,
                    safety_scope_hash,
                    safety_evidence_hash,
                    user_ids["reviewer"],
                ),
            )
            cursor.execute(
                "UPDATE iam.change_requests SET status = 'APPROVED' WHERE request_id = %s",
                (safety_request_id,),
            )
            cursor.execute(
                """
                UPDATE iam.change_requests
                SET status = 'APPLIED', applied_by = %s, applied_at = now(),
                    application_result_hash = %s
                WHERE request_id = %s
                """,
                (user_ids["reviewer"], safety_result_hash, safety_request_id),
            )
            cursor.execute(
                """
                UPDATE iot.feeder_safety_states
                SET state = 'RELEASED', released_by = %s, released_at = %s,
                    release_change_request_id = %s
                WHERE safety_state_id = %s
                """,
                (
                    user_ids["reviewer"],
                    safety_released_at,
                    safety_request_id,
                    safety_state_id,
                ),
            )
            cursor.execute(
                "SELECT count(*) FROM iam.change_request_applications WHERE request_id = %s",
                (safety_request_id,),
            )
            assert cursor.fetchone()[0] == 1
            cursor.execute(
                """
                INSERT INTO iot.feeder_safety_states (
                  station_id, batch_id, reason, evidence_hash, locked_by
                ) VALUES (%s, %s, 'second lock', %s, %s)
                RETURNING safety_state_id
                """,
                (station_id, batch_id, "b2" * 32, user_ids["maker"]),
            )
            second_safety_state_id = cursor.fetchone()[0]
            with pytest.raises(psycopg.errors.RaiseException):
                cursor.execute(
                    """
                    UPDATE iot.feeder_safety_states
                    SET state = 'RELEASED', released_by = %s, released_at = now(),
                        release_change_request_id = %s
                    WHERE safety_state_id = %s
                    """,
                    (
                        user_ids["reviewer"],
                        safety_request_id,
                        second_safety_state_id,
                    ),
                )
            cursor.execute(
                "SELECT count(*) FROM iam.change_request_applications WHERE request_id = %s",
                (safety_request_id,),
            )
            assert cursor.fetchone()[0] == 1
            cursor.execute("SET session_replication_role = 'replica'")
            cursor.execute(
                """
                UPDATE iot.feeder_safety_states
                SET state = 'RELEASED', released_by = %s, released_at = now(),
                    release_change_request_id = %s
                WHERE safety_state_id = %s
                """,
                (user_ids["reviewer"], safety_request_id, second_safety_state_id),
            )
            cursor.execute("SET session_replication_role = 'origin'")

            # A second approved plan fixture retains a live reservation so a BAD
            # correction can be tested specifically at command preparation.
            cursor.execute("SET session_replication_role = 'replica'")
            cursor.execute(
                """
                INSERT INTO iot.feeding_plans (
                  plan_id, batch_id, submitted_by, target_kg, planned_windows,
                  factors, calibration_version, status, approved_by, approved_at,
                  expires_at, evidence_set_hash, created_at
                ) SELECT
                  'behavior-plan-bad', batch_id, submitted_by, target_kg,
                  planned_windows, factors, calibration_version, 'APPROVED',
                  approved_by, approved_at, expires_at, evidence_set_hash, created_at
                FROM iot.feeding_plans WHERE plan_id = 'behavior-plan'
                """
            )
            cursor.execute(
                """
                INSERT INTO iot.feeding_evidence_snapshots (
                  plan_id, evidence_type, observation_event_id, inspection_id,
                  calibration_id, batch_id, value_numeric, value_text, unit,
                  source_type, quality, observed_at, snapshot_hash
                ) SELECT
                  'behavior-plan-bad', evidence_type, observation_event_id,
                  inspection_id, calibration_id, batch_id, value_numeric,
                  value_text, unit, source_type, quality, observed_at,
                  encode(public.digest(snapshot_hash || ':bad-plan', 'sha256'), 'hex')
                FROM iot.feeding_evidence_snapshots WHERE plan_id = 'behavior-plan'
                """
            )
            cursor.execute("SET session_replication_role = 'origin'")
            cursor.execute(
                """
                INSERT INTO iot.feeding_reservations (
                  plan_id, ledger_id, reserved_kg, expires_at, created_by
                ) VALUES (
                  'behavior-plan-bad', %s, 10, now() + interval '1 hour', %s
                )
                """,
                (ledger_id, user_ids["maker"]),
            )

            # Seed a terminal receipt as a fixture with triggers disabled, then
            # prove both the invariant and huahai_control privileges reject edits.
            cursor.execute("SET session_replication_role = 'replica'")
            cursor.execute(
                """
                INSERT INTO iot.feeding_plans (
                  plan_id, batch_id, submitted_by, target_kg,
                  planned_windows, factors, status
                ) VALUES (
                  'terminal-fixture-plan', %s, 'fixture', 1,
                  '{}'::jsonb, '{}'::jsonb, 'DRAFT'
                )
                """,
                (batch_id,),
            )
            cursor.execute(
                """
                INSERT INTO iot.feeding_commands (
                  command_id, plan_id, code, node_id, duration_sec, payload,
                  status, idempotency_key, expires_at, dispatched_at
                ) VALUES (
                  'behavior-command', 'terminal-fixture-plan', 30212, 'behavior-node', 10,
                  '{"code":30212,"type":"json","data":{"node_id":"behavior-node","duration_sec":10}}'::jsonb,
                  'DISPATCHED', 'behavior-command-key', now() + interval '1 hour', now()
                )
                """
            )
            cursor.execute(
                """
                INSERT INTO iot.feeding_executions (
                  command_id, started_at, ended_at, actual_kg, result,
                  receipt_source, receipt
                ) VALUES (
                  'behavior-command', now(), now(), 10, 'SUCCEEDED',
                  'DEVICE_AND_MANUAL', '{"fixture":true}'::jsonb
                ) RETURNING execution_id
                """
            )
            execution_id = cursor.fetchone()[0]
            cursor.execute("SET session_replication_role = 'origin'")
            with pytest.raises(psycopg.errors.RaiseException):
                cursor.execute(
                    "UPDATE iot.feeding_executions SET receipt = '{\"rewritten\":true}' "
                    "WHERE execution_id = %s",
                    (execution_id,),
                )
            cursor.execute("SET ROLE huahai_control")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cursor.execute(
                    "UPDATE iot.feeding_executions SET started_at = now() "
                    "WHERE execution_id = %s",
                    (execution_id,),
                )
            cursor.execute("RESET ROLE")

            # BAD reclassification is a blocking leaf just like INVALIDATE.
            cursor.execute("SET session_replication_role = 'replica'")
            cursor.execute(
                """
                INSERT INTO iot.telemetry_corrections (
                  station_id, metric_code, observed_at, ingest_message_id,
                  observation_event_id, correction_type, replacement_quality,
                  reason, evidence_hash, status, submitted_by, approved_by,
                  reviewed_at, change_request_id
                ) VALUES (
                  %s, 42403, %s, %s, %s, 'RECLASSIFY_QUALITY', 'BAD',
                  'behavior correction', %s, 'APPROVED', %s, %s, now(), %s
                )
                """,
                (
                    station_id,
                    observed_at,
                    ingest_id,
                    event_id,
                    "9" * 64,
                    user_ids["maker"],
                    user_ids["reviewer"],
                    request_id,
                ),
            )
            cursor.execute("SET session_replication_role = 'origin'")
            cursor.execute(
                "SELECT iot.observation_has_blocking_correction(%s)", (event_id,)
            )
            assert cursor.fetchone()[0] is True
            with pytest.raises(
                psycopg.errors.RaiseException,
                match="feeding command evidence became invalid after plan approval",
            ):
                cursor.execute(
                    """
                    INSERT INTO iot.feeding_commands (
                      command_id, plan_id, code, node_id, duration_sec,
                      payload, idempotency_key, expires_at
                    ) VALUES (
                      'bad-correction-command', 'behavior-plan-bad', 30212,
                      'behavior-gateway-node', 10, %s::jsonb,
                      'bad-correction-command-key', now() + interval '30 minutes'
                    )
                    """,
                    (command_payload,),
                )

            # Dirty permission vocabulary is detected, not normalized silently.
            cursor.execute(
                """
                INSERT INTO iam.permissions (
                  permission_code, resource, action
                ) VALUES ('dirty:permission', 'dirty', 'dirty')
                """
            )
            with pytest.raises(psycopg.errors.RaiseException):
                cursor.execute(_without_psql_meta(MIGRATION))
            cursor.execute("ROLLBACK")
            cursor.execute(
                "DELETE FROM iam.permissions WHERE permission_code = 'dirty:permission'"
            )

            cursor.execute(_without_psql_meta(ROLLBACK))
            cursor.execute(
                """
                SELECT status,
                       to_regclass('iam.change_request_reviews') IS NOT NULL,
                       to_regclass('iot.feeding_evidence_snapshots') IS NOT NULL
                FROM iam.schema_migrations
                WHERE migration_key = '004_admin_foundation'
                """
            )
            assert cursor.fetchone() == ("ROLLED_BACK_PRESERVED", True, True)
