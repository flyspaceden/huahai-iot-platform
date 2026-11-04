"""A base-wide IAM viewer must not bypass the member's pond scope via old routes."""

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
from huahai_iot_farm import FarmService, PostgresFarmRepository
from huahai_iot_farm.local_fixture import LOCAL_IDS as I

PRIVATE = Path(__file__).resolve().parents[2] / ".local/farm-dev"
ADMIN = "/api/iot/admin/v1"
FARM = "/api/iot/farm/v1"
ORG = FARM + "/organizations/" + I["organization_id"]


def test_old_batch_and_inspection_routes_intersect_farm_scope(tmp_path):
    if not (PRIVATE / "local-admin.json").exists():
        pytest.skip("explicit task-local IAM and farm database required")
    material = json.loads((PRIVATE / "local-admin.json").read_text())

    def connect(role):
        connection = psycopg.connect((PRIVATE / f"{role}-dsn").read_text())
        assert connection.info.dbname == "huahai_farm_local_20261015"
        return connection

    repo = PostgresAdminRepository(connect_factory=lambda: connect("admin"),
        totp_decryptor=PostgresPgpTotpDecryptor(lambda: connect("admin"), {"farm-local": material["totp_key"]}))
    farm = FarmService(PostgresFarmRepository(lambda: connect("runtime")),
                       private_storage_root=tmp_path, local_test_mode=True)
    origin = "http://127.0.0.1:4192"
    app = create_admin_app(repository=repo, farm_service=farm,
        function_permission_service=FunctionPermissionService(repo),
        settings=AdminSettings(allowed_origins=frozenset({origin}), allow_insecure_loopback=True,
            cookie_secure=False, session_cookie_name="huahai_admin_session",
            mfa_cookie_name="huahai_admin_mfa", require_login_mfa=False))

    def local(profile):
        client = TestClient(app)
        token = client.post(FARM + "/auth/local-session", json={"profile": profile}).json()["data"]["access_token"]
        client.headers["Authorization"] = "Bearer " + token
        token = client.post(FARM + "/auth/company-context", json={"organization_id": I["organization_id"]}).json()["data"]["access_token"]
        client.headers["Authorization"] = "Bearer " + token
        return client

    def post(client, path, values):
        response = client.post(path, json={"client_command_id": str(uuid4()), **values})
        assert response.status_code == 201, response.text
        return response.json()["data"]

    manager, farmer = local("admin"), local("farmer")
    units, batches = [], []
    for label in ["A", "B"]:
        unit = post(manager, ORG + "/units", {"group_id": I["group_id"], "unit_type": "POND", "name": "旧入口范围" + label + uuid4().hex[:8]})
        units.append(unit["unit_id"])
        batch = post(farmer, ORG + "/production/events", {"event_type": "STOCK", "unit_id": unit["unit_id"],
            "species_id": I["species_id"], "count": "100", "occurred_at": "2026-10-15T08:00:00+08:00"})
        batches.append(batch["batch_id"])
    uid, business, login, password = str(uuid4()), str(uuid4()), "scope-fixture-" + uuid4().hex, uuid4().hex
    with connect("owner") as connection:
        connection.execute("INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status) VALUES(%s,%s,'只负责A塘',%s,'ACTIVE')", (uid, login, hash_admin_password(password)))
        connection.execute("INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE role_code='VIEWER'", (uid,))
        connection.execute("INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)", (uid, I["organization_id"]))
        connection.execute("INSERT INTO farm.business_users(user_id,display_name,linked_admin_user_id) VALUES(%s,'只负责A塘',%s)", (business, uid))
        membership = connection.execute("INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) VALUES(%s,%s,'FARMER','SCOPED') RETURNING membership_id", (I["organization_id"], business)).fetchone()[0]
        connection.execute("INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by,valid_from) VALUES(%s,%s,%s,%s,now()-interval '1 day')", (I["organization_id"], membership, units[0], business))
    viewer = TestClient(app, base_url=origin, headers={"Origin": origin})
    response = viewer.post(ADMIN + "/auth/login", json={"login_name": login, "password": password})
    assert response.status_code == 200, response.text
    codes = ["FARM-" + identifier for identifier in batches]
    response = viewer.get(ADMIN + "/batches")
    assert response.status_code == 200, response.text
    visible = {row["batch_id"] for row in response.json()["data"]}
    assert batches[0] in visible and batches[1] not in visible
    assert viewer.get(ADMIN + "/batches/" + codes[0]).status_code == 200
    assert viewer.get(ADMIN + "/batches/" + codes[1]).status_code == 404
    account = material["profiles"]["owner"]
    owner = TestClient(app, base_url=origin, headers={"Origin": origin})
    response = owner.post(ADMIN + "/auth/login", json={"login_name": account["login_name"], "password": account["password"]})
    owner.headers["X-CSRF-Token"] = response.json()["data"]["csrf_token"]
    inspections = []
    for batch in batches:
        response = owner.post(ADMIN + "/inspections", headers={"Idempotency-Key": str(uuid4())},
            json={"batch_id": batch, "result_payload": {"local": "scope check"}})
        assert response.status_code == 201, response.text
        inspections.append(response.json()["data"]["inspection_id"])
    response = viewer.get(ADMIN + "/inspections")
    assert response.status_code == 200, response.text
    visible = {row["inspection_id"] for row in response.json()["data"]}
    assert inspections[0] in visible and inspections[1] not in visible
    assert viewer.get(ADMIN + "/inspections/" + inspections[1]).status_code == 404
    with connect("owner") as connection:
        connection.execute("UPDATE farm.member_scopes SET valid_until=now() WHERE membership_id=%s", (membership,))
    assert viewer.get(ADMIN + "/batches/" + codes[0]).status_code == 404
    assert viewer.get(ADMIN + "/stations").status_code == 200
