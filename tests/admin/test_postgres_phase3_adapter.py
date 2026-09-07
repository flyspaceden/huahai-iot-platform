from __future__ import annotations

import hashlib
import os
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from huahai_iot_admin.metadata_repository import (
    MetadataRepositoryError,
    WriteCommand,
)
from huahai_iot_admin.models import (
    AdminSession,
    AttachmentStatus,
    BatchStatus,
    SecurityAuditEvent,
)
from huahai_iot_admin.postgres_repository import PostgresPhase3Repository
from huahai_iot_admin.production import create_production_admin_app
from huahai_iot_admin.security import hash_admin_password

ROOT = Path(__file__).resolve().parents[2]
BASE = (ROOT / "sql/postgresql/001_schema.sql").read_text(encoding="utf-8")
FOUNDATION = (ROOT / "sql/postgresql/migrations/004_admin_foundation.sql").read_text(
    encoding="utf-8"
)
ADAPTER = (ROOT / "sql/postgresql/migrations/005_admin_rpc_rls.sql").read_text(
    encoding="utf-8"
)
PHASE3 = (ROOT / "sql/postgresql/migrations/006_admin_phase3_rpc.sql").read_text(
    encoding="utf-8"
)
ROLLBACK = (ROOT / "sql/postgresql/migrations/006_admin_phase3_rpc_rollback.sql").read_text(
    encoding="utf-8"
)
# Current authentication requires 015 and its exact predecessor chain.
CURRENT_AUTH_MIGRATIONS = tuple(
    path.read_text(encoding="utf-8")
    for path in sorted((ROOT / "sql/postgresql/migrations").glob("*.sql"))
    if 7 <= int(path.name[:3]) <= 15 and not path.name.endswith("_rollback.sql")
)


def _without_psql_meta(sql: str) -> str:
    return "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("\\"))


def test_phase3_migration_and_rollback_are_fail_closed() -> None:
    assert PHASE3.rstrip().endswith("COMMIT;")
    assert "005_admin_rpc_rls:v3:2026-09-02-rls-service-policy-isolation" in PHASE3
    assert PHASE3.count("FORCE ROW LEVEL SECURITY") >= 5
    for table in (
        "production_batches",
        "inspection_records",
        "inspection_assets",
        "inspection_revisions",
        "alerts",
    ):
        assert f"admin_{table}_scope" in PHASE3
        assert f"service_{table}_access" in PHASE3
    assert "SECURITY DEFINER" in PHASE3
    assert "SET search_path = pg_catalog" in PHASE3
    assert "pg_backend_pid(), txid_current()" in ADAPTER
    assert "REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA admin_rpc FROM PUBLIC" in PHASE3
    for owner in (
        "huahai_schema_owner",
        "huahai_admin_rpc_owner",
        "huahai_admin_data_rpc_owner",
    ):
        assert f"ALTER DEFAULT PRIVILEGES FOR ROLE {owner}" in PHASE3
    assert "quarantine-metadata-only/" in PHASE3
    assert "object_upload_scan_enabled', false" in PHASE3
    assert "consume_applied_change_request" in PHASE3
    assert "production_batches_one_active_station_uq" in PHASE3
    assert "inspection_records_one_live_child_uq" in PHASE3
    assert "006_admin_phase3_rpc:v2:2026-09-02-http-checker-alignment" in PHASE3
    assert "role.role_code IN ('PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'REVIEWER')" in PHASE3
    assert "credential.confirmed_at IS NOT NULL AND credential.revoked_at IS NULL" in PHASE3

    assert "ALTER ROLE huahai_admin_login NOLOGIN" in ROLLBACK
    assert "ROLLED_BACK_PRESERVED" in ROLLBACK
    assert "force_rls_preserved" in ROLLBACK
    assert not re.search(r"\b(DROP\s+TABLE|DROP\s+SCHEMA|TRUNCATE|DELETE\s+FROM)\b", ROLLBACK, re.I)


def test_repository_composes_phase3_without_object_store_fallback() -> None:
    repository = PostgresPhase3Repository(
        connect_factory=lambda: (_ for _ in ()).throw(AssertionError())
    )
    assert repository.capabilities["phase3"] is True
    assert repository.capabilities["phase3.attachment_metadata"] is True
    assert repository.capabilities["phase3.object_upload_scan"] is False
    with pytest.raises(MetadataRepositoryError) as caught:
        repository.create_inspection_upload("inspection")
    assert caught.value.status_code == 503
    assert caught.value.reason_code == "ADMIN_CAPABILITY_DISABLED"


