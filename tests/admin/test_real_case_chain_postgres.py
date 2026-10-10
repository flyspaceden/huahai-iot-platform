"""Run only against disposable local PG. Uses real RPC/RLS and durable channel tables."""

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

from huahai_iot_admin.models import AdminSession, SecurityAuditEvent
from huahai_iot_admin.metadata_repository import WriteCommand, MetadataRepositoryError
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.real_cases import PostgresCaseStore
from huahai_iot_admin.real_case_engine import assess
from huahai_iot_admin.security import hash_admin_password


@pytest.fixture
def chain():
    dsn = os.getenv("REAL_CASE_TEST_DSN")
    if not dsn:
        pytest.skip("Disposable REAL_CASE_TEST_DSN required")
    parsed = conninfo_to_dict(dsn)
    assert parsed["dbname"].startswith("huahai_real_cases_test_") and parsed.get("host") in (
        "127.0.0.1",
        "localhost",
    )
    now = datetime.now(UTC)
    with psycopg.connect(dsn, autocommit=True) as db:
        uid = db.execute(
            "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status,mfa_status) VALUES(%s,'Case manager',%s,'ACTIVE','ENROLLED') RETURNING user_id",
            ("case-" + uuid4().hex, hash_admin_password("test-case-password-only")),
        ).fetchone()[0]
        station, org, gateway, node = db.execute(
            "SELECT s.station_id,s.organization_id,g.gateway_id,g.node_id FROM iot.gateways g JOIN iot.stations s USING(station_id) LIMIT 1"
        ).fetchone()
        db.execute(
            "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE role_code='ORG_ADMIN'",
            (uid,),
        )
        db.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)", (uid, org)
        )
        batch = db.execute(
            "SELECT batch_id FROM iot.production_batches WHERE station_id=%s AND status='ACTIVE' LIMIT 1",
            (station,),
        ).fetchone()[0]
        point = db.execute(
            "INSERT INTO iot.measurement_points(station_id,name,created_by) VALUES(%s,%s,%s) RETURNING point_id",
            (station, "P-" + uuid4().hex, uid),
        ).fetchone()[0]
        channel = str(uuid4())
        asset = str(uuid4())
        payload = {
            "devices": [
                {
                    "enabled": True,
                    "asset_id": asset,
                    "point_id": str(point),
                    "channels": [
                        {"channel_id": channel, "channel_key": "do", "binding_revision": 1, "enabled": True}
                    ],
                    "template": {"outputs": [{"channel_key": "do", "metric_code": 41206, "unit": "mg/L"}]},
                }
            ]
        }
        for n in range(2):
            extra_point = db.execute(
                "INSERT INTO iot.measurement_points(station_id,name,created_by) VALUES(%s,%s,%s) RETURNING point_id",
                (station, "P-extra-" + uuid4().hex, uid),
            ).fetchone()[0]
            payload["devices"].append(
                {
                    "enabled": True,
                    "asset_id": str(uuid4()),
                    "point_id": str(extra_point),
                    "channels": [
                        {
                            "channel_id": str(uuid4()),
                            "channel_key": "do",
                            "binding_revision": 1,
                            "enabled": True,
                        }
                    ],
                    "template": {"outputs": [{"channel_key": "do", "metric_code": 41206, "unit": "mg/L"}]},
                }
            )
        raw = json.dumps(payload)
        digest = hashlib.sha256(raw.encode()).hexdigest()
        revision = db.execute(
            "SELECT coalesce(max(revision),0)+1 FROM iot.sensor_configuration_versions WHERE gateway_id=%s",
            (gateway,),
        ).fetchone()[0]
        db.execute(
            "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,canonical_payload,payload_hash,created_by) VALUES(%s,%s,%s,%s,%s,%s,%s)",
            (gateway, revision, node, station, raw, digest, uid),
        )
        db.execute(
            "INSERT INTO iot.sensor_configuration_state(gateway_id,desired_revision,reported_revision,reported_hash,sync_status) VALUES(%s,%s,%s,%s,'APPLIED') ON CONFLICT(gateway_id) DO UPDATE SET desired_revision=excluded.desired_revision,reported_revision=excluded.reported_revision,reported_hash=excluded.reported_hash,sync_status='APPLIED'",
            (gateway, revision, revision, digest),
        )
        db.execute("ALTER ROLE huahai_admin_login LOGIN PASSWORD 'case-test-only'")
        if not db.execute("SELECT 1 FROM pg_roles WHERE rolname='huahai_sensor_channel_login'").fetchone():
            db.execute(
                "CREATE ROLE huahai_sensor_channel_login LOGIN INHERIT PASSWORD 'worker-case-test-only'"
            )
        db.execute("GRANT huahai_worker TO huahai_sensor_channel_login")
    worker_login = make_conninfo(
        **{**parsed, "user": "huahai_sensor_channel_login", "password": "worker-case-test-only"}
    )
    login = make_conninfo(**{**parsed, "user": "huahai_admin_login", "password": "case-test-only"})
    repo = PostgresAdminRepository(connect_factory=lambda: psycopg.connect(login))
    token = uuid4().hex * 2
    repo.create_session(
        AdminSession(
            session_id=str(uuid4()),
            family_id=str(uuid4()),
            user_id=str(uid),
            user_version=1,
            token_hash=token,
            csrf_hash="c" * 64,
            issued_at=now,
            last_seen_at=now,
            idle_expires_at=now + timedelta(hours=1),
            absolute_expires_at=now + timedelta(hours=8),
            auth_time=now,
            mfa_assurance=True,
        )
    )
    repo.resolve_session(token, now)
    s = SimpleNamespace(station_id=str(station), organization_id=str(org))
    store = PostgresCaseStore(repo)

    def command(key):
        return WriteCommand(
            actor_id=str(uid),
            route_key="case-test|" + key,
            request_hash=hashlib.sha256(key.encode()).hexdigest(),
            idempotency_key_hash=hashlib.sha256(key.encode()).hexdigest(),
            audit_event=SecurityAuditEvent(
                event_id=uuid4().hex,
                trace_id=uuid4().hex,
                actor_hint=str(uid),
                action="case-test",
                target_hint=str(station),
                result="SUCCESS",
                reason_code="CASE_TEST",
                occurred_at=now,
                organization_id=str(org),
                station_id=str(station),
            ),
        )

    body = {
        "pond_id": str(uuid4()),
        "pond_name": "Actual pond " + uuid4().hex[:8],
        "batch_id": str(batch),
        "species_name": "草鱼",
        "scientific_name": "",
        "growth_stage": "成鱼",
        "confirmed_same_pond": True,
        "enabled": True,
        "channels": [{"gateway_id": str(gateway), "channel_id": channel}],
    }
    profile = str(uuid4())
    created = store.configure(s, profile, 0, body, command("configure-" + profile))
    # Advance only this test profile's effective time so continuous source rows can be tested without sleeping.
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(
            "UPDATE iot.pond_case_profiles SET effective_at=now()-interval '3 minutes' WHERE profile_id=%s",
            (profile,),
        )

    def insert(source="DEVICE", value=3.5):
        with psycopg.connect(dsn, autocommit=True) as db:
            base = db.execute("SELECT clock_timestamp()-interval '1 second'").fetchone()[0]
            for seconds in (60, 30, 0):
                t = base - timedelta(seconds=seconds)
                ms = int(t.timestamp() * 1000)
                frozen = {
                    "station_id": str(station),
                    "gateway_id": str(gateway),
                    "channel_id": channel,
                    "asset_id": asset,
                    "point_id": str(point),
                    "metric_code": 41206,
                    "unit": "mg/L",
                    "config_revision": revision,
                    "binding_revision": 1,
                    "source_type": source,
                    "value": value,
                    "quality": "SUSPECT",
                    "calibration_state": "UNVERIFIED",
                }
                db.execute(
                    "INSERT INTO iot.channel_ingest(gateway_id,station_id,message_id,payload_hash,canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) VALUES(%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',%s)",
                    (gateway, station, uuid4().hex, "a" * 64, Jsonb(frozen), uuid4().hex * 2, ms, ms, t),
                )

    yield dsn, worker_login, store, s, profile, created, body, command, insert, login


