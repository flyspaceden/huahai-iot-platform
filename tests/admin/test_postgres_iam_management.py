from __future__ import annotations

import os
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier

import pytest

from huahai_iot_admin.metadata_repository import MetadataRepositoryError, WriteCommand
from huahai_iot_admin.models import (
    AdminSession,
    MfaChallenge,
    SecurityAuditEvent,
    SystemRole,
    UserStatus,
)
from huahai_iot_admin.postgres_repository import PostgresAdminRepository, PostgresPgpTotpDecryptor
from huahai_iot_admin.production import create_production_admin_app
from huahai_iot_admin.security import generate_totp, hash_admin_password, matching_totp_counter, token_hash

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = (ROOT / "sql/postgresql/migrations/009_admin_iam_management.sql").read_text()
LIFECYCLE = (ROOT / "sql/postgresql/migrations/011_admin_mfa_lifecycle.sql").read_text()
ROLLBACK = (ROOT / "sql/postgresql/migrations/011_admin_mfa_lifecycle_rollback.sql").read_text()
PASSWORD_CHANGE = (ROOT / "sql/postgresql/migrations/015_admin_password_change.sql").read_text()
BASE = (ROOT / "sql/postgresql/001_schema.sql").read_text()
MIGRATIONS = [
    (ROOT / f"sql/postgresql/migrations/{name}").read_text()
    for name in (
        "004_admin_foundation.sql",
        "005_admin_rpc_rls.sql",
        "006_admin_phase3_rpc.sql",
        "007_admin_phase4_rpc.sql",
        "008_admin_phase5_rpc.sql",
        "009_admin_iam_management.sql",
        "010_admin_operations_readonly.sql",
        "011_admin_mfa_lifecycle.sql",
        "012_admin_calibration_write.sql",
        "013_admin_operations_bounded.sql",
        "014_admin_ingest_scope_projection.sql",
        "015_admin_password_change.sql",
    )
]


def _without_psql_meta(sql: str) -> str:
    return "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("\\"))


def _command(actor: str, route: str, at: datetime, *, idempotent: bool = False) -> WriteCommand:
    return WriteCommand(
        actor_id=actor,
        route_key=route,
        request_hash="d" * 64,
        idempotency_key_hash=(uuid.uuid4().hex * 2 if idempotent else None),
        audit_event=SecurityAuditEvent(
            uuid.uuid4().hex,
            str(uuid.uuid4()),
            actor,
            route,
            "iam-test",
            "SUCCESS",
            "IAM_TEST",
            at,
            organization_id="11111111-1111-1111-1111-111111111111",
        ),
    )


def test_009_static_security_and_preserving_rollback_contract() -> None:
    assert MIGRATION.rstrip().endswith("COMMIT;")
    for key in range(4, 9):
        assert f"00{key}_" in MIGRATION
    assert "ALTER ROLE huahai_admin_login LOGIN NOINHERIT NOBYPASSRLS" in MIGRATION
    assert "009_admin_iam_management:v2:2026-09-03-mfa-lifecycle" in MIGRATION
    assert "FORCE ROW LEVEL SECURITY" in MIGRATION
    assert "page_size>200" in MIGRATION
    assert "LIMIT page_size+1" in MIGRATION
    assert "USER_SELF_ELEVATION_FORBIDDEN" in MIGRATION
    assert "LAST_PLATFORM_ADMIN_REQUIRED" in MIGRATION
    assert "iam.iam_actor_can_delegate" in MIGRATION
    assert "admin_rpc.revoke_user_sessions" in MIGRATION
    assert "get_pending_mfa_envelope" in MIGRATION
    assert "iam.require_capability('iam.mfa.enroll')" in MIGRATION
    assert "consume_recovery_code" in MIGRATION
    assert "011_admin_mfa_lifecycle:v1:2026-09-03" in LIFECYCLE
    assert "010_admin_operations_readonly:v1:2026-09-03" in LIFECYCLE
    assert "009_admin_iam_management:v1:2026-09-03-user-role-management" in LIFECYCLE
    assert "009_admin_iam_management:v2:2026-09-03-mfa-lifecycle" in LIFECYCLE
    assert "system.read" in LIFECYCLE
    assert "REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA admin_rpc FROM PUBLIC" in MIGRATION
    assert "REVOKE ALL ON ALL TABLES IN SCHEMA iam FROM huahai_admin_login" in MIGRATION
    assert "ALTER ROLE huahai_admin_login NOLOGIN" in ROLLBACK
    assert "ROLLED_BACK_PRESERVED" in ROLLBACK
    assert not re.search(r"\b(DROP\s+TABLE|DROP\s+SCHEMA|TRUNCATE|DELETE\s+FROM)\b", ROLLBACK, re.I)


