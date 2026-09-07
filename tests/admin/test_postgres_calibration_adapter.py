from __future__ import annotations

import hashlib
import os
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from huahai_iot_admin.api import SESSION_COOKIE, create_admin_app
from huahai_iot_admin.metadata_repository import MetadataRepositoryError, WriteCommand
from huahai_iot_admin.models import AdminSession, SecurityAuditEvent
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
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
        "009_admin_iam_management.sql",
        "010_admin_operations_readonly.sql",
        "011_admin_mfa_lifecycle.sql",
        "012_admin_calibration_write.sql",
        "013_admin_operations_bounded.sql",
        "014_admin_ingest_scope_projection.sql",
        "015_admin_password_change.sql",
    )
)
CALIBRATION = (ROOT / "sql/postgresql/migrations/012_admin_calibration_write.sql").read_text(encoding="utf-8")
ROLLBACK = (ROOT / "sql/postgresql/migrations/012_admin_calibration_write_rollback.sql").read_text(
    encoding="utf-8"
)


def _sql(value: str) -> str:
    return "\n".join(line for line in value.splitlines() if not line.lstrip().startswith("\\"))


def test_calibration_migration_is_reviewed_append_only_and_preserving() -> None:
    assert CALIBRATION.rstrip().endswith("COMMIT;")
    assert "011_admin_mfa_lifecycle:v1:2026-09-03" in CALIBRATION
    assert "012_admin_calibration_write:v1:2026-09-03" in CALIBRATION
    assert "sensor_calibration_candidates" in CALIBRATION
    assert "intended_checker_id" in CALIBRATION
    assert "consume_applied_change_request" in CALIBRATION
    assert "LIMIT limit_value+1" in CALIBRATION
    assert "limit_value>200" in CALIBRATION
    assert "direct_single_step_rpc_present" in CALIBRATION
    assert "ALTER ROLE huahai_admin_login NOLOGIN" in ROLLBACK
    assert "ROLLED_BACK_PRESERVED" in ROLLBACK
    assert not re.search(r"\b(DROP\s+TABLE|DROP\s+SCHEMA|TRUNCATE|DELETE\s+FROM)\b", ROLLBACK, re.I)


def _session(user_id: str, nonce: str) -> AdminSession:
    now = datetime.now(UTC)
    return AdminSession(
        session_id=str(uuid.uuid4()),
        family_id=str(uuid.uuid4()),
        user_id=user_id,
        user_version=1,
        token_hash=hashlib.sha256(f"token-{nonce}".encode()).hexdigest(),
        csrf_hash=hashlib.sha256(f"csrf-{nonce}".encode()).hexdigest(),
        issued_at=now,
        last_seen_at=now,
        idle_expires_at=now + timedelta(hours=1),
        absolute_expires_at=now + timedelta(hours=8),
        auth_time=now,
        mfa_assurance=True,
    )


def _command(actor: str, route: str, nonce: str, org: str, station: str) -> WriteCommand:
    now = datetime.now(UTC)
    return WriteCommand(
        actor_id=actor,
        route_key=f"{route}|calibration-integration",
        request_hash=hashlib.sha256(f"request-{nonce}".encode()).hexdigest(),
        idempotency_key_hash=hashlib.sha256(f"key-{nonce}".encode()).hexdigest(),
        audit_event=SecurityAuditEvent(
            event_id=uuid.uuid4().hex,
            trace_id=uuid.uuid4().hex,
            actor_hint=actor,
            action=route,
            target_hint="calibration",
            result="SUCCESS",
            reason_code="CALIBRATION_INTEGRATION",
            occurred_at=now,
            organization_id=org,
            station_id=station,
            remote_address="127.0.0.1",
        ),
    )