def test_real_durable_binding_to_case_and_demo_exclusion(chain):
    dsn, worker_login, store, s, id, created, body, command, insert, login = chain
    assert store.configure(s, id, 0, body, command("configure-" + id)) == created
    insert("TEST_GENERATOR")
    with psycopg.connect(worker_login, autocommit=True) as db:
        assert db.execute("SELECT service_rpc.pond_case_job(%s)", (id,)).fetchone()[0]["readings"] == []
    insert()
    with psycopg.connect(worker_login, autocommit=True) as db:
        job = db.execute("SELECT service_rpc.pond_case_job(%s)", (id,)).fetchone()[0]
        a = assess(job)
        assert a["case_kind"] == "ENVIRONMENT"
        assert db.execute(
            "SELECT service_rpc.pond_case_commit(%s,%s,%s,%s)", (id, 1, job["state_version"], Jsonb(a))
        ).fetchone()[0]
        assert not db.execute(
            "SELECT service_rpc.pond_case_commit(%s,%s,%s,%s)", (id, 1, job["state_version"], Jsonb(a))
        ).fetchone()[0]
    cases = store.cases(s)
    case = next(c for c in cases if c["profile_id"] == id)
    detail = store.cases(s, case["case_id"])
    assert detail["batch_id"] == body["batch_id"] and detail["source_type"] == "DEVICE"
    assert detail["latest_analysis"]["evidence_ids"]
    assert all(e["source_type"] == "DEVICE" for e in detail["latest_analysis"]["evidence"])
    assert not any(k in detail for k in ["diagnosis", "probability", "dose"])
    with psycopg.connect(login, autocommit=True) as db:
        assert db.execute("SELECT admin_rpc.real_case_contract_ready()").fetchone()[0] is True
        with pytest.raises(psycopg.Error):
            db.execute("SELECT * FROM iot.pond_disease_cases")
        with pytest.raises(psycopg.Error):
            db.execute("SELECT service_rpc.pond_case_job(%s)", (id,))
    with pytest.raises(MetadataRepositoryError):
        store.cases(s, str(uuid4()))
    with pytest.raises(MetadataRepositoryError):
        store.configure(s, str(uuid4()), 0, body, command("overlap"))
    noted = store.note(
        s,
        case["case_id"],
        case["version"],
        {"action": "ACKNOWLEDGE", "note": "现场复核处理中"},
        command("note-" + id),
    )
    assert noted["status"] == "ACKNOWLEDGED"
    assert (
        store.note(
            s,
            case["case_id"],
            case["version"],
            {"action": "ACKNOWLEDGE", "note": "现场复核处理中"},
            command("note-" + id),
        )
        == noted
    )


