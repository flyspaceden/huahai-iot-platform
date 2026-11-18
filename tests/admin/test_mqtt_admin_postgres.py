"""Explicit disposable-DB integration: full migration chain and actual admin login."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import AdminSession
from huahai_iot_admin.mqtt_admin_repository import MqttAdminRepository
from huahai_iot_admin.postgres_repository import PostgresPhase2Repository
from huahai_iot_admin.security import hash_admin_password


@pytest.fixture
def mqtt_legacy_db(request, mqtt_base_schema):
    dsn = os.getenv("HUAI_MQTT_TEST_DSN")
    if not dsn:
        pytest.skip("requires disposable HUAI_MQTT_TEST_DSN")
    name = "mqtt_admin_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute(
            "DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_runtime') "
            "THEN CREATE ROLE huahai_runtime NOLOGIN; END IF; END $$"
        )
        c.execute(f"CREATE DATABASE {name}")

    def cleanup():
        with psycopg.connect(dsn, autocommit=True) as c:
            c.execute(f"DROP DATABASE {name} WITH (FORCE)")

    request.addfinalizer(cleanup)
    owner_dsn = make_conninfo(dsn, dbname=name)
    root = Path(__file__).resolve().parents[2]
    paths = list(mqtt_base_schema)
    paths += sorted((root / "sql/postgresql/mqtt").glob("*.sql"))
    with psycopg.connect(owner_dsn) as c:
        for p in paths:
            c.execute("\n".join(s for s in p.read_text().splitlines() if not s.lstrip().startswith("\\")))
        c.execute("ALTER ROLE huahai_admin_login LOGIN PASSWORD 'mqtt-admin-test-only'")
    values = conninfo_to_dict(owner_dsn) | {"user": "huahai_admin_login", "password": "mqtt-admin-test-only"}
    return owner_dsn, make_conninfo(**values)


db = mqtt_legacy_db


@pytest.fixture
def mqtt_admin_db(mqtt_legacy_db):
    db = mqtt_legacy_db
    root = Path(__file__).resolve().parents[2]
    paths = [root / "sql/postgresql/screens" / name for name in ("000_iam_isolation.sql", "001_screens.sql")]
    paths += [
        root / "sql/postgresql/permissions" / name for name in (
            "001_function_permissions.sql", "002_action_grants.sql", "006_mqtt_function_grants.sql",
        )
    ]
    with psycopg.connect(db[0]) as c:
        for path in paths:
            c.execute("\n".join(line for line in path.read_text().splitlines() if not line.lstrip().startswith("\\")))
    return db


def actor_repo(db, role="STATION_OPERATOR"):
    owner, login = db
    with psycopg.connect(owner) as c:
        station, org, gateway = c.execute("""SELECT s.station_id,s.organization_id,g.gateway_id
          FROM iot.stations s JOIN iot.gateways g USING(station_id)
          WHERE s.source_type='TEST_GENERATOR' AND s.data_truth='TEST_ONLY'
          ORDER BY s.station_code LIMIT 1""").fetchone()
        uid = c.execute(
            """INSERT INTO iam.admin_users(login_name,display_name,password_hash,status,mfa_status)
          VALUES(%s,'MQTT tester',%s,'ACTIVE','NOT_ENROLLED') RETURNING user_id""",
            (uuid4().hex, hash_admin_password("mqtt-local-integration-only")),
        ).fetchone()[0]
        c.execute(
            "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE role_code=%s",
            (uid, role),
        )
        c.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)", (uid, org)
        )
        c.execute("INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)", (uid, station))
        user_version = c.execute("SELECT version FROM iam.admin_users WHERE user_id=%s", (uid,)).fetchone()[0]
    repo = PostgresPhase2Repository(connect_factory=lambda: psycopg.connect(login))
    now = datetime.now(UTC)
    session = AdminSession(
        session_id=str(uuid4()),
        family_id=str(uuid4()),
        user_id=str(uid),
        user_version=user_version,
        token_hash=uuid4().hex * 2,
        csrf_hash=uuid4().hex * 2,
        issued_at=now,
        last_seen_at=now,
        idle_expires_at=now + timedelta(minutes=15),
        absolute_expires_at=now + timedelta(hours=1),
        auth_time=now,
        mfa_assurance=False,
    )
    repo.create_session(session)
    assert repo.resolve_session(session.token_hash, now).state.value == "ACTIVE"
    return MqttAdminRepository(repo), str(station), str(gateway)


def test_real_role_request_is_scoped_audited_idempotent_and_non_provisioning(mqtt_admin_db):
    db = mqtt_admin_db
    repo, station, gateway = actor_repo(db)
    data = repo.station(station)
    assert any(i["gateway_id"] == gateway and i["credential_version"] == 0 for i in data["identities"])
    payload = dict(
        station_id=station, gateway_id=gateway, action="ENROLL", expected_version=0, reason="首次联调"
    )
    result = repo.request(payload, "a" * 64, str(uuid4()))
    assert result["status"] == "PENDING_REVIEW" and not result["replayed"]
    assert repo.request(payload, "a" * 64, str(uuid4()))["id"] == result["id"]
    for changed, key, reason in [
        (payload | {"reason": "different"}, "a" * 64, "IDEMPOTENCY_CONFLICT"),
        (payload, "b" * 64, "MQTT_REQUEST_PENDING"),
    ]:
        with pytest.raises(MetadataRepositoryError) as error:
            repo.request(changed, key, str(uuid4()))
        assert error.value.reason_code == reason
    with psycopg.connect(db[0]) as c:
        assert c.execute("SELECT count(*) FROM iot.mqtt_identities").fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM iot.audit_logs WHERE action='mqtt.request'").fetchone()[0] == 1
        foreign = str(
            c.execute(
                "SELECT station_id FROM iot.stations WHERE station_id<>%s LIMIT 1", (station,)
            ).fetchone()[0]
        )
    with pytest.raises(MetadataRepositoryError) as error:
        repo.station(foreign)
    assert error.value.status_code == 404
    with psycopg.connect(db[1]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT * FROM iot.mqtt_admin_requests")


def test_expired_identity_and_stale_version(mqtt_admin_db):
    db = mqtt_admin_db
    repo, station, gateway = actor_repo(db)
    with psycopg.connect(db[0]) as c:
        c.execute(
            """INSERT INTO iot.mqtt_identities(gateway_id,node_id,username,client_id,credential_version,
          status,sync_status,expires_at) SELECT gateway_id,node_id,'mqtt-test','mqtt-test',2,
          'ACTIVE','SYNCED',now()-interval '1 hour' FROM iot.gateways WHERE gateway_id=%s""",
            (gateway,),
        )
    identity = next(i for i in repo.station(station)["identities"] if i["gateway_id"] == gateway)
    assert identity["status"] == "EXPIRED" and identity["sync_status"] == "SYNCED"
    assert identity["latest_received_at"] is None and identity["latest_stored_at"] is None
    payload = dict(station_id=station, gateway_id=gateway, action="ROTATE", expected_version=1, reason="轮换")
    with pytest.raises(MetadataRepositoryError) as error:
        repo.request(payload, "c" * 64, str(uuid4()))
    assert error.value.reason_code == "VERSION_CONFLICT"


def test_real_viewer_and_unauthorized_sql_cannot_submit(mqtt_admin_db):
    db = mqtt_admin_db
    repo, station, gateway = actor_repo(db, "VIEWER")
    payload = dict(
        station_id=station, gateway_id=gateway, action="ENROLL", expected_version=0, reason="不允许"
    )
    with pytest.raises(MetadataRepositoryError) as error:
        repo.request(payload, "d" * 64, str(uuid4()))
    assert error.value.status_code == 403
    with (
        psycopg.connect(db[1]) as c,
        pytest.raises(psycopg.errors.RaiseException, match="ADMIN_TRANSACTION_CAPABILITY_REQUIRED"),
    ):
        c.execute("SELECT admin_rpc.mqtt_station(%s::uuid)", (station,))
    with psycopg.connect(db[0]) as c:
        assert not c.execute(
            "SELECT has_function_privilege('public','admin_rpc.mqtt_station(uuid)','execute')"
        ).fetchone()[0]
        assert c.execute("SELECT count(*) FROM iot.mqtt_admin_requests").fetchone()[0] == 0


def test_real_scope_source_and_gateway_validation(mqtt_admin_db):
    db = mqtt_admin_db
    repo, station, gateway = actor_repo(db)
    payload = dict(
        station_id=station, gateway_id=str(uuid4()), action="ENROLL", expected_version=0, reason="验证"
    )
    with pytest.raises(MetadataRepositoryError) as error:
        repo.request(payload, "e" * 64, str(uuid4()))
    assert error.value.status_code == 404
    with psycopg.connect(db[0]) as c:
        c.execute("UPDATE iot.stations SET field_telemetry_verified=true WHERE station_id=%s", (station,))
    with pytest.raises(MetadataRepositoryError) as error:
        repo.request(payload | {"gateway_id": gateway}, "e" * 64, str(uuid4()))
    assert error.value.reason_code == "MQTT_SOURCE_POLICY_FORBIDDEN"


def test_missing_migration_is_disabled_not_empty_success(mqtt_admin_db):
    db = mqtt_admin_db
    repo, station, _ = actor_repo(db)
    with psycopg.connect(db[0]) as c:
        c.execute("DROP FUNCTION admin_rpc.mqtt_station(uuid)")
    with pytest.raises(MetadataRepositoryError) as error:
        repo.station(station)
    assert error.value.status_code == 503 and error.value.reason_code == "MQTT_ADMIN_DISABLED"
