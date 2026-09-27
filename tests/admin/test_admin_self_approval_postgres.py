"""Named admin self-approval against an explicitly disposable PostgreSQL 16 DB."""

from __future__ import annotations

import hashlib
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from huahai_iot_admin.metadata_repository import MetadataRepositoryError, WriteCommand
from huahai_iot_admin.models import (
    AdminSession,
    MetricChangeAction,
    MetricDirectionDomain,
    SecurityAuditEvent,
    SystemRole,
)
from huahai_iot_admin.postgres_repository import PostgresAdminRepository

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = (
    ROOT / "sql/postgresql/001_schema.sql",
    *(
        ROOT / f"sql/postgresql/migrations/{number:03d}_{name}.sql"
        for number, name in (
            (4, "admin_foundation"),
            (5, "admin_rpc_rls"),
            (6, "admin_phase3_rpc"),
            (7, "admin_phase4_rpc"),
            (8, "admin_phase5_rpc"),
            (9, "admin_iam_management"),
            (10, "admin_operations_readonly"),
            (11, "admin_mfa_lifecycle"),
            (12, "admin_calibration_write"),
            (13, "admin_operations_bounded"),
            (14, "admin_ingest_scope_projection"),
            (15, "admin_password_change"),
        )
    ),
    ROOT / "sql/postgresql/migrations/023_admin_self_approval.sql",
)


def _without_psql_meta(sql: str) -> str:
    return "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("\\"))


def _session(user_id: str, index: int) -> AdminSession:
    now = datetime.now(UTC)
    return AdminSession(
        session_id=str(uuid.uuid4()),
        family_id=str(uuid.uuid4()),
        user_id=user_id,
        user_version=1,
        token_hash=hashlib.sha256(f"self-review-token-{index}".encode()).hexdigest(),
        csrf_hash=hashlib.sha256(f"self-review-csrf-{index}".encode()).hexdigest(),
        issued_at=now,
        last_seen_at=now,
        idle_expires_at=now + timedelta(hours=1),
        absolute_expires_at=now + timedelta(hours=8),
        auth_time=now,
        mfa_assurance=True,
    )


def _command(actor_id: str, action: str, nonce: str) -> WriteCommand:
    return WriteCommand(
        actor_id=actor_id,
        route_key=f"{action}|admin-self-review",
        request_hash=hashlib.sha256(f"request:{nonce}".encode()).hexdigest(),
        idempotency_key_hash=hashlib.sha256(f"key:{nonce}".encode()).hexdigest(),
        audit_event=SecurityAuditEvent(
            event_id=uuid.uuid4().hex,
            trace_id=uuid.uuid4().hex,
            actor_hint=actor_id,
            action=action,
            target_hint="admin-self-review-test",
            result="SUCCESS",
            reason_code="ADMIN_SELF_REVIEW_TEST",
            occurred_at=datetime.now(UTC),
            remote_address="127.0.0.1",
        ),
    )