def test_postgres_16_reviewed_calibration_write_concurrency_keyset_and_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner_dsn = os.getenv("HUAI_ADMIN_PG_CALIBRATION_TEST_DSN")
    if not owner_dsn:
        pytest.skip("set HUAI_ADMIN_PG_CALIBRATION_TEST_DSN to an isolated empty database")
    psycopg = pytest.importorskip("psycopg")
    parsed = psycopg.conninfo.conninfo_to_dict(owner_dsn)
    database = parsed.get("dbname") or parsed.get("database")
    if not database or not database.startswith("huahai_admin_adapter_test_"):
        pytest.fail("integration database name must start with huahai_admin_adapter_test_")
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        if owner.execute("SELECT to_regnamespace('iot')").fetchone()[0] is not None:
            pytest.fail("integration database must be empty")
        owner.execute(_sql(BASE))
        for migration in MIGRATIONS:
            owner.execute(_sql(migration))
        owner.execute(_sql(CALIBRATION))
        password_hash = hash_admin_password("calibration-integration-password-1!")
        users = {}
        for name, role in (("maker", "ORG_ADMIN"), ("checker", "REVIEWER"), ("outsider", "ORG_ADMIN")):
            user = owner.execute(
                "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status,mfa_status) "
                "VALUES(%s,%s,%s,'ACTIVE','ENROLLED') RETURNING user_id",
                (name, name, password_hash),
            ).fetchone()[0]
            owner.execute(
                "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at) "
                "VALUES(%s,%s,'calibration-test',now())",
                (user, b"x" * 32),
            )
            owner.execute(
                "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles "
                "WHERE role_code=%s",
                (user, role),
            )
            users[name] = user
        organizations = []
        stations = []
        for index in range(2):
            org = owner.execute(
                "INSERT INTO iot.organizations(name,status) VALUES(%s,'INACTIVE') RETURNING organization_id",
                (f"cal-org-{index}",),
            ).fetchone()[0]
            owner.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
            station = owner.execute(
                "INSERT INTO iot.stations(organization_id,station_code,name,station_type,status) "
                "VALUES(%s,%s,%s,'AQUACULTURE','INACTIVE') RETURNING station_id",
                (org, f"CAL-ST-{index}", f"cal station {index}"),
            ).fetchone()[0]
            owner.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
            organizations.append(org)
            stations.append(station)
        for name in ("maker", "checker"):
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
        gateway = owner.execute(
            "INSERT INTO iot.gateways(station_id,gateway_code,node_id,serial_no,auth_status) "
            "VALUES(%s,'CAL-GW','CAL-NODE','CAL-SERIAL','PENDING') RETURNING gateway_id",
            (stations[0],),
        ).fetchone()[0]
        sensor = owner.execute(
            "INSERT INTO iot.sensors(gateway_id,sensor_code,metric_code,status) "
            "VALUES(%s,'CAL-SENSOR',41206,'INACTIVE') RETURNING sensor_id",
            (gateway,),
        ).fetchone()[0]
        http_sensor = owner.execute(
            "INSERT INTO iot.sensors(gateway_id,sensor_code,metric_code,status) "
            "VALUES(%s,'CAL-SENSOR-HTTP',41206,'INACTIVE') RETURNING sensor_id",
            (gateway,),
        ).fetchone()[0]
        owner.execute("ALTER ROLE huahai_admin_login PASSWORD 'calibration-login-password'")
    admin_values = dict(parsed)
    admin_values["user"] = "huahai_admin_login"
    admin_values.pop("password", None)
    admin_dsn = psycopg.conninfo.make_conninfo(**admin_values)

    def connect_admin():
        return psycopg.connect(admin_dsn, password="calibration-login-password")

    repos = {}
    for name in users:
        repo = PostgresAdminRepository(connect_factory=connect_admin)
        session = _session(str(users[name]), name)
        repo.create_session(session)
        repo.resolve_session(session.token_hash, datetime.now(UTC))
        repos[name] = repo
    maker = repos["maker"]
    checker = repos["checker"]
    outsider = repos["outsider"]
    org = str(organizations[0])
    station = str(stations[0])
    now = datetime.now(UTC)
    assert maker.validate_contract()["calibration_write"] is True
    assert outsider.get_sensor(str(sensor)) is None
    raw_token = f"calibration-http-{uuid.uuid4().hex}"
    raw_csrf = f"calibration-csrf-{uuid.uuid4().hex}"
    app = create_admin_app(repository=maker)
    http_now = datetime.now(UTC)
    maker.create_session(
        AdminSession(
            session_id=str(uuid.uuid4()),
            family_id=str(uuid.uuid4()),
            user_id=str(users["maker"]),
            user_version=1,
            token_hash=token_hash(raw_token),
            csrf_hash=token_hash(raw_csrf),
            issued_at=http_now,
            last_seen_at=http_now,
            idle_expires_at=http_now + timedelta(seconds=app.state.admin_settings.session_idle_seconds),
            absolute_expires_at=http_now + timedelta(hours=8),
            auth_time=http_now,
            mfa_assurance=True,
        )
    )
    with TestClient(app, base_url="https://iot-admin.huahainongke.com") as client:
        client.cookies.set(SESSION_COOKIE, raw_token)
        http_response = client.post(
            "/api/iot/admin/v1/sensors/CAL-SENSOR-HTTP/calibrations",
            headers={
                "Origin": "https://iot-admin.huahainongke.com",
                "X-CSRF-Token": raw_csrf,
                "Idempotency-Key": "http-calibration-request",
            },
            json={
                "version_label": "HTTP-LAB-V1",
                "parameters": {"offset": 0},
                "calibrated_by": "field laboratory",
                "calibrated_at": (http_now - timedelta(hours=1)).isoformat(),
                "valid_from": (http_now - timedelta(minutes=30)).isoformat(),
                "due_at": (http_now + timedelta(days=30)).isoformat(),
                "source_type": "LAB",
                "calibration_purpose": "SENSOR_MEASUREMENT",
                "quality_status": "VERIFIED",
                "evidence_hash": "a" * 64,
            },
        )
        assert http_response.status_code == 201, http_response.text
        assert http_response.json()["data"]["action"] == "sensor.calibrate"
        assert http_response.json()["data"]["status"] == "DRAFT"
        http_request_id = http_response.json()["data"]["request_id"]
    assert http_sensor
    payloads = []
    for index in range(2):
        payloads.append(
            {
                "version_label": f"LAB-V{index + 1}",
                "parameters": {"offset": index},
                "calibrated_by": "field laboratory",
                "calibrated_at": now - timedelta(hours=1),
                "valid_from": now - timedelta(minutes=30),
                "due_at": now + timedelta(days=30),
                "source_type": "LAB",
                "calibration_purpose": "SENSOR_MEASUREMENT",
                "quality_status": "VERIFIED",
                "evidence_hash": f"{index + 1}" * 64,
            }
        )
    requests = []
    for index, payload in enumerate(payloads):
        created = maker.create_change_request(
            action="sensor.calibrate",
            object_type="sensor",
            object_id="CAL-SENSOR",
            base_version=1,
            payload=payload,
            expires_at=now + timedelta(hours=1),
            command=_command(str(users["maker"]), "sensor.calibrate", f"create-{index}", org, station),
        ).value
        submitted = maker.submit_change_request(
            created.request_id,
            actor_id=str(users["maker"]),
            at=datetime.now(UTC),
            command=_command(str(users["maker"]), "sensor.calibrate", f"submit-{index}", org, station),
        ).value
        with pytest.raises(MetadataRepositoryError):
            maker.review_change_request(
                created.request_id,
                reviewer_id=str(users["maker"]),
                decision="APPROVE",
                supplied_payload_hash=submitted.payload_hash,
                at=datetime.now(UTC),
                command=_command(str(users["maker"]), "sensor.calibrate", f"self-{index}", org, station),
            )
        with pytest.raises(MetadataRepositoryError) as wrong_hash:
            checker.review_change_request(
                created.request_id,
                reviewer_id=str(users["checker"]),
                decision="APPROVE",
                supplied_payload_hash="0" * 64,
                at=datetime.now(UTC),
                command=_command(str(users["checker"]), "sensor.calibrate", f"hash-{index}", org, station),
            )
        assert wrong_hash.value.reason_code == "CHANGE_REQUEST_HASH_MISMATCH"
        reviewed = checker.review_change_request(
            created.request_id,
            reviewer_id=str(users["checker"]),
            decision="APPROVE",
            supplied_payload_hash=submitted.payload_hash,
            at=datetime.now(UTC),
            command=_command(str(users["checker"]), "sensor.calibrate", f"review-{index}", org, station),
        ).value
        requests.append(reviewed)
    checker_repos = []
    session_hashes = []
    for index in range(2):
        repo = PostgresAdminRepository(connect_factory=connect_admin)
        session = _session(str(users["checker"]), f"concurrent-{index}")
        repo.create_session(session)
        checker_repos.append(repo)
        session_hashes.append(session.token_hash)

    def apply(index: int) -> str:
        try:
            checker_repos[index].resolve_session(session_hashes[index], datetime.now(UTC))
            request_value, calibration = (
                checker_repos[index]
                .apply_change_request(
                    requests[index].request_id,
                    actor_id=str(users["checker"]),
                    supplied_payload_hash=requests[index].payload_hash,
                    at=datetime.now(UTC),
                    expected_action=None,
                    expected_object_id=None,
                    command=_command(
                        str(users["checker"]), "sensor.calibrate", f"apply-{index}", org, station
                    ),
                )
                .value
            )
            return f"{request_value.status.value}:{calibration.calibration_id}"
        except MetadataRepositoryError as error:
            return error.reason_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(apply, (0, 1)))
    assert sum(value.startswith("APPLIED:") for value in results) == 1, results
    calibrations = maker.list_sensor_calibrations(str(sensor))
    assert len(calibrations) == 1 and calibrations[0].version_no == 1
    http_request = maker.get_change_request(http_request_id)
    assert http_request is not None
    http_request = maker.submit_change_request(
        http_request_id,
        actor_id=str(users["maker"]),
        at=datetime.now(UTC),
        command=_command(str(users["maker"]), "sensor.calibrate", "http-submit", org, station),
    ).value
    http_request = checker.review_change_request(
        http_request_id,
        reviewer_id=str(users["checker"]),
        decision="APPROVE",
        supplied_payload_hash=http_request.payload_hash,
        at=datetime.now(UTC),
        command=_command(str(users["checker"]), "sensor.calibrate", "http-review", org, station),
    ).value
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            "UPDATE iam.admin_mfa_credentials SET revoked_at=clock_timestamp() "
            "WHERE user_id=%s AND revoked_at IS NULL",
            (users["maker"],),
        )
    with pytest.raises(MetadataRepositoryError) as maker_revoked:
        checker.apply_change_request(
            http_request_id,
            actor_id=str(users["checker"]),
            supplied_payload_hash=http_request.payload_hash,
            at=datetime.now(UTC),
            expected_action=None,
            expected_object_id=None,
            command=_command(str(users["checker"]), "sensor.calibrate", "http-apply-revoked", org, station),
        )
    assert maker_revoked.value.reason_code == "CALIBRATION_ACTOR_AUTHORIZATION_CHANGED"
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at) "
            "VALUES(%s,%s,'calibration-restored',now())",
            (users["maker"], b"r" * 32),
        )
    checker.apply_change_request(
        http_request_id,
        actor_id=str(users["checker"]),
        supplied_payload_hash=http_request.payload_hash,
        at=datetime.now(UTC),
        expected_action=None,
        expected_object_id=None,
        command=_command(str(users["checker"]), "sensor.calibrate", "http-apply-restored", org, station),
    )
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        assert owner.execute("SELECT count(*) FROM iam.change_request_applications").fetchone()[0] == 2
        owner.execute(
            "INSERT INTO iot.gateway_credentials(gateway_id,version_no,credential_hash,"
            "hash_key_version,created_by) VALUES(%s,1,%s,'calibration-test',%s)",
            (gateway, "f" * 64, users["maker"]),
        )
        owner.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway,))
        owner.execute("UPDATE iot.sensors SET status='ACTIVE' WHERE sensor_id=%s", (sensor,))
        active_version = owner.execute(
            "SELECT version FROM iot.sensors WHERE sensor_id=%s", (sensor,)
        ).fetchone()[0]
    with pytest.raises(MetadataRepositoryError) as active_recalibration:
        maker.create_change_request(
            action="sensor.calibrate",
            object_type="sensor",
            object_id="CAL-SENSOR",
            base_version=active_version,
            payload={
                "version_label": "ACTIVE-INVALID",
                "parameters": {},
                "calibrated_by": "lab",
                "calibrated_at": now.isoformat(),
                "valid_from": now.isoformat(),
                "due_at": (now + timedelta(days=10)).isoformat(),
                "source_type": "LAB",
                "calibration_purpose": "SENSOR_MEASUREMENT",
                "quality_status": "VERIFIED",
                "evidence_hash": "9" * 64,
            },
            expires_at=now + timedelta(hours=1),
            command=_command(str(users["maker"]), "sensor.calibrate", "active-recalibration", org, station),
        )
    assert active_recalibration.value.reason_code == "CALIBRATION_SENSOR_STATE_CHANGED"
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute("UPDATE iot.sensors SET status='INACTIVE' WHERE sensor_id=%s", (sensor,))
        with pytest.raises(psycopg.Error):
            owner.execute("UPDATE iot.sensor_calibrations SET version_label='tampered'")
        with pytest.raises(psycopg.Error):
            owner.execute("DELETE FROM iot.sensor_calibration_candidates")
        owner.execute(
            "INSERT INTO iot.sensor_calibrations(sensor_id,version_no,version_label,parameters,"
            "calibrated_by,calibrated_at,valid_from,source_type,calibration_purpose,quality_status,"
            "evidence_hash) SELECT %s,value,'LEGACY-'||value,'{}','legacy',now(),now(),"
            "'LEGACY_IMPORT','SENSOR_MEASUREMENT','UNVERIFIED',"
            "encode(digest('legacy-'||value,'sha256'),'hex') "
            "FROM generate_series(2,206) value",
            (sensor,),
        )
    first = maker.page_sensor_calibrations(sensor_id=str(sensor), after="", limit=200)
    second = maker.page_sensor_calibrations(sensor_id=str(sensor), after=first.next_key or "", limit=200)
    assert len(first.items) == 200 and len(second.items) == 6 and first.next_key
    ids = [item.calibration_id for item in (*first.items, *second.items)]
    assert len(ids) == len(set(ids)) == 206
    dsn_file = tmp_path / "calibration.dsn"
    password_file = tmp_path / "calibration.password"
    totp_file = tmp_path / "calibration-totp.json"
    dsn_file.write_text(admin_dsn, encoding="utf-8")
    password_file.write_text("calibration-login-password", encoding="utf-8")
    totp_file.write_text('{"calibration-test":"fixture-envelope-key"}', encoding="utf-8")
    for path in (dsn_file, password_file, totp_file):
        path.chmod(0o600)
    monkeypatch.setenv("HUAI_ADMIN_REPOSITORY", "postgresql")
    monkeypatch.setenv("HUAI_ADMIN_POSTGRES_DSN_FILE", str(dsn_file))
    monkeypatch.setenv("HUAI_ADMIN_POSTGRES_PASSWORD_FILE", str(password_file))
    monkeypatch.setenv("HUAI_ADMIN_TOTP_KEYS_FILE", str(totp_file))
    production_app = create_production_admin_app()
    assert production_app.state.admin_capabilities["phase2.calibration_write"] is True
    disabled = {
        route.path for route in production_app.routes if "disabled-capability" in getattr(route, "tags", [])
    }
    assert "/api/iot/admin/v1/sensors/{sensor_code}/calibrations" not in disabled
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        before = {
            table: owner.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in (
                "iot.sensor_calibration_candidates",
                "iot.sensor_calibrations",
                "iam.change_request_applications",
                "iot.audit_logs",
            )
        }
        owner.execute(_sql(ROLLBACK))
        after = {table: owner.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in before}
        assert after == before
        owner.execute(_sql(CALIBRATION))
        assert (
            owner.execute(
                "SELECT status FROM iam.schema_migrations WHERE migration_key='012_admin_calibration_write'"
            ).fetchone()[0]
            == "APPLIED"
        )
