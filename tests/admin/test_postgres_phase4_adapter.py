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

from huahai_iot.advice import AdviceStatus
from huahai_iot.feeding import FeedingPlanStatus
from huahai_iot_admin.api import SESSION_COOKIE, create_admin_app
from huahai_iot_admin.metadata_repository import MetadataRepositoryError, WriteCommand
from huahai_iot_admin.models import AdminSession, SecurityAuditEvent
from huahai_iot_admin.postgres_repository import PostgresPhase4Repository
from huahai_iot_admin.production import create_production_admin_app
from huahai_iot_admin.security import hash_admin_password, token_hash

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
PHASE4 = (ROOT / "sql/postgresql/migrations/007_admin_phase4_rpc.sql").read_text(
    encoding="utf-8"
)
# Current authentication requires 015 and its exact predecessor chain.
CURRENT_AUTH_MIGRATIONS = tuple(
    path.read_text(encoding="utf-8")
    for path in sorted((ROOT / "sql/postgresql/migrations").glob("*.sql"))
    if 8 <= int(path.name[:3]) <= 15 and not path.name.endswith("_rollback.sql")
)
ROLLBACK = (
    ROOT / "sql/postgresql/migrations/007_admin_phase4_rpc_rollback.sql"
).read_text(encoding="utf-8")
INGEST_VISIBILITY = (
    ROOT / "sql/postgresql/migrations/020_admin_advice_ingest_visibility.sql"
).read_text(encoding="utf-8")
INGEST_VISIBILITY_ROLLBACK = (
    ROOT / "sql/postgresql/migrations/020_admin_advice_ingest_visibility_rollback.sql"
).read_text(encoding="utf-8")


def _without_psql_meta(sql: str) -> str:
    return "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("\\"))


def test_advice_ingest_visibility_is_only_a_scoped_read_policy() -> None:
    assert 'FOR SELECT TO huahai_admin_rpc_owner' in INGEST_VISIBILITY
    assert 'gateway_id IS NOT NULL AND iam.capability_allows_gateway(gateway_id)' in INGEST_VISIBILITY
    assert 'GRANT ' not in INGEST_VISIBILITY
    assert '019_' not in INGEST_VISIBILITY
    assert 'DROP POLICY IF EXISTS admin_advice_ingest_trigger_scope' in INGEST_VISIBILITY_ROLLBACK
    assert 'DROP TABLE' not in INGEST_VISIBILITY_ROLLBACK


def test_phase4_migration_is_draft_only_and_rollback_preserves_evidence() -> None:
    assert PHASE4.rstrip().endswith("COMMIT;")
    assert "006_admin_phase3_rpc:v2:2026-09-02-http-checker-alignment" in PHASE4
    assert "007_admin_phase4_rpc:v3:2026-09-02-credential-and-keyset-pagination" in PHASE4
    assert PHASE4.count("FORCE ROW LEVEL SECURITY") >= 9
    assert "feeding_policy_registry" in PHASE4
    assert "pg_backend_pid()" in ADAPTER and "txid_current()" in ADAPTER
    assert "PENDING_NOT_DISPATCHED" in PHASE4 and "'PENDING'" in PHASE4
    assert "command_draft_only',true" in PHASE4
    assert "dispatch_rpc_present" in PHASE4
    assert "receipt_rpc_present" in PHASE4
    assert "emergency_rpc_present" in PHASE4
    assert "consume_applied_change_request" in PHASE4
    assert "iot.observation_has_blocking_correction" in PHASE4
    assert "FEEDING_SIX_EVIDENCE_CLASSES_REQUIRED" in PHASE4
    assert "require_current_gateway_authentication" in PHASE4
    assert "credential.valid_from<=transaction_timestamp()" in PHASE4
    assert "transaction_timestamp()<credential.valid_until" in PHASE4
    assert "credential_purpose='GATEWAY_AUTHENTICATION'" in PHASE4
    assert "FOR UPDATE OF gateway,credential" in PHASE4
    for function in (
        "page_phase4_advices",
        "page_feeding_plans",
        "page_feeding_ledgers",
        "page_feeding_commands",
        "page_feeding_safety_locks",
    ):
        assert function in PHASE4
    assert "least(greatest(coalesce(requested_limit,50),1),200)+1" in PHASE4
    assert "list_phase4_advices()" not in PHASE4
    assert "REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA admin_rpc FROM PUBLIC" in PHASE4
    for owner in (
        "huahai_schema_owner",
        "huahai_admin_rpc_owner",
        "huahai_admin_data_rpc_owner",
    ):
        assert f"ALTER DEFAULT PRIVILEGES FOR ROLE {owner}" in PHASE4

    assert "ALTER ROLE huahai_admin_login NOLOGIN" in ROLLBACK
    assert "ROLLED_BACK_PRESERVED" in ROLLBACK
    assert "evidence_preserved',true" in ROLLBACK
    assert not re.search(r"\b(DROP\s+TABLE|DROP\s+SCHEMA|TRUNCATE|DELETE\s+FROM)\b", ROLLBACK, re.I)


def test_repository_composes_phase4_without_memory_or_dispatch_fallback() -> None:
    repository = PostgresPhase4Repository(
        connect_factory=lambda: (_ for _ in ()).throw(AssertionError())
    )
    assert repository.capabilities["phase4"] is True
    assert repository.capabilities["phase4.command_draft_only"] is True
    assert repository.capabilities["phase4.dispatch"] is False
    assert repository.capabilities["phase4.receipt"] is False
    assert repository.capabilities["phase4.emergency_stop"] is False
    assert repository.capabilities["phase5"] is False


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


def _command(actor_id: str, action: str, organization_id: str, station_id: str, nonce: str):
    now = datetime.now(UTC)
    return WriteCommand(
        actor_id=actor_id,
        route_key=f"{action}|phase4-integration",
        request_hash=hashlib.sha256(f"request:{nonce}".encode()).hexdigest(),
        idempotency_key_hash=hashlib.sha256(f"key:{nonce}".encode()).hexdigest(),
        audit_event=SecurityAuditEvent(
            event_id=uuid.uuid4().hex,
            trace_id=uuid.uuid4().hex,
            actor_hint=actor_id,
            action=action,
            target_hint="phase4-integration",
            result="SUCCESS",
            reason_code="PHASE4_INTEGRATION_SUCCESS",
            occurred_at=now,
            organization_id=organization_id,
            station_id=station_id,
            remote_address="127.0.0.1",
        ),
    )


