"""独立临时PG完整MQTT链演练，只写申请/审核，不运行Broker或worker。"""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.function_permissions import FunctionPermissionService
from huahai_iot_admin.models import AdminSession
from huahai_iot_admin.postgres_repository import PostgresAdminRepository, PostgresPgpTotpDecryptor
from huahai_iot_admin.security import token_hash

ROOT = Path(__file__).resolve().parents[2]
PRIVATE = ROOT / ".local/farm-dev"
P = "/api/iot/admin/v1"


@pytest.fixture(scope="module")
def mqtt_environment():
    file = Path(os.environ.get("HUAI_MQTT_FUNCTION_TEST_DSN_FILE", PRIVATE / "mqtt-rehearsal-owner-dsn"))
    if not file.exists():
        pytest.skip("独立完整MQTT链数据库未配置")
    owner_dsn = file.read_text().strip()
    with psycopg.connect(owner_dsn) as c:
        assert c.info.dbname == "huahai_farm_mqtt_grants_test_20261016"
        database = c.info.dbname
        assert c.execute(
            "SELECT to_regprocedure('admin_rpc.mqtt_submit(jsonb,text,uuid)') IS NOT NULL"
        ).fetchone()[0]
        # 重复安装不得回退最新014函数的设备证明、源策略或续期语义。
        before = c.execute(
            "SELECT pg_get_functiondef('admin_rpc.mqtt_request(jsonb,text,uuid)'::regprocedure)"
        ).fetchone()[0]
        migration = (ROOT / "sql/postgresql/permissions/006_mqtt_function_grants.sql").read_text()
        c.execute(migration)
        c.execute(migration)
        after = c.execute(
            "SELECT pg_get_functiondef('admin_rpc.mqtt_request(jsonb,text,uuid)'::regprocedure)"
        ).fetchone()[0]
        assert "mqtt_station_source_policy" in before and "mqtt_station_source_policy" in after
        assert "prior.status='APPLIED'" in before and "prior.status='APPLIED'" in after
        assert c.execute(
            "SELECT pg_get_functiondef('iot.mqtt_require_device_rotation_proof()'::regprocedure)"
        ).fetchone()[0]
    material = json.loads((PRIVATE / "local-admin.json").read_text())
    admin_dsn = make_conninfo(
        **(conninfo_to_dict((PRIVATE / "mqtt-rehearsal-admin-dsn").read_text()) | {"dbname": database})
    )

    def connect():
        c = psycopg.connect(admin_dsn)
        assert c.info.dbname == database and c.info.user == "huahai_admin_login"
        return c

    repo = PostgresAdminRepository(
        connect_factory=connect,
        totp_decryptor=PostgresPgpTotpDecryptor(connect, {"farm-local": material["totp_key"]}),
    )
    app = create_admin_app(
        repository=repo,
        function_permission_service=FunctionPermissionService(repo),
        settings=AdminSettings(
            allowed_origins=frozenset({"http://127.0.0.1:4192"}),
            allow_insecure_loopback=True,
            cookie_secure=False,
            session_cookie_name="huahai_admin_session",
            mfa_cookie_name="huahai_admin_mfa",
            require_login_mfa=False,
        ),
    )
    org, other_org, station, other_station = [str(uuid4()) for _ in range(4)]
    actor = material["profiles"]["platform"]["user_id"]
    actors, clients = {}, {}
    with psycopg.connect(owner_dsn) as c:
        for company, target in ((org, station), (other_org, other_station)):
            c.execute(
                "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'独立MQTT授权测试')",
                (company,),
            )
            c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (company,))
            c.execute(
                "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type,source_type,data_truth) "
                "VALUES(%s,%s,%s,'独立MQTT测试（非现场）','AQUACULTURE','TEST_GENERATOR','TEST_ONLY')",
                (target, company, "MQ-" + uuid4().hex),
            )
            c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (target,))
        for name, permissions, confirmed in (
            ("requester", ["gateway:update", "gateway:activate"], False),
            ("reviewer", ["gateway:activate"], True),
        ):
            uid = str(uuid4())
            actors[name] = uid
            c.execute(
                "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) "
                "VALUES(%s,%s,'MQTT独立授权测试','$argon2id$fixture-only','ACTIVE',%s)",
                (uid, uuid4().hex, "ENROLLED" if confirmed else "NOT_ENROLLED"),
            )
            c.execute(
                "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE role_code='VIEWER'",
                (uid,),
            )
            for company in (org, other_org):
                c.execute(
                    "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
                    (uid, company),
                )
                c.execute(
                    "INSERT INTO iam.function_permission_sets(user_id,organization_id,grants,updated_by) VALUES(%s,%s,%s,%s)",
                    (
                        uid,
                        company,
                        Jsonb([{"permission_code": code, "allowed": company == org} for code in permissions]),
                        actor,
                    ),
                )
            if confirmed:
                c.execute(
                    "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,enrolled_at,confirmed_at) "
                    "SELECT %s,secret_ciphertext,key_version,enrolled_at,confirmed_at FROM iam.admin_mfa_credentials "
                    "WHERE user_id=%s AND revoked_at IS NULL",
                    (uid, material["profiles"]["owner"]["user_id"]),
                )

    def session(name, assurance=True):
        uid, now, raw, csrf = actors[name], datetime.now(UTC), uuid4().hex * 2, uuid4().hex * 2
        with psycopg.connect(owner_dsn) as c:
            version = c.execute("SELECT version FROM iam.admin_users WHERE user_id=%s", (uid,)).fetchone()[0]
        repo.create_session(
            AdminSession(
                session_id=str(uuid4()),
                family_id=str(uuid4()),
                user_id=uid,
                user_version=version,
                token_hash=token_hash(raw),
                csrf_hash=token_hash(csrf),
                issued_at=now,
                last_seen_at=now,
                idle_expires_at=now + timedelta(minutes=15),
                absolute_expires_at=now + timedelta(hours=1),
                auth_time=now,
                mfa_assurance=assurance,
            )
        )
        client = TestClient(
            app,
            base_url="http://127.0.0.1:4192",
            headers={"Origin": "http://127.0.0.1:4192", "X-CSRF-Token": csrf},
        )
        client.cookies.set("huahai_admin_session", raw)
        return client

    actors["platform"] = actor
    for name in actors:
        clients[name] = session(name)
    yield {
        "owner": owner_dsn,
        "org": org,
        "other_org": other_org,
        "station": station,
        "other_station": other_station,
        "actors": actors,
        "clients": clients,
        "session": session,
    }
    for client in clients.values():
        client.close()