def test_binding_version_changes_discard_old_evaluation_and_test_batches(chain):
    dsn, worker_login, store, s, id, _, body, command, insert, _ = chain
    insert()
    with psycopg.connect(worker_login, autocommit=True) as db:
        old = db.execute("SELECT service_rpc.pond_case_job(%s)", (id,)).fetchone()[0]
    store.configure(s, id, 1, {**body, "enabled": False}, command("disable-" + id))
    with psycopg.connect(dsn, autocommit=True) as db:
        assert not db.execute(
            "SELECT service_rpc.pond_case_commit(%s,%s,%s,%s)",
            (id, 1, old["state_version"], Jsonb(assess(old))),
        ).fetchone()[0]
        db.execute(
            "UPDATE iot.production_batches SET traceability='{"
            + '"source_type":"TEST_GENERATOR","not_field_batch":true'
            + "}' WHERE batch_id=%s",
            (body["batch_id"],),
        )
    try:
        with pytest.raises(MetadataRepositoryError):
            store.configure(s, str(uuid4()), 0, {**body, "enabled": True}, command("test-batch"))
    finally:
        with psycopg.connect(dsn, autocommit=True) as db:
            db.execute(
                "UPDATE iot.production_batches SET traceability='{}' WHERE batch_id=%s", (body["batch_id"],)
            )


