from __future__ import annotations

import hashlib
import os
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from huahai_iot_admin.metadata_repository import MetadataRepositoryError, WriteCommand
from huahai_iot_admin.models import AdminSession, SecurityAuditEvent
from huahai_iot_admin.postgres_repository import PostgresPhase2Repository
from huahai_iot_admin.production import create_production_admin_app
from huahai_iot_admin.security import hash_admin_password

ROOT = Path(__file__).resolve().parents[2]
BASE = (ROOT / "sql/postgresql/001_schema.sql").read_text(encoding="utf-8")
FOUNDATION = (ROOT / "sql/postgresql/migrations/004_admin_foundation.sql").read_text(
    encoding="utf-8"
)
MIGRATION = (ROOT / "sql/postgresql/migrations/005_admin_rpc_rls.sql").read_text(
    encoding="utf-8"
)
ROLLBACK = (ROOT / "sql/postgresql/migrations/005_admin_rpc_rls_rollback.sql").read_text(
    encoding="utf-8"
)
SESSION_ACTIVITY_FIX = (ROOT / "sql/postgresql/screens/003_session_activity_monotonic.sql").read_text(
    encoding="utf-8"
)
# Current authentication requires 015 and its exact predecessor chain.
CURRENT_AUTH_MIGRATIONS = tuple(
    path.read_text(encoding="utf-8")
    for path in sorted((ROOT / "sql/postgresql/migrations").glob("*.sql"))
    if 6 <= int(path.name[:3]) <= 15 and not path.name.endswith("_rollback.sql")
)


def _without_psql_meta(sql: str) -> str:
    return "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("\\"))


def test_static_rpc_rls_contract_is_fail_closed() -> None:
    assert MIGRATION.rstrip().endswith("COMMIT;")
    assert "004_admin_foundation:v4:2026-09-02-default-privilege-remediation" in MIGRATION
    assert "exact APPLIED 004_admin_foundation v4 contract" in MIGRATION
    assert "request_capabilities" in MIGRATION
    assert "pg_backend_pid(), txid_current()" in MIGRATION
    assert "current_setting(" not in MIGRATION.lower()
    assert MIGRATION.count("FORCE ROW LEVEL SECURITY") >= 6
    assert "huahai_admin_data_rpc_owner NOLOGIN NOINHERIT NOBYPASSRLS" in MIGRATION
    assert "pg_auth_members" in MIGRATION
    assert "admin LOGIN must have no role-membership graph edges" in MIGRATION
    assert "rolcanlogin" in MIGRATION
    assert "NOT role_value.rolinherit" in MIGRATION
    assert "NOT role_value.rolbypassrls" in MIGRATION
    assert "has_sequence_privilege" in MIGRATION
    assert "has_database_privilege('huahai_admin_login', current_database(), 'CREATE')" in MIGRATION
    for owner_role in (
        "huahai_schema_owner",
        "huahai_admin_rpc_owner",
        "huahai_admin_data_rpc_owner",
    ):
        assert (
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {owner_role}\n"
            "  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC"
        ) in MIGRATION
    assert "REVOKE ALL ON ALL TABLES IN SCHEMA iot FROM huahai_admin_login" in MIGRATION
    assert "REVOKE ALL ON ALL TABLES IN SCHEMA iam FROM huahai_admin_login" in MIGRATION
    assert "GRANT EXECUTE ON FUNCTION" in MIGRATION
    assert "SET search_path = pg_catalog" in MIGRATION
    assert "admin_session_tokens_one_current_uq" in MIGRATION
    assert "TOKEN_REUSE" in MIGRATION
    assert "complete_mfa_challenge" in MIGRATION
    assert "last_accepted_counter" in MIGRATION
    assert "consume_applied_change_request" in MIGRATION
    assert "phase2_calibration_write', false" in MIGRATION
    assert "service_sensors_access" in MIGRATION
    assert "service_sensor_calibrations_access" in MIGRATION
    assert "iam.capability_allows_gateway(gateway_id)" in MIGRATION
    assert "iam.capability_allows_sensor(sensor_id)" in MIGRATION