def test_admin_can_create_review_and_apply_metric_without_second_account() -> None:
    owner_dsn = os.getenv("HUAI_ADMIN_SELF_APPROVAL_TEST_DSN")
    if not owner_dsn:
        pytest.skip("requires an explicitly isolated empty PostgreSQL test database")
    psycopg = pytest.importorskip("psycopg")
    parsed = psycopg.conninfo.conninfo_to_dict(owner_dsn)
    database = parsed.get("dbname") or parsed.get("database")
    if not database or not database.startswith("huahai_admin_adapter_test_"):
        pytest.fail("test database name must start with huahai_admin_adapter_test_")

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        if owner.execute("SELECT to_regnamespace('iot')").fetchone()[0] is not None:
            pytest.fail("test database must start empty")
        for path in MIGRATIONS:
            owner.execute(_without_psql_meta(path.read_text()))
        users: dict[str, object] = {}
        for name, role in (("admin", "PLATFORM_SUPER_ADMIN"), ("ordinary", "REVIEWER")):
            user_id = owner.execute(
                "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status,mfa_status) "
                "VALUES(%s,%s,%s,'ACTIVE','ENROLLED') RETURNING user_id",
                (name, name, "$argon2id$synthetic-test"),
            ).fetchone()[0]
            owner.execute(
                "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at) "
                "VALUES(%s,%s,'admin-self-test',now())",
                (user_id, b"x" * 32),
            )
            owner.execute(
                "INSERT INTO iam.user_roles(user_id,role_id) "
                "SELECT %s,role_id FROM iam.roles WHERE role_code=%s",
                (user_id, role),
            )
            users[name] = user_id
        assert owner.execute(
            "SELECT iam.admin_can_self_approve(%s),iam.admin_can_self_approve(%s)",
            (users["admin"], users["ordinary"]),
        ).fetchone() == (True, False)
        owner.execute("ALTER ROLE huahai_admin_login PASSWORD 'admin-self-test-password'")

    admin_values = dict(parsed)
    admin_values["user"] = "huahai_admin_login"
    admin_values.pop("password", None)
    admin_dsn = psycopg.conninfo.make_conninfo(**admin_values)

    def connect_admin():
        return psycopg.connect(admin_dsn, password="admin-self-test-password")

    repositories: dict[str, PostgresAdminRepository] = {}
    for index, name in enumerate(users, 1):
        repository = PostgresAdminRepository(connect_factory=connect_admin)
        session = _session(str(users[name]), index)
        repository.create_session(session)
        repository.resolve_session(session.token_hash, datetime.now(UTC))
        repositories[name] = repository

    def create(name: str, code: int):
        return repositories[name].create_metric_change_request(
            action=MetricChangeAction.ADD,
            code=code,
            direction_domain=MetricDirectionDomain.STATION_REPORT,
            name=f"Synthetic reference register {code}",
            unit="raw",
            value_type="NUMBER",
            recommended_interval_seconds=30,
            display_interval_seconds=30,
            valid_min=0,
            valid_max=65535,
            allowed_station_types=(),
            registry_status="ACTIVE",
            protocol_version="synthetic-v1",
            metadata={"source_semantics": "unverified_reference"},
            source_document_ref="synthetic test, no physical sensor",
            compatibility_plan=None,
            schema_change_required=False,
            base_version=0,
            actor_id=str(users[name]),
            at=datetime.now(UTC),
            command=_command(str(users[name]), "metric.change.create", f"create-{code}"),
        ).value

    def review(name: str, candidate):
        return repositories[name].review_metric_change_request(
            candidate.request_id,
            expected_version=candidate.version,
            decision="APPROVED",
            reviewer_id=str(users[name]),
            supplied_payload_hash=candidate.payload_hash,
            supplied_object_hash=candidate.object_hash,
            supplied_scope_hash=candidate.scope_hash,
            base_version=0,
            at=datetime.now(UTC),
            command=_command(str(users[name]), "metric.change.review", f"review-{candidate.code}"),
        ).value

    def apply(name: str, candidate):
        return repositories[name].apply_metric_change_request(
            candidate.request_id,
            expected_version=candidate.version,
            actor_id=str(users[name]),
            supplied_payload_hash=candidate.payload_hash,
            supplied_object_hash=candidate.object_hash,
            supplied_scope_hash=candidate.scope_hash,
            at=datetime.now(UTC),
            command=_command(str(users[name]), "metric.change.apply", f"apply-{candidate.code}"),
        ).value

    own = create("admin", 41312)
    own = review("admin", own)
    apply("admin", own)

    other = create("ordinary", 41313)
    with pytest.raises(MetadataRepositoryError) as denied:
        review("ordinary", other)
    assert denied.value.reason_code == "METRIC_SELF_REVIEW_FORBIDDEN"
    other = review("admin", other)
    apply("admin", other)

    role_request = repositories["admin"].create_user_role_change_request(
        str(users["ordinary"]),
        actor_id=str(users["admin"]),
        role=SystemRole.AUDITOR,
        organization_ids=frozenset(),
        station_ids=frozenset(),
        valid_until=None,
        reason="synthetic role request in disposable database",
        base_version=1,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        command=_command(str(users["admin"]), "iam.role.assign", "role-create"),
    ).value
    role_request = repositories["admin"].submit_user_role_change_request(
        role_request.request_id,
        actor_id=str(users["admin"]),
        at=datetime.now(UTC),
        command=_command(str(users["admin"]), "iam.role.assign", "role-submit"),
    ).value
    role_request = repositories["admin"].review_user_role_change_request(
        role_request.request_id,
        reviewer_id=str(users["admin"]),
        decision="APPROVE",
        supplied_payload_hash=role_request.payload_hash,
        at=datetime.now(UTC),
        command=_command(str(users["admin"]), "iam.role.assign", "role-review"),
    ).value
    repositories["admin"].apply_user_role_change_request(
        role_request.request_id,
        actor_id=str(users["admin"]),
        supplied_payload_hash=role_request.payload_hash,
        at=datetime.now(UTC),
        command=_command(str(users["admin"]), "iam.role.assign", "role-apply"),
    )

    with psycopg.connect(owner_dsn) as owner:
        assert owner.execute(
            "SELECT code FROM iot.metric_definitions WHERE code IN (41312,41313) ORDER BY code"
        ).fetchall() == [(41312,), (41313,)]
        assert owner.execute(
            "SELECT count(*) FROM iam.change_requests WHERE action='metric:change' "
            "AND created_by=applied_by AND status='APPLIED'"
        ).fetchone()[0] == 1
        assert owner.execute(
            "SELECT count(*) FROM iam.user_roles AS binding JOIN iam.roles AS role "
            "ON role.role_id=binding.role_id WHERE binding.user_id=%s "
            "AND role.role_code='AUDITOR'",
            (users["ordinary"],),
        ).fetchone()[0] == 1