def test_worker_rejects_fake_or_missing_environment_evidence(chain):
    from copy import deepcopy

    _, worker, _, _, id, _, _, _, insert, _ = chain
    insert()
    with psycopg.connect(worker, autocommit=True) as db:
        job = db.execute("SELECT service_rpc.pond_case_job(%s)", (id,)).fetchone()[0]
        a = assess(job)
        for change in ("empty", "id", "point", "demo", "finding"):
            fake = deepcopy(a)
            if change == "empty":
                fake["evidence"] = []
                fake["evidence_ids"] = []
            if change == "id":
                fake["evidence_ids"] = [str(uuid4())]
            if change == "point":
                fake["evidence"][0]["point_id"] = str(uuid4())
            if change == "demo":
                fake["evidence"][0]["source_type"] = "TEST_GENERATOR"
            if change == "finding":
                fake["findings"][0]["evidence_ids"] = [str(uuid4())]
            with pytest.raises(psycopg.Error):
                db.execute(
                    "SELECT service_rpc.pond_case_commit(%s,%s,%s,%s)",
                    (id, 1, job["state_version"], Jsonb(fake)),
                )
        with pytest.raises(psycopg.Error):
            db.execute("SELECT * FROM iot.pond_disease_cases")
        assert db.execute(
            "SELECT service_rpc.pond_case_commit(%s,%s,%s,%s)", (id, 1, job["state_version"], Jsonb(a))
        ).fetchone()[0]


def test_one_batch_many_ponds_and_parallel_batches_via_real_public_rpc(chain):
    from huahai_iot_admin.models import BatchStatus

    dsn, worker, store, s, id, _, body, command, _, _ = chain
    channels = store.profiles(s)["channels"]
    extra = [c for c in channels if c["channel_id"] != body["channels"][0]["channel_id"]]
    with psycopg.connect(dsn, autocommit=True) as db:
        sensor = db.execute(
            "SELECT sensor.sensor_id FROM iot.sensors sensor JOIN iot.gateways g USING(gateway_id) WHERE g.station_id=%s AND sensor.metric_code/100 IN(422,423,424) LIMIT 1",
            (s.station_id,),
        ).fetchone()[0]
        actor = store.profiles(s)["profiles"][0]["created_by"]
        reviewer = db.execute(
            "SELECT user_id FROM iam.admin_users WHERE user_id<>%s LIMIT 1", (actor,)
        ).fetchone()[0]
        request = db.execute(
            "INSERT INTO iam.change_requests(action,object_type,object_id,organization_id,station_id,payload,payload_hash,scope_hash,evidence_hash,approval_policy,expires_at,created_by,intended_applier_id) VALUES('sensor.calibrate','sensor',%s,%s,%s,'{}',%s,%s,%s,'{\"required_approvals\":1}',now()+interval '1 day',%s,%s) RETURNING request_id",
            (str(sensor), s.organization_id, s.station_id, "a" * 64, "a" * 64, "a" * 64, actor, reviewer),
        ).fetchone()[0]
        db.execute(
            "INSERT INTO iot.sensor_calibrations(sensor_id,version_no,version_label,parameters,calibrated_by,calibrated_at,valid_from,due_at,source_type,quality_status,evidence_hash,change_request_id) SELECT %s,coalesce(max(version_no),0)+1,%s,'{}','test fixture only',now(),now(),now()+interval '1 day','MANUAL','VERIFIED',%s,%s FROM iot.sensor_calibrations WHERE sensor_id=%s",
            (sensor, "fixture-" + uuid4().hex, "a" * 64, request, sensor),
        )
        db.execute("UPDATE iot.sensors SET status='ACTIVE' WHERE sensor_id=%s", (sensor,))
    newbatch = store.repo.create_batch(
        station_id=s.station_id,
        batch_code="actual-" + uuid4().hex,
        commodity="草鱼",
        planned_started_at=None,
        command=command("new-batch"),
    )
    # Legacy fixtures include stock-scoped V1 probes: refusal protects their current collection.
    with pytest.raises(MetadataRepositoryError, match="database rejected") as blocked:
        store.repo.transition_batch(
            newbatch.value.batch_id,
            expected_version=newbatch.value.version,
            target_status=BatchStatus.ACTIVE,
            command=command("protect-v1"),
        )
    assert blocked.value.reason_code == "BATCH_SCOPED_DEVICE_BINDING_REQUIRED"
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(
            "UPDATE iot.sensors SET status='INACTIVE' WHERE gateway_id IN(SELECT gateway_id FROM iot.gateways WHERE station_id=%s) AND metric_code/100 IN(422,423,424)",
            (s.station_id,),
        )
    active = store.repo.transition_batch(
        newbatch.value.batch_id,
        expected_version=newbatch.value.version,
        target_status=BatchStatus.ACTIVE,
        command=command("activate-batch"),
    )
    assert active.value.status == BatchStatus.ACTIVE
    for n, batch in enumerate((body["batch_id"], active.value.batch_id)):
        store.configure(
            s,
            str(uuid4()),
            0,
            {
                **body,
                "pond_id": str(uuid4()),
                "pond_name": "another actual " + uuid4().hex,
                "batch_id": batch,
                "channels": [{"gateway_id": extra[n]["gateway_id"], "channel_id": extra[n]["channel_id"]}],
            },
            command("pond-" + str(n)),
        )
    values = store.profiles(s)
    assert len([p for p in values["profiles"] if p["batch_id"] == body["batch_id"] and p["enabled"]]) >= 2
    assert {body["batch_id"], active.value.batch_id} <= {b["batch_id"] for b in values["batches"]}
    paused = store.pause(s, id, 1, command("pause-broken"))
    assert not paused["enabled"] and paused["version"] == 2
    with psycopg.connect(worker, autocommit=True) as db:
        assert id not in db.execute("SELECT service_rpc.pond_case_jobs(NULL)").fetchone()[0]


