"""Run only against an explicitly named isolated aquaculture test database.

AQUACULTURE_TEST_DSN must point to a disposable database with an empty iot schema.
The test bootstraps schema 001/004/005/006 and independently checks DB privileges.
"""

import hashlib
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from huahai_iot_admin.aquaculture import PostgresAquacultureMixin
from huahai_iot_admin.metadata_repository import MetadataRepositoryError, WriteCommand
from huahai_iot_admin.models import AdminSession, SecurityAuditEvent
from huahai_iot_admin.postgres_repository import PostgresPhase2Repository
from huahai_iot_admin.security import hash_admin_password

ROOT = Path(__file__).resolve().parents[2]


def sql(path):
    return "\n".join(line for line in (ROOT / path).read_text().splitlines() if not line.startswith("\\"))


class Repo(PostgresAquacultureMixin, PostgresPhase2Repository):
    pass


def test_isolated_persistence_rls_idempotency_and_public_projection():
    dsn = os.environ.get("AQUACULTURE_TEST_DSN")
    if not dsn:
        pytest.skip("isolated AQUACULTURE_TEST_DSN required")
    parsed = psycopg.conninfo.conninfo_to_dict(dsn)
    assert parsed.get("dbname", "").startswith("huahai_aquaculture_test"), "Refuse a non-test database"
    migration = sql("sql/postgresql/migrations/021_aquaculture_alerts.sql")
    with psycopg.connect(dsn, autocommit=True) as owner:
        assert owner.execute("SELECT to_regnamespace('iot')").fetchone()[0] is None, (
            "Use an empty disposable database"
        )
        if not owner.execute("SELECT 1 FROM pg_roles WHERE rolname='huahai_runtime'").fetchone():
            owner.execute("CREATE ROLE huahai_runtime NOLOGIN")
        for path in [
            "sql/postgresql/001_schema.sql",
            "sql/postgresql/migrations/004_admin_foundation.sql",
            "sql/postgresql/migrations/005_admin_rpc_rls.sql",
            "sql/postgresql/migrations/006_admin_phase3_rpc.sql",
        ]:
            owner.execute(sql(path))
        owner.execute("ALTER ROLE huahai_admin_login PASSWORD 'test-aqua-admin-only'")
        org = owner.execute(
            "INSERT INTO iot.organizations(name,status) VALUES('test-one','INACTIVE') "
            "RETURNING organization_id"
        ).fetchone()[0]
        other_org = owner.execute(
            "INSERT INTO iot.organizations(name,status) VALUES('test-two','INACTIVE') "
            "RETURNING organization_id"
        ).fetchone()[0]
        stations = []
        for code, org_id in [
            ("aquaculture_station_01", org),
            ("yangjiang_station_01", other_org),
            ("guilin_station_01", org),
        ]:
            stations.append(
                owner.execute(
                    "INSERT INTO "
                    "iot.stations(organization_id,station_code,name,station_type,status) "
                    "VALUES(%s,%s,%s,'AQUACULTURE','INACTIVE') RETURNING station_id",
                    (org_id, code, code),
                ).fetchone()[0]
            )
        owner.execute(
            "INSERT INTO "
            "iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)"
            " "
            "VALUES('020_admin_advice_ingest_visibility',encode(public.digest('020_admin_advice_ingest_visibility:v1:2026-09-05','sha256'),'hex'),'APPLIED',now(),now(),'{}')"
            " ON CONFLICT DO NOTHING"
        )
        owner.execute(migration)
        owner.execute(migration)
        assert owner.execute("SELECT count(*) FROM iot.aquaculture_units").fetchone()[0] == 4
        actors = []
        for name, role in [("manager", "ORG_ADMIN"), ("viewer", "VIEWER"), ("operator", "STATION_OPERATOR")]:
            actor = owner.execute(
                "INSERT INTO "
                "iam.admin_users(login_name,display_name,password_hash,status,mfa_status) "
                "VALUES(%s,%s,%s,'ACTIVE','ENROLLED') RETURNING user_id",
                (name, name, hash_admin_password("Test-only-password!9")),
            ).fetchone()[0]
            owner.execute(
                "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM "
                "iam.roles WHERE role_code=%s",
                (actor, role),
            )
            owner.execute(
                "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
                (actor, org),
            )
            actors.append(str(actor))
        owner.execute("GRANT USAGE ON SCHEMA iot TO huahai_runtime")
    admin_dsn = psycopg.conninfo.make_conninfo(
        **{**parsed, "user": "huahai_admin_login", "password": "test-aqua-admin-only"}
    )

    def make_repo(actor):
        repo = Repo(connect_factory=lambda: psycopg.connect(admin_dsn))
        now = datetime.now(UTC)
        session = AdminSession(
            session_id=str(uuid4()),
            family_id=str(uuid4()),
            user_id=actor,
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
        return repo, session

    repo, session = make_repo(actors[0])
    assert all(repo.validate_aquaculture_contract().values())
    snap = repo.aquaculture_snapshot(str(stations[0]))
    assert len(snap["units"]) == 2
    unit = repo.aquaculture_unit(snap["units"][0]["id"])
    with pytest.raises(MetadataRepositoryError):
        repo.aquaculture_snapshot(str(stations[1]))

    def command(key):
        return WriteCommand(
            actor_id=actors[0],
            route_key="aquaculture.scenario|test",
            request_hash=hashlib.sha256(key.encode()).hexdigest(),
            idempotency_key_hash=hashlib.sha256(key.encode()).hexdigest(),
            audit_event=SecurityAuditEvent(
                event_id=uuid4().hex,
                trace_id=uuid4().hex,
                actor_hint=actors[0],
                action="aquaculture.scenario",
                target_hint=unit["id"],
                result="SUCCESS",
                reason_code="AQUACULTURE_UPDATED",
                occurred_at=datetime.now(UTC),
                organization_id=str(org),
                station_id=str(stations[0]),
            ),
        )

    cmd = command("first")
    result = repo.aquaculture_write(unit["id"], "scenario", {"scenario_id": "critical"}, 1, cmd, unit)[
        "value"
    ]
    assert result["version"] == 2 and result["evaluation"]["status"] == "critical"
    retry = repo.aquaculture_write(unit["id"], "scenario", {"scenario_id": "critical"}, 1, cmd, result)
    assert retry["replayed"] and retry["value"] == result
    with pytest.raises(MetadataRepositoryError):
        repo.aquaculture_write(
            unit["id"], "scenario", {"scenario_id": "normal"}, 1, command("stale-version"), result
        )
    ack = repo.aquaculture_write(
        unit["id"],
        "ack",
        {"event_id": result["evaluation"]["event_id"], "note": "private note"},
        2,
        command("ack"),
        result,
    )["value"]
    assert ack["evaluation"] == result["evaluation"] and ack["ack"]["note"] == "private note"
    with psycopg.connect(dsn, autocommit=True) as owner:
        owner.execute("SET ROLE huahai_runtime")
        public = owner.execute("SELECT iot.aquaculture_public_snapshot('aquaculture_station_01')").fetchone()[
            0
        ]
        public_ack = next(x for x in public["units"] if x["id"] == unit["id"])["ack"]
        assert public_ack["at"] and "note" not in public_ack
    updated = repo.aquaculture_write(unit["id"], "rule", {"duration_seconds": 600}, 3, command("rule"), ack)[
        "value"
    ]
    assert updated["run_id"] != ack["run_id"] and updated["ack"] is None and updated["rule_version"] == 2
    # Reconstruct repository to prove no process memory supplies state.
    restarted = Repo(connect_factory=lambda: psycopg.connect(admin_dsn))
    restarted.resolve_session(session.token_hash, datetime.now(UTC))
    assert restarted.aquaculture_unit(unit["id"]) == updated
    # Replay a successful old patch after later changes make that patch invalid.
    first_patch = repo.aquaculture_write(unit["id"], "rule", {"min": 5}, 4, command("old-patch"), updated)[
        "value"
    ]
    later = repo.aquaculture_write(
        unit["id"],
        "rule",
        {"min": 3, "max": 4, "ideal_min": None, "ideal_max": None},
        5,
        command("later-patch"),
        first_patch,
    )["value"]
    repeated = repo.aquaculture_write(unit["id"], "rule", {"min": 5}, 4, command("old-patch"), later)
    assert repeated["replayed"] and repeated["value"] == first_patch
    with pytest.raises(MetadataRepositoryError):
        repo.aquaculture_write(
            unit["id"],
            "ack",
            {"event_id": ack["evaluation"]["event_id"], "note": ""},
            6,
            command("old-run"),
            later,
        )
    operator, _ = make_repo(actors[2])
    from dataclasses import replace

    with pytest.raises(MetadataRepositoryError) as forbidden:
        operator.aquaculture_write(
            unit["id"],
            "scenario",
            {"scenario_id": "normal"},
            6,
            replace(command("operator-denied"), actor_id=actors[2]),
            later,
        )
    assert forbidden.value.reason_code == "ROLE_FORBIDDEN"
    viewer, _ = make_repo(actors[1])
    with pytest.raises(MetadataRepositoryError):
        viewer.aquaculture_write(
            unit["id"], "scenario", {"scenario_id": "normal"}, 4, command("viewer-denied"), updated
        )
    with psycopg.connect(dsn, autocommit=True) as owner:
        owner.execute("SET ROLE huahai_runtime")
        value = owner.execute("SELECT iot.aquaculture_public_snapshot('aquaculture_station_01')").fetchone()[
            0
        ]
        assert len(value["units"]) == 2 and all("fixture_values" not in x for x in value["units"])
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            owner.execute("UPDATE iot.aquaculture_units SET version=version+1")
        owner.execute("RESET ROLE")
        assert (
            owner.execute(
                "SELECT count(*) FROM iot.aquaculture_rule_versions WHERE unit_id=%s", (unit["id"],)
            ).fetchone()[0]
            == 4
        )
        # A changed checksum must fail loudly and preserve all data.
        owner.execute(
            "UPDATE iam.schema_migrations SET contract_checksum=repeat('0',64) WHERE "
            "migration_key='021_aquaculture_alerts'"
        )
        with pytest.raises(psycopg.errors.RaiseException, match="checksum mismatch"):
            owner.execute(migration)
        owner.execute("ROLLBACK")
        owner.execute(sql("sql/postgresql/migrations/021_aquaculture_alerts_rollback.sql"))
        assert owner.execute("SELECT count(*) FROM iot.aquaculture_units").fetchone()[0] == 4