def gateway(env, station=None):
    with psycopg.connect(env["owner"]) as c:
        return str(
            c.execute(
                "INSERT INTO iot.gateways(station_id,gateway_code,node_id) VALUES(%s,%s,%s) RETURNING gateway_id",
                (station or env["station"], uuid4().hex, uuid4().hex),
            ).fetchone()[0]
        )


def submit(client, env, target, key=None, **changes):
    body = {
        "station_id": env["station"],
        "gateway_id": target,
        "action": "ENROLL",
        "expected_version": 0,
        "reason": "本地精确授权演练",
        **changes,
    }
    return client.post(P + "/mqtt/requests", json=body, headers={"Idempotency-Key": key or str(uuid4())})


def deny_parent_reads(env, name):
    # 旧的按人功能权限接口已删除。本用例的申请人／复核人是夹具直接写
    # iam.function_permission_sets 的旧后台账号（独立 MQTT 演练库早于职责体系），
    # 这里同样直接改这两行：只收回 station:read / gateway:read，其余授权不变。
    with psycopg.connect(env["owner"]) as c:
        for organization in (env["org"], env["other_org"]):
            row = c.execute(
                "SELECT grants FROM iam.function_permission_sets "
                "WHERE user_id=%s AND organization_id=%s FOR UPDATE",
                (env["actors"][name], organization),
            ).fetchone()
            grants = {item["permission_code"]: item["allowed"] for item in row[0]}
            grants.update({"station:read": False, "gateway:read": False})
            c.execute(
                "UPDATE iam.function_permission_sets SET grants=%s,version=version+1,updated_at=now() "
                "WHERE user_id=%s AND organization_id=%s",
                (
                    Jsonb([{"permission_code": k, "allowed": v} for k, v in sorted(grants.items())]),
                    env["actors"][name],
                    organization,
                ),
            )


def test_viewer_grant_submits_idempotently_without_role_or_company_expansion(mqtt_environment):
    env = mqtt_environment
    client = env["clients"]["requester"]
    target = gateway(env)
    key = str(uuid4())
    station = client.get(P + "/mqtt/stations/" + env["station"])
    assert station.status_code == 200, station.text
    assert station.json()["data"]["actions"]["request"] is True
    deny_parent_reads(env, "requester")
    assert client.get(P + "/stations").status_code == 403
    assert client.get(P + "/mqtt/stations/" + env["station"]).status_code == 403
    response = submit(client, env, target, key)
    assert response.status_code == 202, response.text
    assert response.json()["data"]["status"] == "PENDING_REVIEW"
    assert submit(client, env, target, key).json()["data"]["id"] == response.json()["data"]["id"]
    assert submit(client, env, target, key, reason="不同内容").status_code == 409
    assert client.get(P + "/me").json()["data"]["roles"] == ["VIEWER"]
    foreign = gateway(env, env["other_station"])
    assert submit(client, env, foreign, station_id=env["other_station"]).status_code in {403, 404}
    with psycopg.connect(env["owner"]) as c:
        assert (
            c.execute("SELECT count(*) FROM iot.mqtt_identities WHERE gateway_id=%s", (target,)).fetchone()[0]
            == 0
        )


