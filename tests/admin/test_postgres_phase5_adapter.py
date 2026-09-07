from __future__ import annotations

import hashlib
import os
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from huahai_iot_admin.api import SESSION_COOKIE, create_admin_app
from huahai_iot_admin.metadata_repository import MetadataRepositoryError, WriteCommand
from huahai_iot_admin.models import (
    AdminJobStatus,
    AdminSession,
    MetricChangeAction,
    MetricDirectionDomain,
    SecurityAuditEvent,
    TelemetryCorrectionOperation,
    TelemetryCorrectionType,
)
from huahai_iot_admin.postgres_repository import (
    PostgresAdminRepository,
    PostgresPhase4Repository,
)
from huahai_iot_admin.production import create_production_admin_app
from huahai_iot_admin.security import hash_admin_password, token_hash

ROOT = Path(__file__).resolve().parents[2]
BASE = (ROOT / "sql/postgresql/001_schema.sql").read_text(encoding="utf-8")
MIGRATIONS = tuple(
    (ROOT / f"sql/postgresql/migrations/{name}").read_text(encoding="utf-8")
    for name in (
        "004_admin_foundation.sql",
        "005_admin_rpc_rls.sql",
        "006_admin_phase3_rpc.sql",
        "007_admin_phase4_rpc.sql",
        "008_admin_phase5_rpc.sql",
    )
)
PHASE5 = MIGRATIONS[-1]
ROLLBACK = (
    ROOT / "sql/postgresql/migrations/008_admin_phase5_rpc_rollback.sql"
).read_text(encoding="utf-8")
IAM_MANAGEMENT = (
    ROOT / "sql/postgresql/migrations/009_admin_iam_management.sql"
).read_text(encoding="utf-8")
OPERATIONS_READONLY = (
    ROOT / "sql/postgresql/migrations/010_admin_operations_readonly.sql"
).read_text(encoding="utf-8")
MFA_LIFECYCLE = (
    ROOT / "sql/postgresql/migrations/011_admin_mfa_lifecycle.sql"
).read_text(encoding="utf-8")
CALIBRATION_WRITE = (
    ROOT / "sql/postgresql/migrations/012_admin_calibration_write.sql"
).read_text(encoding="utf-8")
OPERATIONS_BOUNDED = (
    ROOT / "sql/postgresql/migrations/013_admin_operations_bounded.sql"
).read_text(encoding="utf-8")
INGEST_SCOPE_PROJECTION = (
    ROOT / "sql/postgresql/migrations/014_admin_ingest_scope_projection.sql"
).read_text(encoding="utf-8")
PASSWORD_CHANGE = (
    ROOT / "sql/postgresql/migrations/015_admin_password_change.sql"
).read_text(encoding="utf-8")


def _without_psql_meta(sql: str) -> str:
    return "\n".join(
        line for line in sql.splitlines() if not line.lstrip().startswith("\\")
    )


def test_phase5_migration_contract_is_local_only_and_preserving() -> None:
    assert PHASE5.rstrip().endswith("COMMIT;")
    assert "007_admin_phase4_rpc:v3:2026-09-02-credential-and-keyset-pagination" in PHASE5
    assert "008_admin_phase5_rpc:v1:2026-09-02-corrections-registry-local-export" in PHASE5
    assert "observation_field_verifications" in PHASE5
    assert "metric_change_candidates" in PHASE5
    assert "admin_job_artifacts" in PHASE5
    assert "time_to_value-time_from_value>interval '31 days'" in PHASE5
    assert "fact_count>5000 OR correction_count>10000 OR audit_count>10000" in PHASE5
    assert "limit_value+1" in PHASE5
    assert "limit_value>200" in PHASE5
    assert "schema_statements_executed',0" in PHASE5
    assert "external_attestation_completed',false" in PHASE5
    assert "tdengine_delete_enabled',false" in PHASE5
    assert "REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA admin_rpc FROM PUBLIC" in PHASE5
    for forbidden in (
        "dispatch_phase5",
        "receipt_phase5",
        "emergency_phase5",
        "delete_tdengine",
        "execute_td_cleanup",
        "sign_oss",
        "submit_attestation",
    ):
        assert forbidden not in PHASE5.lower()
    assert "ALTER ROLE huahai_admin_login NOLOGIN" in ROLLBACK
    assert "ROLLED_BACK_PRESERVED" in ROLLBACK
    assert "evidence_preserved',true" in ROLLBACK
    assert not re.search(
        r"\b(DROP\s+TABLE|DROP\s+SCHEMA|TRUNCATE|DELETE\s+FROM)\b", ROLLBACK, re.I
    )


def test_repository_composes_stage4_and_current_phase5_without_external_fallbacks() -> None:
    stage4 = PostgresPhase4Repository(
        connect_factory=lambda: (_ for _ in ()).throw(AssertionError())
    )
    current = PostgresAdminRepository(
        connect_factory=lambda: (_ for _ in ()).throw(AssertionError())
    )
    assert stage4.capabilities["phase4"] is True
    assert stage4.capabilities["phase5"] is False
    assert current.capabilities["phase5"] is True
    assert current.capabilities["phase5.corrections"] is True
    assert current.capabilities["phase5.metric_registry"] is True
    assert current.capabilities["phase5.export_candidate"] is True
    assert current.capabilities["phase5.tdengine_read"] is False
    assert current.capabilities["phase5.tdengine_cleanup_dry_run"] is False
    assert current.capabilities["phase5.tdengine_delete"] is False
    assert current.capabilities["phase5.oss_signature"] is False
    assert current.capabilities["phase5.external_attestation"] is False


def _session(user_id: str, index: int, *, mfa: bool = True) -> AdminSession:
    now = datetime.now(UTC)
    return AdminSession(
        session_id=str(uuid.uuid4()),
        family_id=str(uuid.uuid4()),
        user_id=user_id,
        user_version=1,
        token_hash=hashlib.sha256(f"session-token-{index}".encode()).hexdigest(),
        csrf_hash=hashlib.sha256(f"session-csrf-{index}".encode()).hexdigest(),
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
    nonce: str,
    organization_id: str | None = None,
    station_id: str | None = None,
) -> WriteCommand:
    now = datetime.now(UTC)
    return WriteCommand(
        actor_id=actor_id,
        route_key=f"{action}|phase5-integration",
        request_hash=hashlib.sha256(f"request:{nonce}".encode()).hexdigest(),
        idempotency_key_hash=hashlib.sha256(f"key:{nonce}".encode()).hexdigest(),
        audit_event=SecurityAuditEvent(
            event_id=uuid.uuid4().hex,
            trace_id=uuid.uuid4().hex,
            actor_hint=actor_id,
            action=action,
            target_hint="phase5-integration",
            result="SUCCESS",
            reason_code="PHASE5_INTEGRATION_SUCCESS",
            occurred_at=now,
            organization_id=organization_id,
            station_id=station_id,
            remote_address="127.0.0.1",
        ),
    )


def _assert_reason(error: pytest.ExceptionInfo[MetadataRepositoryError], reason: str) -> None:
    assert error.value.reason_code == reason