def test_production_factory_with_real_case_flag_and_low_privilege_login(chain, tmp_path, monkeypatch):
    from huahai_iot import vision_provider
    from huahai_iot_admin.production import create_production_admin_app

    dsn, _, _, _, _, _, _, _, _, _ = chain
    parsed = conninfo_to_dict(dsn)
    parsed.update(user="huahai_admin_login")
    parsed.pop("password", None)

    def protected(name, value):
        p = tmp_path / name
        p.write_text(value)
        p.chmod(0o600)
        return str(p)

    monkeypatch.setenv("HUAI_ADMIN_REPOSITORY", "postgresql")
    monkeypatch.setenv("HUAI_ADMIN_POSTGRES_DSN_FILE", protected("postgres.dsn", make_conninfo(**parsed)))
    monkeypatch.setenv("HUAI_ADMIN_POSTGRES_PASSWORD_FILE", protected("postgres.password", "case-test-only"))
    monkeypatch.setenv(
        "HUAI_ADMIN_TOTP_KEYS_FILE", protected("totp.keys", json.dumps({"test": "fixture-key"}))
    )
    monkeypatch.setenv("HUAI_REAL_CASES_ENABLED", "true")
    for flag in (
        "HUAI_SENSOR_CONFIG_ENABLED",
        "HUAI_SENSOR_DIAGNOSTIC_ENABLED",
        "HUAI_SENSOR_ADDRESS_ENABLED",
        "HUAI_SCREENS_ENABLED",
        "HUAI_DISEASE_DEMO_ENABLED",
        "HUAI_GATEWAY_ONBOARDING_ENABLED",
    ):
        monkeypatch.setenv(flag, "false")
    for env in ("HUAI_ADMIN_READ_PROXY_URL", "HUAI_ADMIN_READ_PROXY_TOKEN_FILE", "HUAHAI_PHONE_CONFIG_FILE"):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setattr(vision_provider, "build_vision_provider_from_env", lambda: None)
    # Minimal isolated fixture has no legacy demo migration. Its existing partial-install
    # probe cannot run without iot USAGE; keep that unrelated probe out of this startup test.
    monkeypatch.setattr(PostgresAdminRepository, "disease_demo_available", lambda self: False)
    app = create_production_admin_app()
    assert app.state.admin_settings.real_cases_enabled
    assert "/api/iot/admin/v1/real-cases" in app.openapi()["paths"]