def test_review_requires_confirmed_mfa_distinct_person_and_original_version(mqtt_environment):
    env = mqtt_environment
    target = gateway(env)
    applicant = env["clients"]["requester"]
    reviewer = env["clients"]["reviewer"]
    request = submit(applicant, env, target).json()["data"]
    path = P + "/mqtt/requests/" + request["id"] + "/review"

    def review(client, version=1):
        return client.post(
            path,
            json={"decision": "APPROVE", "version": version, "note": "独立复核"},
            headers={"If-Match": str(version), "Idempotency-Key": str(uuid4())},
        )

    assert review(applicant).status_code == 403
    # 补齐同一申请人的MFA后仍须被原双人规则拒绝，而不是仅因缺MFA失败。
    material = json.loads((PRIVATE / "local-admin.json").read_text())
    with psycopg.connect(env["owner"]) as c:
        c.execute(
            "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,enrolled_at,confirmed_at) "
            "SELECT %s,secret_ciphertext,key_version,enrolled_at,confirmed_at FROM iam.admin_mfa_credentials "
            "WHERE user_id=%s AND revoked_at IS NULL",
            (env["actors"]["requester"], material["profiles"]["owner"]["user_id"]),
        )
        c.execute(
            "UPDATE iam.admin_users SET mfa_status='ENROLLED' WHERE user_id=%s", (env["actors"]["requester"],)
        )
    env["clients"]["requester"] = env["session"]("requester")
    applicant.close()
    denied = review(env["clients"]["requester"])
    assert denied.status_code == 403 and denied.json()["error"]["reason_code"] == "MQTT_REVIEW_FORBIDDEN"
    with env["session"]("reviewer", False) as weak:
        assert review(weak).status_code == 403
    available = reviewer.get(P + "/mqtt/stations/" + env["station"])
    assert available.status_code == 200, available.text
    assert (
        next(item for item in available.json()["data"]["requests"] if item["id"] == request["id"])[
            "can_review"
        ]
        is True
    )
    deny_parent_reads(env, "reviewer")
    assert reviewer.get(P + "/stations").status_code == 403
    assert reviewer.get(P + "/mqtt/stations/" + env["station"]).status_code == 403
    assert review(reviewer, 9).status_code == 409
    response = review(reviewer)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "APPROVED"
    with psycopg.connect(env["owner"]) as c:
        row = c.execute(
            "SELECT actor_id,reviewer_id,review_policy FROM iot.mqtt_admin_requests WHERE id=%s",
            (request["id"],),
        ).fetchone()
        assert row[0] != row[1] and row[2] == "DUAL"
        assert (
            c.execute("SELECT count(*) FROM iot.mqtt_identities WHERE gateway_id=%s", (target,)).fetchone()[0]
            == 0
        )


def test_existing_direct_mode_and_latest_projection_are_preserved(mqtt_environment):
    env = mqtt_environment
    target = gateway(env)
    with psycopg.connect(env["owner"]) as c:
        c.execute("UPDATE iot.simple_device_management SET enabled=true,reason='独立临时库兼容演练'")
    try:
        response = submit(env["clients"]["requester"], env, target)
        assert response.status_code == 202, response.text
        assert response.json()["data"]["review_policy"] == "DIRECT_LOGIN"
        assert response.json()["data"]["status"] == "APPROVED"
        row = env["clients"]["platform"].get(P + "/mqtt/stations/" + env["station"])
        assert row.status_code == 200, row.text
        identity = next(item for item in row.json()["data"]["identities"] if item["gateway_id"] == target)
        assert "can_renew" in identity
        with psycopg.connect(env["owner"]) as c:
            assert (
                c.execute(
                    "SELECT count(*) FROM iot.mqtt_identities WHERE gateway_id=%s", (target,)
                ).fetchone()[0]
                == 0
            )
    finally:
        with psycopg.connect(env["owner"]) as c:
            c.execute("UPDATE iot.simple_device_management SET enabled=false,reason='演练恢复默认关闭'")
