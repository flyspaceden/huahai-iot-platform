"""Real HTTP and PostgreSQL checks for grants, surface isolation and company boundaries."""
import json
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.function_permissions import FunctionPermissionService
from huahai_iot_admin.postgres_repository import PostgresAdminRepository, PostgresPgpTotpDecryptor
from huahai_iot_admin.security import hash_admin_password
from huahai_iot_farm.local_fixture import LOCAL_IDS

P = "/api/iot/admin/v1"
PRIVATE = Path(__file__).resolve().parents[2] / ".local" / "farm-dev"


@pytest.fixture(scope="module")
def http_environment():
    if not (PRIVATE / "local-admin.json").exists():
        pytest.skip("explicit local IAM fixture not installed")
    material = json.loads((PRIVATE / "local-admin.json").read_text())
    def connect():
        c = psycopg.connect((PRIVATE / "admin-dsn").read_text())
        assert c.info.dbname == "huahai_farm_local_20261015"
        return c
    repository = PostgresAdminRepository(connect_factory=connect,
        totp_decryptor=PostgresPgpTotpDecryptor(connect, {"farm-local": material["totp_key"]}))
    app = create_admin_app(repository=repository,
        function_permission_service=FunctionPermissionService(repository),
        settings=AdminSettings(allowed_origins=frozenset({"http://127.0.0.1:4192"}),
            allow_insecure_loopback=True, cookie_secure=False, session_cookie_name="huahai_admin_session",
            mfa_cookie_name="huahai_admin_mfa",
            require_login_mfa=False, screens_enabled=True, disease_demo_enabled=True))
    clients = {}
    for name in ("platform", "owner", "screen", "other_owner"):
        profile = material["profiles"][name]
        client = TestClient(app, base_url="http://127.0.0.1:4192", headers={"Origin": "http://127.0.0.1:4192"})
        response = client.post(P + "/auth/login", json={"login_name": profile["login_name"], "password": profile["password"]})
        assert response.status_code == 200
        client.headers["X-CSRF-Token"] = response.json()["data"]["csrf_token"]
        clients[name] = client
    uid, login, password = str(uuid4()), "http-fixture-" + uuid4().hex, uuid4().hex
    with psycopg.connect((PRIVATE / "owner-dsn").read_text()) as connection:
        connection.execute("INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status) VALUES(%s,%s,'HTTP授权测试人员',%s,'ACTIVE')",
                           (uid, login, hash_admin_password(password)))
        connection.execute("INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE role_code='VIEWER'", (uid,))
        connection.execute("INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)", (uid, LOCAL_IDS["organization_id"]))
    viewer = TestClient(app, base_url="http://127.0.0.1:4192", headers={"Origin": "http://127.0.0.1:4192"})
    response = viewer.post(P + "/auth/login", json={"login_name": login, "password": password})
    assert response.status_code == 200
    viewer.headers["X-CSRF-Token"] = response.json()["data"]["csrf_token"]
    clients["viewer"] = viewer
    yield clients, uid
    for client in clients.values():
        client.close()


def test_screen_only_can_restore_identity_and_read_screen_but_not_admin(http_environment):
    clients, _ = http_environment
    screen = clients["screen"]
    me = screen.get(P + "/me")
    assert me.status_code == 200
    assert me.json()["data"]["function_access"]["surface_mode"] == "SCREEN_ONLY"
    assert screen.get(P + "/screens").status_code == 200
    assert screen.get(P + "/stations").status_code == 403
    assert screen.get(P + "/users").status_code == 403
    assert screen.get(P + "/stations/" + LOCAL_IDS["station_id"] + "/screen-draft").status_code == 403


def test_explicit_grant_enables_one_real_write_without_broad_role_or_other_company(http_environment):
    clients, uid = http_environment
    platform, viewer = clients["platform"], clients["viewer"]
    company = LOCAL_IDS["organization_id"]
    route = P + f"/organizations/{company}/users/{uid}/function-permissions"
    current = platform.get(route)
    assert current.status_code == 200
    response = platform.put(route, json={"client_command_id": str(uuid4()),
        "expected_version": current.json()["data"]["version"], "surface_mode": "BACKEND_AND_SCREEN",
        "reason": "隔离本地：验证单项授权", "grants": [
            {"permission_code": "station:update", "allowed": True},
            {"permission_code": "batch:read", "allowed": False}]})
    assert response.status_code == 200
    body = {"organization_id": company, "name": "本地权限测试基地", "station_type": "AQUACULTURE"}
    created = viewer.post(P + "/stations", json=body, headers={"Idempotency-Key": str(uuid4())})
    assert created.status_code == 201, created.text
    assert viewer.get(P + "/me").json()["data"]["roles"] == ["VIEWER"]
    assert viewer.get(P + "/batches").status_code == 403
    assert viewer.post(P + "/sensors", json={"gateway_id": str(uuid4()), "metric_code": 41206},
                       headers={"Idempotency-Key": str(uuid4())}).status_code == 403
    body["organization_id"] = LOCAL_IDS["other_organization_id"]
    assert viewer.post(P + "/stations", json=body, headers={"Idempotency-Key": str(uuid4())}).status_code == 403


def test_other_company_owner_cannot_manage_this_company_people(http_environment):
    clients, uid = http_environment
    route = P + f"/organizations/{LOCAL_IDS['organization_id']}/users/{uid}/function-permissions"
    assert clients["other_owner"].get(route).status_code == 403
    assert clients["platform"].get(route).status_code == 200


def test_function_permission_conflicts_return_structured_http_errors(http_environment):
    clients, uid = http_environment
    platform = clients["platform"]
    route = P + f"/organizations/{LOCAL_IDS['organization_id']}/users/{uid}/function-permissions"
    version = platform.get(route).json()["data"]["version"]
    body = {"client_command_id": str(uuid4()), "expected_version": version + 1,
            "surface_mode": "BACKEND_AND_SCREEN", "reason": "本地测试过期版本", "grants": []}
    response = platform.put(route, json=body, headers={"If-Match": f'"{version}"'})
    assert response.status_code == 422
    assert response.json()["error"]["reason_code"] == "VERSION_HEADER_MISMATCH"
    for malformed in [f'"{version + 1}', f'{version + 1}"']:
        assert platform.put(route, json=body, headers={"If-Match": malformed}).status_code == 422
    response = platform.put(route, json=body)
    assert response.status_code == 409
    assert response.json()["error"]["reason_code"] == "VERSION_CONFLICT"
    assert platform.get(route).json()["data"]["version"] == version