def test_postgres_16_phase4_real_evidence_concurrency_rls_and_preserving_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner_dsn = os.getenv("HUAI_ADMIN_PG_PHASE4_TEST_DSN")
    if not owner_dsn:
        pytest.skip("set HUAI_ADMIN_PG_PHASE4_TEST_DSN to an isolated empty database")
    psycopg = pytest.importorskip("psycopg")
    parsed = psycopg.conninfo.conninfo_to_dict(owner_dsn)
    database = parsed.get("dbname") or parsed.get("database")
    if not database or not database.startswith("huahai_admin_adapter_test_"):
        pytest.fail("integration database name must start with huahai_admin_adapter_test_")

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        if owner.execute("SELECT to_regnamespace('iot')").fetchone()[0] is not None:
            pytest.fail("integration database must start without the iot schema")
        for sql in (BASE, FOUNDATION, ADAPTER, PHASE3, PHASE4, PHASE4):
            owner.execute(_without_psql_meta(sql))
        for sql in CURRENT_AUTH_MIGRATIONS:
            owner.execute(_without_psql_meta(sql))
        owner.execute(_without_psql_meta(INGEST_VISIBILITY))
        owner.execute(_without_psql_meta(INGEST_VISIBILITY))

        password_hash = hash_admin_password("phase4-integration-password-1!")
        users: dict[str, object] = {}
        for name, role, mfa in (
            ("analyst", "AI_ANALYST", False),
            ("reviewer", "REVIEWER", True),
            ("control", "CONTROL_OPERATOR", True),
            ("control-checker", "CONTROL_OPERATOR", True),
            ("outsider", "VIEWER", False),
        ):
            user_id = owner.execute(
                """
                INSERT INTO iam.admin_users(login_name,display_name,password_hash,status,mfa_status)
                VALUES(%s,%s,%s,'ACTIVE',%s) RETURNING user_id
                """,
                (name, name, password_hash, "ENROLLED" if mfa else "NOT_ENROLLED"),
            ).fetchone()[0]
            owner.execute(
                "INSERT INTO iam.user_roles(user_id,role_id) "
                "SELECT %s,role_id FROM iam.roles WHERE role_code=%s",
                (user_id, role),
            )
            if mfa:
                    owner.execute(
                        "INSERT INTO iam.admin_mfa_credentials("
                        "user_id,secret_ciphertext,key_version,confirmed_at) "
                        "VALUES(%s,public.pgp_sym_encrypt(%s,%s),'phase4-test',now())",
                        (user_id, "JBSWY3DPEHPK3PXP", "fixture-envelope-key"),
                    )
            users[name] = user_id

        organizations: list[object] = []
        stations: list[object] = []
        for index in (1, 2):
            organization_id = owner.execute(
                "INSERT INTO iot.organizations(name,status) VALUES(%s,'INACTIVE') RETURNING organization_id",
                (f"phase4-org-{index}",),
            ).fetchone()[0]
            owner.execute(
                "UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s",
                (organization_id,),
            )
            station_id = owner.execute(
                """
                INSERT INTO iot.stations(
                  organization_id,station_code,name,station_type,status,source_type
                ) VALUES(%s,%s,%s,'AQUACULTURE','INACTIVE','ADMIN_MANAGED')
                RETURNING station_id
                """,
                (organization_id, f"P4-{index}", f"phase4 station {index}"),
            ).fetchone()[0]
            owner.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station_id,))
            organizations.append(organization_id)
            stations.append(station_id)

        for name in ("analyst", "reviewer", "control", "control-checker"):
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
            """
            INSERT INTO iot.gateways(station_id,gateway_code,node_id,serial_no,auth_status)
            VALUES(%s,'P4-GW','P4-ED1','P4-SERIAL','PENDING') RETURNING gateway_id
            """,
            (stations[0],),
        ).fetchone()[0]
        gateway_credential_id, _gateway_credential_valid_from = owner.execute(
            """
            INSERT INTO iot.gateway_credentials(
              gateway_id,version_no,credential_hash,hash_key_version,valid_from,valid_until,created_by
            ) VALUES(%s,1,%s,'test',now()-interval '1 day',now()+interval '30 days',%s)
            RETURNING credential_id,valid_from
            """,
            (gateway_id, "1" * 64, users["reviewer"]),
        ).fetchone()
        owner.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway_id,))
        batch_id = owner.execute(
            """
            INSERT INTO iot.production_batches(
              station_id,batch_code,species,growth_stage,start_date,status
            ) VALUES(%s,'P4-BATCH','bass','GROW',current_date,'PLANNED') RETURNING batch_id
            """,
            (stations[0],),
        ).fetchone()[0]
        owner.execute("UPDATE iot.production_batches SET status='ACTIVE' WHERE batch_id=%s", (batch_id,))

        event_ids: list[object] = []
        observations = (
            (42403, "100", "DEVICE"),
            (42404, "1", "DEVICE"),
            (42402, "90", "MANUAL"),
            (41202, "7", "DEVICE"),
            (41206, "6", "DEVICE"),
            (41207, "0.1", "DEVICE"),
            (41208, "0.05", "DEVICE"),
            (41101, "25", "MANUAL"),
        )
        for index, (code, value, source_type) in enumerate(observations, 1):
            if source_type == "DEVICE":
                sensor_id = owner.execute(
                    "INSERT INTO iot.sensors(gateway_id,sensor_code,metric_code,status) "
                    "VALUES(%s,%s,%s,'INACTIVE') RETURNING sensor_id",
                    (gateway_id, f"P4-S-{code}", code),
                ).fetchone()[0]
                owner.execute("SET session_replication_role='replica'")
                owner.execute(
                    """
                    INSERT INTO iot.sensor_calibrations(
                      sensor_id,version_no,version_label,parameters,calibrated_by,calibrated_at,
                      valid_from,due_at,source_type,calibration_purpose,quality_status,evidence_hash,created_by
                    ) VALUES(%s,1,%s,'{}','fixture',now()-interval '1 day',now()-interval '1 day',
                      now()+interval '30 days','LAB','SENSOR_MEASUREMENT','VERIFIED',%s,%s)
                    """,
                    (sensor_id, f"sensor-{code}-v1", f"{index:x}" * 64, users["reviewer"]),
                )
                owner.execute("SET session_replication_role='origin'")
                owner.execute("UPDATE iot.sensors SET status='ACTIVE' WHERE sensor_id=%s", (sensor_id,))
            message_id = owner.execute(
                """
                INSERT INTO iot.ingest_messages(
                  trace_id,fingerprint,observation_key,gateway_id,node_id,metric_code,
                  source_type,quality,time_source,raw_json,status
                ) VALUES(gen_random_uuid(),%s,%s,%s,'P4-ED1',%s,%s,'GOOD',
                  'SERVER_RECEIVE','{}','PROCESSED') RETURNING message_id
                """,
                (f"{index + 1:x}" * 64, f"{index + 2:x}" * 64, gateway_id, code, source_type),
            ).fetchone()[0]
            event_ids.append(
                owner.execute(
                    """
                    INSERT INTO iot.observation_events(
                      ingest_message_id,station_id,batch_id,metric_code,value_text,observed_at,
                      source_type,quality,time_source
                    ) VALUES(%s,%s,%s,%s,%s,now()-interval '1 minute',%s,'GOOD','SERVER_RECEIVE')
                    RETURNING event_id
                    """,
                    (message_id, stations[0], batch_id, code, value, source_type),
                ).fetchone()[0]
            )

        invalid_event_ids: dict[str, object] = {}
        for name, source_type, quality, observed_expression in (
                ("test", "TEST_GENERATOR", "GOOD", "now()-interval '1 minute'"),
                ("bad", "MANUAL", "BAD", "now()-interval '1 minute'"),
                ("stale", "MANUAL", "GOOD", "now()-interval '25 hours'"),
                ("future", "MANUAL", "GOOD", "now()+interval '2 hours'"),
            ):
            message_id = owner.execute(
                """
                INSERT INTO iot.ingest_messages(
                  trace_id,fingerprint,observation_key,gateway_id,node_id,metric_code,
                  source_type,quality,time_source,raw_json,status
                ) VALUES(gen_random_uuid(),%s,%s,%s,'P4-ED1',42402,%s,%s,
                  'SERVER_RECEIVE','{}','PROCESSED') RETURNING message_id
                """,
                (
                    hashlib.sha256(f"invalid-fingerprint-{name}".encode()).hexdigest(),
                    hashlib.sha256(f"invalid-key-{name}".encode()).hexdigest(),
                    gateway_id,
                    source_type,
                    quality,
                ),
            ).fetchone()[0]
            invalid_event_ids[name] = owner.execute(
                f"""
                INSERT INTO iot.observation_events(
                  ingest_message_id,station_id,batch_id,metric_code,value_text,observed_at,
                  source_type,quality,time_source
                ) VALUES(%s,%s,%s,42402,'90',{observed_expression},%s,%s,'SERVER_RECEIVE')
                RETURNING event_id
                """,
                (message_id, stations[0], batch_id, source_type, quality),
            ).fetchone()[0]

        no_cal_gateway = owner.execute(
            """
            INSERT INTO iot.gateways(station_id,gateway_code,node_id,serial_no,auth_status)
            VALUES(%s,'P4-NOCAL-GW','P4-NOCAL','P4-NOCAL-SERIAL','PENDING') RETURNING gateway_id
            """,
            (stations[0],),
        ).fetchone()[0]
        owner.execute(
            """
            INSERT INTO iot.gateway_credentials(
              gateway_id,version_no,credential_hash,hash_key_version,valid_from,valid_until,created_by
            ) VALUES(%s,1,%s,'test',now()-interval '1 day',now()+interval '30 days',%s)
            """,
            (no_cal_gateway, "9" * 64, users["reviewer"]),
        )
        owner.execute(
            "UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (no_cal_gateway,)
        )
        no_cal_message = owner.execute(
            """
            INSERT INTO iot.ingest_messages(
              trace_id,fingerprint,observation_key,gateway_id,node_id,metric_code,
              source_type,quality,time_source,raw_json,status
            ) VALUES(gen_random_uuid(),%s,%s,%s,'P4-NOCAL',42403,'DEVICE','GOOD',
              'SERVER_RECEIVE','{}','PROCESSED') RETURNING message_id
            """,
            ("a" * 64, "b" * 64, no_cal_gateway),
        ).fetchone()[0]
        invalid_event_ids["no-calibration"] = owner.execute(
            """
            INSERT INTO iot.observation_events(
              ingest_message_id,station_id,batch_id,metric_code,value_text,observed_at,
              source_type,quality,time_source
            ) VALUES(%s,%s,%s,42403,'100',now()-interval '1 minute','DEVICE','GOOD',
              'SERVER_RECEIVE') RETURNING event_id
            """,
            (no_cal_message, stations[0], batch_id),
        ).fetchone()[0]

        def credential_gateway(
            code: str, node: str, hash_char: str, valid_from_sql: str, valid_until_sql: str
        ) -> tuple[object, object, datetime]:
            target_gateway = owner.execute(
                "INSERT INTO iot.gateways(station_id,gateway_code,node_id,serial_no,auth_status) "
                "VALUES(%s,%s,%s,%s,'PENDING') RETURNING gateway_id",
                (stations[0], code, node, f"{code}-SERIAL"),
            ).fetchone()[0]
            target_credential, target_expiry = owner.execute(
                f"""
                INSERT INTO iot.gateway_credentials(
                  gateway_id,version_no,credential_hash,hash_key_version,
                  valid_from,valid_until,created_by
                ) VALUES(%s,1,%s,'test',{valid_from_sql},{valid_until_sql},%s)
                RETURNING credential_id,valid_until
                """,
                (target_gateway, hash_char * 64, users["reviewer"]),
            ).fetchone()
            return target_gateway, target_credential, target_expiry

        expiring_gateway, _expiring_credential, expiring_at = credential_gateway(
            "P4-EXPIRING", "P4-EXPIRING-NODE", "4",
            "transaction_timestamp()-interval '1 minute'",
            "transaction_timestamp()+interval '20 seconds'",
        )
        owner.execute(
            "UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s",
            (expiring_gateway,),
        )
        revoked_gateway, revoked_credential, _ = credential_gateway(
            "P4-REVOKE", "P4-REVOKE-NODE", "5",
            "transaction_timestamp()-interval '1 minute'",
            "transaction_timestamp()+interval '1 day'",
        )
        owner.execute(
            "UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s",
            (revoked_gateway,),
        )
        future_gateway, _future_credential, _ = credential_gateway(
            "P4-FUTURE", "P4-FUTURE-NODE", "6",
            "transaction_timestamp()+interval '1 hour'",
            "transaction_timestamp()+interval '2 hours'",
        )
        owner.execute("SET session_replication_role='replica'")
        owner.execute(
            "UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s",
            (future_gateway,),
        )
        owner.execute("SET session_replication_role='origin'")

        feeder_sensor = owner.execute(
            "INSERT INTO iot.sensors(gateway_id,sensor_code,metric_code,status) "
            "VALUES(%s,'P4-FEEDER',42410,'INACTIVE') RETURNING sensor_id",
            (gateway_id,),
        ).fetchone()[0]
        owner.execute("SET session_replication_role='replica'")
        feeder_calibration = owner.execute(
            """
            INSERT INTO iot.sensor_calibrations(
              sensor_id,version_no,version_label,parameters,calibrated_by,calibrated_at,
              valid_from,due_at,source_type,calibration_purpose,quality_status,evidence_hash,created_by
            ) VALUES(%s,1,'feeder-v1','{"kg_per_second":0.1}','fixture',now()-interval '1 day',
              now()-interval '1 day',now()+interval '30 days','LAB','FEEDER_DURATION_TO_KG',
              'VERIFIED',%s,%s) RETURNING calibration_id
            """,
            (feeder_sensor, "f" * 64, users["reviewer"]),
        ).fetchone()[0]
        owner.execute("SET session_replication_role='origin'")
        owner.execute(
            """
            INSERT INTO iot.feeding_policy_registry(
              species,growth_stage,policy_version,base_feed_rate,approved_by,
              source_ref,evidence_hash,valid_from,status
            ) VALUES('bass','GROW','policy-v1',0.04,%s,'approved fixture policy',%s,
              now()-interval '1 day','ACTIVE')
            """,
            (users["reviewer"], "e" * 64),
        )

        advice_id = f"adv-p4-{uuid.uuid4().hex}"
        owner.execute(
            """
            INSERT INTO iot.decision_advice(
              advice_id,station_id,batch_id,advice_type,severity,title,content,confidence,
              rule_version,snapshot_hash,generated_by,generated_by_user_id,
              valid_from,valid_until,generated_at
            ) VALUES(%s,%s,%s,'WATER_QUALITY','INFO','safe','evidence backed',1,
              'rule-v1',%s,%s,%s,now()-interval '2 minutes',now()+interval '1 hour',
              now()-interval '2 minutes')
            """,
            (advice_id, stations[0], batch_id, "d" * 64, str(users["analyst"]), users["analyst"]),
        )
        owner.execute(
            """
            INSERT INTO iot.decision_evidence_items(
              advice_id,evidence_type,ingest_message_id,observation_event_id,source_type,
              quality,observed_at,snapshot_hash,generated_by,created_by
            ) SELECT %s,'OBSERVATION',ingest_message_id,event_id,source_type,quality,
              observed_at,%s,'fixture',%s FROM iot.observation_events WHERE event_id=%s
            """,
            (advice_id, "c" * 64, users["analyst"], event_ids[4]),
        )
        owner.execute("ALTER ROLE huahai_admin_login PASSWORD 'phase4-login-password'")

    admin_values = dict(parsed)
    admin_values["user"] = "huahai_admin_login"
    admin_values.pop("password", None)
    admin_dsn = psycopg.conninfo.make_conninfo(**admin_values)

    def connect_admin():
        return psycopg.connect(admin_dsn, password="phase4-login-password")

    repositories: dict[str, PostgresPhase4Repository] = {}
    session_tokens: dict[str, str] = {}
    for index, (name, mfa) in enumerate(
        (("analyst", False), ("reviewer", True), ("control", True),
         ("control-checker", True), ("outsider", False)),
        1,
    ):
        repository = PostgresPhase4Repository(connect_factory=connect_admin)
        session = _session(str(users[name]), index, mfa=mfa)
        repository.create_session(session)
        repository.resolve_session(session.token_hash, datetime.now(UTC))
        repositories[name] = repository
        session_tokens[name] = session.token_hash

    org_id, station_id = str(organizations[0]), str(stations[0])
    analyst = repositories["analyst"]
    reviewer = repositories["reviewer"]
    control = repositories["control"]
    outsider = repositories["outsider"]

    # Simulate the existing SECURITY DEFINER guard's role after the real
    # authorize_request handshake. Only this isolated owner connection can
    # switch identities; the login itself must retain no direct table access.
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        policy = owner.execute(
            "SELECT cmd,roles,qual,with_check FROM pg_policies WHERE schemaname='iot' "
            "AND tablename='ingest_messages' AND policyname='admin_advice_ingest_trigger_scope'"
        ).fetchone()
        assert policy[0] == 'SELECT' and policy[1] == ['huahai_admin_rpc_owner']
        assert 'capability_allows_gateway(gateway_id)' in policy[2] and policy[3] is None
        assert not owner.execute(
            "SELECT has_table_privilege('huahai_admin_login','iot.ingest_messages',"
            "'SELECT,INSERT,UPDATE,DELETE')"
        ).fetchone()[0]
        allowed_message = owner.execute(
            "SELECT ingest_message_id FROM iot.observation_events WHERE event_id=%s", (event_ids[4],)
        ).fetchone()[0]
        peer_station = owner.execute(
            "INSERT INTO iot.stations(organization_id,station_code,name,station_type) "
            "VALUES(%s,'P4-PEER-ST','peer','AQUACULTURE') RETURNING station_id", (organizations[0],)
        ).fetchone()[0]
        denied_messages = []
        for name, target_station in [('OTHER-ORG', stations[1]), ('OTHER-STATION', peer_station)]:
            probe_gateway = owner.execute(
                "INSERT INTO iot.gateways(station_id,gateway_code,node_id,auth_status) "
                "VALUES(%s,%s,%s,'PENDING') RETURNING gateway_id",
                (target_station, f'P4-{name}', f'P4-{name}'),
            ).fetchone()[0]
            denied_messages.append(owner.execute(
                "INSERT INTO iot.ingest_messages(trace_id,fingerprint,observation_key,gateway_id,node_id,"
                "metric_code,source_type,quality,time_source,raw_json,status) "
                "VALUES(gen_random_uuid(),%s,%s,%s,%s,41206,'DEVICE','GOOD',"
                "'SERVER_RECEIVE','{}','PROCESSED') "
                "RETURNING message_id",
                (hashlib.sha256(name.encode()).hexdigest(),
                 hashlib.sha256((name+'-key').encode()).hexdigest(),
                 probe_gateway, f'P4-{name}'),
            ).fetchone()[0])
        denied_messages.append(owner.execute(
            "INSERT INTO iot.ingest_messages(trace_id,fingerprint,observation_key,node_id,"
            "metric_code,source_type,quality,time_source,raw_json,status) "
            "VALUES(gen_random_uuid(),%s,%s,'P4-UNBOUND',41206,'DEVICE','GOOD',"
            "'SERVER_RECEIVE','{}','PROCESSED') RETURNING message_id", ('a1'*32, 'a2'*32)
        ).fetchone()[0])

    def visible_probe_messages(actor: str | None) -> set[str]:
        with psycopg.connect(owner_dsn) as probe:
            if actor:
                probe.execute('SET SESSION AUTHORIZATION huahai_admin_login')
                probe.execute(
                    "SELECT iam.authorize_request(%s,'advice.read',NULL,NULL)", (session_tokens[actor],)
                )
                probe.execute('RESET SESSION AUTHORIZATION')
            probe.execute('SET LOCAL ROLE huahai_admin_rpc_owner')
            return {str(row[0]) for row in probe.execute(
                "SELECT message_id FROM iot.ingest_messages WHERE message_id=ANY(%s)",
                ([allowed_message, *denied_messages],),
            ).fetchall()}

    assert visible_probe_messages(None) == set()
    assert visible_probe_messages('reviewer') == {str(allowed_message)}
    assert visible_probe_messages('outsider') == {str(denied_messages[0])}
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        before_count = owner.execute('SELECT count(*) FROM iot.ingest_messages').fetchone()[0]
        owner.execute(_without_psql_meta(INGEST_VISIBILITY_ROLLBACK))
        owner.execute(_without_psql_meta(INGEST_VISIBILITY_ROLLBACK))
        assert owner.execute('SELECT count(*) FROM iot.ingest_messages').fetchone()[0] == before_count
    assert visible_probe_messages('reviewer') == set()
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(_without_psql_meta(INGEST_VISIBILITY))
    assert visible_probe_messages('reviewer') == {str(allowed_message)}

    contract = analyst.validate_contract()
    assert contract["phase4"] is True and contract["phase5"] is False
    assert outsider.list_feeding_plans() == []
    assert outsider.get_advice(advice_id) is None
    with connect_admin() as restricted, pytest.raises(psycopg.errors.InsufficientPrivilege):
        restricted.execute("SELECT count(*) FROM iot.feeding_plans").fetchone()

    advice = reviewer.get_advice(advice_id)
    assert advice is not None
    advice = reviewer.review_advice(
        advice_id,
        expected_version=1,
        decision=AdviceStatus.APPROVED,
        reviewer_id=str(users["reviewer"]),
        supplied_evidence_set_hash=advice.evidence_set_hash,
        comment="approved",
        at=datetime.now(UTC),
        command=_command(str(users["reviewer"]), "advice.review", org_id, station_id, "advice"),
    ).value
    assert advice.review_status is AdviceStatus.APPROVED and advice.version == 2

    evidence_ids = tuple(str(value) for value in (*event_ids, feeder_calibration))

    for name, expected_reason in (
        ("test", "EVIDENCE_PRODUCTION_SOURCE_REQUIRED"),
        ("bad", "EVIDENCE_QUALITY_NOT_GOOD"),
        ("stale", "EVIDENCE_STALE"),
        ("future", "EVIDENCE_FUTURE"),
        ("no-calibration", "EVIDENCE_CALIBRATION_INVALID"),
    ):
        invalid_ids = list(evidence_ids)
        invalid_ids[0 if name == "no-calibration" else 2] = str(invalid_event_ids[name])
        with pytest.raises(MetadataRepositoryError) as rejected:
            analyst.create_feeding_plan(
                station_id=station_id,
                batch_id=str(batch_id),
                gateway_code="P4-GW",
                species="bass",
                growth_stage="GROW",
                policy_version="policy-v1",
                remaining_windows=1,
                machine_and_batch_limit_kg=4,
                evidence_ids=tuple(invalid_ids),
                valid_until=datetime.now(UTC) + timedelta(hours=1),
                actor_id=str(users["analyst"]),
                at=datetime.now(UTC),
                command=_command(
                    str(users["analyst"]), "feeding.plan.create", org_id, station_id,
                    f"negative-{name}",
                ),
            )
        assert rejected.value.reason_code == expected_reason

    with pytest.raises(MetadataRepositoryError) as not_yet_valid:
        analyst.create_feeding_plan(
            station_id=station_id,
            batch_id=str(batch_id),
            gateway_code="P4-FUTURE",
            species="bass",
            growth_stage="GROW",
            policy_version="policy-v1",
            remaining_windows=1,
            machine_and_batch_limit_kg=4,
            evidence_ids=evidence_ids,
            valid_until=datetime.now(UTC) + timedelta(hours=1),
            actor_id=str(users["analyst"]),
            at=datetime.now(UTC),
            command=_command(
                str(users["analyst"]), "feeding.plan.create", org_id, station_id,
                "future-credential",
            ),
        )
    assert not_yet_valid.value.reason_code == "FEEDING_CURRENT_GATEWAY_CREDENTIAL_REQUIRED"

    def approved_plan(suffix: str, gateway_code: str = "P4-GW"):
        plan = analyst.create_feeding_plan(
            station_id=station_id,
            batch_id=str(batch_id),
            gateway_code=gateway_code,
            species="bass",
            growth_stage="GROW",
            policy_version="policy-v1",
            remaining_windows=1,
            machine_and_batch_limit_kg=4,
            evidence_ids=evidence_ids,
            valid_until=datetime.now(UTC) + timedelta(hours=1),
            actor_id=str(users["analyst"]),
            at=datetime.now(UTC),
            command=_command(
                str(users["analyst"]), "feeding.plan.create", org_id, station_id,
                f"create-{suffix}",
            ),
        ).value
        assert plan.version == 1 and len(plan.evidence) == 9
        plan = analyst.submit_feeding_plan(
            plan.plan_id,
            expected_version=1,
            actor_id=str(users["analyst"]),
            supplied_evidence_set_hash=plan.evidence_set_hash,
            at=datetime.now(UTC),
            command=_command(
                str(users["analyst"]), "feeding.plan.submit", org_id, station_id,
                f"submit-{suffix}",
            ),
        ).value
        return reviewer.review_feeding_plan(
            plan.plan_id,
            expected_version=2,
            review_request_id=plan.review_request_id or "",
            decision=FeedingPlanStatus.APPROVED,
            reviewer_id=str(users["reviewer"]),
            supplied_evidence_set_hash=plan.evidence_set_hash,
            comment="approved",
            at=datetime.now(UTC),
            command=_command(
                str(users["reviewer"]), "feeding.plan.review", org_id, station_id,
                f"review-{suffix}",
            ),
        ).value

    expiring_plan = approved_plan("expiring", "P4-EXPIRING")
    revoked_plan = approved_plan("revoked", "P4-REVOKE")
    plans = (approved_plan("one"), approved_plan("two"))
    correction_plan = approved_plan("correction")

    def prepare(values):
        plan, suffix = values
        repository = PostgresPhase4Repository(connect_factory=connect_admin)
        repository.resolve_session("3" * 64, datetime.now(UTC))
        try:
            draft, ledger, reservation = repository.prepare_feeding_command(
                plan.plan_id,
                expected_version=3,
                actor_id=str(users["control"]),
                supplied_evidence_set_hash=plan.evidence_set_hash,
                at=datetime.now(UTC),
                command=_command(
                    str(users["control"]), "feeding.command.prepare", org_id, station_id,
                    f"prepare-{suffix}",
                ),
            ).value
            assert draft.command_status.value == "PENDING_NOT_DISPATCHED"
            assert draft.duration_sec <= 3600 and reservation.plan_id == plan.plan_id
            return "OK", ledger.reserved_kg
        except MetadataRepositoryError as exc:
            return exc.reason_code, str(exc.__cause__)

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(prepare, ((plans[0], "one"), (plans[1], "two"))))
    assert [value[0] for value in outcomes].count("OK") == 1, outcomes
    assert {value[0] for value in outcomes} <= {
        "OK", "FEEDING_DAILY_LIMIT_EXCEEDED", "SERIALIZATION_CONFLICT"
    }

    lock_connection = psycopg.connect(owner_dsn)
    try:
        assert lock_connection.execute(
            "SELECT admin_rpc.require_current_gateway_authentication(%s,%s,%s,%s)",
            (gateway_id, organizations[0], stations[0], "P4-ED1"),
        ).fetchone()[0] == gateway_credential_id
        with psycopg.connect(owner_dsn) as competing:
            competing.execute("SET LOCAL lock_timeout='100ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable):
                competing.execute(
                    "UPDATE iot.gateway_credentials SET revoked_at=now(),"
                    "revoke_reason='concurrent revoke' WHERE credential_id=%s",
                    (gateway_credential_id,),
                )
    finally:
        lock_connection.rollback()
        lock_connection.close()

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        purpose, status = owner.execute(
            "SELECT credential_purpose,credential_status FROM iot.gateway_credentials "
            "WHERE credential_id=%s", (gateway_credential_id,)
        ).fetchone()
        assert (purpose, status) == ("GATEWAY_AUTHENTICATION", "ACTIVE")
        with pytest.raises(psycopg.errors.GeneratedAlways):
            owner.execute(
                "UPDATE iot.gateway_credentials SET credential_purpose='FORGED' "
                "WHERE credential_id=%s", (gateway_credential_id,)
            )
        with pytest.raises(psycopg.errors.RaiseException):
            owner.execute(
                "SELECT admin_rpc.require_current_gateway_authentication(%s,%s,%s,%s)",
                (gateway_id, organizations[0], stations[0], "WRONG-NODE"),
            )

    wait_seconds = max(0.0, (expiring_at - datetime.now(UTC)).total_seconds()) + 0.05
    time.sleep(wait_seconds)
    with pytest.raises(MetadataRepositoryError) as expired_credential:
        control.prepare_feeding_command(
            expiring_plan.plan_id,
            expected_version=3,
            actor_id=str(users["control"]),
            supplied_evidence_set_hash=expiring_plan.evidence_set_hash,
            at=datetime.now(UTC),
            command=_command(
                str(users["control"]), "feeding.command.prepare", org_id, station_id,
                "prepare-expired-credential",
            ),
        )
    assert expired_credential.value.reason_code == "FEEDING_CURRENT_GATEWAY_CREDENTIAL_REQUIRED"

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            "UPDATE iot.gateway_credentials SET revoked_at=transaction_timestamp(),"
            "revoke_reason='integration revoke' WHERE credential_id=%s",
            (revoked_credential,),
        )
        assert owner.execute(
            "SELECT gateway.auth_status,credential.credential_status "
            "FROM iot.gateways AS gateway JOIN iot.gateway_credentials AS credential "
            "ON credential.gateway_id=gateway.gateway_id WHERE gateway.gateway_id=%s",
            (revoked_gateway,),
        ).fetchone() == ("ACTIVE", "REVOKED")
    with pytest.raises(MetadataRepositoryError) as revoked:
        control.prepare_feeding_command(
            revoked_plan.plan_id,
            expected_version=3,
            actor_id=str(users["control"]),
            supplied_evidence_set_hash=revoked_plan.evidence_set_hash,
            at=datetime.now(UTC),
            command=_command(
                str(users["control"]), "feeding.command.prepare", org_id, station_id,
                "prepare-revoked-credential",
            ),
        )
    assert revoked.value.reason_code == "FEEDING_CURRENT_GATEWAY_CREDENTIAL_REQUIRED"

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        correction_request = owner.execute(
            "SELECT request_id FROM iam.change_requests WHERE action='feeding:review' "
            "AND status='APPLIED' LIMIT 1"
        ).fetchone()[0]
        target = owner.execute(
            """
            SELECT event.ingest_message_id,sensor.sensor_id,event.observed_at
            FROM iot.observation_events AS event
            JOIN iot.ingest_messages AS message ON message.message_id=event.ingest_message_id
            JOIN iot.sensors AS sensor ON sensor.gateway_id=message.gateway_id
              AND sensor.metric_code=event.metric_code
            WHERE event.event_id=%s
            """,
            (event_ids[0],),
        ).fetchone()
        owner.execute("SET session_replication_role='replica'")
        owner.execute(
            """
            INSERT INTO iot.telemetry_corrections(
              station_id,sensor_id,metric_code,observed_at,ingest_message_id,
              observation_event_id,correction_type,operation,replacement_quality,
              reason,evidence_hash,status,submitted_by,approved_by,reviewed_at,
              change_request_id
            ) VALUES(%s,%s,42403,%s,%s,%s,'RECLASSIFY_QUALITY','APPLY','BAD',
              'post-approval correction',%s,'APPROVED',%s,%s,now(),%s)
            """,
            (
                stations[0], target[1], target[2], target[0], event_ids[0], "7" * 64,
                users["analyst"], users["reviewer"], correction_request,
            ),
        )
        owner.execute("SET session_replication_role='origin'")
    with pytest.raises(MetadataRepositoryError) as corrected:
        control.prepare_feeding_command(
            correction_plan.plan_id,
            expected_version=3,
            actor_id=str(users["control"]),
            supplied_evidence_set_hash=correction_plan.evidence_set_hash,
            at=datetime.now(UTC),
            command=_command(
                str(users["control"]), "feeding.command.prepare", org_id, station_id,
                "prepare-corrected",
            ),
        )
    assert corrected.value.reason_code == "EVIDENCE_EFFECTIVE_BAD_CORRECTION"

    lock_at = datetime.now(UTC)
    lock_command = _command(
        str(users["control"]), "feeding.safety_lock.create", org_id, station_id, "lock"
    )
    lock_result = control.create_feeding_safety_lock(
        station_id=station_id,
        batch_id=str(batch_id),
        reason="local inspection",
        actor_id=str(users["control"]),
        at=lock_at,
        command=lock_command,
    )
    safety = lock_result.value
    replay = control.create_feeding_safety_lock(
        station_id=station_id,
        batch_id=str(batch_id),
        reason="local inspection",
        actor_id=str(users["control"]),
        at=lock_at,
        command=lock_command,
    )
    assert replay.replayed is True and replay.value.lock_id == safety.lock_id
    safety = control.request_feeding_safety_lock_release(
        safety.lock_id,
        expected_version=1,
        actor_id=str(users["control"]),
        at=datetime.now(UTC),
        command=_command(
            str(users["control"]), "feeding.safety_lock.release_request",
            org_id, station_id, "release-request",
        ),
    ).value
    safety = repositories["control-checker"].release_feeding_safety_lock(
        safety.lock_id,
        expected_version=2,
        release_request_id=safety.release_request_id or "",
        supplied_request_hash=safety.release_request_hash or "",
        reviewer_id=str(users["control-checker"]),
        at=datetime.now(UTC),
        command=_command(
            str(users["control-checker"]), "feeding.safety_lock.release",
            org_id, station_id, "release",
        ),
    ).value
    assert safety.status.value == "RELEASED" and safety.version == 3

    # Seed enough retained evidence rows to prove every Phase 4 list RPC is
    # keyset-bounded in the real database. Trigger bypass is fixture-only.
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        template_plan_id = plans[0].plan_id
        applied_request = owner.execute(
            "SELECT request_id FROM iam.change_requests WHERE status='APPLIED' LIMIT 1"
        ).fetchone()[0]
        owner.execute("SET session_replication_role='replica'")
        owner.execute(
            """
            INSERT INTO iot.feeding_plans(
              plan_id,batch_id,submitted_by,target_kg,planned_windows,factors,
              calibration_version,status,expires_at,gateway_id,gateway_code,node_id,
              policy_species,policy_growth_stage,policy_version,policy_approved_by,
              base_feed_rate,surviving_count,average_weight_kg,average_age_days,
              biomass_kg,base_daily_feed_kg,target_daily_feed_kg,
              already_committed_today_kg,remaining_daily_feed_kg,remaining_windows,
              machine_and_batch_limit_kg,phase4_evidence_set_hash,created_by_user_id,
              created_at,updated_at,version
            )
            SELECT 'feed-page-'||lpad(series::text,4,'0'),template.batch_id,
              template.submitted_by,template.target_kg,template.planned_windows,template.factors,
              template.calibration_version,'DRAFT',now()+interval '1 hour',template.gateway_id,
              template.gateway_code,template.node_id,template.policy_species,
              template.policy_growth_stage,template.policy_version,template.policy_approved_by,
              template.base_feed_rate,template.surviving_count,template.average_weight_kg,
              template.average_age_days,template.biomass_kg,template.base_daily_feed_kg,
              template.target_daily_feed_kg,template.already_committed_today_kg,
              template.remaining_daily_feed_kg,template.remaining_windows,
              template.machine_and_batch_limit_kg,template.phase4_evidence_set_hash,
              template.created_by_user_id,now(),now(),1
            FROM generate_series(1,205) AS series
            CROSS JOIN LATERAL (
              SELECT * FROM iot.feeding_plans WHERE plan_id=%s
            ) AS template
            """,
            (template_plan_id,),
        )
        owner.execute(
            """
            INSERT INTO iot.feeding_daily_ledgers(
              station_id,batch_id,ledger_date,daily_limit_kg,reserved_kg,executed_kg,
              evidence_hash,version,created_at,updated_at
            ) SELECT %s,%s,current_date-series,4,0,0,%s,1,now(),now()
              FROM generate_series(1,205) AS series
            """,
            (stations[0], batch_id, "8" * 64),
        )
        owner.execute(
            """
            INSERT INTO iot.feeding_reservations(
              reservation_id,plan_id,ledger_id,reserved_kg,status,expires_at,created_by,created_at
            ) SELECT gen_random_uuid(),'feed-page-'||lpad(series::text,4,'0'),ledger.ledger_id,
              1,'ACTIVE',now()+interval '1 hour',%s,now()
            FROM generate_series(1,205) AS series
            JOIN iot.feeding_daily_ledgers AS ledger
              ON ledger.station_id=%s AND ledger.batch_id=%s
             AND ledger.ledger_date=current_date-series
            """,
            (users["control"], stations[0], batch_id),
        )
        owner.execute(
            """
            INSERT INTO iot.feeding_commands(
              command_id,plan_id,code,node_id,duration_sec,payload,status,idempotency_key,
              expires_at,created_at,target_kg,calibration_id,calibration_version,
              evidence_set_hash,reservation_id,version
            ) SELECT 'feed-page-cmd-'||lpad(series::text,4,'0'),reservation.plan_id,30212,
              'P4-ED1',10,jsonb_build_object('code',30212,'type','json','data',
                jsonb_build_object('node_id','P4-ED1','duration_sec',10)),
              'PENDING','feed-page-key-'||lpad(series::text,4,'0'),now()+interval '1 hour',
              now(),1,%s,'feeder-v1',%s,reservation.reservation_id,1
            FROM generate_series(1,205) AS series
            JOIN iot.feeding_reservations AS reservation
              ON reservation.plan_id='feed-page-'||lpad(series::text,4,'0')
            """,
            (feeder_calibration, plans[0].evidence_set_hash),
        )
        owner.execute(
            """
            INSERT INTO iot.feeder_safety_states(
              station_id,batch_id,state,reason,evidence_hash,locked_by,locked_at,
              released_by,released_at,release_change_request_id,version
            ) SELECT %s,%s,'RELEASED','retained page fixture',%s,%s,now(),%s,now(),%s,1
              FROM generate_series(1,205)
            """,
            (
                stations[0], batch_id, "9" * 64, users["analyst"],
                users["reviewer"], applied_request,
            ),
        )
        owner.execute(
            """
            INSERT INTO iot.decision_advice(
              advice_id,station_id,batch_id,advice_type,severity,title,content,confidence,
              rule_version,snapshot_hash,generated_by,review_status,action_status,valid_from,
              valid_until,generated_at,feedback,version,updated_at,generated_by_user_id
            ) SELECT 'adv-page-'||lpad(series::text,4,'0'),source.station_id,source.batch_id,
              source.advice_type,source.severity,source.title,source.content,source.confidence,
              source.rule_version,source.snapshot_hash,source.generated_by,'PENDING_REVIEW','NONE',
              now(),now()+interval '1 hour',now(),source.feedback,1,now(),source.generated_by_user_id
            FROM generate_series(1,205) AS series
            CROSS JOIN LATERAL (
              SELECT * FROM iot.decision_advice WHERE advice_id=%s
            ) AS source
            """,
            (advice_id,),
        )
        owner.execute(
            """
            INSERT INTO iot.decision_evidence_items(
              advice_id,evidence_type,ingest_message_id,observation_event_id,source_type,
              quality,observed_at,evidence_role,snapshot_hash,generated_by,created_by,created_at
            ) SELECT advice.advice_id,source.evidence_type,source.ingest_message_id,
              source.observation_event_id,source.source_type,source.quality,source.observed_at,
              source.evidence_role,source.snapshot_hash,source.generated_by,source.created_by,now()
            FROM iot.decision_advice AS advice
            CROSS JOIN LATERAL (
              SELECT * FROM iot.decision_evidence_items WHERE advice_id=%s LIMIT 1
            ) AS source
            WHERE advice.advice_id LIKE 'adv-page-%%'
            """,
            (advice_id,),
        )
        owner.execute("SET session_replication_role='origin'")

    with connect_admin() as bounded_sql:
        bounded_sql.execute(
            "SELECT iam.authorize_request(%s,'advice.read',NULL,NULL)", ("1" * 64,)
        )
        assert len(bounded_sql.execute(
            "SELECT admin_rpc.page_phase4_advices('',10000,NULL)"
        ).fetchone()[0]) == 201
    with connect_admin() as bounded_sql:
        bounded_sql.execute(
            "SELECT iam.authorize_request(%s,'feeding.read',NULL,NULL)", ("3" * 64,)
        )
        for statement in (
            "SELECT admin_rpc.page_feeding_plans('',10000,NULL)",
            "SELECT admin_rpc.page_feeding_ledgers('',10000)",
            "SELECT admin_rpc.page_feeding_commands('',10000)",
            "SELECT admin_rpc.page_feeding_safety_locks('',10000)",
        ):
            assert len(bounded_sql.execute(statement).fetchone()[0]) == 201

    def collect_pages(fetch_page, key):
        after = ""
        collected: list[str] = []
        while True:
            result = fetch_page(after)
            assert len(result.items) <= 37
            page_keys = [key(item) for item in result.items]
            assert page_keys == sorted(page_keys)
            assert not set(page_keys) & set(collected)
            collected.extend(page_keys)
            if result.next_key is None:
                return collected
            assert result.next_key == page_keys[-1]
            after = result.next_key

    advice_page_keys = collect_pages(
        lambda after: analyst.page_advices(after=after, limit=37, review_status=None),
        lambda item: item.advice_id,
    )
    plan_page_keys = collect_pages(
        lambda after: control.page_feeding_plans(after=after, limit=37, status=None),
        lambda item: item.plan_id,
    )
    ledger_page_keys = collect_pages(
        lambda after: control.page_feeding_ledgers(after=after, limit=37),
        lambda item: f"{item.ledger_date.isoformat()}:{item.ledger_id}",
    )
    command_page_keys = collect_pages(
        lambda after: control.page_feeding_commands(after=after, limit=37),
        lambda item: item.command_id,
    )
    safety_page_keys = collect_pages(
        lambda after: control.page_feeding_safety_locks(after=after, limit=37),
        lambda item: item.lock_id,
    )
    for keys in (
        advice_page_keys, plan_page_keys, ledger_page_keys,
        command_page_keys, safety_page_keys,
    ):
        assert len(keys) >= 205 and len(keys) == len(set(keys))
    with pytest.raises(ValueError):
        control.page_feeding_plans(after="", limit=201, status=None)

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        command_id = owner.execute(
            "SELECT command_id FROM iot.feeding_commands WHERE evidence_set_hash IS NOT NULL"
        ).fetchone()[0]
        with pytest.raises(psycopg.errors.RaiseException):
            owner.execute(
                "UPDATE iot.feeding_commands SET status='DISPATCHED',dispatched_at=now() "
                "WHERE command_id=%s", (command_id,)
            )
        with pytest.raises(psycopg.errors.RaiseException):
            owner.execute(
                "INSERT INTO iot.feeding_executions(command_id,result) VALUES(%s,'PENDING')",
                (command_id,),
            )
        for role, table in (
            ("huahai_api", "iot.decision_advice"),
            ("huahai_api", "iot.feeding_commands"),
            ("huahai_control", "iot.feeder_safety_states"),
            ("huahai_backup", "iot.feeding_evidence_snapshots"),
        ):
            owner.execute(f"SET ROLE {role}")
            owner.execute(f"SELECT count(*) FROM {table}").fetchone()
            owner.execute("RESET ROLE")
        assert owner.execute(
            "SELECT count(*) FROM iot.audit_logs WHERE action LIKE '%phase4-integration'"
        ).fetchone()[0] >= 10

    dsn_file = tmp_path / "phase4.dsn"
    password_file = tmp_path / "phase4.password"
    totp_file = tmp_path / "phase4-totp.json"
    dsn_file.write_text(admin_dsn, encoding="utf-8")
    password_file.write_text("phase4-login-password", encoding="utf-8")
    totp_file.write_text('{"phase4-test":"fixture-envelope-key"}', encoding="utf-8")
    for path in (dsn_file, password_file, totp_file):
        path.chmod(0o600)
    monkeypatch.setenv("HUAI_ADMIN_REPOSITORY", "postgresql")
    monkeypatch.setenv("HUAI_ADMIN_POSTGRES_DSN_FILE", str(dsn_file))
    monkeypatch.setenv("HUAI_ADMIN_POSTGRES_PASSWORD_FILE", str(password_file))
    monkeypatch.setenv("HUAI_ADMIN_TOTP_KEYS_FILE", str(totp_file))
    # Current authentication needs the full chain; explicitly remove the
    # Phase 5 contract temporarily to preserve the partial-app rejection test.
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            "ALTER FUNCTION admin_rpc.phase5_contract_status() RENAME TO phase5_contract_status_missing"
        )
    try:
        with pytest.raises(RuntimeError, match="POSTGRES_ADMIN_PHASE5_RPC_CONTRACT_UNAVAILABLE"):
            create_production_admin_app()
    finally:
        with psycopg.connect(owner_dsn, autocommit=True) as owner:
            owner.execute(
                "ALTER FUNCTION admin_rpc.phase5_contract_status_missing() RENAME TO phase5_contract_status"
            )
    # The stage-specific repository still exercises its HTTP contract.
    production_app = create_admin_app(repository=analyst)

    raw_http_token = f"phase4-page-{uuid.uuid4().hex}"
    raw_control_http_token = f"phase4-control-page-{uuid.uuid4().hex}"
    http_now = datetime.now(UTC)
    analyst.create_session(
        AdminSession(
            session_id=str(uuid.uuid4()),
            family_id=str(uuid.uuid4()),
            user_id=str(users["analyst"]),
            user_version=1,
            token_hash=token_hash(raw_http_token),
            csrf_hash=token_hash(f"csrf-{raw_http_token}"),
            issued_at=http_now,
            last_seen_at=http_now,
            idle_expires_at=http_now + timedelta(
                seconds=production_app.state.admin_settings.session_idle_seconds
            ),
            absolute_expires_at=http_now + timedelta(hours=8),
            auth_time=http_now,
            mfa_assurance=False,
        )
    )
    control.create_session(
        AdminSession(
            session_id=str(uuid.uuid4()),
            family_id=str(uuid.uuid4()),
            user_id=str(users["control"]),
            user_version=1,
            token_hash=token_hash(raw_control_http_token),
            csrf_hash=token_hash(f"csrf-{raw_control_http_token}"),
            issued_at=http_now,
            last_seen_at=http_now,
            idle_expires_at=http_now + timedelta(
                seconds=production_app.state.admin_settings.session_idle_seconds
            ),
            absolute_expires_at=http_now + timedelta(hours=8),
            auth_time=http_now,
            mfa_assurance=True,
        )
    )

    def collect_http_pages(client: TestClient, path: str, key):
        cursor = None
        collected: list[str] = []
        while True:
            params = {"limit": 37}
            if cursor is not None:
                params["cursor"] = cursor
            response = client.get(path, params=params)
            assert response.status_code == 200, response.text
            rows = response.json()["data"]
            assert len(rows) <= 37
            page_keys = [key(row) for row in rows]
            assert page_keys == sorted(page_keys)
            assert not set(page_keys) & set(collected)
            collected.extend(page_keys)
            cursor = response.headers.get("X-Next-Cursor")
            if cursor is None:
                return collected
            assert "SELECT" not in cursor.upper() and " " not in cursor

    with TestClient(production_app, base_url="https://phase4.test") as web:
        web.cookies.set(SESSION_COOKIE, raw_http_token)
        assert collect_http_pages(
            web, "/api/iot/admin/v1/decision-advice", lambda row: row["advice_id"]
        ) == advice_page_keys
        web.cookies.set(SESSION_COOKIE, raw_control_http_token)
        assert collect_http_pages(
            web, "/api/iot/admin/v1/feeding-plans", lambda row: row["plan_id"]
        ) == plan_page_keys
        assert collect_http_pages(
            web,
            "/api/iot/admin/v1/feeding-ledgers",
            lambda row: f"{row['ledger_date']}:{row['ledger_id']}",
        ) == ledger_page_keys
        assert collect_http_pages(
            web, "/api/iot/admin/v1/feeding/safety-locks", lambda row: row["lock_id"]
        ) == safety_page_keys
        assert web.get("/api/iot/admin/v1/feeding-plans", params={"limit": 201}).status_code == 422

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        counts_before = owner.execute(
            "SELECT (SELECT count(*) FROM iot.decision_advice),"
            "(SELECT count(*) FROM iot.feeding_plans),"
            "(SELECT count(*) FROM iot.feeding_commands),"
            "(SELECT count(*) FROM iam.change_request_applications)"
        ).fetchone()
        owner.execute(_without_psql_meta(ROLLBACK))
        assert owner.execute(
            "SELECT status FROM iam.schema_migrations WHERE migration_key='007_admin_phase4_rpc'"
        ).fetchone()[0] == "ROLLED_BACK_PRESERVED"
        assert owner.execute(
            "SELECT (SELECT count(*) FROM iot.decision_advice),"
            "(SELECT count(*) FROM iot.feeding_plans),"
            "(SELECT count(*) FROM iot.feeding_commands),"
            "(SELECT count(*) FROM iam.change_request_applications)"
        ).fetchone() == counts_before
        owner.execute(_without_psql_meta(PHASE4))
        assert owner.execute(
            "SELECT status FROM iam.schema_migrations WHERE migration_key='007_admin_phase4_rpc'"
        ).fetchone()[0] == "APPLIED"
