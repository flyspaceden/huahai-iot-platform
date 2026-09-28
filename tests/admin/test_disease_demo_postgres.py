"""Full isolated PostgreSQL rehearsal for migration 023 and the protected RPC contract."""

import hashlib
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from huahai_iot_admin.disease_demo_engine import DemoRun
from huahai_iot_admin.metadata_repository import MetadataRepositoryError, WriteCommand
from huahai_iot_admin.models import AdminSession, SecurityAuditEvent
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.security import hash_admin_password

ROOT = Path(__file__).resolve().parents[2]


def read_sql(path: Path) -> str:
    return "\n".join(line for line in path.read_text().splitlines() if not line.startswith("\\"))


def test_full_chain_applies_023_and_enforces_test_only_station_scoped_rpc():
    dsn = os.environ.get("DISEASE_DEMO_TEST_DSN")
    if not dsn:
        pytest.skip("isolated DISEASE_DEMO_TEST_DSN required")
    parsed = conninfo_to_dict(dsn)
    assert parsed.get("dbname", "").startswith("huahai_disease_demo_test_")

    migration_022 = ROOT / "sql/postgresql/migrations/022_aquaculture_live_configs.sql"
    migration_023 = ROOT / "sql/postgresql/migrations/023_disease_demo_control.sql"
    with psycopg.connect(dsn, autocommit=True) as owner:
        assert owner.execute("SELECT to_regnamespace('iot')").fetchone()[0] is None
        if not owner.execute("SELECT 1 FROM pg_roles WHERE rolname='huahai_runtime'").fetchone():
            owner.execute("CREATE ROLE huahai_runtime NOLOGIN")
        owner.execute(read_sql(ROOT / "sql/postgresql/001_schema.sql"))
        owner.execute(read_sql(ROOT / "sql/postgresql/002_demo_seed.sql"))
        for path in sorted((ROOT / "sql/postgresql/migrations").glob("*.sql")):
            if path.name.endswith("_rollback.sql") or not 4 <= int(path.name[:3]) <= 21:
                continue
            owner.execute(read_sql(path))
        owner.execute(read_sql(migration_022))
        owner.execute(read_sql(migration_023))
        owner.execute(read_sql(migration_023))
        contract = owner.execute("SELECT admin_rpc.disease_demo_contract_status()").fetchone()[0]
        assert contract == {
            "applied": True,
            "force_rls": True,
            "login_no_table_access": True,
            "runtime_no_write": True,
            "rpc_complete": True,
        }
        station_id, organization_id = owner.execute(
            "SELECT s.station_id,s.organization_id FROM iot.stations s "
            "JOIN iot.organizations o USING(organization_id) WHERE s.station_code='aquaculture_station_01'"
        ).fetchone()
        owner.execute(
            "UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s",
            (organization_id,),
        )
        owner.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station_id,))
        actor = owner.execute(
            "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status,mfa_status) "
            "VALUES('disease-demo-manager','disease-demo-manager',%s,'ACTIVE','ENROLLED') RETURNING user_id",
            (hash_admin_password("Test-only-password!9"),),
        ).fetchone()[0]
        owner.execute(
            "INSERT INTO iam.user_roles(user_id,role_id) "
            "SELECT %s,role_id FROM iam.roles WHERE role_code='ORG_ADMIN'", (actor,)
        )
        owner.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (actor, organization_id),
        )
        viewer = owner.execute(
            "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status,mfa_status) "
            "VALUES('disease-demo-viewer','disease-demo-viewer',%s,'ACTIVE','ENROLLED') RETURNING user_id",
            (hash_admin_password("Test-only-password!9"),),
        ).fetchone()[0]
        owner.execute(
            "INSERT INTO iam.user_roles(user_id,role_id) "
            "SELECT %s,role_id FROM iam.roles WHERE role_code='VIEWER'", (viewer,)
        )
        owner.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (viewer, organization_id),
        )
        owner.execute("ALTER ROLE huahai_admin_login PASSWORD 'disease-demo-test-only'")

    admin_dsn = make_conninfo(
        **{**parsed, "user": "huahai_admin_login", "password": "disease-demo-test-only"}
    )

    def repository_for(user_id):
        repo = PostgresAdminRepository(connect_factory=lambda: psycopg.connect(admin_dsn))
        now = datetime.now(UTC)
        session = AdminSession(
            session_id=str(uuid4()),
            family_id=str(uuid4()),
            user_id=str(user_id),
            user_version=1,
            token_hash=hashlib.sha256(uuid4().bytes).hexdigest(),
            csrf_hash="c" * 64,
            issued_at=now,
            last_seen_at=now,
            idle_expires_at=now + timedelta(minutes=15),
            absolute_expires_at=now + timedelta(hours=8),
            auth_time=now,
            mfa_assurance=True,
        )
        repo.create_session(session)
        repo.resolve_session(session.token_hash, now)
        return repo

    repo = repository_for(actor)
    snapshot = repo.disease_demo_snapshot(str(station_id))
    assert snapshot["states"] == {}
    state = DemoRun("plant_irrigation", seed=42).payload()

    def command(key, user_id=actor):
        return WriteCommand(
            actor_id=str(user_id),
            route_key="disease-demo.reset|isolated-test",
            request_hash=hashlib.sha256(b"plant-irrigation-seed-42").hexdigest(),
            idempotency_key_hash=hashlib.sha256(key.encode()).hexdigest(),
            audit_event=SecurityAuditEvent(
                event_id=uuid4().hex,
                trace_id=uuid4().hex,
                actor_hint=str(actor),
                action="disease_demo.reset",
                target_hint="isolated-test",
                result="SUCCESS",
                reason_code="DISEASE_DEMO_UPDATED",
                occurred_at=datetime.now(UTC),
                organization_id=str(organization_id),
                station_id=str(station_id),
            ),
        )

    first = repo.disease_demo_write(str(station_id), "plant", "reset", 0, state, command("demo-1"), None)
    assert first["value"]["version"] == 1
    assert first["value"]["snapshot"]["source_type"] == "TEST_GENERATOR"
    assert first["value"]["snapshot"]["data_truth"] == "TEST_ONLY"
    retry = repo.disease_demo_write(str(station_id), "plant", "reset", 0, state, command("demo-1"), None)
    assert retry["replayed"] and retry["value"] == first["value"]
    assert repo.disease_demo_snapshot(str(station_id))["states"]["plant"]["version"] == 1

    viewer_repo = repository_for(viewer)
    assert viewer_repo.disease_demo_snapshot(str(station_id))["states"]["plant"]["version"] == 1
    with pytest.raises(MetadataRepositoryError):
        viewer_repo.disease_demo_write(
            str(station_id), "plant", "advance", 1, state, command("viewer-write", viewer), None
        )

    with psycopg.connect(dsn, autocommit=True) as owner:
        assert owner.execute(
            "SELECT count(*) FROM iot.disease_demo_runs WHERE station_id=%s AND sector='plant' "
            "AND source_type='TEST_GENERATOR' AND data_truth='TEST_ONLY'", (station_id,)
        ).fetchone()[0] == 1
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            owner.execute("SET ROLE huahai_admin_login")
            owner.execute("SELECT * FROM iot.disease_demo_runs")
        owner.execute("RESET ROLE")
        owner.execute("SET ROLE huahai_runtime")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            owner.execute(
                "INSERT INTO iot.disease_demo_runs(station_id,sector,version,scenario_id,run_id,"
                "seed,step,source_type,data_truth,snapshot) VALUES(gen_random_uuid(),'plant',1,"
                "'plant_baseline','0123456789abcdef0123456789abcdef',42,0,'TEST_GENERATOR',"
                "'TEST_ONLY','{}')"
            )