def test_preserving_rollback_disables_login_without_deleting_evidence() -> None:
    assert "ALTER ROLE huahai_admin_login NOLOGIN" in ROLLBACK
    assert "ROLLED_BACK_PRESERVED" in ROLLBACK
    assert "force_rls_preserved" in ROLLBACK
    assert not re.search(r"\b(DROP\s+TABLE|DROP\s+SCHEMA|TRUNCATE|DELETE\s+FROM)\b", ROLLBACK, re.I)


def test_postgres_adapter_has_no_memory_fallback_for_disabled_calibration() -> None:
    repository = PostgresPhase2Repository(connect_factory=lambda: (_ for _ in ()).throw(AssertionError()))
    with pytest.raises(MetadataRepositoryError) as caught:
        repository.create_sensor_calibration("sensor", command=object())
    assert caught.value.status_code == 503
    assert caught.value.reason_code == "ADMIN_CAPABILITY_DISABLED"
    assert repository.capabilities["phase2.calibration_write"] is False
    assert repository.capabilities["phase3"] is False


def _session(user_id: str, *, token_hash: str, csrf_hash: str, mfa: bool) -> AdminSession:
    now = datetime.now(UTC)
    return AdminSession(
        session_id=str(uuid.uuid4()),
        family_id=str(uuid.uuid4()),
        user_id=user_id,
        user_version=1,
        token_hash=token_hash,
        csrf_hash=csrf_hash,
        issued_at=now,
        last_seen_at=now,
        idle_expires_at=now + timedelta(minutes=15),
        absolute_expires_at=now + timedelta(hours=8),
        auth_time=now,
        mfa_assurance=mfa,
    )


def _command(actor_id: str, key_hash: str, request_hash: str) -> WriteCommand:
    now = datetime.now(UTC)
    return WriteCommand(
        actor_id=actor_id,
        route_key="organization.create|integration",
        request_hash=request_hash,
        idempotency_key_hash=key_hash,
        audit_event=SecurityAuditEvent(
            event_id=uuid.uuid4().hex,
            trace_id=uuid.uuid4().hex,
            actor_hint=actor_id,
            action="organization.create",
            target_hint="organization:new",
            result="SUCCESS",
            reason_code="ORGANIZATION_CREATED",
            occurred_at=now,
            remote_address="127.0.0.1",
        ),
    )