def test_postgres_adapter_role_request_has_exact_parameter_arity_and_production_wiring() -> None:
    statements: list[tuple[str, tuple[object, ...]]] = []

    class Probe(PostgresAdminRepository):
        def _protected_rpc(self, action, statement, params=(), **kwargs):
            statements.append((statement, params))
            return {
                "value": {
                    "request_id": "00000000-0000-0000-0000-000000000001",
                    "action": "iam.role.assign",
                    "object_type": "admin_user",
                    "object_id": "00000000-0000-0000-0000-000000000002",
                    "organization_id": None,
                    "station_id": None,
                    "payload": {},
                    "payload_hash": "a" * 64,
                    "scope_hash": "b" * 64,
                    "object_hash": "c" * 64,
                    "base_version": 1,
                    "status": "DRAFT",
                    "created_by": "00000000-0000-0000-0000-000000000003",
                    "intended_applier_id": "00000000-0000-0000-0000-000000000004",
                    "expires_at": "2026-09-04T00:00:00+00:00",
                    "version": 1,
                    "reviews": [],
                },
                "replayed": False,
            }

    probe = Probe(connect_factory=lambda: None)
    now = datetime(2026, 9, 3, tzinfo=UTC)
    command = WriteCommand(
        "actor",
        "route",
        "d" * 64,
        SecurityAuditEvent("event", "trace", "actor", "action", "target", "SUCCESS", "OK", now),
    )
    probe.create_user_role_change_request(
        "00000000-0000-0000-0000-000000000002",
        actor_id="actor",
        role=SystemRole.VIEWER,
        organization_ids=frozenset(),
        station_ids=frozenset(),
        valid_until=None,
        reason="test",
        base_version=1,
        expires_at=now,
        command=command,
    )
    statement, params = statements[-1]
    assert statement.count("%s") == 9
    assert len(params) == 9
    assert PostgresAdminRepository.capabilities["phase1.iam_management"] is True
    assert PostgresAdminRepository.capabilities["supports_iam_keyset_pagination"] is True