def _session(user_id: str, index: int, *, mfa: bool) -> AdminSession:
    now = datetime.now(UTC)
    return AdminSession(
        session_id=str(uuid.uuid4()),
        family_id=str(uuid.uuid4()),
        user_id=user_id,
        user_version=1,
        token_hash=f"{index:x}" * 64,
        csrf_hash=f"{index + 8:x}" * 64,
        issued_at=now,
        last_seen_at=now,
        idle_expires_at=now + timedelta(hours=1),
        absolute_expires_at=now + timedelta(hours=8),
        auth_time=now,
        mfa_assurance=mfa,
    )


def _command(
    actor_id: str,
    action: str,
    organization_id: str,
    station_id: str,
    nonce: str,
) -> WriteCommand:
    now = datetime.now(UTC)
    return WriteCommand(
        actor_id=actor_id,
        route_key=f"{action}|phase3-integration",
        request_hash=hashlib.sha256(f"request:{nonce}".encode()).hexdigest(),
        idempotency_key_hash=hashlib.sha256(f"key:{nonce}".encode()).hexdigest(),
        audit_event=SecurityAuditEvent(
            event_id=uuid.uuid4().hex,
            trace_id=uuid.uuid4().hex,
            actor_hint=actor_id,
            action=action,
            target_hint="phase3-integration",
            result="SUCCESS",
            reason_code="PHASE3_INTEGRATION_SUCCESS",
            occurred_at=now,
            organization_id=organization_id,
            station_id=station_id,
            remote_address="127.0.0.1",
        ),
    )


