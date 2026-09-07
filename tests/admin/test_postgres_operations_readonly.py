from __future__ import annotations

import os
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_admin.security import hash_admin_password, token_hash

ROOT = Path(__file__).resolve().parents[2]
BASE = (ROOT / "sql/postgresql/001_schema.sql").read_text(encoding="utf-8")
MIGRATIONS = tuple(
    (ROOT / f"sql/postgresql/migrations/00{number}_{name}.sql").read_text(encoding="utf-8")
    for number, name in (
        (4, "admin_foundation"),
        (5, "admin_rpc_rls"),
        (6, "admin_phase3_rpc"),
        (7, "admin_phase4_rpc"),
        (8, "admin_phase5_rpc"),
        (9, "admin_iam_management"),
    )
)
OPERATIONS = (ROOT / "sql/postgresql/migrations/010_admin_operations_readonly.sql").read_text(
    encoding="utf-8"
)
OPERATIONS_ROLLBACK = (
    ROOT / "sql/postgresql/migrations/010_admin_operations_readonly_rollback.sql"
).read_text(encoding="utf-8")
MFA_LIFECYCLE = (
    ROOT / "sql/postgresql/migrations/011_admin_mfa_lifecycle.sql"
).read_text(encoding="utf-8")
CALIBRATION = (
    ROOT / "sql/postgresql/migrations/012_admin_calibration_write.sql"
).read_text(encoding="utf-8")
BOUNDED = (
    ROOT / "sql/postgresql/migrations/013_admin_operations_bounded.sql"
).read_text(encoding="utf-8")
BOUNDED_ROLLBACK = (
    ROOT / "sql/postgresql/migrations/013_admin_operations_bounded_rollback.sql"
).read_text(encoding="utf-8")
PROJECTION = (
    ROOT / "sql/postgresql/migrations/014_admin_ingest_scope_projection.sql"
).read_text(encoding="utf-8")
PROJECTION_ROLLBACK = (
    ROOT / "sql/postgresql/migrations/014_admin_ingest_scope_projection_rollback.sql"
).read_text(encoding="utf-8")
PASSWORD_CHANGE = (
    ROOT / "sql/postgresql/migrations/015_admin_password_change.sql"
).read_text(encoding="utf-8")
ORIGIN = "http://127.0.0.1"


def _without_psql_meta(sql: str) -> str:
    return "\n".join(line for line in sql.splitlines() if not line.startswith("\\"))


def test_operations_migration_is_read_only_bounded_and_fail_closed() -> None:
    assert OPERATIONS.rstrip().endswith("COMMIT;")
    assert "FORCE ROW LEVEL SECURITY" in OPERATIONS
    assert OPERATIONS.count("LIMIT page_size+1") == 2
    assert "page_size>200" in OPERATIONS
    assert "raw_json" not in re.search(
        r"CREATE OR REPLACE FUNCTION admin_rpc\.page_ingest_messages.*?\n\$\$;",
        OPERATIONS,
        re.DOTALL,
    ).group(0)
    assert "remote_address" not in re.search(
        r"CREATE OR REPLACE FUNCTION admin_rpc\.page_ingest_rejections.*?\n\$\$;",
        OPERATIONS,
        re.DOTALL,
    ).group(0)
    created_rpc_names = set(
        re.findall(r"CREATE OR REPLACE FUNCTION admin_rpc\.([a-z0-9_]+)", OPERATIONS)
    )
    assert not any(
        fragment in name
        for name in created_rpc_names
        for fragment in ("retry", "dispatch", "receipt", "emergency", "tdengine", "restore")
    )
    assert "ROLLED_BACK_PRESERVED" in OPERATIONS_ROLLBACK
    assert "DROP TABLE" not in OPERATIONS_ROLLBACK
    assert "013_admin_operations_bounded:v1:2026-09-03" in BOUNDED
    assert "ingest_rejection_summary" in BOUNDED
    assert "LIMIT page_size+1" in BOUNDED
    assert "health_uses_full_count" in BOUNDED
    health_function = re.search(
        r"CREATE OR REPLACE FUNCTION admin_rpc\.postgres_operations_health.*?\n\$\$;",
        BOUNDED,
        re.DOTALL,
    ).group(0)
    assert "EXISTS(" in health_function
    assert "count(" not in health_function.lower()
    assert "ROLLED_BACK_PRESERVED" in BOUNDED_ROLLBACK
    assert "DROP TABLE" not in BOUNDED_ROLLBACK
    assert "014_admin_ingest_scope_projection:v1:2026-09-03" in PROJECTION
    assert "admin_ingest_scope_projection" in PROJECTION
    assert "page_uses_base_messages" in PROJECTION
    assert "rebuild_admin_ingest_scope_projection" in PROJECTION
    assert "ROLLED_BACK_PRESERVED" in PROJECTION_ROLLBACK
    assert "DROP TABLE" not in PROJECTION_ROLLBACK