def test_isolated_postgres_16_rpc_rls_sessions_idempotency_and_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner_dsn = os.getenv("HUAI_ADMIN_PG_TEST_DSN")
    if not owner_dsn:
        pytest.skip("set HUAI_ADMIN_PG_TEST_DSN to an explicitly isolated empty database")
    psycopg = pytest.importorskip("psycopg")
    parsed = psycopg.conninfo.conninfo_to_dict(owner_dsn)
    database = parsed.get("dbname") or parsed.get("database")
    if not database or not database.startswith("huahai_admin_adapter_test_"):
        pytest.fail("integration database name must start with huahai_admin_adapter_test_")

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        if owner.execute("SELECT to_regnamespace('iot')").fetchone()[0] is not None:
            pytest.fail("integration database must start without the iot schema")
        owner.execute(_without_psql_meta(BASE))
        owner.execute(_without_psql_meta(FOUNDATION))
        expected_foundation_checksum = hashlib.sha256(
            b"004_admin_foundation:v4:2026-09-02-default-privilege-remediation"
        ).hexdigest()
        assert owner.execute(
            "SELECT contract_checksum FROM iam.schema_migrations "
            "WHERE migration_key='004_admin_foundation'"
        ).fetchone()[0] == expected_foundation_checksum
        owner.execute(
            "UPDATE iam.schema_migrations SET contract_checksum=%s "
            "WHERE migration_key='004_admin_foundation'",
            ("0" * 64,),
        )
        with pytest.raises(psycopg.errors.RaiseException, match="exact APPLIED.*v4"):
            owner.execute(_without_psql_meta(MIGRATION))
        owner.execute("ROLLBACK")
        owner.execute(
            "UPDATE iam.schema_migrations SET contract_checksum=%s "
            "WHERE migration_key='004_admin_foundation'",
            (expected_foundation_checksum,),
        )
        owner.execute(_without_psql_meta(MIGRATION))
        owner.execute(_without_psql_meta(MIGRATION))
        for sql in CURRENT_AUTH_MIGRATIONS:
            owner.execute(_without_psql_meta(sql))
        owner.execute(_without_psql_meta(SESSION_ACTIVITY_FIX))

        for index, owner_role in enumerate((
            "huahai_schema_owner",
            "huahai_admin_rpc_owner",
            "huahai_admin_data_rpc_owner",
        )):
            probe_schema = f"default_acl_probe_{index}"
            owner.execute(f"CREATE SCHEMA {probe_schema} AUTHORIZATION {owner_role}")
            owner.execute(f"SET ROLE {owner_role}")
            owner.execute(
                f"CREATE FUNCTION {probe_schema}.probe() RETURNS integer "
                "LANGUAGE sql AS 'SELECT 1'"
            )
            owner.execute("RESET ROLE")
            assert owner.execute(
                "SELECT has_function_privilege('public', %s::regprocedure, 'EXECUTE')",
                (f"{probe_schema}.probe()",),
            ).fetchone()[0] is False
            owner.execute(f"DROP SCHEMA {probe_schema} CASCADE")

        org_one = owner.execute(
            "INSERT INTO iot.organizations(name, status) VALUES ('one', 'INACTIVE') "
            "RETURNING organization_id"
        ).fetchone()[0]
        org_two = owner.execute(
            "INSERT INTO iot.organizations(name, status) VALUES ('two', 'INACTIVE') "
            "RETURNING organization_id"
        ).fetchone()[0]
        scoped_devices: list[tuple[object, object]] = []
        for suffix, organization_id in (("one", org_one), ("two", org_two)):
            station_id = owner.execute(
                """
                INSERT INTO iot.stations(
                  organization_id, station_code, name, station_type, status
                ) VALUES (%s, %s, %s, 'AQUACULTURE', 'INACTIVE')
                RETURNING station_id
                """,
                (organization_id, f"station-{suffix}", f"station {suffix}"),
            ).fetchone()[0]
            gateway_id = owner.execute(
                """
                INSERT INTO iot.gateways(
                  station_id, gateway_code, node_id, serial_no, auth_status
                ) VALUES (%s, %s, %s, %s, 'PENDING')
                RETURNING gateway_id
                """,
                (
                    station_id,
                    f"gateway-{suffix}",
                    f"node-{suffix}",
                    f"serial-{suffix}",
                ),
            ).fetchone()[0]
            sensor_id = owner.execute(
                """
                INSERT INTO iot.sensors(
                  gateway_id, sensor_code, metric_code, status
                ) VALUES (%s, %s, 41101, 'INACTIVE')
                RETURNING sensor_id
                """,
                (gateway_id, f"sensor-{suffix}"),
            ).fetchone()[0]
            calibration_id = owner.execute(
                """
                INSERT INTO iot.sensor_calibrations(
                  sensor_id, version_no, version_label, parameters,
                  calibrated_by, calibrated_at, valid_from, due_at,
                  source_type, quality_status, evidence_hash
                ) VALUES (
                  %s, 1, 'legacy-v1', '{}'::jsonb, 'legacy-import',
                  now(), now(), now() + interval '1 day',
                  'LEGACY_IMPORT', 'UNVERIFIED', %s
                ) RETURNING calibration_id
                """,
                (sensor_id, ("a" if suffix == "one" else "b") * 64),
            ).fetchone()[0]
            scoped_devices.append((sensor_id, calibration_id))

        owner.execute("SET ROLE huahai_ai")
        assert owner.execute("SELECT count(*) FROM iot.sensors").fetchone()[0] == 2
        assert owner.execute("SELECT count(*) FROM iot.sensor_calibrations").fetchone()[0] == 2
        assert owner.execute(
            "SELECT has_table_privilege(current_user, 'iot.gateways', 'SELECT')"
        ).fetchone()[0] is False
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            owner.execute("SELECT count(*) FROM iot.gateways").fetchone()
        owner.execute("RESET ROLE")
        password_hash = hash_admin_password("integration-password-1!")
        viewer_id = owner.execute(
            """
            INSERT INTO iam.admin_users(
              login_name, display_name, password_hash, status, mfa_status
            ) VALUES ('viewer', 'viewer', %s, 'ACTIVE', 'NOT_ENROLLED')
            RETURNING user_id
            """,
            (password_hash,),
        ).fetchone()[0]
        owner.execute(
            """
            INSERT INTO iam.user_roles(user_id, role_id)
            SELECT %s, role_id FROM iam.roles WHERE role_code = 'VIEWER'
            """,
            (viewer_id,),
        )
        owner.execute(
            "INSERT INTO iam.user_organization_scopes(user_id, organization_id) VALUES (%s, %s)",
            (viewer_id, org_one),
        )
        platform_id = owner.execute(
            """
            INSERT INTO iam.admin_users(
              login_name, display_name, password_hash, status, mfa_status
            ) VALUES ('platform', 'platform', %s, 'ACTIVE', 'ENROLLED')
            RETURNING user_id
            """,
            (password_hash,),
        ).fetchone()[0]
        owner.execute(
            """
            INSERT INTO iam.user_roles(user_id, role_id)
            SELECT %s, role_id FROM iam.roles WHERE role_code = 'PLATFORM_SUPER_ADMIN'
            """,
            (platform_id,),
        )
        owner.execute("ALTER ROLE huahai_admin_login PASSWORD 'integration-only-password'")

    admin_values = dict(parsed)
    admin_values["user"] = "huahai_admin_login"
    admin_values.pop("password", None)
    admin_dsn = psycopg.conninfo.make_conninfo(**admin_values)

    def connect_admin():
        return psycopg.connect(admin_dsn, password="integration-only-password")

    viewer_repository = PostgresPhase2Repository(connect_factory=connect_admin)
    assert viewer_repository.validate_contract()["adapter_status"] == "APPLIED"
    dsn_file = tmp_path / "admin.dsn"
    password_file = tmp_path / "admin.password"
    totp_keys_file = tmp_path / "totp-keys.json"
    dsn_file.write_text(admin_dsn, encoding="utf-8")
    password_file.write_text("integration-only-password", encoding="utf-8")
    totp_keys_file.write_text('{"integration-key":"integration-value"}', encoding="utf-8")
    for protected_path in (dsn_file, password_file, totp_keys_file):
        protected_path.chmod(0o600)
    monkeypatch.setenv("HUAI_ADMIN_REPOSITORY", "postgresql")
    monkeypatch.setenv("HUAI_ADMIN_POSTGRES_DSN_FILE", str(dsn_file))
    monkeypatch.setenv("HUAI_ADMIN_POSTGRES_PASSWORD_FILE", str(password_file))
    monkeypatch.setenv("HUAI_ADMIN_TOTP_KEYS_FILE", str(totp_keys_file))
    # Current authentication needs the later migration chain. Explicitly make
    # Phase 3 unavailable to retain the production fail-closed assertion.
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            "ALTER FUNCTION admin_rpc.phase3_contract_status() RENAME TO phase3_contract_status_missing"
        )
    try:
        with pytest.raises(RuntimeError, match="POSTGRES_ADMIN_PHASE3_RPC_CONTRACT_UNAVAILABLE"):
            create_production_admin_app()
    finally:
        with psycopg.connect(owner_dsn, autocommit=True) as owner:
            owner.execute(
                "ALTER FUNCTION admin_rpc.phase3_contract_status_missing() RENAME TO phase3_contract_status"
            )

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            "ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_rpc_owner "
            "GRANT EXECUTE ON FUNCTIONS TO PUBLIC"
        )
    with pytest.raises(RuntimeError, match="POSTGRES_ADMIN_RPC_CONTRACT_INVALID"):
        viewer_repository.validate_contract()
    with pytest.raises(RuntimeError, match="POSTGRES_ADMIN_RPC_CONTRACT_INVALID"):
        create_production_admin_app()
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            "ALTER DEFAULT PRIVILEGES FOR ROLE huahai_admin_rpc_owner "
            "REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC"
        )
    assert viewer_repository.validate_contract()["adapter_status"] == "APPLIED"

    privilege_drifts = (
        (
            "GRANT SELECT ON iot.organizations TO huahai_admin_login",
            "REVOKE SELECT ON iot.organizations FROM huahai_admin_login",
        ),
        (
            "GRANT USAGE ON SEQUENCE iam.security_audit_events_event_id_seq "
            "TO huahai_admin_login",
            "REVOKE USAGE ON SEQUENCE iam.security_audit_events_event_id_seq "
            "FROM huahai_admin_login",
        ),
        (
            "GRANT CREATE ON SCHEMA iot TO huahai_admin_login",
            "REVOKE CREATE ON SCHEMA iot FROM huahai_admin_login",
        ),
        (
            "ALTER ROLE huahai_admin_login INHERIT BYPASSRLS",
            "ALTER ROLE huahai_admin_login NOINHERIT NOBYPASSRLS",
        ),
    )
    for introduce_drift, restore_boundary in privilege_drifts:
        with psycopg.connect(owner_dsn, autocommit=True) as owner:
            owner.execute(introduce_drift)
        with pytest.raises(RuntimeError, match="POSTGRES_ADMIN_RPC_CONTRACT_INVALID"):
            viewer_repository.validate_contract()
        with psycopg.connect(owner_dsn, autocommit=True) as owner:
            owner.execute(restore_boundary)
        assert viewer_repository.validate_contract()["adapter_status"] == "APPLIED"

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            psycopg.sql.SQL("GRANT CREATE ON DATABASE {} TO huahai_admin_login").format(
                psycopg.sql.Identifier(database)
            )
        )
    with pytest.raises(RuntimeError, match="POSTGRES_ADMIN_RPC_CONTRACT_INVALID"):
        viewer_repository.validate_contract()
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            psycopg.sql.SQL("REVOKE CREATE ON DATABASE {} FROM huahai_admin_login").format(
                psycopg.sql.Identifier(database)
            )
        )
    assert viewer_repository.validate_contract()["adapter_status"] == "APPLIED"

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute("GRANT huahai_admin_rpc_owner TO huahai_admin_login")
    with pytest.raises(RuntimeError, match="POSTGRES_ADMIN_RPC_CONTRACT_INVALID"):
        viewer_repository.validate_contract()
    with pytest.raises(RuntimeError, match="POSTGRES_ADMIN_RPC_CONTRACT_INVALID"):
        create_production_admin_app()
    with connect_admin() as drifted:
        drifted.execute("SET ROLE huahai_admin_rpc_owner")
        assert drifted.execute("SELECT count(*) FROM iot.organizations").fetchone()[0] == 2
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        with pytest.raises(psycopg.errors.RaiseException, match="role-membership graph"):
            owner.execute(_without_psql_meta(MIGRATION))
        owner.execute("ROLLBACK")
        owner.execute("REVOKE huahai_admin_rpc_owner FROM huahai_admin_login")
    assert viewer_repository.validate_contract()["adapter_status"] == "APPLIED"

    viewer_session = _session(str(viewer_id), token_hash="1" * 64, csrf_hash="2" * 64, mfa=False)
    viewer_repository.create_session(viewer_session)
    activity_session = _session(str(viewer_id), token_hash="a" * 64, csrf_hash="b" * 64, mfa=False)
    viewer_repository.create_session(activity_session)
    late = activity_session.issued_at + timedelta(minutes=2)
    early = activity_session.issued_at + timedelta(minutes=1)
    viewer_repository.touch_session(activity_session.session_id, late, late + timedelta(minutes=15))
    touched = viewer_repository.touch_session(
        activity_session.session_id, early, early + timedelta(minutes=15)
    )
    assert touched is not None
    assert touched.last_seen_at == late
    assert touched.idle_expires_at == late + timedelta(minutes=15)
    activity_replacement = replace(
        activity_session,
        token_hash="c" * 64,
        csrf_hash="d" * 64,
        last_seen_at=early,
        idle_expires_at=early + timedelta(minutes=15),
        rotated_from_hash=activity_session.token_hash,
    )
    assert viewer_repository.rotate_session(
        activity_session.token_hash, activity_replacement, early
    ) == "ROTATED"
    with psycopg.connect(owner_dsn) as owner:
        observed = owner.execute(
            "SELECT last_seen_at,idle_expires_at,absolute_expires_at FROM iam.admin_sessions "
            "WHERE session_id=%s", (activity_session.session_id,),
        ).fetchone()
    assert observed == (late, late + timedelta(minutes=15), activity_session.absolute_expires_at)
    assert (
        viewer_repository.resolve_session(viewer_session.token_hash, datetime.now(UTC)).state.value
        == "ACTIVE"
    )
    assert [item.organization_id for item in viewer_repository.list_organizations()] == [str(org_one)]
    assert str(org_two) not in {item.organization_id for item in viewer_repository.list_organizations()}
    assert [item.sensor_id for item in viewer_repository.list_sensors()] == [
        str(scoped_devices[0][0])
    ]
    assert len(viewer_repository.list_sensor_calibrations(str(scoped_devices[0][0]))) == 1
    assert viewer_repository.list_sensor_calibrations(str(scoped_devices[1][0])) == []

    with connect_admin() as restricted:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            restricted.execute("SELECT * FROM iot.organizations").fetchall()
        restricted.rollback()
        restricted.execute("SELECT set_config('huai.organization_id', %s, true)", (str(org_two),))
        with pytest.raises(psycopg.errors.RaiseException):
            restricted.execute("SELECT admin_rpc.list_organizations()").fetchone()

    replacement = replace(
        viewer_session,
        token_hash="3" * 64,
        csrf_hash="4" * 64,
        last_seen_at=datetime.now(UTC),
        idle_expires_at=datetime.now(UTC) + timedelta(minutes=15),
        rotated_from_hash=viewer_session.token_hash,
    )
    first = PostgresPhase2Repository(connect_factory=connect_admin)
    second = PostgresPhase2Repository(connect_factory=connect_admin)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(
            lambda repository: repository.rotate_session(
                viewer_session.token_hash, replacement, datetime.now(UTC)
            ),
            (first, second),
        ))
    assert sorted(results) == ["REUSED", "ROTATED"]
    assert (
        viewer_repository.resolve_session(replacement.token_hash, datetime.now(UTC)).state.value
        == "REVOKED"
    )

    platform_repository = PostgresPhase2Repository(connect_factory=connect_admin)
    platform_session = _session(str(platform_id), token_hash="5" * 64, csrf_hash="6" * 64, mfa=True)
    platform_repository.create_session(platform_session)
    platform_repository.resolve_session(platform_session.token_hash, datetime.now(UTC))
    command = _command(str(platform_id), "7" * 64, "8" * 64)
    first_write = platform_repository.create_organization(
        name="idempotent", credit_subject_ref=None, command=command
    )
    replay = platform_repository.create_organization(
        name="idempotent", credit_subject_ref=None, command=command
    )
    assert replay.replayed is True
    assert replay.value.organization_id == first_write.value.organization_id
    with pytest.raises(MetadataRepositoryError) as mismatch:
        platform_repository.create_organization(
            name="different",
            credit_subject_ref=None,
            command=replace(command, request_hash="9" * 64),
        )
    assert mismatch.value.reason_code == "IDEMPOTENCY_KEY_REUSED"

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        counts_before = owner.execute(
            "SELECT count(*) FROM iot.organizations"
        ).fetchone()[0]
        owner.execute(_without_psql_meta(ROLLBACK))
        assert owner.execute(
            "SELECT status FROM iam.schema_migrations WHERE migration_key='005_admin_rpc_rls'"
        ).fetchone()[0] == "ROLLED_BACK_PRESERVED"
        assert owner.execute("SELECT count(*) FROM iot.organizations").fetchone()[0] == counts_before
    with pytest.raises(RuntimeError, match="POSTGRES_ADMIN_RPC_CONTRACT_UNAVAILABLE"):
        PostgresPhase2Repository(connect_factory=connect_admin).validate_contract()