def test_postgres_16_phase3_scope_concurrency_approval_and_preserving_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner_dsn = os.getenv("HUAI_ADMIN_PG_PHASE3_TEST_DSN")
    if not owner_dsn:
        pytest.skip("set HUAI_ADMIN_PG_PHASE3_TEST_DSN to an isolated empty database")
    psycopg = pytest.importorskip("psycopg")
    parsed = psycopg.conninfo.conninfo_to_dict(owner_dsn)
    database = parsed.get("dbname") or parsed.get("database")
    if not database or not database.startswith("huahai_admin_adapter_test_"):
        pytest.fail("integration database name must start with huahai_admin_adapter_test_")

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        if owner.execute("SELECT to_regnamespace('iot')").fetchone()[0] is not None:
            pytest.fail("integration database must start without the iot schema")
        for sql in (BASE, FOUNDATION, ADAPTER, PHASE3, PHASE3):
            owner.execute(_without_psql_meta(sql))
        for sql in CURRENT_AUTH_MIGRATIONS:
            owner.execute(_without_psql_meta(sql))

        password_hash = hash_admin_password("phase3-integration-password-1!")
        users: dict[str, object] = {}
        for login_name, role_code, mfa in (
            ("operator", "STATION_OPERATOR", False),
            ("inspector", "INSPECTOR", False),
            ("reviewer", "REVIEWER", True),
            ("viewer-other", "VIEWER", False),
        ):
            if login_name == "reviewer":
                user_id = owner.execute(
                    """
                    INSERT INTO iam.admin_users(
                      user_id, login_name, display_name, password_hash, status, mfa_status
                    ) VALUES (%s, %s, %s, %s, 'ACTIVE', 'ENROLLED') RETURNING user_id
                    """,
                    (
                        "ffffffff-ffff-ffff-ffff-fffffffffff0",
                        login_name,
                        login_name,
                        password_hash,
                    ),
                ).fetchone()[0]
            else:
                user_id = owner.execute(
                    """
                    INSERT INTO iam.admin_users(
                      login_name, display_name, password_hash, status, mfa_status
                    ) VALUES (%s, %s, %s, 'ACTIVE', %s) RETURNING user_id
                    """,
                    (
                        login_name,
                        login_name,
                        password_hash,
                        "ENROLLED" if mfa else "NOT_ENROLLED",
                    ),
                ).fetchone()[0]
            owner.execute(
                "INSERT INTO iam.user_roles(user_id, role_id) "
                "SELECT %s, role_id FROM iam.roles WHERE role_code = %s",
                (user_id, role_code),
            )
            users[login_name] = user_id

        for index, role_code in enumerate(
            ("INSPECTOR", "INSPECTOR", "STATION_OPERATOR", "STATION_OPERATOR"), start=1
        ):
            login_name = f"low-{role_code.lower()}-{index}"
            user_id = owner.execute(
                """
                INSERT INTO iam.admin_users(
                  user_id, login_name, display_name, password_hash, status, mfa_status
                ) VALUES (%s, %s, %s, %s, 'ACTIVE', 'NOT_ENROLLED') RETURNING user_id
                """,
                (f"00000000-0000-0000-0000-{index:012d}", login_name, login_name, password_hash),
            ).fetchone()[0]
            owner.execute(
                "INSERT INTO iam.user_roles(user_id, role_id) "
                "SELECT %s, role_id FROM iam.roles WHERE role_code = %s",
                (user_id, role_code),
            )
            users[login_name] = user_id

        for index, (login_name, role_code) in enumerate(
            (
                ("low-org-admin-without-credential", "ORG_ADMIN"),
                ("low-reviewer-revoked-credential", "REVIEWER"),
            ),
            start=5,
        ):
            user_id = owner.execute(
                """
                INSERT INTO iam.admin_users(
                  user_id, login_name, display_name, password_hash, status, mfa_status
                ) VALUES (%s, %s, %s, %s, 'ACTIVE', 'ENROLLED') RETURNING user_id
                """,
                (f"00000000-0000-0000-0000-{index:012d}", login_name, login_name, password_hash),
            ).fetchone()[0]
            owner.execute(
                "INSERT INTO iam.user_roles(user_id, role_id) "
                "SELECT %s, role_id FROM iam.roles WHERE role_code = %s",
                (user_id, role_code),
            )
            users[login_name] = user_id

        owner.execute(
            """
            INSERT INTO iam.admin_mfa_credentials(
              user_id, secret_ciphertext, key_version, enrolled_at, confirmed_at, revoked_at
            ) VALUES (
              %s, decode(%s, 'hex'), 'revoked-test-key',
              now() - interval '1 minute', now(), now()
            )
            """,
            (users["low-reviewer-revoked-credential"], "cd" * 32),
        )

        owner.execute(
            """
            INSERT INTO iam.admin_mfa_credentials(
              user_id, secret_ciphertext, key_version, confirmed_at
            ) VALUES (%s, decode(%s, 'hex'), 'phase3-test-key', now())
            """,
            (users["reviewer"], "ab" * 32),
        )

        organizations: list[object] = []
        stations: list[object] = []
        alerts: list[object] = []
        for index in (1, 2):
            organization_id = owner.execute(
                "INSERT INTO iot.organizations(name, status) VALUES (%s, 'INACTIVE') "
                "RETURNING organization_id",
                (f"organization-{index}",),
            ).fetchone()[0]
            owner.execute(
                "UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s",
                (organization_id,),
            )
            station_id = owner.execute(
                """
                INSERT INTO iot.stations(
                  organization_id, station_code, name, station_type, status
                ) VALUES (%s, %s, %s, 'AQUACULTURE', 'INACTIVE') RETURNING station_id
                """,
                (organization_id, f"station-{index}", f"station {index}"),
            ).fetchone()[0]
            owner.execute(
                "UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s",
                (station_id,),
            )
            alert_id = owner.execute(
                """
                INSERT INTO iot.alerts(
                  station_id, alert_type, severity, title, message, triggered_at
                ) VALUES (%s, 'DO_LOW', 'HIGH', 'low', 'low', now()) RETURNING alert_id
                """,
                (station_id,),
            ).fetchone()[0]
            organizations.append(organization_id)
            stations.append(station_id)
            alerts.append(alert_id)

        for name in (
            "operator",
            "inspector",
            "reviewer",
            "low-inspector-1",
            "low-inspector-2",
            "low-station_operator-3",
            "low-station_operator-4",
            "low-org-admin-without-credential",
            "low-reviewer-revoked-credential",
        ):
            owner.execute(
                "INSERT INTO iam.user_organization_scopes(user_id, organization_id) "
                "VALUES (%s, %s)",
                (users[name], organizations[0]),
            )
            owner.execute(
                "INSERT INTO iam.user_station_scopes(user_id, station_id) VALUES (%s, %s)",
                (users[name], stations[0]),
            )
        owner.execute(
            "INSERT INTO iam.user_organization_scopes(user_id, organization_id) VALUES (%s, %s)",
            (users["viewer-other"], organizations[1]),
        )
        owner.execute(
            "INSERT INTO iam.user_station_scopes(user_id, station_id) VALUES (%s, %s)",
            (users["viewer-other"], stations[1]),
        )
        owner.execute("ALTER ROLE huahai_admin_login PASSWORD 'phase3-login-password'")

    admin_values = dict(parsed)
    admin_values["user"] = "huahai_admin_login"
    admin_values.pop("password", None)
    admin_dsn = psycopg.conninfo.make_conninfo(**admin_values)

    def connect_admin():
        return psycopg.connect(admin_dsn, password="phase3-login-password")

    repositories: dict[str, PostgresPhase3Repository] = {}
    for index, (name, mfa) in enumerate(
        (("operator", False), ("inspector", False), ("reviewer", True), ("viewer-other", False)),
        start=1,
    ):
        repository = PostgresPhase3Repository(connect_factory=connect_admin)
        session = _session(str(users[name]), index, mfa=mfa)
        repository.create_session(session)
        assert repository.resolve_session(session.token_hash, datetime.now(UTC)).state.value == "ACTIVE"
        repositories[name] = repository

    operator = repositories["operator"]
    inspector = repositories["inspector"]
    reviewer = repositories["reviewer"]
    outsider = repositories["viewer-other"]
    org_id, station_id = str(organizations[0]), str(stations[0])

    assert operator.validate_contract()["phase3"] is True
    assert outsider.list_batches() == []
    assert [item.alert_id for item in outsider.list_alerts()] == [str(alerts[1])]
    with connect_admin() as restricted, pytest.raises(psycopg.errors.InsufficientPrivilege):
        restricted.execute("SELECT count(*) FROM iot.production_batches").fetchone()

    batch = operator.create_batch(
        station_id=station_id,
        batch_code="batch-a",
        commodity="bass",
        planned_started_at=None,
        command=_command(str(users["operator"]), "batch.create", org_id, station_id, "batch-a"),
    ).value
    assert outsider.get_batch(batch.batch_id) is None
    batch = operator.transition_batch(
        "batch-a",
        expected_version=1,
        target_status=BatchStatus.ACTIVE,
        command=_command(str(users["operator"]), "batch.transition", org_id, station_id, "active"),
    ).value

    # FORCE RLS must not silently break the pre-existing least-privilege
    # ingestion, API, AI, inspection, control, or backup roles.
    with psycopg.connect(owner_dsn) as service_probe:
        service_probe.execute("SET ROLE huahai_ai")
        assert service_probe.execute("SELECT count(*) FROM iot.production_batches").fetchone()[0] == 1
        service_probe.execute("RESET ROLE")
        service_probe.execute("SET ROLE huahai_worker")
        service_probe.execute(
            """
            INSERT INTO iot.alerts(
              station_id, alert_type, severity, title, message, triggered_at
            ) VALUES (%s, 'SERVICE_PROBE', 'INFO', 'probe', 'probe', now())
            """,
            (stations[0],),
        )
        service_probe.execute("RESET ROLE")
        service_probe.execute("SET ROLE huahai_inspection")
        service_probe.execute(
            """
            INSERT INTO iot.inspection_records(
              batch_id, inspection_type, result_status, laboratory, sampled_at
            ) VALUES (%s, 'OTHER', 'PENDING', 'service-probe', now())
            """,
            (batch.batch_id,),
        )
        service_probe.execute("RESET ROLE")
        service_probe.execute("SET ROLE huahai_control")
        service_probe.execute(
            "UPDATE iot.alerts SET status='ACKNOWLEDGED', handled_at=now(), "
            "handled_by='service-probe' WHERE alert_id=%s",
            (alerts[0],),
        )
        service_probe.execute("RESET ROLE")
        service_probe.rollback()

    pending = inspector.create_inspection(
        batch_id=batch.batch_id,
        result_payload={"ph": 7.1},
        source_type="LAB",
        actor_id=str(users["inspector"]),
        at=datetime.now(UTC),
        command=_command(
            str(users["inspector"]), "inspection.create", org_id, station_id, "inspection"
        ),
    ).value
    request = inspector.create_change_request(
        action="inspection.finalize",
        object_type="inspection",
        object_id=pending.inspection_id,
        base_version=1,
        payload={"payload_hash": pending.payload_hash, "target_status": "PASS"},
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        command=_command(
            str(users["inspector"]), "change_request.create", org_id, station_id, "final-create"
        ),
    ).value
    with psycopg.connect(owner_dsn) as owner:
        intended_applier = owner.execute(
            "SELECT intended_applier_id FROM iam.change_requests WHERE request_id=%s",
            (request.request_id,),
        ).fetchone()[0]
    assert intended_applier == users["reviewer"]
    request = inspector.submit_change_request(
        request.request_id,
        actor_id=str(users["inspector"]),
        at=datetime.now(UTC),
        command=_command(
            str(users["inspector"]), "change_request.submit", org_id, station_id, "final-submit"
        ),
    ).value
    request = reviewer.review_change_request(
        request.request_id,
        reviewer_id=str(users["reviewer"]),
        decision="APPROVE",
        supplied_payload_hash=request.payload_hash,
        at=datetime.now(UTC),
        command=_command(
            str(users["reviewer"]), "change_request.review", org_id, station_id, "final-review"
        ),
    ).value
    applied, finalized = reviewer.apply_phase3_change_request(
        request.request_id,
        actor_id=str(users["reviewer"]),
        supplied_payload_hash=request.payload_hash,
        expected_action="inspection.finalize",
        expected_object_id=pending.inspection_id,
        at=datetime.now(UTC),
        command=_command(
            str(users["reviewer"]), "inspection.finalize", org_id, station_id, "final-apply"
        ),
    ).value
    assert applied.status.value == "APPLIED"
    assert finalized.status.value == "PASS"
    with pytest.raises(MetadataRepositoryError) as reused:
        reviewer.apply_phase3_change_request(
            request.request_id,
            actor_id=str(users["reviewer"]),
            supplied_payload_hash=request.payload_hash,
            expected_action="inspection.finalize",
            expected_object_id=pending.inspection_id,
            at=datetime.now(UTC),
            command=_command(
                str(users["reviewer"]), "inspection.finalize", org_id, station_id, "reuse"
            ),
        )
    assert reused.value.reason_code == "CHANGE_REQUEST_ALREADY_APPLIED"

    revision = inspector.append_inspection_revision(
        finalized.inspection_id,
        result_payload={"ph": 7.0},
        source_type="MANUAL",
        expected_version=finalized.version,
        actor_id=str(users["inspector"]),
        at=datetime.now(UTC),
        command=_command(
            str(users["inspector"]), "inspection.revise", org_id, station_id, "revision"
        ),
    ).value
    cancelled = inspector.cancel_pending_inspection(
        revision.inspection_id,
        expected_version=1,
        reason="sample contamination",
        actor_id=str(users["inspector"]),
        at=datetime.now(UTC),
        command=_command(
            str(users["inspector"]), "inspection.cancel", org_id, station_id, "cancel"
        ),
    ).value
    replacement = inspector.append_inspection_revision(
        finalized.inspection_id,
        result_payload={"ph": 7.05},
        source_type="MANUAL",
        expected_version=finalized.version,
        actor_id=str(users["inspector"]),
        at=datetime.now(UTC),
        command=_command(
            str(users["inspector"]), "inspection.revise", org_id, station_id, "replacement"
        ),
    ).value
    assert cancelled.status.value == "CANCELLED"
    assert replacement.revision_no == revision.revision_no + 1

    quarantined = inspector.register_inspection_attachment(
        replacement.inspection_id,
        filename="result.pdf",
        content_type="application/pdf",
        byte_size=42,
        sha256="a" * 64,
        actor_id=str(users["inspector"]),
        at=datetime.now(UTC),
        command=_command(
            str(users["inspector"]),
            "inspection.attachment.register",
            org_id,
            station_id,
            "attachment",
        ),
    ).value
    assert quarantined.storage_status is AttachmentStatus.QUARANTINED

    blocked_request = inspector.create_change_request(
        action="inspection.finalize",
        object_type="inspection",
        object_id=replacement.inspection_id,
        base_version=1,
        payload={"payload_hash": replacement.payload_hash, "target_status": "FAIL"},
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        command=_command(
            str(users["inspector"]),
            "change_request.create",
            org_id,
            station_id,
            "blocked-create",
        ),
    ).value
    blocked_request = inspector.submit_change_request(
        blocked_request.request_id,
        actor_id=str(users["inspector"]),
        at=datetime.now(UTC),
        command=_command(
            str(users["inspector"]),
            "change_request.submit",
            org_id,
            station_id,
            "blocked-submit",
        ),
    ).value
    blocked_request = reviewer.review_change_request(
        blocked_request.request_id,
        reviewer_id=str(users["reviewer"]),
        decision="APPROVE",
        supplied_payload_hash=blocked_request.payload_hash,
        at=datetime.now(UTC),
        command=_command(
            str(users["reviewer"]),
            "change_request.review",
            org_id,
            station_id,
            "blocked-review",
        ),
    ).value
    with pytest.raises(MetadataRepositoryError) as blocked:
        reviewer.apply_phase3_change_request(
            blocked_request.request_id,
            actor_id=str(users["reviewer"]),
            supplied_payload_hash=blocked_request.payload_hash,
            expected_action="inspection.finalize",
            expected_object_id=replacement.inspection_id,
            at=datetime.now(UTC),
            command=_command(
                str(users["reviewer"]),
                "inspection.finalize",
                org_id,
                station_id,
                "blocked-apply",
            ),
        )
    assert blocked.value.reason_code == "INSPECTION_ATTACHMENT_QUARANTINED"

    acknowledged = operator.transition_alert(
        str(alerts[0]),
        expected_version=1,
        action="ack",
        actor_id=str(users["operator"]),
        at=datetime.now(UTC),
        conclusion=None,
        evidence_ref=None,
        command=_command(str(users["operator"]), "alert.ack", org_id, station_id, "ack"),
    ).value
    resolved = reviewer.transition_alert(
        acknowledged.alert_id,
        expected_version=2,
        action="resolve",
        actor_id=str(users["reviewer"]),
        at=datetime.now(UTC),
        conclusion="retest normal",
        evidence_ref=f"inspection:{finalized.inspection_id}",
        command=_command(
            str(users["reviewer"]), "alert.resolve", org_id, station_id, "resolve"
        ),
    ).value
    assert resolved.status.value == "RESOLVED"
    assert resolved.disposition_evidence_ref == f"inspection:{finalized.inspection_id}"

    cancellation = operator.create_change_request(
        action="batch.cancel",
        object_type="batch",
        object_id=batch.batch_code,
        base_version=batch.version,
        payload={"target_status": "CANCELLED", "reason": "quality incident"},
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        command=_command(
            str(users["operator"]), "change_request.create", org_id, station_id, "cancel-create"
        ),
    ).value
    with psycopg.connect(owner_dsn) as owner:
        intended_applier = owner.execute(
            "SELECT intended_applier_id FROM iam.change_requests WHERE request_id=%s",
            (cancellation.request_id,),
        ).fetchone()[0]
    assert intended_applier == users["reviewer"]
    cancellation = operator.submit_change_request(
        cancellation.request_id,
        actor_id=str(users["operator"]),
        at=datetime.now(UTC),
        command=_command(
            str(users["operator"]), "change_request.submit", org_id, station_id, "cancel-submit"
        ),
    ).value
    cancellation = reviewer.review_change_request(
        cancellation.request_id,
        reviewer_id=str(users["reviewer"]),
        decision="APPROVE",
        supplied_payload_hash=cancellation.payload_hash,
        at=datetime.now(UTC),
        command=_command(
            str(users["reviewer"]), "change_request.review", org_id, station_id, "cancel-review"
        ),
    ).value
    consumed, cancelled_batch = reviewer.apply_phase3_change_request(
        cancellation.request_id,
        actor_id=str(users["reviewer"]),
        supplied_payload_hash=cancellation.payload_hash,
        expected_action="batch.cancel",
        expected_object_id=batch.batch_code,
        at=datetime.now(UTC),
        command=_command(
            str(users["reviewer"]), "batch.cancel", org_id, station_id, "cancel-apply"
        ),
    ).value
    assert consumed.status.value == "APPLIED"
    assert cancelled_batch.status is BatchStatus.CANCELLED

    scheduled = datetime.now(UTC) + timedelta(days=1)
    second = operator.create_batch(
        station_id=station_id,
        batch_code="batch-b",
        commodity="carp",
        planned_started_at=scheduled,
        command=_command(str(users["operator"]), "batch.create", org_id, station_id, "batch-b"),
    ).value
    assert second.version == 1
    assert second.planned_started_at == scheduled
    rescheduled = scheduled + timedelta(days=1)
    second = operator.update_batch(
        "batch-b",
        expected_version=1,
        changes={"planned_started_at": rescheduled},
        command=_command(
            str(users["operator"]), "batch.update", org_id, station_id, "reschedule"
        ),
    ).value
    assert second.version == 2
    assert second.planned_started_at == rescheduled

    def concurrent_patch(values: tuple[str, str]) -> str:
        commodity, nonce = values
        competing = PostgresPhase3Repository(connect_factory=connect_admin)
        competing.resolve_session("1" * 64, datetime.now(UTC))
        try:
            competing.update_batch(
                "batch-b",
                expected_version=2,
                changes={"commodity": commodity},
                command=_command(
                    str(users["operator"]), "batch.update", org_id, station_id, nonce
                ),
            )
            return "OK"
        except MetadataRepositoryError as exc:
            return exc.reason_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(concurrent_patch, (("one", "one"), ("two", "two"))))
    assert outcomes.count("OK") == 1
    assert set(outcomes) <= {"OK", "VERSION_CONFLICT", "SERIALIZATION_CONFLICT"}

    dsn_file = tmp_path / "phase3.dsn"
    password_file = tmp_path / "phase3.password"
    totp_file = tmp_path / "phase3-totp.json"
    dsn_file.write_text(admin_dsn, encoding="utf-8")
    password_file.write_text("phase3-login-password", encoding="utf-8")
    totp_file.write_text('{"test":"test-envelope-key"}', encoding="utf-8")
    for path in (dsn_file, password_file, totp_file):
        path.chmod(0o600)
    monkeypatch.setenv("HUAI_ADMIN_REPOSITORY", "postgresql")
    monkeypatch.setenv("HUAI_ADMIN_POSTGRES_DSN_FILE", str(dsn_file))
    monkeypatch.setenv("HUAI_ADMIN_POSTGRES_PASSWORD_FILE", str(password_file))
    monkeypatch.setenv("HUAI_ADMIN_TOTP_KEYS_FILE", str(totp_file))
    # The shared authentication now needs later migrations. Temporarily hide
    # Phase 4 explicitly to retain the incomplete-production rejection check.
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            "ALTER FUNCTION admin_rpc.phase4_contract_status() RENAME TO phase4_contract_status_missing"
        )
    try:
        with pytest.raises(RuntimeError, match="POSTGRES_ADMIN_PHASE4_RPC_CONTRACT_UNAVAILABLE"):
            create_production_admin_app()
    finally:
        with psycopg.connect(owner_dsn, autocommit=True) as owner:
            owner.execute(
                "ALTER FUNCTION admin_rpc.phase4_contract_status_missing() RENAME TO phase4_contract_status"
            )

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        counts_before = owner.execute(
            "SELECT (SELECT count(*) FROM iot.production_batches), "
            "(SELECT count(*) FROM iot.inspection_records), "
            "(SELECT count(*) FROM iot.inspection_assets), "
            "(SELECT count(*) FROM iot.alerts)"
        ).fetchone()
        owner.execute(_without_psql_meta(ROLLBACK))
        assert owner.execute(
            "SELECT status FROM iam.schema_migrations "
            "WHERE migration_key='006_admin_phase3_rpc'"
        ).fetchone()[0] == "ROLLED_BACK_PRESERVED"
        assert owner.execute(
            "SELECT (SELECT count(*) FROM iot.production_batches), "
            "(SELECT count(*) FROM iot.inspection_records), "
            "(SELECT count(*) FROM iot.inspection_assets), "
            "(SELECT count(*) FROM iot.alerts)"
        ).fetchone() == counts_before
        owner.execute(_without_psql_meta(PHASE3))
        assert owner.execute(
            "SELECT status FROM iam.schema_migrations "
            "WHERE migration_key='006_admin_phase3_rpc'"
        ).fetchone()[0] == "APPLIED"