def test_postgres16_iam_management_rpc_keyset_scope_apply_and_preserving_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner_dsn = os.getenv("HUAI_ADMIN_PG_IAM_TEST_DSN")
    if not owner_dsn:
        pytest.skip("set HUAI_ADMIN_PG_IAM_TEST_DSN to an isolated empty PostgreSQL 16 database")
    psycopg = pytest.importorskip("psycopg")
    parsed = psycopg.conninfo.conninfo_to_dict(owner_dsn)
    database = parsed.get("dbname") or parsed.get("database")
    if not database or not database.startswith("huahai_admin_iam_test_"):
        pytest.fail("integration database name must start with huahai_admin_iam_test_")
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        if owner.execute("SELECT to_regnamespace('iot')").fetchone()[0] is not None:
            pytest.fail("integration database must start empty")
        owner.execute(_without_psql_meta(BASE))
        for migration in MIGRATIONS:
            owner.execute(_without_psql_meta(migration))
        owner.execute(_without_psql_meta(LIFECYCLE))
        owner.execute(_without_psql_meta(PASSWORD_CHANGE))
        owner.execute("ALTER ROLE huahai_admin_login PASSWORD 'iam-lifecycle-test-only'")
        owner.execute(
            """INSERT INTO iot.organizations(organization_id,name,status) VALUES
              ('11111111-1111-1111-1111-111111111111','one','INACTIVE'),
              ('22222222-2222-2222-2222-222222222222','two','INACTIVE')"""
        )
        with owner.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,
                  status,mfa_status) VALUES(%s,%s,%s,%s,%s,%s)""",
                [
                    (
                        "10000000-0000-0000-0000-000000000001",
                        "maker",
                        "maker",
                        hash_admin_password("iam integration password 0!"),
                        "ACTIVE",
                        "ENROLLED",
                    ),
                    (
                        "10000000-0000-0000-0000-000000000002",
                        "checker",
                        "checker",
                        hash_admin_password("iam integration password 1!"),
                        "ACTIVE",
                        "ENROLLED",
                    ),
                    (
                        "10000000-0000-0000-0000-000000000003",
                        "target",
                        "target",
                        hash_admin_password("iam integration password 2!"),
                        "PENDING",
                        "NOT_ENROLLED",
                    ),
                    (
                        "10000000-0000-0000-0000-000000000004",
                        "external",
                        "external",
                        hash_admin_password("iam integration password 3!"),
                        "PENDING",
                        "NOT_ENROLLED",
                    ),
                    (
                        "10000000-0000-0000-0000-000000000005",
                        "low-user",
                        "low user",
                        hash_admin_password("iam integration password 4!"),
                        "ACTIVE",
                        "NOT_ENROLLED",
                    ),
                    (
                        "10000000-0000-0000-0000-000000000006",
                        "password-user",
                        "password user",
                        hash_admin_password("iam integration password 6!"),
                        "ACTIVE",
                        "NOT_ENROLLED",
                    ),
                ],
            )
        owner.execute(
            """INSERT INTO iam.user_roles(user_id,role_id)
            SELECT user_id,role_id FROM (VALUES
              ('10000000-0000-0000-0000-000000000001'::uuid,'ORG_ADMIN'),
              ('10000000-0000-0000-0000-000000000002'::uuid,'ORG_ADMIN'),
              ('10000000-0000-0000-0000-000000000005'::uuid,'VIEWER'),
              ('10000000-0000-0000-0000-000000000006'::uuid,'VIEWER')) value(user_id,role_code)
              JOIN iam.roles USING(role_code);
            INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES
              ('10000000-0000-0000-0000-000000000001','11111111-1111-1111-1111-111111111111'),
              ('10000000-0000-0000-0000-000000000002','11111111-1111-1111-1111-111111111111'),
              ('10000000-0000-0000-0000-000000000003','11111111-1111-1111-1111-111111111111'),
              ('10000000-0000-0000-0000-000000000004','22222222-2222-2222-2222-222222222222'),
              ('10000000-0000-0000-0000-000000000005','11111111-1111-1111-1111-111111111111'),
              ('10000000-0000-0000-0000-000000000006','11111111-1111-1111-1111-111111111111')"""
        )
        for suffix, user_id in (
            ("1", "10000000-0000-0000-0000-000000000001"),
            ("2", "10000000-0000-0000-0000-000000000002"),
            ("5", "10000000-0000-0000-0000-000000000005"),
            ("3", "10000000-0000-0000-0000-000000000006"),
        ):
            owner.execute(
                """INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,
                  token_hash,csrf_hash,issued_at,last_seen_at,idle_expires_at,
                  absolute_expires_at,auth_time,mfa_assurance,user_version)
                VALUES(%s,%s,%s,%s,%s,now(),now(),now()+interval '1 hour',
                  now()+interval '2 hour',now(),'TOTP',1)""",
                (
                    f"30000000-0000-0000-0000-00000000000{suffix}",
                    f"30000000-0000-0000-0000-00000000000{suffix}",
                    user_id,
                    suffix * 64,
                    ("a" if suffix == "1" else "b") * 64,
                ),
            )
        owner.execute(
            """INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at)
            SELECT token_hash,session_id,csrf_hash,issued_at FROM iam.admin_sessions"""
        )

    def connect_as_login():
        connection = psycopg.connect(owner_dsn, autocommit=False)
        connection.execute("SET SESSION AUTHORIZATION huahai_admin_login")
        return connection

    parsed_admin = dict(parsed)
    parsed_admin["user"] = "huahai_admin_login"
    parsed_admin.pop("password", None)
    admin_dsn = psycopg.conninfo.make_conninfo(**parsed_admin)
    dsn_file = tmp_path / "iam.dsn"
    password_file = tmp_path / "iam.password"
    totp_file = tmp_path / "iam-totp.json"
    dsn_file.write_text(admin_dsn, encoding="utf-8")
    password_file.write_text("iam-lifecycle-test-only", encoding="utf-8")
    totp_file.write_text('{"test-v1":"test envelope key"}', encoding="utf-8")
    for path in (dsn_file, password_file, totp_file):
        path.chmod(0o600)
    monkeypatch.setenv("HUAI_ADMIN_REPOSITORY", "postgresql")
    monkeypatch.setenv("HUAI_ADMIN_POSTGRES_DSN_FILE", str(dsn_file))
    monkeypatch.setenv("HUAI_ADMIN_POSTGRES_PASSWORD_FILE", str(password_file))
    monkeypatch.setenv("HUAI_ADMIN_TOTP_KEYS_FILE", str(totp_file))

    repository = PostgresAdminRepository(connect_factory=connect_as_login)
    assert repository.validate_contract()["iam_management_status"] == "APPLIED"
    now = datetime.now(UTC)
    assert repository.resolve_session("1" * 64, now).state.value == "ACTIVE"
    password_repository = PostgresAdminRepository(connect_factory=connect_as_login)
    assert password_repository.resolve_session("3" * 64, now).state.value == "ACTIVE"
    password_user = password_repository.get_user("10000000-0000-0000-0000-000000000006")
    assert password_user is not None
    replacement_hash = hash_admin_password("Changed integration password 6!")
    changed_user, revoked_count = password_repository.change_password(
        user_id=password_user.user_id,
        expected_password_hash=password_user.password_hash,
        new_password_hash=replacement_hash,
        at=now,
        audit_event=SecurityAuditEvent(
            uuid.uuid4().hex,
            str(uuid.uuid4()),
            password_user.user_id,
            "auth.password.change",
            password_user.user_id,
            "SUCCESS",
            "AUTH_PASSWORD_CHANGED",
            now,
        ),
    )
    assert changed_user.version == password_user.version + 1
    assert changed_user.password_hash == replacement_hash
    assert revoked_count == 1
    assert password_repository.resolve_session("3" * 64, now).state.value == "REVOKED"
    assert repository.get_managed_user("10000000-0000-0000-0000-000000000004", actor_id="ignored") is None
    mfa_repository = PostgresAdminRepository(
        connect_factory=connect_as_login,
        totp_decryptor=PostgresPgpTotpDecryptor(connect_as_login, {"test-v1": "test envelope key"}),
    )
    assert mfa_repository.resolve_session("5" * 64, now).state.value == "ACTIVE"
    with (
        connect_as_login() as unscoped,
        pytest.raises(psycopg.Error, match="ADMIN_TRANSACTION_CAPABILITY_REQUIRED"),
    ):
        unscoped.execute(
            "SELECT admin_rpc.get_pending_mfa_envelope(%s)",
            ("10000000-0000-0000-0000-000000000005",),
        ).fetchone()
    old_secret = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
    mfa_repository.start_mfa_enrollment(
        actor_id="10000000-0000-0000-0000-000000000005",
        secret=old_secret,
        at=now,
        command=_command("10000000-0000-0000-0000-000000000005", "iam.mfa.enroll.start", now),
    )
    replacement_secret = "KRUGS4ZANFZSAYJAORSXG5AON5XCA5LO"
    mfa_repository.start_mfa_enrollment(
        actor_id="10000000-0000-0000-0000-000000000005",
        secret=replacement_secret,
        at=now + timedelta(seconds=1),
        command=_command("10000000-0000-0000-0000-000000000005", "iam.mfa.enroll.restart", now),
    )
    assert (
        mfa_repository.get_pending_mfa_secret(actor_id="10000000-0000-0000-0000-000000000005")
        == replacement_secret
    )
    auth_projection = mfa_repository.get_user("10000000-0000-0000-0000-000000000005")
    assert auth_projection is not None and auth_projection.totp_secret is None
    with pytest.raises(MetadataRepositoryError) as cross_pending:
        mfa_repository.get_pending_mfa_secret(actor_id="10000000-0000-0000-0000-000000000004")
    assert cross_pending.value.reason_code == "SCOPE_FORBIDDEN"
    mfa_at = now + timedelta(seconds=2)
    counter = matching_totp_counter(
        replacement_secret, generate_totp(replacement_secret, at=mfa_at), at=mfa_at
    )
    assert counter is not None
    recovery_codes = tuple(f"recovery-{index}" for index in range(8))
    enrolled = mfa_repository.confirm_mfa_enrollment(
        actor_id="10000000-0000-0000-0000-000000000005",
        accepted_counter=counter,
        recovery_code_hashes=tuple(token_hash(value) for value in recovery_codes),
        at=mfa_at,
        command=_command("10000000-0000-0000-0000-000000000005", "iam.mfa.enroll.confirm", mfa_at),
    ).value
    assert enrolled.mfa_status == "ENROLLED" and enrolled.version == 2
    assert mfa_repository.resolve_session("5" * 64, now).state.value == "REVOKED"
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        credential = owner.execute(
            """SELECT confirmed_at IS NOT NULL,encode(secret_ciphertext,'escape')
            FROM iam.admin_mfa_credentials
            WHERE user_id='10000000-0000-0000-0000-000000000005'
              AND revoked_at IS NULL"""
        ).fetchone()
        assert credential[0] is True and replacement_secret not in credential[1]
        assert (
            owner.execute(
                """SELECT count(*) FROM iam.admin_mfa_credentials
            WHERE user_id='10000000-0000-0000-0000-000000000005'
              AND confirmed_at IS NULL AND revoked_at IS NOT NULL"""
            ).fetchone()[0]
            == 1
        )
        stored_hashes = {
            row[0]
            for row in owner.execute(
                """SELECT code_hash FROM iam.admin_recovery_codes
                WHERE user_id='10000000-0000-0000-0000-000000000005'"""
            )
        }
        assert stored_hashes == {token_hash(value) for value in recovery_codes}
        owner.execute(
            """INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,
              token_hash,csrf_hash,issued_at,last_seen_at,idle_expires_at,
              absolute_expires_at,auth_time,mfa_assurance,user_version)
            VALUES('30000000-0000-0000-0000-000000000006',
              '30000000-0000-0000-0000-000000000006',
              '10000000-0000-0000-0000-000000000005',repeat('6',64),repeat('e',64),
              now(),now(),now()+interval '1 hour',now()+interval '2 hour',now(),'TOTP',2);
            INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at)
            SELECT token_hash,session_id,csrf_hash,issued_at FROM iam.admin_sessions
            WHERE session_id='30000000-0000-0000-0000-000000000006'"""
        )
        owner.execute(
            """INSERT INTO iam.admin_recovery_codes(user_id,code_hash,issued_at,expires_at)
            VALUES
              ('10000000-0000-0000-0000-000000000005',%s,%s,%s),
              ('10000000-0000-0000-0000-000000000004',%s,%s,%s)""",
            (
                token_hash("expired-recovery"),
                mfa_at - timedelta(days=2),
                mfa_at - timedelta(days=1),
                token_hash("cross-user-recovery"),
                mfa_at,
                mfa_at + timedelta(days=1),
            ),
        )
    assert mfa_repository.resolve_session("6" * 64, mfa_at).state.value == "ACTIVE"
    with pytest.raises(MetadataRepositoryError) as active_enrollment:
        mfa_repository.start_mfa_enrollment(
            actor_id="10000000-0000-0000-0000-000000000005",
            secret=old_secret,
            at=mfa_at,
            command=_command(
                "10000000-0000-0000-0000-000000000005",
                "iam.mfa.enroll.duplicate",
                mfa_at,
            ),
        )
    assert active_enrollment.value.reason_code == "MFA_ENROLLMENT_EXISTS"
    first_challenge = token_hash("recovery-challenge-one")
    recovery_session = AdminSession(
        session_id="91000000-0000-0000-0000-000000000001",
        family_id="91000000-0000-0000-0000-000000000001",
        user_id="10000000-0000-0000-0000-000000000005",
        user_version=2,
        token_hash="9" * 64,
        csrf_hash="f" * 64,
        issued_at=mfa_at,
        last_seen_at=mfa_at,
        idle_expires_at=mfa_at + timedelta(minutes=15),
        absolute_expires_at=mfa_at + timedelta(hours=8),
        auth_time=mfa_at,
        mfa_assurance=True,
    )
    mfa_repository.save_mfa_challenge(
        MfaChallenge(
            challenge_hash=first_challenge,
            user_id="10000000-0000-0000-0000-000000000005",
            created_at=mfa_at,
            expires_at=mfa_at + timedelta(minutes=5),
        )
    )
    assert (
        mfa_repository.consume_recovery_code(
            first_challenge, token_hash("wrong-recovery"), recovery_session, mfa_at
        )[0]
        == "INVALID"
    )
    assert (
        mfa_repository.consume_recovery_code(
            first_challenge, token_hash(recovery_codes[0]), recovery_session, mfa_at
        )[0]
        == "ACCEPTED"
    )
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        atomic_state = owner.execute(
            """SELECT
              (SELECT used_at IS NOT NULL FROM iam.admin_recovery_codes
                WHERE user_id='10000000-0000-0000-0000-000000000005' AND code_hash=%s),
              (SELECT consumed_at IS NOT NULL FROM iam.mfa_challenges WHERE challenge_hash=%s),
              EXISTS(SELECT 1 FROM iam.admin_sessions WHERE session_id=%s AND mfa_assurance='TOTP')""",
            (token_hash(recovery_codes[0]), first_challenge, recovery_session.session_id),
        ).fetchone()
        assert atomic_state == (True, True, True)
    assert (
        mfa_repository.consume_recovery_code(
            first_challenge, token_hash(recovery_codes[0]), recovery_session, mfa_at
        )[0]
        == "INVALID"
    )
    for suffix, supplied_code in (
        ("two", recovery_codes[0]),
        ("three", "expired-recovery"),
        ("four", "cross-user-recovery"),
    ):
        challenge_hash = token_hash(f"recovery-challenge-{suffix}")
        mfa_repository.save_mfa_challenge(
            MfaChallenge(
                challenge_hash=challenge_hash,
                user_id="10000000-0000-0000-0000-000000000005",
                created_at=mfa_at,
                expires_at=mfa_at + timedelta(minutes=5),
            )
        )
        assert (
            mfa_repository.consume_recovery_code(
                challenge_hash, token_hash(supplied_code), recovery_session, mfa_at
            )[0]
            == "INVALID"
        )
    created = repository.create_user_role_change_request(
        "10000000-0000-0000-0000-000000000003",
        actor_id="10000000-0000-0000-0000-000000000001",
        role=SystemRole.VIEWER,
        organization_ids=frozenset({"11111111-1111-1111-1111-111111111111"}),
        station_ids=frozenset(),
        valid_until=now + timedelta(days=1),
        reason="integration grant",
        base_version=1,
        expires_at=now + timedelta(hours=1),
        command=_command("10000000-0000-0000-0000-000000000001", "iam.role.create", now, idempotent=True),
    ).value
    submitted = repository.submit_user_role_change_request(
        created.request_id,
        actor_id="10000000-0000-0000-0000-000000000001",
        at=now,
        command=_command("10000000-0000-0000-0000-000000000001", "iam.role.submit", now),
    ).value
    assert submitted.status.value == "PENDING_REVIEW"
    assert repository.resolve_session("2" * 64, now).state.value == "ACTIVE"
    reviewed = repository.review_user_role_change_request(
        created.request_id,
        reviewer_id="10000000-0000-0000-0000-000000000002",
        decision="APPROVE",
        supplied_payload_hash=created.payload_hash,
        at=now,
        command=_command("10000000-0000-0000-0000-000000000002", "iam.role.review", now),
    ).value
    assert reviewed.status.value == "APPROVED"
    _request, user = repository.apply_user_role_change_request(
        created.request_id,
        actor_id="10000000-0000-0000-0000-000000000002",
        supplied_payload_hash=created.payload_hash,
        at=now,
        command=_command("10000000-0000-0000-0000-000000000002", "iam.role.apply", now, idempotent=True),
    ).value
    assert user.roles == frozenset({SystemRole.VIEWER})
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        persisted = owner.execute(
            """SELECT binding.valid_until,users.version,count(application.request_id)
            FROM iam.user_roles binding JOIN iam.roles role USING(role_id)
            JOIN iam.admin_users users ON users.user_id=binding.user_id
            LEFT JOIN iam.change_request_applications application ON true
              AND application.request_id=%s
            WHERE binding.user_id=%s AND role.role_code='VIEWER'
            GROUP BY binding.valid_until,users.version""",
            (created.request_id, "10000000-0000-0000-0000-000000000003"),
        ).fetchone()
        assert persisted[0] == now + timedelta(days=1)
        assert persisted[1:] == (2, 1)
        owner.execute(
            """INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status)
            SELECT ('90000000-0000-0000-0000-'||lpad(value::text,12,'0'))::uuid,
              'bulk-'||lpad(value::text,4,'0'),'bulk','$argon2id$bulk-test','PENDING'
            FROM generate_series(1,205) value;
            INSERT INTO iam.user_organization_scopes(user_id,organization_id)
            SELECT ('90000000-0000-0000-0000-'||lpad(value::text,12,'0'))::uuid,
              '11111111-1111-1111-1111-111111111111'::uuid
            FROM generate_series(1,205) value;
            INSERT INTO iam.change_requests(request_id,action,object_type,object_id,
              organization_id,payload,payload_hash,base_version,scope_hash,evidence_hash,
              approval_policy,expires_at,created_by,intended_applier_id)
            SELECT ('80000000-0000-0000-0000-'||lpad(value::text,12,'0'))::uuid,
              'batch.cancel','batch','bulk-'||value,
              '11111111-1111-1111-1111-111111111111','{}'::jsonb,repeat('a',64),1,
              repeat('b',64),repeat('c',64),'{"required_approvals":1}'::jsonb,
              now()+interval '1 day','10000000-0000-0000-0000-000000000001',
              '10000000-0000-0000-0000-000000000002'
            FROM generate_series(1,205) value"""
        )
    assert repository.resolve_session("1" * 64, now).state.value == "ACTIVE"
    first_users, user_cursor = repository.page_managed_users(
        actor_id="ignored",
        after_user_id=None,
        limit=200,
        organization_id=None,
        status=None,
    )
    second_users, final_user_cursor = repository.page_managed_users(
        actor_id="ignored",
        after_user_id=user_cursor,
        limit=200,
        organization_id=None,
        status=None,
    )
    user_ids = [item.user_id for item in first_users + second_users]
    assert len(first_users) == 200 and len(user_ids) == len(set(user_ids)) == 210
    assert final_user_cursor is None
    first_requests, request_cursor = repository.page_change_requests(
        actor_id="ignored",
        after_request_id=None,
        limit=200,
        status=None,
        organization_id=None,
        station_id=None,
    )
    second_requests, final_request_cursor = repository.page_change_requests(
        actor_id="ignored",
        after_request_id=request_cursor,
        limit=200,
        status=None,
        organization_id=None,
        station_id=None,
    )
    request_ids = [item.request_id for item in first_requests + second_requests]
    assert len(first_requests) == 200 and len(request_ids) == len(set(request_ids)) == 206
    assert final_request_cursor is None
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            """INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status)
            VALUES
              ('70000000-0000-0000-0000-000000000001','platform-a','a','$argon2id$test','ACTIVE','ENROLLED'),
              ('70000000-0000-0000-0000-000000000002','platform-b','b','$argon2id$test','ACTIVE','ENROLLED');
            INSERT INTO iam.user_roles(user_id,role_id)
            SELECT user_id,role_id FROM (VALUES
              ('70000000-0000-0000-0000-000000000001'::uuid,'PLATFORM_SUPER_ADMIN'),
              ('70000000-0000-0000-0000-000000000002'::uuid,'PLATFORM_SUPER_ADMIN')) value(user_id,role_code)
              JOIN iam.roles USING(role_code);
            INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,token_hash,csrf_hash,
              issued_at,last_seen_at,idle_expires_at,absolute_expires_at,auth_time,mfa_assurance,user_version)
            SELECT session_id,session_id,user_id,token_hash,csrf_hash,now(),now(),now()+interval '1 hour',
              now()+interval '2 hour',now(),'TOTP',1 FROM (VALUES
              ('70000000-0000-0000-0000-000000000011'::uuid,
               '70000000-0000-0000-0000-000000000001'::uuid,
               repeat('7',64)::char(64),repeat('c',64)::char(64)),
              ('70000000-0000-0000-0000-000000000012'::uuid,
               '70000000-0000-0000-0000-000000000002'::uuid,
               repeat('8',64)::char(64),repeat('d',64)::char(64)))
              value(session_id,user_id,token_hash,csrf_hash);
            INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at)
            SELECT token_hash,session_id,csrf_hash,issued_at FROM iam.admin_sessions
            WHERE user_id IN (
              '70000000-0000-0000-0000-000000000001',
              '70000000-0000-0000-0000-000000000002')"""
        )
    barrier = Barrier(2)

    def disable_other(token: str, actor: str, target: str) -> str:
        worker = PostgresAdminRepository(connect_factory=connect_as_login)
        assert worker.resolve_session(token, now).state.value == "ACTIVE"
        barrier.wait()
        try:
            worker.update_managed_user(
                target,
                actor_id=actor,
                expected_version=1,
                display_name=None,
                target_status=UserStatus.DISABLED,
                command=_command(actor, f"iam.concurrent.{actor}", now),
            )
            return "APPLIED"
        except MetadataRepositoryError as exc:
            return exc.reason_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = (
            pool.submit(
                disable_other,
                "7" * 64,
                "70000000-0000-0000-0000-000000000001",
                "70000000-0000-0000-0000-000000000002",
            ),
            pool.submit(
                disable_other,
                "8" * 64,
                "70000000-0000-0000-0000-000000000002",
                "70000000-0000-0000-0000-000000000001",
            ),
        )
        outcomes = [future.result() for future in results]
    assert outcomes.count("APPLIED") == 1
    fresh_factory = create_production_admin_app()
    assert fresh_factory.state.admin_database_contract["mfa_lifecycle_status"] == "APPLIED"
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        assert (
            owner.execute(
                """SELECT count(*) FROM iam.admin_users users WHERE status='ACTIVE'
              AND mfa_status='ENROLLED' AND EXISTS(SELECT 1 FROM iam.user_roles binding
                JOIN iam.roles role USING(role_id) WHERE binding.user_id=users.user_id
                AND role.role_code='PLATFORM_SUPER_ADMIN' AND binding.valid_from<=now()
                AND (binding.valid_until IS NULL OR binding.valid_until>now()))"""
            ).fetchone()[0]
            == 1
        )
        owner.execute(_without_psql_meta(ROLLBACK))
        assert (
            owner.execute(
                "SELECT status FROM iam.schema_migrations WHERE migration_key='011_admin_mfa_lifecycle'"
            ).fetchone()[0]
            == "ROLLED_BACK_PRESERVED"
        )
        assert (
            owner.execute(
                """SELECT status='APPLIED' AND contract_checksum=encode(public.digest(
              '009_admin_iam_management:v2:2026-09-03-mfa-lifecycle','sha256'),'hex')
            FROM iam.schema_migrations WHERE migration_key='009_admin_iam_management'"""
            ).fetchone()[0]
            is True
        )
        assert (
            owner.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname='huahai_admin_login'").fetchone()[0]
            is False
        )
        owner.execute(_without_psql_meta(LIFECYCLE))
        assert (
            owner.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname='huahai_admin_login'").fetchone()[0]
            is True
        )

        # Upgrade path B: emulate the exact installed 009 v1 marker and its
        # capability-free pending-envelope RPC, then prove only 011 repairs it.
        owner.execute(_without_psql_meta(ROLLBACK))
        owner.execute(
            """UPDATE iam.schema_migrations SET status='APPLIED',contract_checksum=encode(
              public.digest('009_admin_iam_management:v1:2026-09-03-user-role-management',
                'sha256'),'hex') WHERE migration_key='009_admin_iam_management';
            CREATE OR REPLACE FUNCTION admin_rpc.get_pending_mfa_envelope(identifier UUID)
            RETURNS JSONB LANGUAGE plpgsql STABLE SECURITY DEFINER
            SET search_path=pg_catalog,iam AS $$
            BEGIN
              IF session_user<>'huahai_admin_login' THEN
                RAISE EXCEPTION 'HUAI_REASON:AUTH_DATABASE_CALLER_FORBIDDEN'; END IF;
              RETURN (SELECT jsonb_build_object(
                'ciphertext_hex',encode(secret_ciphertext,'hex'),'key_version',key_version)
                FROM iam.admin_mfa_credentials WHERE user_id=identifier
                  AND confirmed_at IS NULL AND revoked_at IS NULL
                ORDER BY enrolled_at DESC LIMIT 1);
            END $$;
            ALTER FUNCTION admin_rpc.get_pending_mfa_envelope(UUID)
              OWNER TO huahai_admin_rpc_owner;
            GRANT EXECUTE ON FUNCTION admin_rpc.get_pending_mfa_envelope(UUID)
              TO huahai_admin_login"""
        )
        owner.execute(_without_psql_meta(LIFECYCLE))
        upgraded = owner.execute(
            """SELECT
              (SELECT contract_checksum=encode(public.digest(
                '009_admin_iam_management:v2:2026-09-03-mfa-lifecycle','sha256'),'hex')
                FROM iam.schema_migrations WHERE migration_key='009_admin_iam_management'),
              (SELECT status='APPLIED' FROM iam.schema_migrations
                WHERE migration_key='011_admin_mfa_lifecycle'),
              (SELECT owner_role.rolname='huahai_admin_data_rpc_owner'
                FROM pg_proc procedure JOIN pg_namespace namespace
                  ON namespace.oid=procedure.pronamespace
                JOIN pg_roles owner_role ON owner_role.oid=procedure.proowner
                WHERE namespace.nspname='admin_rpc'
                  AND procedure.proname='get_pending_mfa_envelope')"""
        ).fetchone()
        assert upgraded == (True, True, True)
        owner.execute(
            """INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,
              status,mfa_status) VALUES('10000000-0000-0000-0000-000000000009',
              'upgrade-user','upgrade user','$argon2id$upgrade','ACTIVE','NOT_ENROLLED');
            INSERT INTO iam.user_roles(user_id,role_id)
              SELECT '10000000-0000-0000-0000-000000000009',role_id FROM iam.roles
              WHERE role_code='VIEWER';
            INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(
              '10000000-0000-0000-0000-000000000009',
              '11111111-1111-1111-1111-111111111111');
            INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,token_hash,
              csrf_hash,issued_at,last_seen_at,idle_expires_at,absolute_expires_at,auth_time,
              mfa_assurance,user_version) VALUES(
              '30000000-0000-0000-0000-000000000009',
              '30000000-0000-0000-0000-000000000009',
              '10000000-0000-0000-0000-000000000009',repeat('0',64),repeat('9',64),
              now(),now(),now()+interval '1 hour',now()+interval '2 hour',now(),'NONE',1);
            INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at)
              SELECT token_hash,session_id,csrf_hash,issued_at FROM iam.admin_sessions
              WHERE session_id='30000000-0000-0000-0000-000000000009'"""
        )

    upgrade_repository = PostgresAdminRepository(
        connect_factory=connect_as_login,
        totp_decryptor=PostgresPgpTotpDecryptor(connect_as_login, {"test-v1": "test envelope key"}),
    )
    assert upgrade_repository.validate_contract()["mfa_lifecycle_status"] == "APPLIED"
    upgrade_at = datetime.now(UTC)
    assert upgrade_repository.resolve_session("0" * 64, upgrade_at).state.value == "ACTIVE"
    upgrade_repository.start_mfa_enrollment(
        actor_id="10000000-0000-0000-0000-000000000009",
        secret=old_secret,
        at=upgrade_at,
        command=_command("10000000-0000-0000-0000-000000000009", "iam.upgrade.start", upgrade_at),
    )
    upgrade_repository.start_mfa_enrollment(
        actor_id="10000000-0000-0000-0000-000000000009",
        secret=replacement_secret,
        at=upgrade_at + timedelta(seconds=1),
        command=_command("10000000-0000-0000-0000-000000000009", "iam.upgrade.restart", upgrade_at),
    )
    assert (
        upgrade_repository.get_pending_mfa_secret(actor_id="10000000-0000-0000-0000-000000000009")
        == replacement_secret
    )
    upgrade_confirm_at = upgrade_at + timedelta(seconds=2)
    upgrade_counter = matching_totp_counter(
        replacement_secret,
        generate_totp(replacement_secret, at=upgrade_confirm_at),
        at=upgrade_confirm_at,
    )
    assert upgrade_counter is not None
    upgrade_codes = tuple(f"upgrade-recovery-{index}" for index in range(8))
    upgrade_repository.confirm_mfa_enrollment(
        actor_id="10000000-0000-0000-0000-000000000009",
        accepted_counter=upgrade_counter,
        recovery_code_hashes=tuple(token_hash(value) for value in upgrade_codes),
        at=upgrade_confirm_at,
        command=_command(
            "10000000-0000-0000-0000-000000000009",
            "iam.upgrade.confirm",
            upgrade_confirm_at,
        ),
    )
    upgrade_challenge = token_hash("upgrade-recovery-challenge")
    upgrade_repository.save_mfa_challenge(
        MfaChallenge(
            challenge_hash=upgrade_challenge,
            user_id="10000000-0000-0000-0000-000000000009",
            created_at=upgrade_confirm_at,
            expires_at=upgrade_confirm_at + timedelta(minutes=5),
        )
    )
    upgrade_session = AdminSession(
        session_id="91000000-0000-0000-0000-000000000009",
        family_id="91000000-0000-0000-0000-000000000009",
        user_id="10000000-0000-0000-0000-000000000009",
        user_version=2,
        token_hash="a" * 64,
        csrf_hash="b" * 64,
        issued_at=upgrade_confirm_at,
        last_seen_at=upgrade_confirm_at,
        idle_expires_at=upgrade_confirm_at + timedelta(minutes=15),
        absolute_expires_at=upgrade_confirm_at + timedelta(hours=8),
        auth_time=upgrade_confirm_at,
        mfa_assurance=True,
    )
    assert (
        upgrade_repository.consume_recovery_code(
            upgrade_challenge,
            token_hash(upgrade_codes[0]),
            upgrade_session,
            upgrade_confirm_at,
        )[0]
        == "ACCEPTED"
    )
    upgraded_factory = create_production_admin_app()
    assert upgraded_factory.state.admin_database_contract["mfa_lifecycle_status"] == "APPLIED"
