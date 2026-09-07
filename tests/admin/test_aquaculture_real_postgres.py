"""Full 001-022 chain on an empty, explicitly isolated test database."""

import hashlib
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest

from huahai_iot_admin.aquaculture_real import LiveConfigBody, LiveRule, PostgresAquacultureRealMixin
from huahai_iot_admin.metadata_repository import MetadataRepositoryError, WriteCommand
from huahai_iot_admin.models import AdminSession, SecurityAuditEvent
from huahai_iot_admin.postgres_repository import PostgresPhase2Repository
from huahai_iot_admin.security import hash_admin_password

ROOT = Path(__file__).resolve().parents[2]


def read_sql(path):
    return "\n".join(x for x in (ROOT / path).read_text().splitlines() if not x.startswith("\\"))


class Repo(PostgresAquacultureRealMixin, PostgresPhase2Repository):
    pass


def test_full_chain_live_drafts_scoping_versions_and_preserving_rollback():
    dsn = os.environ.get("AQUACULTURE_REAL_TEST_DSN")
    if not dsn:
        pytest.skip("isolated AQUACULTURE_REAL_TEST_DSN required")
    parsed = psycopg.conninfo.conninfo_to_dict(dsn)
    assert parsed.get("dbname", "").startswith("huahai_aqua_real_test")
    migration = read_sql("sql/postgresql/migrations/022_aquaculture_live_configs.sql")
    with psycopg.connect(dsn, autocommit=True) as owner:
        assert owner.execute("SELECT to_regnamespace('iot')").fetchone()[0] is None
        if not owner.execute("SELECT 1 FROM pg_roles WHERE rolname='huahai_runtime'").fetchone():
            owner.execute("CREATE ROLE huahai_runtime NOLOGIN")
        owner.execute(read_sql("sql/postgresql/001_schema.sql"))
        owner.execute(read_sql("sql/postgresql/002_demo_seed.sql"))
        for path in sorted((ROOT / "sql/postgresql/migrations").glob("*.sql")):
            if path.name.endswith("_rollback.sql") or not 4 <= int(path.name[:3]) <= 21:
                continue
            owner.execute(read_sql(path))
        owner.execute("ALTER ROLE huahai_admin_login PASSWORD 'real-test-admin-only'")
        owner.execute(migration)
        owner.execute(migration)
        assert owner.execute("SELECT count(*) FROM iot.aquaculture_live_configs").fetchone()[0] == 0
        station_id, org_id = owner.execute(
            "SELECT station_id,organization_id FROM iot.stations WHERE station_code='aquaculture_station_01'"
        ).fetchone()
        other_station = owner.execute(
            "SELECT station_id FROM iot.stations WHERE station_code='yangjiang_station_01'"
        ).fetchone()[0]
        other_sensor = owner.execute(
            "SELECT s.sensor_id FROM iot.sensors s JOIN iot.gateways g USING(gateway_id) "
            "WHERE g.station_id=%s LIMIT 1",
            (other_station,),
        ).fetchone()[0]
        other_batch = owner.execute(
            "INSERT INTO iot.production_batches(station_id,batch_code,species,start_date,status) "
            "VALUES(%s,'other-test-batch','test',current_date,'PLANNED') RETURNING batch_id",
            (other_station,),
        ).fetchone()[0]
        actors = []
        for role in ["ORG_ADMIN", "VIEWER", "STATION_OPERATOR"]:
            actor = owner.execute(
                "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status,mfa_status) "
                "VALUES(%s,%s,%s,'ACTIVE','ENROLLED') RETURNING user_id",
                (role, role, hash_admin_password("Test-only-password!9")),
            ).fetchone()[0]
            owner.execute(
                "INSERT INTO iam.user_roles(user_id,role_id) "
                "SELECT %s,role_id FROM iam.roles WHERE role_code=%s",
                (actor, role),
            )
            owner.execute(
                "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
                (actor, org_id),
            )
            actors.append(str(actor))
    admin_dsn = psycopg.conninfo.make_conninfo(
        **{**parsed, "user": "huahai_admin_login", "password": "real-test-admin-only"}
    )

    def repository(actor):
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
        return repo

    repo = repository(actors[0])
    station = SimpleNamespace(station_id=str(station_id), organization_id=str(org_id))
    assert repo.aquaculture_real_available()
    assert repo.aquaculture_real_snapshot(str(station_id))["configs"] == []

    def command(key, actor=actors[0]):
        return WriteCommand(
            actor_id=actor,
            route_key="aquaculture-real.test",
            request_hash=hashlib.sha256(key.encode()).hexdigest(),
            idempotency_key_hash=hashlib.sha256(key.encode()).hexdigest(),
            audit_event=SecurityAuditEvent(
                event_id=uuid4().hex,
                trace_id=uuid4().hex,
                actor_hint=actor,
                action="aquaculture-real.write",
                target_hint="draft",
                result="SUCCESS",
                reason_code="DRAFT_SAVED",
                occurred_at=datetime.now(UTC),
                organization_id=str(org_id),
                station_id=str(station_id),
            ),
        )

    body = LiveConfigBody(
        unit_name="现场待核实池",
        species_name="黄鳝",
        rules=[LiveRule(metric_code=41202, minimum=6.5, maximum=8)],
    ).model_dump()
    identifier = str(uuid4())
    first = repo.aquaculture_real_write(identifier, station, body, None, command("create"))["value"]
    assert first["status"] == "DRAFT" and first["rules"][0]["unit"] is not None
    repeated = repo.aquaculture_real_write(str(uuid4()), station, body, None, command("create"))
    assert repeated["replayed"] and repeated["value"] == first
    updated = repo.aquaculture_real_write(
        identifier, station, {**body, "unit_name": "更新池"}, 1, command("update")
    )["value"]
    assert updated["version"] == 2
    with pytest.raises(MetadataRepositoryError):
        repo.aquaculture_real_write(identifier, station, body, 1, command("old-version"))
    # Exercise the SQL boundary directly, bypassing Pydantic's default filling.
    missing_batch = {key: value for key, value in body.items() if key != "batch_id"}
    missing_sensor = {
        **body,
        "rules": [{key: value for key, value in body["rules"][0].items() if key != "sensor_id"}],
    }
    for index, invalid in enumerate(
        [
            missing_batch,
            missing_sensor,
            {**body, "scientific_name": 123},
            {**body, "rules": [{**body["rules"][0], "undeclared": True}]},
        ]
    ):
        with pytest.raises(MetadataRepositoryError):
            repo.aquaculture_real_write(identifier, station, invalid, 2, command(f"missing-{index}"))
    for patch in [{"sensor_id": str(other_sensor)}, {"unit": "ml/L"}]:
        invalid = {**body, "rules": [{**body["rules"][0], **patch}]}
        with pytest.raises(MetadataRepositoryError):
            repo.aquaculture_real_write(identifier, station, invalid, 2, command(str(patch)))
    with pytest.raises(MetadataRepositoryError):
        repo.aquaculture_real_write(
            identifier, station, {**body, "batch_id": str(other_batch)}, 2, command("cross-batch")
        )
    for actor in actors[1:]:
        unprivileged = repository(actor)
        with pytest.raises(MetadataRepositoryError):
            unprivileged.aquaculture_real_write(identifier, station, body, 2, command(actor, actor))
    ready = repo.aquaculture_real_snapshot(str(station_id))["configs"][0]["readiness"]
    assert not ready["ready"] and {"DEVICE_INGRESS_NOT_VERIFIED", "RULE_REVIEW_REQUIRED"} <= {
        x["code"] for x in ready["blockers"]
    }
    with psycopg.connect(dsn, autocommit=True) as owner:
        assert owner.execute("SELECT count(*) FROM iot.aquaculture_live_config_revisions").fetchone()[0] == 2
        owner.execute("SET ROLE huahai_runtime")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            owner.execute("SELECT * FROM iot.aquaculture_live_configs")
        owner.execute("RESET ROLE")
        owner.execute(read_sql("sql/postgresql/migrations/022_aquaculture_live_configs_rollback.sql"))
        assert owner.execute("SELECT count(*) FROM iot.aquaculture_live_configs").fetchone()[0] == 1
    assert not repo.aquaculture_real_available()