def test_healthz_is_liveness_and_readyz_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    repository = InMemoryAdminRepository.demo()
    monkeypatch.setattr(type(repository), "readiness", lambda _self: False, raising=False)
    app = create_admin_app(repository=repository)
    with TestClient(app) as client:
        liveness = client.get("/healthz")
        assert liveness.status_code == 200
        assert liveness.json()["data"]["status"] == "ok"
        assert "database_connected" not in liveness.text
        assert "repository_mode" not in liveness.text
        readiness = client.get("/readyz")
        assert readiness.status_code == 503
        assert readiness.json()["error"]["reason_code"] == "ADMIN_DEPENDENCY_UNAVAILABLE"


def test_postgres16_operations_scope_pagination_health_and_preserving_rollback() -> None:
    owner_dsn = os.getenv("HUAI_ADMIN_PG_OPERATIONS_TEST_DSN")
    if not owner_dsn:
        pytest.skip("set HUAI_ADMIN_PG_OPERATIONS_TEST_DSN to an isolated empty PostgreSQL 16 database")
    psycopg = pytest.importorskip("psycopg")
    parsed = psycopg.conninfo.conninfo_to_dict(owner_dsn)
    database = parsed.get("dbname") or parsed.get("database")
    if not database or not database.startswith("huahai_admin_operations_test_"):
        pytest.fail("integration database name must start with huahai_admin_operations_test_")

    users: dict[str, object] = {}
    organizations: list[object] = []
    stations: list[object] = []
    late_message_id: object | None = None
    raw_tokens = {
        "platform": "ops-platform-session-token",
        "auditor": "ops-auditor-session-token",
        "org_admin": "ops-org-session-token",
        "outsider": "ops-outsider-session-token",
    }
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        if owner.execute("SELECT to_regnamespace('iot')").fetchone()[0] is not None:
            pytest.fail("integration database must start empty")
        owner.execute(_without_psql_meta(BASE))
        owner.execute(
            "DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_runtime') "
            "THEN CREATE ROLE huahai_runtime LOGIN INHERIT; END IF; END $$"
        )
        owner.execute("ALTER ROLE huahai_runtime LOGIN INHERIT")
        owner.execute("GRANT huahai_ingest,huahai_worker,huahai_api TO huahai_runtime")
        for migration in MIGRATIONS:
            owner.execute(_without_psql_meta(migration))
        owner.execute(_without_psql_meta(OPERATIONS))
        owner.execute(_without_psql_meta(OPERATIONS))
        owner.execute(_without_psql_meta(MFA_LIFECYCLE))
        owner.execute(_without_psql_meta(MFA_LIFECYCLE))
        owner.execute(_without_psql_meta(CALIBRATION))
        owner.execute(_without_psql_meta(BOUNDED))
        owner.execute(_without_psql_meta(BOUNDED))

        for index in range(2):
            organization_id = owner.execute(
                "INSERT INTO iot.organizations(name,status) VALUES(%s,'INACTIVE') RETURNING organization_id",
                (f"ops organization {index}",),
            ).fetchone()[0]
            owner.execute(
                "UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s",
                (organization_id,),
            )
            station_id = owner.execute(
                "INSERT INTO iot.stations(organization_id,station_code,name,station_type,status) "
                "VALUES(%s,%s,%s,'AQUACULTURE','INACTIVE') RETURNING station_id",
                (organization_id, f"OPS-ST-{index}", f"ops station {index}"),
            ).fetchone()[0]
            owner.execute(
                "UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station_id,)
            )
            owner.execute(
                "INSERT INTO iot.gateways(station_id,gateway_code,node_id,auth_status,created_at) "
                "VALUES(%s,%s,%s,'PENDING',now()-interval '2 days')",
                (station_id, f"OPS-GW-{index}", f"OPS-NODE-{index}"),
            )
            organizations.append(organization_id)
            stations.append(station_id)

        for name, role in (
            ("platform", "PLATFORM_SUPER_ADMIN"),
            ("auditor", "AUDITOR"),
            ("org_admin", "ORG_ADMIN"),
            ("outsider", "ORG_ADMIN"),
        ):
            user_id = owner.execute(
                "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status,mfa_status) "
                "VALUES(%s,%s,%s,'ACTIVE','ENROLLED') RETURNING user_id",
                (name, name, hash_admin_password(f"operations-{name}-password!")),
            ).fetchone()[0]
            owner.execute(
                "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at) "
                "VALUES(%s,%s,'ops-test',now())",
                (user_id, b"x" * 32),
            )
            owner.execute(
                "INSERT INTO iam.user_roles(user_id,role_id) "
                "SELECT %s,role_id FROM iam.roles WHERE role_code=%s",
                (user_id, role),
            )
            users[name] = user_id

        for name, index in (("org_admin", 0), ("outsider", 1)):
            owner.execute(
                "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
                (users[name], organizations[index]),
            )
            owner.execute(
                "INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)",
                (users[name], stations[index]),
            )

        for index in range(206):
            owner.execute(
                "INSERT INTO iot.ingest_messages(fingerprint,observation_key,node_id,metric_code,"
                "source_type,quality,time_source,raw_json,status,attempts,received_at) "
                "VALUES(%s,%s,'OPS-NODE-0',41206,'DEVICE','GOOD','DEVICE_RTC',"
                "jsonb_build_object('secret_payload',%s::text),'PROCESSED',1,"
                "now()-%s*interval '1 second')",
                (f"{index:064x}", f"{index + 1000:064x}", f"secret-{index}", index),
            )
        owner.execute(
            "INSERT INTO iot.ingest_messages(fingerprint,observation_key,node_id,metric_code,"
            "source_type,quality,time_source,raw_json,status,attempts,received_at,last_error) "
            "VALUES(%s,%s,'OPS-NODE-1',41206,'DEVICE','GOOD','DEVICE_RTC','{}','DEAD',5,"
            "now(),'password=never-return-this TDengine unavailable')",
            ("f" * 64, "e" * 64),
        )
        owner.execute(
            "INSERT INTO iot.ingest_messages(fingerprint,observation_key,node_id,metric_code,"
            "source_type,quality,time_source,raw_json,status,attempts,received_at) "
            "VALUES(%s,%s,'UNKNOWN-NODE',41206,'TEST_GENERATOR','GOOD','SERVER_RECEIVE','{}',"
            "'RECEIVED',0,now())",
            ("d" * 64, "c" * 64),
        )
        late_message_id = owner.execute(
            "INSERT INTO iot.ingest_messages(fingerprint,observation_key,node_id,metric_code,"
            "source_type,quality,time_source,raw_json,status,attempts,received_at) "
            "VALUES(%s,%s,'LATE-NODE',41206,'DEVICE','GOOD','DEVICE_RTC','{}',"
            "'RECEIVED',0,now()-interval '1 day') RETURNING message_id",
            ("7" * 64, "6" * 64),
        ).fetchone()[0]
        with owner.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO iot.ingest_rejections(reason_code,safe_excerpt,created_at) "
                "VALUES(%s,%s,now()-%s*interval '1 second')",
                [
                    (f"reason_{index:03d}", f"sha256={index:064x} bytes={index}", index)
                    for index in range(206)
                ],
            )

        for index, (name, raw_token) in enumerate(raw_tokens.items(), start=1):
            hashed = token_hash(raw_token)
            session_id = f"40000000-0000-0000-0000-{index:012d}"
            owner.execute(
                "INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,token_hash,csrf_hash,"
                "issued_at,last_seen_at,idle_expires_at,absolute_expires_at,auth_time,"
                "mfa_assurance,user_version) "
                "VALUES(%s,%s,%s,%s,%s,now(),now(),now()+interval '10 minutes',"
                "now()+interval '2 hours',"
                "now(),'TOTP',1)",
                (session_id, session_id, users[name], hashed, "a" * 64),
            )
            owner.execute(
                "INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) "
                "VALUES(%s,%s,%s,now())",
                (hashed, session_id, "a" * 64),
            )

        # Historical path: 014 backfills rows that predate the projection.
        owner.execute(_without_psql_meta(PROJECTION))
        owner.execute(_without_psql_meta(PASSWORD_CHANGE))
        owner.execute(_without_psql_meta(PROJECTION))
        owner.execute(_without_psql_meta(PASSWORD_CHANGE))
        assert owner.execute(
            "SELECT count(*) FROM iot.admin_ingest_scope_projection"
        ).fetchone()[0] == 209

        # RLS must preserve the existing ingest and worker service paths.
        owner.execute("SET ROLE huahai_ingest")
        owner.execute(
            "INSERT INTO iot.ingest_rejections(reason_code,safe_excerpt) "
            "VALUES('service_probe','password=never-return-rejection')"
        )
        owner.execute("RESET ROLE")
        owner.execute("SET ROLE huahai_worker")
        assert owner.execute("SELECT count(*) FROM iot.ingest_messages").fetchone()[0] == 209
        owner.execute("RESET ROLE")
        owner.execute("SET ROLE huahai_ai")
        assert owner.execute("SELECT count(*) FROM iot.ingest_messages").fetchone()[0] == 209
        owner.execute("RESET ROLE")
        owner.execute("SET ROLE huahai_runtime")
        owner.execute(
            "INSERT INTO iot.ingest_rejections(reason_code,safe_excerpt) "
            "VALUES('runtime_probe',"
            "'sha256=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb bytes=4')"
        )
        runtime_message_id = owner.execute(
            "INSERT INTO iot.ingest_messages(fingerprint,observation_key,node_id,metric_code,"
            "source_type,quality,time_source,raw_json) VALUES(%s,%s,'RUNTIME-NODE',41206,"
            "'TEST_GENERATOR','GOOD','SERVER_RECEIVE','{}') RETURNING message_id",
            ("9" * 64, "8" * 64),
        ).fetchone()[0]
        owner.execute(
            "UPDATE iot.ingest_messages SET status='PROCESSING',attempts=1,"
            "next_attempt_at=now()+interval '1 minute' WHERE node_id='RUNTIME-NODE'"
        )
        owner.execute("RESET ROLE")
        assert owner.execute(
            "SELECT status FROM iot.admin_ingest_scope_projection WHERE message_id=%s",
            (runtime_message_id,),
        ).fetchone()[0] == "PROCESSING"
        owner.execute("SET ROLE huahai_backup")
        assert owner.execute("SELECT count(*) FROM iot.ingest_rejection_summary").fetchone()[0] == 208
        owner.execute("RESET ROLE")

    def connect_as_login():
        connection = psycopg.connect(owner_dsn, autocommit=False)
        connection.execute("SET SESSION AUTHORIZATION huahai_admin_login")
        return connection

    repository = PostgresAdminRepository(connect_factory=connect_as_login)
    assert repository.validate_contract()["operations_status"] == "APPLIED"
    assert repository.readiness() is True
    settings = AdminSettings(
        allowed_origins=frozenset({ORIGIN}),
        allow_insecure_loopback=True,
        cookie_secure=False,
        session_cookie_name="huai_admin_session",
        mfa_cookie_name="huai_admin_mfa",
    )
    app = create_admin_app(repository=repository, settings=settings)

    def client_for(name: str) -> TestClient:
        client = TestClient(app)
        client.cookies.set(settings.session_cookie_name, raw_tokens[name])
        return client

    with client_for("org_admin") as org_client:
        first = org_client.get(
            "/api/iot/admin/v1/ingest/messages?limit=200",
            headers={"Origin": ORIGIN},
        )
        assert first.status_code == 200, first.text
        first_items = first.json()["data"]
        assert len(first_items) == 200
        assert first.headers.get("X-Next-Cursor")
        assert all(item["station_id"] == str(stations[0]) for item in first_items)
        assert all("raw_json" not in item and "last_error" not in item for item in first_items)
        second = org_client.get(
            "/api/iot/admin/v1/ingest/messages",
            params={"limit": 200, "cursor": first.headers["X-Next-Cursor"]},
            headers={"Origin": ORIGIN},
        )
        assert second.status_code == 200, second.text
        assert len(second.json()["data"]) == 6
        assert not ({item["message_id"] for item in first_items} & {
            item["message_id"] for item in second.json()["data"]
        })
        denied = org_client.get(
            "/api/iot/admin/v1/ingest/rejections", headers={"Origin": ORIGIN}
        )
        assert denied.status_code == 403
        health = org_client.get(
            "/api/iot/admin/v1/system/health", headers={"Origin": ORIGIN}
        )
        assert health.status_code == 200, health.text
        by_component = {item["component"]: item for item in health.json()["data"]}
        assert by_component["postgresql"]["status"] == "HEALTHY"
        for component in ("tdengine", "worker", "disk", "backup"):
            assert by_component[component]["status"] == "UNVERIFIED"

    with client_for("outsider") as outsider:
        response = outsider.get(
            "/api/iot/admin/v1/ingest/messages", headers={"Origin": ORIGIN}
        )
        assert response.status_code == 200
        assert len(response.json()["data"]) == 1
        assert response.json()["data"][0]["error_code"] == "TDENGINE_WRITE_FAILED"
        assert "never-return-this" not in response.text

    with client_for("platform") as platform:
        response = platform.get(
            "/api/iot/admin/v1/ingest/messages?status=RECEIVED",
            headers={"Origin": ORIGIN},
        )
        assert response.status_code == 200
        assert response.json()["data"][0]["scope_binding"] == "UNBOUND"

    assert late_message_id is not None
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        late_gateway = owner.execute(
            "INSERT INTO iot.gateways(station_id,gateway_code,node_id,auth_status) "
            "VALUES(%s,'LATE-GW','LATE-NODE','PENDING') RETURNING gateway_id",
            (stations[0],),
        ).fetchone()[0]
        projection_before = owner.execute(
            "SELECT organization_id,binding_state FROM iot.admin_ingest_scope_projection "
            "WHERE message_id=%s",
            (late_message_id,),
        ).fetchone()
        assert projection_before == (None, "UNBOUND")
        event_id = owner.execute(
            "SELECT event_id FROM iot.admin_ingest_scope_rebuild_events "
            "WHERE node_id='LATE-NODE' AND status='PENDING'"
        ).fetchone()[0]
        assert owner.execute(
            "SELECT iot.rebuild_admin_ingest_scope_projection(%s,'release-test','verified late binding')",
            (event_id,),
        ).fetchone()[0] == 1
        assert owner.execute(
            "SELECT organization_id,binding_state FROM iot.admin_ingest_scope_projection "
            "WHERE message_id=%s",
            (late_message_id,),
        ).fetchone() == (organizations[0], "REBUILT_AFTER_GATEWAY_CHANGE")
        owner.execute(
            "UPDATE iot.gateways SET station_id=%s WHERE gateway_id=%s",
            (stations[1], late_gateway),
        )
        assert owner.execute(
            "SELECT organization_id FROM iot.admin_ingest_scope_projection WHERE message_id=%s",
            (late_message_id,),
        ).fetchone()[0] == organizations[0]
        migration_event = owner.execute(
            "SELECT event_id FROM iot.admin_ingest_scope_rebuild_events "
            "WHERE node_id='LATE-NODE' AND status='PENDING'"
        ).fetchone()[0]
        assert owner.execute(
            "SELECT iot.rebuild_admin_ingest_scope_projection(%s,'release-test',"
            "'verified gateway station migration')",
            (migration_event,),
        ).fetchone()[0] == 1
        assert owner.execute(
            "SELECT organization_id,binding_state FROM iot.admin_ingest_scope_projection "
            "WHERE message_id=%s",
            (late_message_id,),
        ).fetchone() == (organizations[1], "REBUILT_AFTER_GATEWAY_CHANGE")
        assert owner.execute(
            "SELECT count(*) FROM iot.audit_logs WHERE action='INGEST_SCOPE_PROJECTION_REBUILT' "
            "AND object_id='LATE-NODE'"
        ).fetchone()[0] == 2

    with client_for("org_admin") as org_client:
        response = org_client.get(
            "/api/iot/admin/v1/ingest/messages?status=RECEIVED",
            headers={"Origin": ORIGIN},
        )
        assert response.status_code == 200
        assert all(item["message_id"] != str(late_message_id) for item in response.json()["data"])
    with client_for("outsider") as outsider:
        response = outsider.get(
            "/api/iot/admin/v1/ingest/messages?status=RECEIVED",
            headers={"Origin": ORIGIN},
        )
        assert response.status_code == 200
        assert [item["message_id"] for item in response.json()["data"]] == [str(late_message_id)]

    with client_for("auditor") as auditor:
        first = auditor.get(
            "/api/iot/admin/v1/ingest/rejections?limit=200",
            headers={"Origin": ORIGIN},
        )
        assert first.status_code == 200, first.text
        assert len(first.json()["data"]) == 200
        assert first.headers.get("X-Next-Cursor")
        assert "remote_address" not in first.text
        assert "never-return-rejection" not in first.text
        second = auditor.get(
            "/api/iot/admin/v1/ingest/rejections",
            params={"limit": 200, "cursor": first.headers["X-Next-Cursor"]},
            headers={"Origin": ORIGIN},
        )
        assert second.status_code == 200
        assert len(second.json()["data"]) == 8

    # A large fixture proves that projection pages, the incremental rejection
    # summary, and health probes remain bounded.
    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        owner.execute(
            "INSERT INTO iot.ingest_messages(fingerprint,observation_key,node_id,metric_code,"
            "source_type,quality,time_source,raw_json,status,attempts,received_at,processed_at) "
            "SELECT encode(digest('bulk-f-'||value,'sha256'),'hex'),"
            "encode(digest('bulk-o-'||value,'sha256'),'hex'),"
            "CASE value%3 WHEN 0 THEN 'OPS-NODE-0' WHEN 1 THEN 'OPS-NODE-1' "
            "ELSE 'UNBOUND-BULK' END,41206,'DEVICE','GOOD',"
            "'DEVICE_RTC','{}','PROCESSED',1,now()-value*interval '1 millisecond',"
            "now()-value*interval '1 millisecond' FROM generate_series(1,200000) value"
        )
        owner.execute(
            "INSERT INTO iot.ingest_rejections(reason_code,safe_excerpt,created_at) "
            "SELECT 'bulk_'||lpad(value::text,6,'0'),"
            "'sha256='||encode(digest('rejection-'||value,'sha256'),'hex')||' bytes=1',"
            "now()-value*interval '1 millisecond' FROM generate_series(1,200000) value"
        )
        owner.execute("ANALYZE iot.ingest_messages")
        owner.execute("ANALYZE iot.ingest_rejection_summary")
        owner.execute("ANALYZE iot.admin_ingest_scope_projection")
        owner.execute(
            """CREATE OR REPLACE FUNCTION admin_rpc.test_projection_explain(
              organization_filter uuid,station_filter uuid) RETURNS json
              LANGUAGE plpgsql SECURITY DEFINER
              SET search_path=pg_catalog,iam,iot AS $$
              DECLARE result json;
              BEGIN
                IF organization_filter IS NULL THEN
                  EXECUTE 'EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON)
                    SELECT message_id FROM iot.admin_ingest_scope_projection
                    WHERE status=''PROCESSED''
                    ORDER BY received_at DESC,message_id DESC LIMIT 201' INTO result;
                ELSE
                  EXECUTE 'EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON)
                    SELECT message_id FROM iot.admin_ingest_scope_projection
                    WHERE organization_id=$1 AND station_id=$2 AND status=''PROCESSED''
                    ORDER BY received_at DESC,message_id DESC LIMIT 201'
                    INTO result USING organization_filter,station_filter;
                END IF;
                RETURN result;
              END $$;
              ALTER FUNCTION admin_rpc.test_projection_explain(uuid,uuid)
                OWNER TO huahai_admin_data_rpc_owner;
              REVOKE ALL ON FUNCTION admin_rpc.test_projection_explain(uuid,uuid) FROM PUBLIC;
              GRANT EXECUTE ON FUNCTION admin_rpc.test_projection_explain(uuid,uuid)
                TO huahai_admin_login"""
        )
        plans = [
            owner.execute(
                "EXPLAIN (FORMAT JSON) SELECT reason_code FROM iot.ingest_rejection_summary "
                "ORDER BY last_seen_at DESC,reason_code LIMIT 201"
            ).fetchone()[0],
            owner.execute(
                "EXPLAIN (FORMAT JSON) SELECT processed_at FROM iot.admin_ingest_scope_projection "
                "WHERE status='PROCESSED' AND processed_at IS NOT NULL "
                "ORDER BY processed_at DESC,message_id DESC LIMIT 1"
            ).fetchone()[0],
        ]
        rendered_plans = [str(plan) for plan in plans]
        assert all("Seq Scan" not in plan for plan in rendered_plans)
        assert "ingest_rejection_summary_ops_page_idx" in rendered_plans[0]
        assert "admin_ingest_scope_global_processed_idx" in rendered_plans[1]

    def projection_plan(raw_token: str, organization_id: object | None, station_id: object | None):
        with connect_as_login() as connection:
            connection.execute(
                "SELECT iam.authorize_request(%s,'telemetry.read',NULL,NULL)",
                (token_hash(raw_token),),
            ).fetchone()
            return connection.execute(
                "SELECT admin_rpc.test_projection_explain(%s,%s)",
                (organization_id, station_id),
            ).fetchone()[0]

    tenant_plan = projection_plan(raw_tokens["org_admin"], organizations[0], stations[0])
    global_plan = projection_plan(raw_tokens["platform"], None, None)
    tenant_rendered = str(tenant_plan)
    global_rendered = str(global_plan)
    assert "Seq Scan" not in tenant_rendered
    assert "admin_ingest_scope_org_station_status_page_idx" in tenant_rendered
    assert "Seq Scan" not in global_rendered
    assert any(
        index_name in global_rendered
        for index_name in (
            "admin_ingest_scope_global_page_idx",
            "admin_ingest_scope_global_status_page_idx",
        )
    )

    def rows_removed(value: object) -> int:
        if isinstance(value, dict):
            return int(value.get("Rows Removed by Filter", 0)) + sum(
                rows_removed(child) for child in value.values()
            )
        if isinstance(value, list):
            return sum(rows_removed(child) for child in value)
        return 0

    assert rows_removed(tenant_plan) < 1_000
    assert rows_removed(global_plan) < 1_000
    started = time.perf_counter()
    with client_for("org_admin") as org_client:
        response = org_client.get(
            "/api/iot/admin/v1/ingest/messages?status=PROCESSED&limit=200",
            headers={"Origin": ORIGIN},
        )
        assert response.status_code == 200
        assert len(response.json()["data"]) == 200
        assert all(item["organization_id"] == str(organizations[0]) for item in response.json()["data"])
        health = org_client.get(
            "/api/iot/admin/v1/system/health", headers={"Origin": ORIGIN}
        )
        assert health.status_code == 200
    assert time.perf_counter() - started < 2.0

    with TestClient(app) as anonymous:
        assert anonymous.get("/healthz").status_code == 200
        assert anonymous.get("/readyz").status_code == 200

    with psycopg.connect(owner_dsn, autocommit=True) as owner:
        evidence_count = owner.execute("SELECT count(*) FROM iot.ingest_messages").fetchone()[0]
        summary_count = owner.execute(
            "SELECT count(*) FROM iot.ingest_rejection_summary"
        ).fetchone()[0]
        projection_count = owner.execute(
            "SELECT count(*) FROM iot.admin_ingest_scope_projection"
        ).fetchone()[0]
        owner.execute(_without_psql_meta(PROJECTION_ROLLBACK))
        assert owner.execute(
            "SELECT status FROM iam.schema_migrations "
            "WHERE migration_key='014_admin_ingest_scope_projection'"
        ).fetchone()[0] == "ROLLED_BACK_PRESERVED"
        assert owner.execute("SELECT count(*) FROM iot.ingest_messages").fetchone()[0] == evidence_count
        assert owner.execute(
            "SELECT count(*) FROM iot.ingest_rejection_summary"
        ).fetchone()[0] == summary_count
        assert owner.execute(
            "SELECT count(*) FROM iot.admin_ingest_scope_projection"
        ).fetchone()[0] == projection_count
        with TestClient(app) as rolled_back_client:
            readiness = rolled_back_client.get("/readyz")
            assert readiness.status_code == 503
            assert readiness.json()["error"]["reason_code"] == "ADMIN_DEPENDENCY_UNAVAILABLE"
        owner.execute(_without_psql_meta(PROJECTION))
    assert repository.readiness() is True