def test_postgres_16_phase5_corrections_registry_exports_keyset_and_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner_dsn = os.getenv("HUAI_ADMIN_PG_PHASE5_TEST_DSN")
    if not owner_dsn:
        pytest.skip("set HUAI_ADMIN_PG_PHASE5_TEST_DSN to an isolated empty database")
    psycopg = pytest.importorskip("psycopg")
    parsed = psycopg.conninfo.conninfo_to_dict(owner_dsn)
    database = parsed.get("dbname") or parsed.get("database")
    if not database or not database.startswith("huahai_admin_adapter_test_"):
        pytest.fail("integration database name must start with huahai_admin_adapter_test_")

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        if owner.execute("SELECT to_regnamespace('iot')").fetchone()[0] is not None:
            pytest.fail("integration database must start without the iot schema")
        owner.execute(_without_psql_meta(BASE))
        for migration in MIGRATIONS:
            owner.execute(_without_psql_meta(migration))
        owner.execute(_without_psql_meta(PHASE5))
        owner.execute(_without_psql_meta(IAM_MANAGEMENT))
        owner.execute(_without_psql_meta(OPERATIONS_READONLY))
        owner.execute(_without_psql_meta(MFA_LIFECYCLE))
        owner.execute(_without_psql_meta(CALIBRATION_WRITE))
        owner.execute(_without_psql_meta(OPERATIONS_BOUNDED))
        owner.execute(_without_psql_meta(INGEST_SCOPE_PROJECTION))
        owner.execute(_without_psql_meta(PASSWORD_CHANGE))

        password_hash = hash_admin_password("phase5-integration-password-1!")
        users: dict[str, object] = {}
        for name, role in (
            ("maker", "REVIEWER"),
            ("checker", "REVIEWER"),
            ("platform", "PLATFORM_SUPER_ADMIN"),
            ("auditor", "AUDITOR"),
            ("outsider", "STATION_OPERATOR"),
        ):
            user_id = owner.execute(
                """
                INSERT INTO iam.admin_users(login_name,display_name,password_hash,status,mfa_status)
                VALUES(%s,%s,%s,'ACTIVE','ENROLLED') RETURNING user_id
                """,
                (name, name, password_hash),
            ).fetchone()[0]
            owner.execute(
                "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at) "
                "VALUES(%s,%s,'phase5-test',now())",
                (user_id, b"x" * 32),
            )
            owner.execute(
                "INSERT INTO iam.user_roles(user_id,role_id) "
                "SELECT %s,role_id FROM iam.roles WHERE role_code=%s",
                (user_id, role),
            )
            users[name] = user_id

        organizations: list[object] = []
        stations: list[object] = []
        for index in range(2):
            org_id = owner.execute(
                """
                INSERT INTO iot.organizations(name,status,source_type,data_truth,truth_label,
                  field_telemetry_verified)
                VALUES(%s,'INACTIVE','ADMIN_MANAGED','FIELD_VERIFIED','field accepted',true)
                RETURNING organization_id
                """,
                (f"phase5-org-{index}",),
            ).fetchone()[0]
            owner.execute(
                "UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s",
                (org_id,),
            )
            station_id = owner.execute(
                """
                INSERT INTO iot.stations(organization_id,station_code,name,station_type,status,
                  source_type,data_truth,truth_label,field_telemetry_verified)
                VALUES(%s,%s,%s,'AQUACULTURE','INACTIVE','ADMIN_MANAGED','FIELD_VERIFIED',
                  'field accepted',true) RETURNING station_id
                """,
                (org_id, f"P5-ST-{index}", f"phase5 station {index}"),
            ).fetchone()[0]
            owner.execute(
                "UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s",
                (station_id,),
            )
            organizations.append(org_id)
            stations.append(station_id)

        for name in ("maker", "checker", "auditor"):
            owner.execute(
                "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
                (users[name], organizations[0]),
            )
            owner.execute(
                "INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)",
                (users[name], stations[0]),
            )
        owner.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (users["outsider"], organizations[1]),
        )
        owner.execute(
            "INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)",
            (users["outsider"], stations[1]),
        )

        gateway_id = owner.execute(
            "INSERT INTO iot.gateways(station_id,gateway_code,node_id,serial_no,auth_status) "
            "VALUES(%s,'P5-GW','P5-NODE','P5-SERIAL','PENDING') RETURNING gateway_id",
            (stations[0],),
        ).fetchone()[0]
        owner.execute(
            "INSERT INTO iot.gateway_credentials(gateway_id,version_no,credential_hash,"
            "hash_key_version,created_by) VALUES(%s,1,%s,'phase5',%s)",
            (gateway_id, "a" * 64, users["platform"]),
        )
        owner.execute(
            "UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway_id,)
        )
        sensor_id = owner.execute(
            "INSERT INTO iot.sensors(gateway_id,sensor_code,metric_code,status) "
            "VALUES(%s,'P5-DO',41206,'INACTIVE') RETURNING sensor_id",
            (gateway_id,),
        ).fetchone()[0]
        # Fixture-only bypass: Phase 4 already proves the approved calibration
        # write path; this test needs one accepted immutable calibration fact.
        owner.execute("SET session_replication_role='replica'")
        calibration_id = owner.execute(
            """
            INSERT INTO iot.sensor_calibrations(sensor_id,version_no,version_label,parameters,
              calibrated_by,calibrated_at,valid_from,due_at,source_type,calibration_purpose,
              quality_status,evidence_hash,created_by)
            VALUES(%s,1,'p5-cal-1','{}','field lab',now()-interval '2 days',
              now()-interval '2 days',now()+interval '30 days','LAB','SENSOR_MEASUREMENT',
              'VERIFIED',%s,%s) RETURNING calibration_id
            """,
            (sensor_id, "b" * 64, users["platform"]),
        ).fetchone()[0]
        owner.execute("SET session_replication_role='origin'")
        assert calibration_id
        owner.execute("UPDATE iot.sensors SET status='ACTIVE' WHERE sensor_id=%s", (sensor_id,))
        message_id, trace_id = owner.execute(
            """
            INSERT INTO iot.ingest_messages(fingerprint,observation_key,gateway_id,node_id,
              metric_code,source_type,quality,time_source,raw_json,status,processed_at)
            VALUES(%s,%s,%s,'P5-NODE',41206,'DEVICE','GOOD','DEVICE_RTC','{}','PROCESSED',now())
            RETURNING message_id,trace_id
            """,
            ("c" * 64, "d" * 64, gateway_id),
        ).fetchone()
        event_id = owner.execute(
            """
            INSERT INTO iot.observation_events(ingest_message_id,station_id,metric_code,value_text,
              observed_at,source_type,quality,time_source,metadata)
            VALUES(%s,%s,41206,'7.2',now()-interval '1 minute','DEVICE','GOOD','DEVICE_RTC','{}')
            RETURNING event_id
            """,
            (message_id, stations[0]),
        ).fetchone()[0]
        owner.execute(
            "INSERT INTO iot.observation_field_verifications(observation_event_id,"
            "verification_method,evidence_hash,verified_by,verified_at) "
            "VALUES(%s,'FIELD_ACCEPTANCE',%s,%s,now())",
            (event_id, "e" * 64, users["platform"]),
        )
        owner.execute("ALTER ROLE huahai_admin_login PASSWORD 'phase5-login-password'")

    admin_values = dict(parsed)
    admin_values["user"] = "huahai_admin_login"
    admin_values.pop("password", None)
    admin_dsn = psycopg.conninfo.make_conninfo(**admin_values)

    def connect_admin():
        return psycopg.connect(admin_dsn, password="phase5-login-password")

    repositories: dict[str, PostgresAdminRepository] = {}
    for index, name in enumerate(users, 1):
        repository = PostgresAdminRepository(connect_factory=connect_admin)
        session = _session(str(users[name]), index)
        repository.create_session(session)
        repository.resolve_session(session.token_hash, datetime.now(UTC))
        repositories[name] = repository

    maker = repositories["maker"]
    checker = repositories["checker"]
    platform = repositories["platform"]
    auditor = repositories["auditor"]
    outsider = repositories["outsider"]
    org_id = str(organizations[0])
    station_id = str(stations[0])

    contract = maker.validate_contract()
    assert contract["phase5"] is True
    assert contract["tdengine_rpc_present"] is False
    assert contract["oss_or_attestation_rpc_present"] is False
    assert outsider.get_observation(str(event_id)) is None
    observation = maker.get_observation(str(event_id))
    assert observation is not None and observation.field_verified is True
    original_value = observation.value_text

    created = maker.create_telemetry_correction(
        observation_event_id=str(event_id),
        correction_type=TelemetryCorrectionType.REPLACE_DISPLAY_VALUE,
        operation=TelemetryCorrectionOperation.APPLY,
        replacement_quality=None,
        corrected_value="7.1",
        reason="field certificate correction",
        evidence_hash="f" * 64,
        supersedes_correction_id=None,
        revokes_correction_id=None,
        base_version=1,
        actor_id=str(users["maker"]),
        at=datetime.now(UTC),
        command=_command(
            str(users["maker"]), "telemetry.correct.create", "correction-create", org_id, station_id
        ),
    ).value
    replay = maker.create_telemetry_correction(
        observation_event_id=str(event_id),
        correction_type=TelemetryCorrectionType.REPLACE_DISPLAY_VALUE,
        operation=TelemetryCorrectionOperation.APPLY,
        replacement_quality=None,
        corrected_value="7.1",
        reason="field certificate correction",
        evidence_hash="f" * 64,
        supersedes_correction_id=None,
        revokes_correction_id=None,
        base_version=1,
        actor_id=str(users["maker"]),
        at=datetime.now(UTC),
        command=_command(
            str(users["maker"]), "telemetry.correct.create", "correction-create", org_id, station_id
        ),
    )
    assert replay.replayed is True and replay.value.correction_id == created.correction_id
    approved = checker.review_telemetry_correction(
        created.correction_id,
        expected_version=created.version,
        decision="APPROVED",
        reviewer_id=str(users["checker"]),
        supplied_payload_hash=created.payload_hash,
        supplied_object_hash=created.target_object_hash,
        supplied_scope_hash=created.scope_hash,
        supplied_leaf_hash=created.submitted_leaf_hash,
        at=datetime.now(UTC),
        command=_command(
            str(users["checker"]), "telemetry.correct.review", "correction-review", org_id, station_id
        ),
    ).value
    assert approved.version == 2 and approved.status.value == "APPROVED"
    assert maker.get_observation(str(event_id)).value_text == original_value
    with pytest.raises(MetadataRepositoryError) as reused_review:
        checker.review_telemetry_correction(
            created.correction_id,
            expected_version=approved.version,
            decision="APPROVED",
            reviewer_id=str(users["checker"]),
            supplied_payload_hash=created.payload_hash,
            supplied_object_hash=created.target_object_hash,
            supplied_scope_hash=created.scope_hash,
            supplied_leaf_hash=created.submitted_leaf_hash,
            at=datetime.now(UTC),
            command=_command(
                str(users["checker"]), "telemetry.correct.review", "correction-review-2", org_id, station_id
            ),
        )
    _assert_reason(reused_review, "CORRECTION_REVIEW_ALREADY_CONSUMED")

    revoked = maker.create_telemetry_correction(
        observation_event_id=str(event_id),
        correction_type=TelemetryCorrectionType.REPLACE_DISPLAY_VALUE,
        operation=TelemetryCorrectionOperation.REVOKE,
        replacement_quality=None,
        corrected_value="7.1",
        reason="revoke the approved display overlay",
        evidence_hash="1" * 64,
        supersedes_correction_id=None,
        revokes_correction_id=approved.correction_id,
        base_version=1,
        actor_id=str(users["maker"]),
        at=datetime.now(UTC),
        command=_command(
            str(users["maker"]), "telemetry.correct.revoke", "correction-revoke", org_id, station_id
        ),
    ).value
    revoked = checker.review_telemetry_correction(
        revoked.correction_id,
        expected_version=revoked.version,
        decision="APPROVED",
        reviewer_id=str(users["checker"]),
        supplied_payload_hash=revoked.payload_hash,
        supplied_object_hash=revoked.target_object_hash,
        supplied_scope_hash=revoked.scope_hash,
        supplied_leaf_hash=revoked.submitted_leaf_hash,
        at=datetime.now(UTC),
        command=_command(
            str(users["checker"]), "telemetry.correct.review", "correction-revoke-review", org_id, station_id
        ),
    ).value
    assert revoked.operation is TelemetryCorrectionOperation.REVOKE

    restored = maker.create_telemetry_correction(
        observation_event_id=str(event_id),
        correction_type=TelemetryCorrectionType.REPLACE_DISPLAY_VALUE,
        operation=TelemetryCorrectionOperation.APPLY,
        replacement_quality=None,
        corrected_value="7.15",
        reason="restore a corrected display overlay",
        evidence_hash="2" * 64,
        supersedes_correction_id=revoked.correction_id,
        revokes_correction_id=None,
        base_version=1,
        actor_id=str(users["maker"]),
        at=datetime.now(UTC),
        command=_command(
            str(users["maker"]), "telemetry.correct.create", "correction-restore", org_id, station_id
        ),
    ).value
    restored = checker.review_telemetry_correction(
        restored.correction_id,
        expected_version=restored.version,
        decision="APPROVED",
        reviewer_id=str(users["checker"]),
        supplied_payload_hash=restored.payload_hash,
        supplied_object_hash=restored.target_object_hash,
        supplied_scope_hash=restored.scope_hash,
        supplied_leaf_hash=restored.submitted_leaf_hash,
        at=datetime.now(UTC),
        command=_command(
            str(users["checker"]), "telemetry.correct.review", "correction-restore-review", org_id, station_id
        ),
    ).value
    assert restored.operation is TelemetryCorrectionOperation.APPLY

    def pending_child(parent_id: str, index: int, nonce_prefix: str):
        return maker.create_telemetry_correction(
                observation_event_id=str(event_id),
                correction_type=TelemetryCorrectionType.REPLACE_DISPLAY_VALUE,
                operation=TelemetryCorrectionOperation.APPLY,
                replacement_quality=None,
                corrected_value=("7.05", "7.06")[index],
                reason=f"concurrent fork candidate {index}",
                evidence_hash=f"{index + 3}" * 64,
                supersedes_correction_id=parent_id,
                revokes_correction_id=None,
                base_version=1,
                actor_id=str(users["maker"]),
                at=datetime.now(UTC),
                command=_command(
                    str(users["maker"]),
                    "telemetry.correct.create",
                    f"{nonce_prefix}-{index}",
                    org_id,
                    station_id,
                ),
            ).value

    pending_a = pending_child(restored.correction_id, 0, "correction-rejected-child")
    pending_b = pending_child(restored.correction_id, 1, "correction-surviving-child")
    rejected_a = checker.review_telemetry_correction(
        pending_a.correction_id,
        expected_version=1,
        decision="REJECTED",
        reviewer_id=str(users["checker"]),
        supplied_payload_hash=pending_a.payload_hash,
        supplied_object_hash=pending_a.target_object_hash,
        supplied_scope_hash=pending_a.scope_hash,
        supplied_leaf_hash=pending_a.submitted_leaf_hash,
        at=datetime.now(UTC),
        command=_command(
            str(users["checker"]), "telemetry.correct.review", "reject-first-child", org_id, station_id
        ),
    ).value
    assert rejected_a.status.value == "REJECTED"
    approved_b = checker.review_telemetry_correction(
        pending_b.correction_id,
        expected_version=1,
        decision="APPROVED",
        reviewer_id=str(users["checker"]),
        supplied_payload_hash=pending_b.payload_hash,
        supplied_object_hash=pending_b.target_object_hash,
        supplied_scope_hash=pending_b.scope_hash,
        supplied_leaf_hash=pending_b.submitted_leaf_hash,
        at=datetime.now(UTC),
        command=_command(
            str(users["checker"]), "telemetry.correct.review", "approve-second-child", org_id, station_id
        ),
    ).value
    concurrent_candidates = (
        pending_child(approved_b.correction_id, 0, "correction-concurrent-child"),
        pending_child(approved_b.correction_id, 1, "correction-concurrent-child"),
    )
    checker_repositories = []
    checker_session_hashes = []
    for index in (10, 11):
        repo = PostgresAdminRepository(connect_factory=connect_admin)
        session = _session(str(users["checker"]), index)
        repo.create_session(session)
        repo.resolve_session(session.token_hash, datetime.now(UTC))
        checker_repositories.append(repo)
        checker_session_hashes.append(session.token_hash)

    def approve_fork(index: int) -> str:
        candidate = concurrent_candidates[index]
        try:
            checker_repositories[index].resolve_session(
                checker_session_hashes[index], datetime.now(UTC)
            )
            return checker_repositories[index].review_telemetry_correction(
                candidate.correction_id,
                expected_version=1,
                decision="APPROVED",
                reviewer_id=str(users["checker"]),
                supplied_payload_hash=candidate.payload_hash,
                supplied_object_hash=candidate.target_object_hash,
                supplied_scope_hash=candidate.scope_hash,
                supplied_leaf_hash=candidate.submitted_leaf_hash,
                at=datetime.now(UTC),
                command=_command(
                    str(users["checker"]), "telemetry.correct.review",
                    f"approve-concurrent-child-{index}", org_id, station_id
                ),
            ).value.correction_id
        except MetadataRepositoryError as error:
            return error.reason_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        fork_results = list(executor.map(approve_fork, (0, 1)))
    assert (
        sum(re.fullmatch(r"[0-9a-f-]{36}", result) is not None for result in fork_results)
        == 1
    ), fork_results
    with psycopg.connect(owner_dsn) as owner:
        assert owner.execute(
            """
            SELECT count(*) FROM iot.telemetry_corrections AS candidate
            WHERE candidate.observation_event_id=%s AND candidate.correction_type='REPLACE_DISPLAY_VALUE'
              AND candidate.status='APPROVED' AND NOT EXISTS (
                SELECT 1 FROM iot.telemetry_corrections child WHERE child.status='APPROVED'
                  AND (child.supersedes_correction_id=candidate.correction_id
                    OR child.revokes_correction_id=candidate.correction_id))
            """,
            (event_id,),
        ).fetchone()[0] == 1

    authorization_candidate = maker.create_telemetry_correction(
        observation_event_id=str(event_id),correction_type=TelemetryCorrectionType.INVALIDATE,
        operation=TelemetryCorrectionOperation.APPLY,replacement_quality=None,
        corrected_value=None,reason="authorization revalidation fixture",evidence_hash="8"*64,
        supersedes_correction_id=None,revokes_correction_id=None,base_version=1,
        actor_id=str(users["maker"]),at=datetime.now(UTC),
        command=_command(str(users["maker"]),"telemetry.correct.create","correction-auth",org_id,station_id),
    ).value
    with pytest.raises(MetadataRepositoryError) as correction_hash_mismatch:
        checker.review_telemetry_correction(
            authorization_candidate.correction_id,expected_version=1,decision="APPROVED",
            reviewer_id=str(users["checker"]),supplied_payload_hash="0"*64,
            supplied_object_hash=authorization_candidate.target_object_hash,
            supplied_scope_hash=authorization_candidate.scope_hash,
            supplied_leaf_hash=authorization_candidate.submitted_leaf_hash,
            at=datetime.now(UTC),command=_command(
                str(users["checker"]),"telemetry.correct.review","correction-auth-hash",org_id,station_id),
        )
    _assert_reason(correction_hash_mismatch,"CORRECTION_REVIEW_BINDING_MISMATCH")
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        for table in ("user_organization_scopes","user_station_scopes"):
            owner.execute(
                f"UPDATE iam.{table} SET valid_until=clock_timestamp()+interval '1 second' "
                "WHERE user_id=%s AND valid_until IS NULL",(users["maker"],),
            )
    time.sleep(1.1)
    with pytest.raises(MetadataRepositoryError) as correction_scope_changed:
        checker.review_telemetry_correction(
            authorization_candidate.correction_id,expected_version=1,decision="APPROVED",
            reviewer_id=str(users["checker"]),
            supplied_payload_hash=authorization_candidate.payload_hash,
            supplied_object_hash=authorization_candidate.target_object_hash,
            supplied_scope_hash=authorization_candidate.scope_hash,
            supplied_leaf_hash=authorization_candidate.submitted_leaf_hash,
            at=datetime.now(UTC),command=_command(
                str(users["checker"]),"telemetry.correct.review","correction-auth-scope",org_id,station_id),
        )
    _assert_reason(correction_scope_changed,"CORRECTION_MAKER_AUTHORIZATION_CHANGED")
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (users["maker"],organizations[0]),
        )
        owner.execute(
            "INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)",
            (users["maker"],stations[0]),
        )
        owner.execute(
            "UPDATE iam.admin_mfa_credentials SET revoked_at=clock_timestamp() "
            "WHERE user_id=%s AND revoked_at IS NULL",(users["maker"],),
        )
    with pytest.raises(MetadataRepositoryError) as correction_mfa_changed:
        checker.review_telemetry_correction(
            authorization_candidate.correction_id,expected_version=1,decision="APPROVED",
            reviewer_id=str(users["checker"]),
            supplied_payload_hash=authorization_candidate.payload_hash,
            supplied_object_hash=authorization_candidate.target_object_hash,
            supplied_scope_hash=authorization_candidate.scope_hash,
            supplied_leaf_hash=authorization_candidate.submitted_leaf_hash,
            at=datetime.now(UTC),command=_command(
                str(users["checker"]),"telemetry.correct.review","correction-auth-mfa",org_id,station_id),
        )
    _assert_reason(correction_mfa_changed,"CORRECTION_MAKER_AUTHORIZATION_CHANGED")
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at) "
            "VALUES(%s,%s,'phase5-correction-restored',now())",(users["maker"],b"c"*32),
        )
    rejected_auth_candidate = checker.review_telemetry_correction(
        authorization_candidate.correction_id,expected_version=1,decision="REJECTED",
        reviewer_id=str(users["checker"]),
        supplied_payload_hash=authorization_candidate.payload_hash,
        supplied_object_hash=authorization_candidate.target_object_hash,
        supplied_scope_hash=authorization_candidate.scope_hash,
        supplied_leaf_hash=authorization_candidate.submitted_leaf_hash,
        at=datetime.now(UTC),command=_command(
            str(users["checker"]),"telemetry.correct.review","correction-auth-reject",org_id,station_id),
    ).value
    assert rejected_auth_candidate.status.value=="REJECTED"

    def submit_metric(
        code: int,
        nonce: str,
        *,
        direction: MetricDirectionDomain = MetricDirectionDomain.STATION_REPORT,
        schema_change_required: bool = False,
    ):
        return maker.create_metric_change_request(
            action=MetricChangeAction.ADD,code=code,direction_domain=direction,
            name=f"Phase5 field metric {code}",unit="unit",value_type="NUMBER",
            recommended_interval_seconds=300,display_interval_seconds=300,
            valid_min=0,valid_max=100,allowed_station_types=("AQUACULTURE",),
            registry_status="ACTIVE",protocol_version="v2.1",
            metadata={"source":"phase5-integration"},
            source_document_ref="approved phase5 integration fixture",
            compatibility_plan=None,schema_change_required=schema_change_required,
            base_version=0,actor_id=str(users["maker"]),at=datetime.now(UTC),
            command=_command(str(users["maker"]),"metric.change.create",nonce),
        ).value

    metric = submit_metric(41989,"metric-initial")
    metric = checker.review_metric_change_request(
        metric.request_id,expected_version=metric.version,decision="APPROVED",
        reviewer_id=str(users["checker"]),supplied_payload_hash=metric.payload_hash,
        supplied_object_hash=metric.object_hash,supplied_scope_hash=metric.scope_hash,
        base_version=0,at=datetime.now(UTC),
        command=_command(str(users["checker"]),"metric.change.review","metric-initial-review"),
    ).value
    platform.apply_metric_change_request(
        metric.request_id,expected_version=metric.version,actor_id=str(users["platform"]),
        supplied_payload_hash=metric.payload_hash,supplied_object_hash=metric.object_hash,
        supplied_scope_hash=metric.scope_hash,at=datetime.now(UTC),
        command=_command(str(users["platform"]),"metric.change.apply","metric-initial-apply"),
    )
    with pytest.raises(MetadataRepositoryError) as repeated_metric_apply:
        platform.apply_metric_change_request(
            metric.request_id,expected_version=metric.version,actor_id=str(users["platform"]),
            supplied_payload_hash=metric.payload_hash,supplied_object_hash=metric.object_hash,
            supplied_scope_hash=metric.scope_hash,at=datetime.now(UTC),
            command=_command(str(users["platform"]),"metric.change.apply","metric-apply-repeat"),
        )
    assert repeated_metric_apply.value.reason_code in {
        "VERSION_CONFLICT","METRIC_REQUEST_NOT_APPROVED"
    }

    def review_metric(candidate, nonce: str):
        return checker.review_metric_change_request(
            candidate.request_id,expected_version=candidate.version,decision="APPROVED",
            reviewer_id=str(users["checker"]),supplied_payload_hash=candidate.payload_hash,
            supplied_object_hash=candidate.object_hash,supplied_scope_hash=candidate.scope_hash,
            base_version=0,at=datetime.now(UTC),
            command=_command(str(users["checker"]),"metric.change.review",nonce),
        ).value

    def apply_metric(candidate, nonce: str, repository=platform):
        return repository.apply_metric_change_request(
            candidate.request_id,expected_version=candidate.version,
            actor_id=str(users["platform"]),supplied_payload_hash=candidate.payload_hash,
            supplied_object_hash=candidate.object_hash,supplied_scope_hash=candidate.scope_hash,
            at=datetime.now(UTC),
            command=_command(str(users["platform"]),"metric.change.apply",nonce),
        ).value

    reviewer_revoked = review_metric(submit_metric(41988,"metric-reviewer-auth"),"reviewer-auth-review")
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            "UPDATE iam.admin_mfa_credentials SET revoked_at=clock_timestamp() "
            "WHERE user_id=%s AND revoked_at IS NULL",(users["checker"],),
        )
    with pytest.raises(MetadataRepositoryError) as reviewer_changed:
        apply_metric(reviewer_revoked,"reviewer-auth-apply")
    _assert_reason(reviewer_changed,"METRIC_REVIEWER_AUTHORIZATION_CHANGED")
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at) "
            "VALUES(%s,%s,'phase5-restored',now())",(users["checker"],b"r"*32),
        )
    apply_metric(reviewer_revoked,"reviewer-auth-apply-restored")

    maker_revoked = review_metric(submit_metric(41987,"metric-maker-auth"),"maker-auth-review")
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            "UPDATE iam.admin_mfa_credentials SET revoked_at=clock_timestamp() "
            "WHERE user_id=%s AND revoked_at IS NULL",(users["maker"],),
        )
    with pytest.raises(MetadataRepositoryError) as maker_changed:
        apply_metric(maker_revoked,"maker-auth-apply")
    _assert_reason(maker_changed,"METRIC_MAKER_AUTHORIZATION_CHANGED")
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at) "
            "VALUES(%s,%s,'phase5-restored',now())",(users["maker"],b"m"*32),
        )
    apply_metric(maker_revoked,"maker-auth-apply-restored")

    applier_revoked = review_metric(submit_metric(41986,"metric-applier-auth"),"applier-auth-review")
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            "UPDATE iam.admin_mfa_credentials SET revoked_at=clock_timestamp() "
            "WHERE user_id=%s AND revoked_at IS NULL",(users["platform"],),
        )
    with pytest.raises(MetadataRepositoryError) as applier_changed:
        apply_metric(applier_revoked,"applier-auth-apply")
    _assert_reason(applier_changed,"METRIC_GLOBAL_APPLY_FORBIDDEN")
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at) "
            "VALUES(%s,%s,'phase5-restored',now())",(users["platform"],b"p"*32),
        )
    apply_metric(applier_revoked,"applier-auth-apply-restored")

    concurrent_metric = review_metric(
        submit_metric(41985,"metric-concurrent"),"metric-concurrent-review"
    )
    platform_repositories = []
    platform_session_hashes = []
    for index in (12,13):
        repo = PostgresAdminRepository(connect_factory=connect_admin)
        session = _session(str(users["platform"]),index)
        repo.create_session(session)
        platform_repositories.append(repo)
        platform_session_hashes.append(session.token_hash)

    def concurrent_apply(index: int) -> str:
        try:
            platform_repositories[index].resolve_session(
                platform_session_hashes[index],datetime.now(UTC))
            return apply_metric(
                concurrent_metric,f"metric-concurrent-apply-{index}",platform_repositories[index]
            )[0].status.value
        except MetadataRepositoryError as error:
            return error.reason_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        metric_apply_results=list(executor.map(concurrent_apply,(0,1)))
    assert metric_apply_results.count("APPLIED")==1,metric_apply_results

    def submit_metric(
        code: int,
        nonce: str,
        *,
        direction: MetricDirectionDomain = MetricDirectionDomain.STATION_REPORT,
        schema_change_required: bool = False,
    ):
        return maker.create_metric_change_request(
            action=MetricChangeAction.ADD,code=code,direction_domain=direction,
            name=f"Phase5 field metric {code}",unit="unit",value_type="NUMBER",
            recommended_interval_seconds=300,display_interval_seconds=300,
            valid_min=0,valid_max=100,allowed_station_types=("AQUACULTURE",),
            registry_status="ACTIVE",protocol_version="v2.1",
            metadata={"source":"phase5-integration"},
            source_document_ref="approved phase5 integration fixture",
            compatibility_plan=None,schema_change_required=schema_change_required,
            base_version=0,actor_id=str(users["maker"]),at=datetime.now(UTC),
            command=_command(str(users["maker"]),"metric.change.create",nonce),
        ).value

    with pytest.raises(MetadataRepositoryError) as ddl_forbidden:
        submit_metric(41988,"metric-ddl",schema_change_required=True)
    _assert_reason(ddl_forbidden,"METRIC_DDL_FORBIDDEN")
    with pytest.raises(MetadataRepositoryError) as direction_forbidden:
        submit_metric(41988,"metric-direction",direction=MetricDirectionDomain.DISPLAY)
    _assert_reason(direction_forbidden,"METRIC_DIRECTION_DOMAIN_MISMATCH")
    with pytest.raises(MetadataRepositoryError) as debug_forbidden:
        submit_metric(41990,"metric-debug")
    _assert_reason(debug_forbidden,"METRIC_DEBUG_DOMAIN_PRODUCTION_FORBIDDEN")

    metric = submit_metric(41984,"metric-create")
    assert metric.base_version == 0
    with pytest.raises(MetadataRepositoryError) as metric_hash_mismatch:
        checker.review_metric_change_request(
            metric.request_id,expected_version=metric.version,decision="APPROVED",
            reviewer_id=str(users["checker"]),supplied_payload_hash="0"*64,
            supplied_object_hash=metric.object_hash,supplied_scope_hash=metric.scope_hash,
            base_version=0,at=datetime.now(UTC),
            command=_command(str(users["checker"]),"metric.change.review","metric-bad-hash"),
        )
    _assert_reason(metric_hash_mismatch,"METRIC_REVIEW_BINDING_MISMATCH")
    metric = checker.review_metric_change_request(
        metric.request_id,
        expected_version=metric.version,
        decision="APPROVED",
        reviewer_id=str(users["checker"]),
        supplied_payload_hash=metric.payload_hash,
        supplied_object_hash=metric.object_hash,
        supplied_scope_hash=metric.scope_hash,
        base_version=0,
        at=datetime.now(UTC),
        command=_command(str(users["checker"]), "metric.change.review", "metric-review"),
    ).value
    with pytest.raises(MetadataRepositoryError) as checker_apply:
        checker.apply_metric_change_request(
            metric.request_id,
            expected_version=metric.version,
            actor_id=str(users["checker"]),
            supplied_payload_hash=metric.payload_hash,
            supplied_object_hash=metric.object_hash,
            supplied_scope_hash=metric.scope_hash,
            at=datetime.now(UTC),
            command=_command(str(users["checker"]), "metric.change.apply", "metric-apply-checker"),
        )
    _assert_reason(checker_apply, "METRIC_GLOBAL_APPLY_FORBIDDEN")
    applied_request, applied_version = platform.apply_metric_change_request(
        metric.request_id,
        expected_version=metric.version,
        actor_id=str(users["platform"]),
        supplied_payload_hash=metric.payload_hash,
        supplied_object_hash=metric.object_hash,
        supplied_scope_hash=metric.scope_hash,
        at=datetime.now(UTC),
        command=_command(str(users["platform"]), "metric.change.apply", "metric-apply"),
    ).value
    assert applied_request.status.value == "APPLIED"
    assert applied_version.effective is True and applied_version.code == 41984
    with psycopg.connect(owner_dsn) as owner:
        assert owner.execute(
            "SELECT count(*) FROM iam.change_request_applications WHERE request_id=%s",
            (metric.request_id,),
        ).fetchone()[0] == 1

    # The database rejects future export cutoffs. Keep this fixture safely
    # behind transaction_timestamp() even under sub-millisecond clock skew.
    now = datetime.now(UTC) - timedelta(seconds=1)
    export = auditor.create_export_job(
        export_kind="CREDIT_EVIDENCE",
        organization_id=org_id,
        station_id=station_id,
        time_from=now - timedelta(hours=1),
        time_to=now,
        production_claim=True,
        actor_id=str(users["auditor"]),
        at=now,
        command=_command(str(users["auditor"]), "audit.export.create", "export", org_id, station_id),
    ).value
    assert export.status.value == "SUCCEEDED"
    assert export.artifact is not None
    assert export.artifact.production_attestation_eligible is True
    assert export.artifact.oss_upload_status == "NOT_ATTEMPTED"
    assert export.artifact.signature_status == "NOT_CONFIGURED"
    detail = auditor.get_admin_job(export.job_id)
    assert detail is not None and detail.artifact is not None
    manifest = detail.artifact.manifest
    assert manifest["external_operations"] == {
        "oss_upload_attempted": False,
        "signature_created": False,
        "attestation_submitted": False,
    }
    item = manifest["observation_inventory"][0]
    assert item["field_verification"]["evidence_hash"] == "e" * 64
    assert item["device_calibration_evidence"][0]["calibration_id"] == str(calibration_id)
    assert detail.artifact.manifest_sha256 == export.artifact.manifest_sha256
    deterministic = auditor.create_export_job(
        export_kind="CREDIT_EVIDENCE",organization_id=org_id,station_id=station_id,
        time_from=now-timedelta(hours=1),time_to=now,production_claim=True,
        actor_id=str(users["auditor"]),at=datetime.now(UTC),
        command=_command(str(users["auditor"]),"audit.export.create","export-repeat",org_id,station_id),
    ).value
    assert deterministic.artifact is not None
    assert deterministic.artifact.manifest_sha256 == detail.artifact.manifest_sha256
    with pytest.raises(MetadataRepositoryError) as future_cutoff:
        auditor.create_export_job(
            export_kind="AUDIT",organization_id=org_id,station_id=station_id,
            time_from=now-timedelta(minutes=1),time_to=now+timedelta(minutes=1),
            production_claim=False,actor_id=str(users["auditor"]),at=datetime.now(UTC),
            command=_command(str(users["auditor"]),"audit.export.create","future-cutoff",org_id,station_id),
        )
    _assert_reason(future_cutoff, "EXPORT_TIME_RANGE_INVALID")
    with pytest.raises(MetadataRepositoryError) as too_wide:
        auditor.create_export_job(
            export_kind="AUDIT",
            organization_id=org_id,
            station_id=station_id,
            time_from=now - timedelta(days=32),
            time_to=now,
            production_claim=False,
            actor_id=str(users["auditor"]),
            at=now,
            command=_command(str(users["auditor"]), "audit.export.create", "export-wide", org_id, station_id),
        )
    _assert_reason(too_wide, "EXPORT_TIME_RANGE_TOO_LARGE")

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            """
            INSERT INTO iot.stations(organization_id,station_code,name,station_type,status,
              source_type,data_truth,truth_label,field_telemetry_verified)
            VALUES(%s,'P5-UNVERIFIED-ST','unverified station','AQUACULTURE','INACTIVE',
              'ADMIN_MANAGED','FIELD_UNVERIFIED','not field accepted',false)
            RETURNING station_id
            """,
            (organizations[0],),
        ).fetchone()[0]
        for index, (source, quality, age_hours, verify) in enumerate(
            (
                ("DEVICE", "BAD", 3, True),
                ("AI_DERIVED", "GOOD", 6, False),
                ("TEST_GENERATOR", "GOOD", 9, False),
                ("DEVICE", "GOOD", 12, False),
            ),
            1,
        ):
            message, generated_trace = owner.execute(
                """
                INSERT INTO iot.ingest_messages(fingerprint,observation_key,gateway_id,node_id,
                  metric_code,source_type,quality,time_source,raw_json,status,processed_at)
                VALUES(%s,%s,%s,'P5-NODE',41206,%s,%s,'SERVER_RECEIVE','{}','PROCESSED',now())
                RETURNING message_id,trace_id
                """,
                (
                    hashlib.sha256(f"negative-fingerprint-{index}".encode()).hexdigest(),
                    hashlib.sha256(f"negative-observation-{index}".encode()).hexdigest(),
                    gateway_id,
                    source,
                    quality,
                ),
            ).fetchone()
            negative_event = owner.execute(
                """
                INSERT INTO iot.observation_events(ingest_message_id,station_id,metric_code,
                  value_text,observed_at,source_type,quality,time_source,metadata)
                VALUES(%s,%s,41206,'6.8',now()-(%s||' hours')::interval,%s,%s,
                  'SERVER_RECEIVE','{}') RETURNING event_id
                """,
                (message, stations[0], age_hours, source, quality),
            ).fetchone()[0]
            assert generated_trace
            if verify:
                owner.execute(
                    "INSERT INTO iot.observation_field_verifications(observation_event_id,"
                    "verification_method,evidence_hash,verified_by,verified_at) "
                    "VALUES(%s,'FIELD_ACCEPTANCE',%s,%s,now())",
                    (
                        negative_event,
                        hashlib.sha256(f"negative-evidence-{index}".encode()).hexdigest(),
                        users["platform"],
                    ),
                )

    with pytest.raises(MetadataRepositoryError) as mixed_scope:
        auditor.create_export_job(
            export_kind="CREDIT_EVIDENCE",organization_id=org_id,station_id=None,
            time_from=now-timedelta(hours=1),time_to=now,
            production_claim=True,actor_id=str(users["auditor"]),at=now,
            command=_command(str(users["auditor"]),"audit.export.create","mixed-station",org_id),
        )
    _assert_reason(mixed_scope, "EVIDENCE_PRODUCTION_ATTESTATION_FORBIDDEN")
    for label, age_hours, expected in (
        ("bad", 3, "FIELD_UNVERIFIED"),
        ("ai", 6, "AI_DERIVED_UNVERIFIED"),
        ("test", 9, "TEST_ONLY"),
        ("unverified", 12, "FIELD_UNVERIFIED"),
    ):
        center = now - timedelta(hours=age_hours)
        negative = auditor.create_export_job(
            export_kind="CREDIT_EVIDENCE",organization_id=org_id,station_id=station_id,
            time_from=center-timedelta(minutes=10),time_to=center+timedelta(minutes=10),
            production_claim=False,actor_id=str(users["auditor"]),at=now,
            command=_command(str(users["auditor"]),"audit.export.create",f"negative-{label}",org_id,station_id),
        ).value
        assert negative.artifact is not None and negative.artifact.classification == expected
        with pytest.raises(MetadataRepositoryError) as production_rejected:
            auditor.create_export_job(
                export_kind="CREDIT_EVIDENCE",organization_id=org_id,station_id=station_id,
                time_from=center-timedelta(minutes=10),time_to=center+timedelta(minutes=10),
                production_claim=True,actor_id=str(users["auditor"]),at=now,
                command=_command(str(users["auditor"]),"audit.export.create",f"claim-{label}",org_id,station_id),
            )
        assert production_rejected.value.reason_code in {
            "TEST_DATA_PRODUCTION_ATTESTATION_FORBIDDEN",
            "EVIDENCE_PRODUCTION_ATTESTATION_FORBIDDEN",
        }

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            """
            WITH inserted AS (
              INSERT INTO iot.ingest_messages(fingerprint,observation_key,node_id,metric_code,
                source_type,quality,time_source,raw_json,status,processed_at)
              SELECT encode(digest('bulk-f-'||value::text,'sha256'),'hex'),
                encode(digest('bulk-o-'||value::text,'sha256'),'hex'),'P5-BULK',41206,
                'MANUAL','GOOD','BACKFILL',jsonb_build_object('i',value),'PROCESSED',now()
              FROM generate_series(1,5001) value
              RETURNING message_id,(raw_json->>'i')::integer AS value
            )
            INSERT INTO iot.observation_events(ingest_message_id,station_id,metric_code,value_text,
              observed_at,source_type,quality,time_source,metadata)
            SELECT message_id,%s,41206,'7.0',now()-interval '2 days'
              +(value||' milliseconds')::interval,'MANUAL','GOOD','BACKFILL','{}'
            FROM inserted
            """,
            (stations[0],),
        )
        owner.execute(
            """
            INSERT INTO iot.audit_logs(actor_type,actor_id,action,object_type,object_id,context,occurred_at)
            SELECT 'ADMIN',%s,'phase5-cap','fixture',value::text,
              jsonb_build_object('organization_id',%s::text,'station_id',%s::text),
              now()-interval '4 days' FROM generate_series(1,10001) value
            """,
            (str(users["auditor"]), organizations[0], stations[0]),
        )
    for label, start, end in (
        ("facts", now-timedelta(days=3), now-timedelta(days=1)),
        ("audits", now-timedelta(days=5), now-timedelta(days=3)),
    ):
        with pytest.raises(MetadataRepositoryError) as too_many:
            auditor.create_export_job(
                export_kind="AUDIT",organization_id=org_id,station_id=station_id,
                time_from=start,time_to=end,production_claim=False,
                actor_id=str(users["auditor"]),at=now,
                command=_command(str(users["auditor"]),"audit.export.create",f"cap-{label}",org_id,station_id),
            )
        _assert_reason(too_many, "EXPORT_SCOPE_TOO_LARGE")

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            """
            CREATE TEMP TABLE p5_correction_page_ids AS
            SELECT value,gen_random_uuid() request_id,gen_random_uuid() correction_id
            FROM generate_series(1,205) value
            """
        )
        owner.execute(
            """
            INSERT INTO iam.change_requests(request_id,action,object_type,object_id,
              organization_id,station_id,payload,payload_hash,base_version,scope_hash,
              evidence_hash,approval_policy,status,expires_at,created_by,intended_applier_id)
            SELECT request_id,'telemetry:correct','telemetry_correction',correction_id::text,
              %s,%s,'{}',encode(digest('cp-'||value::text,'sha256'),'hex'),1,
              encode(digest('cs-'||value::text,'sha256'),'hex'),
              encode(digest('co-'||value::text,'sha256'),'hex'),
              '{"required_approvals":1}','DRAFT',now()+interval '1 day',%s,%s
            FROM p5_correction_page_ids
            """,
            (organizations[0], stations[0], users["maker"], users["checker"]),
        )
        owner.execute(
            """
            INSERT INTO iot.telemetry_corrections(correction_id,station_id,sensor_id,metric_code,
              observed_at,ingest_message_id,observation_event_id,original_trace_id,correction_type,
              operation,reason,evidence_hash,status,submitted_by,change_request_id,
              target_object_hash,payload_hash,scope_hash,base_version,submitted_leaf_hash,version)
            SELECT ids.correction_id,%s,%s,41206,event.observed_at,event.ingest_message_id,
              event.event_id,%s,'INVALIDATE','APPLY','pagination fixture',
              encode(digest('ce-'||ids.value::text,'sha256'),'hex'),'PENDING_REVIEW',%s,
              ids.request_id,encode(digest('ct-'||ids.value::text,'sha256'),'hex'),
              encode(digest('cp-'||ids.value::text,'sha256'),'hex'),
              encode(digest('cs-'||ids.value::text,'sha256'),'hex'),1,
              encode(digest('cl-'||ids.value::text,'sha256'),'hex'),1
            FROM p5_correction_page_ids ids
            CROSS JOIN (SELECT * FROM iot.observation_events WHERE event_id=%s) event
            """,
            (stations[0], sensor_id, trace_id, users["maker"], event_id),
        )
        owner.execute(
            """
            INSERT INTO iot.metric_definition_versions(code,version_no,direction_domain,name,unit,
              value_type,recommended_interval_seconds,display_interval_seconds,allowed_station_types,
              registry_status,protocol_version,metadata,source_document_ref,compatibility_plan,
              snapshot_hash,status,created_by)
            SELECT 41989,value,'STATION_REPORT','pagination metric','unit','NUMBER',300,300,
              ARRAY['AQUACULTURE'],'TEST_ONLY','v2.1','{}','pagination fixture','not effective',
              encode(digest('mv-'||value::text,'sha256'),'hex'),'DRAFT',%s
            FROM generate_series(2,206) value
            """,
            (users["maker"],),
        )
        owner.execute(
            """
            CREATE TEMP TABLE p5_metric_page_ids AS
            SELECT value,gen_random_uuid() request_id FROM generate_series(1,205) value
            """
        )
        owner.execute(
            """
            INSERT INTO iam.change_requests(request_id,action,object_type,object_id,payload,
              payload_hash,scope_hash,evidence_hash,approval_policy,status,expires_at,created_by,
              intended_applier_id)
            SELECT request_id,'metric:change','metric_definition',(43000+value)::text,'{}',
              encode(digest('mp-'||value::text,'sha256'),'hex'),
              encode(digest('ms-'||value::text,'sha256'),'hex'),
              encode(digest('mo-'||value::text,'sha256'),'hex'),'{"required_approvals":1}',
              'DRAFT',now()+interval '1 day',%s,%s FROM p5_metric_page_ids
            """,
            (users["maker"], users["platform"]),
        )
        owner.execute(
            """
            INSERT INTO iot.metric_change_candidates(request_id,action,code,proposed_version_no,
              direction_domain,name,unit,value_type,recommended_interval_seconds,
              display_interval_seconds,allowed_station_types,registry_status,protocol_version,
              metadata,source_document_ref,schema_change_required,snapshot_hash,
              production_eligible,created_by,created_at)
            SELECT request_id,'ADD',43000+value,1,'STATION_REPORT','pagination candidate','unit',
              'NUMBER',300,300,ARRAY['AQUACULTURE'],'TEST_ONLY','v2.1','{}','pagination fixture',
              false,encode(digest('mp-'||value::text,'sha256'),'hex'),false,%s,now()
            FROM p5_metric_page_ids
            """,
            (users["maker"],),
        )
        owner.execute(
            """
            INSERT INTO iot.admin_jobs(job_type,organization_id,station_id,input_hash,status,created_by)
            SELECT 'AUDIT_EXPORT',%s,%s,encode(digest('page-'||value::text,'sha256'),'hex'),
              'PENDING',%s FROM generate_series(1,205) AS value
            """,
            (organizations[0], stations[0], users["auditor"]),
        )
    first = auditor.page_admin_jobs(after="", limit=200, status=AdminJobStatus.PENDING)
    assert len(first.items) == 200 and first.next_key is not None
    second = auditor.page_admin_jobs(
        after=first.next_key, limit=200, status=AdminJobStatus.PENDING
    )
    all_ids = [item.job_id for item in (*first.items, *second.items)]
    assert len(second.items) == 5 and len(all_ids) == len(set(all_ids)) == 205
    correction_first = maker.page_telemetry_corrections(
        after="", limit=200, station_id=station_id, observation_event_id=None
    )
    correction_second = maker.page_telemetry_corrections(
        after=correction_first.next_key or "",
        limit=200,
        station_id=station_id,
        observation_event_id=None,
    )
    correction_ids = [
        item.correction_id for item in (*correction_first.items, *correction_second.items)
    ]
    assert correction_first.next_key is not None
    assert len(correction_ids) >= 212 and len(correction_ids) == len(set(correction_ids))
    assert outsider.page_telemetry_corrections(
        after="", limit=200, station_id=None, observation_event_id=None
    ).items == ()
    version_first = maker.page_metric_versions(code=41989, after="", limit=200)
    version_second = maker.page_metric_versions(
        code=41989, after=version_first.next_key or "", limit=200
    )
    assert len((*version_first.items, *version_second.items)) == 206
    request_first = maker.page_metric_change_requests(after="", limit=200, status=None)
    request_second = maker.page_metric_change_requests(
        after=request_first.next_key or "", limit=200, status=None
    )
    request_ids = [item.request_id for item in (*request_first.items, *request_second.items)]
    with psycopg.connect(owner_dsn) as owner:
        expected_metric_requests = owner.execute(
            "SELECT count(*) FROM iot.metric_change_candidates"
        ).fetchone()[0]
    assert len(request_ids) == expected_metric_requests
    assert len(request_ids) == len(set(request_ids))

    maker_raw_token = f"phase5-maker-http-{uuid.uuid4().hex}"
    maker_app = create_admin_app(repository=maker)
    maker_now = datetime.now(UTC)
    maker.create_session(
        AdminSession(
            session_id=str(uuid.uuid4()),family_id=str(uuid.uuid4()),
            user_id=str(users["maker"]),user_version=1,
            token_hash=token_hash(maker_raw_token),csrf_hash=token_hash(f"csrf-{maker_raw_token}"),
            issued_at=maker_now,last_seen_at=maker_now,
            idle_expires_at=maker_now+timedelta(
                seconds=maker_app.state.admin_settings.session_idle_seconds),
            absolute_expires_at=maker_now+timedelta(hours=8),auth_time=maker_now,
            mfa_assurance=True,
        )
    )
    maker_client = TestClient(maker_app)
    maker_client.cookies.set(SESSION_COOKIE, maker_raw_token)
    for path, expected_total in (
        (f"/api/iot/admin/v1/telemetry-corrections?station_id={station_id}", len(correction_ids)),
        ("/api/iot/admin/v1/metrics/41989/versions", 206),
        ("/api/iot/admin/v1/metric-change-requests", expected_metric_requests),
    ):
        first_http = maker_client.get(f"{path}&limit=200" if "?" in path else f"{path}?limit=200")
        assert first_http.status_code == 200 and len(first_http.json()["data"]) == 200
        cursor = first_http.headers["X-Next-Cursor"]
        second_http = maker_client.get(
            f"{path}&limit=200&cursor={cursor}" if "?" in path
            else f"{path}?limit=200&cursor={cursor}"
        )
        assert second_http.status_code == 200
        assert len(first_http.json()["data"]) + len(second_http.json()["data"]) == expected_total

    raw_token = f"phase5-http-{uuid.uuid4().hex}"
    app = create_admin_app(repository=auditor)
    http_session = AdminSession(
        session_id=str(uuid.uuid4()),
        family_id=str(uuid.uuid4()),
        user_id=str(users["auditor"]),
        user_version=1,
        token_hash=token_hash(raw_token),
        csrf_hash=token_hash(f"csrf-{raw_token}"),
        issued_at=now,
        last_seen_at=now,
        idle_expires_at=now
        + timedelta(seconds=app.state.admin_settings.session_idle_seconds),
        absolute_expires_at=now + timedelta(hours=8),
        auth_time=now,
        mfa_assurance=True,
    )
    auditor.create_session(http_session)
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE, raw_token)
    response = client.get("/api/iot/admin/v1/system/jobs?limit=200&status=PENDING")
    assert response.status_code == 200
    assert len(response.json()["data"]) == 200
    next_cursor = response.headers["X-Next-Cursor"]
    response2 = client.get(
        f"/api/iot/admin/v1/system/jobs?limit=200&status=PENDING&cursor={next_cursor}"
    )
    assert response2.status_code == 200 and len(response2.json()["data"]) == 5

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(_without_psql_meta(IAM_MANAGEMENT))
        owner.execute(_without_psql_meta(OPERATIONS_READONLY))
        owner.execute(_without_psql_meta(MFA_LIFECYCLE))
        owner.execute(_without_psql_meta(CALIBRATION_WRITE))
        owner.execute(_without_psql_meta(OPERATIONS_BOUNDED))
        owner.execute(_without_psql_meta(INGEST_SCOPE_PROJECTION))
        owner.execute(_without_psql_meta(PASSWORD_CHANGE))

    dsn_file = tmp_path / "phase5.dsn"
    password_file = tmp_path / "phase5.password"
    totp_file = tmp_path / "phase5-totp.json"
    dsn_file.write_text(admin_dsn, encoding="utf-8")
    password_file.write_text("phase5-login-password", encoding="utf-8")
    totp_file.write_text('{"phase5-test":"fixture-envelope-key"}', encoding="utf-8")
    for path in (dsn_file, password_file, totp_file):
        path.chmod(0o600)
    monkeypatch.setenv("HUAI_ADMIN_REPOSITORY", "postgresql")
    monkeypatch.setenv("HUAI_ADMIN_POSTGRES_DSN_FILE", str(dsn_file))
    monkeypatch.setenv("HUAI_ADMIN_POSTGRES_PASSWORD_FILE", str(password_file))
    monkeypatch.setenv("HUAI_ADMIN_TOTP_KEYS_FILE", str(totp_file))
    production_app = create_production_admin_app()
    assert production_app.state.admin_capabilities["phase5"] is True
    disabled = {
        route.path
        for route in production_app.routes
        if "disabled-capability" in getattr(route, "tags", [])
    }
    assert "/api/iot/admin/v1/telemetry/latest" in disabled
    assert "/api/iot/admin/v1/telemetry/series" in disabled
    assert "/api/iot/admin/v1/system/td-cleanup-dry-runs" in disabled
    assert "/api/iot/admin/v1/telemetry-corrections" not in disabled
    assert "/api/iot/admin/v1/metric-change-requests" not in disabled
    assert "/api/iot/admin/v1/audit-exports" not in disabled

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        for statement, params in (
            ("UPDATE iot.observation_events SET value_text='tampered' WHERE event_id=%s", (event_id,)),
            ("DELETE FROM iot.observation_events WHERE event_id=%s", (event_id,)),
            (
                "UPDATE iot.telemetry_corrections SET reason='tampered' WHERE correction_id=%s",
                (approved.correction_id,),
            ),
            ("DELETE FROM iot.telemetry_corrections WHERE correction_id=%s", (approved.correction_id,)),
            (
                "UPDATE iot.metric_change_candidates SET name='tampered' WHERE request_id=%s",
                (metric.request_id,),
            ),
            ("DELETE FROM iot.metric_change_candidates WHERE request_id=%s", (metric.request_id,)),
            (
                "UPDATE iot.admin_job_artifacts SET classification='FIELD_UNVERIFIED' "
                "WHERE job_id=%s",
                (export.job_id,),
            ),
            ("DELETE FROM iot.admin_job_artifacts WHERE job_id=%s", (export.job_id,)),
        ):
            with pytest.raises(psycopg.Error):
                owner.execute(statement, params)
        assert owner.execute(
            "SELECT NOT has_function_privilege('public',"
            "'iam.phase5_capability_action_is(text[])','EXECUTE') AND "
            "NOT has_function_privilege('huahai_admin_login',"
            "'iam.phase5_capability_action_is(text[])','EXECUTE')"
        ).fetchone()[0]
        for table in (
            "iot.metric_change_candidates",
            "iot.admin_job_artifacts",
            "iot.observation_field_verifications",
        ):
            assert owner.execute(
                "SELECT has_table_privilege('huahai_backup',%s,'SELECT')", (table,)
            ).fetchone()[0]
        assert owner.execute(
            """
            SELECT count(*)=2 FROM pg_indexes WHERE schemaname='iot'
              AND indexname IN ('telemetry_corrections_one_approved_supersession_uq',
                'telemetry_corrections_one_approved_revocation_uq')
              AND indexdef LIKE '%%WHERE%%status%%APPROVED%%'
            """
        ).fetchone()[0]
        preserved_tables = (
            "iot.telemetry_corrections",
            "iot.metric_change_candidates",
            "iot.metric_definition_versions",
            "iot.admin_jobs",
            "iot.admin_job_artifacts",
            "iot.observation_field_verifications",
            "iam.change_request_applications",
            "iam.idempotency_requests",
            "iot.audit_logs",
        )
        before = {
            table: owner.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in preserved_tables
        }
        owner.execute(_without_psql_meta(ROLLBACK))
        assert owner.execute(
            "SELECT status FROM iam.schema_migrations WHERE migration_key='008_admin_phase5_rpc'"
        ).fetchone()[0] == "ROLLED_BACK_PRESERVED"
        assert {
            table: owner.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in preserved_tables
        } == before
        owner.execute(_without_psql_meta(PHASE5))
        owner.execute(_without_psql_meta(IAM_MANAGEMENT))
        owner.execute(_without_psql_meta(OPERATIONS_READONLY))
        owner.execute(_without_psql_meta(MFA_LIFECYCLE))
        owner.execute(_without_psql_meta(CALIBRATION_WRITE))
        owner.execute(_without_psql_meta(OPERATIONS_BOUNDED))
        owner.execute(_without_psql_meta(INGEST_SCOPE_PROJECTION))
        owner.execute(_without_psql_meta(PASSWORD_CHANGE))
        assert owner.execute(
            "SELECT status FROM iam.schema_migrations WHERE migration_key='008_admin_phase5_rpc'"
        ).fetchone()[0] == "APPLIED"
        assert {
            table: owner.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in preserved_tables
        } == before
