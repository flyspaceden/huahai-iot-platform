"""Real HTTP and PostgreSQL checks for grants, surface isolation and company boundaries.

后台权限按现行模型造数据：测试人员是小程序成员的电脑影子账号（sms_<摘要>、只有 VIEWER），
按职责（farm.company_memberships.role_code → farm.role_default_items）派生，再叠加个人调整
（farm.member_permission_overrides）。旧的按人功能权限接口已删除。
"""
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.function_permissions import FunctionPermissionService
from huahai_iot_admin.models import AdminSession
from huahai_iot_admin.postgres_repository import PostgresAdminRepository, PostgresPgpTotpDecryptor
from huahai_iot_admin.security import hash_admin_password, token_hash
from huahai_iot_farm.local_fixture import LOCAL_IDS, LOCAL_PROFILES

P = "/api/iot/admin/v1"
PRIVATE = Path(__file__).resolve().parents[2] / ".local" / "farm-dev"
ROLE = "OBSERVER"  # 只读职责：与旧 VIEWER 基线相比少 alert:read / change_request:read / feeding:read


def owner():
    c = psycopg.connect((PRIVATE / "owner-dsn").read_text())
    assert c.info.dbname == "huahai_farm_local_20261015"
    return c


def join(uid, organization, role=ROLE):
    """成员影子账号在该公司有在用成员关系（成员表触发器同步补公司范围）。"""
    with owner() as c:
        person = c.execute(
            "SELECT user_id FROM farm.business_users WHERE linked_admin_user_id=%s", (uid,)
        ).fetchone()[0]
        c.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
            "VALUES(%s,%s,%s,'ALL_COMPANY')",
            (organization, person, role),
        )


def adjust(uid, organization, grants):
    """个人调整：整体替换该成员在该公司的覆盖码。

    与农事侧 members/{id}/adjustments 写同一张表、同样按码存（接口按清单项换算成码，这里直接给码）。
    """
    with owner() as c:
        membership = c.execute(
            "SELECT m.membership_id FROM farm.company_memberships m "
            "JOIN farm.business_users b USING(user_id) "
            "WHERE b.linked_admin_user_id=%s AND m.organization_id=%s AND m.status='ACTIVE'",
            (uid, organization),
        ).fetchone()[0]
        c.execute(
            "DELETE FROM farm.member_permission_overrides WHERE organization_id=%s AND membership_id=%s",
            (organization, membership),
        )
        for item in grants:
            c.execute(
                "INSERT INTO farm.member_permission_overrides"
                "(organization_id,membership_id,permission_code,allowed,updated_by) VALUES(%s,%s,%s,%s,%s)",
                (organization, membership, item["permission_code"], item["allowed"],
                 LOCAL_PROFILES["admin"]),
            )


def screen_only(uid, organization, grants=()):
    """只大屏使用面没有对应的职责项，仍记在账号的 iam.function_permission_sets。

    写法同 scripts/farm/local_admin_fixture.py 给 screen 档写的那一行。
    """
    actor = json.loads((PRIVATE / "local-admin.json").read_text())["profiles"]["platform"]["user_id"]
    with owner() as c:
        c.execute(
            "INSERT INTO iam.function_permission_sets AS p"
            "(user_id,organization_id,version,grants,surface_mode,updated_by) "
            "VALUES(%s,%s,1,%s,'SCREEN_ONLY',%s) ON CONFLICT(user_id,organization_id) DO UPDATE SET "
            "version=p.version+1,grants=EXCLUDED.grants,surface_mode='SCREEN_ONLY',"
            "updated_by=EXCLUDED.updated_by,updated_at=now()",
            (uid, organization, Jsonb(list(grants)), actor),
        )


def sign_in(client, uid, *, assurance=True):
    """成员影子账号不能用 sms_ 登录名做密码登录：直接签一张会话。

    未开登录验证器时密码登录的会话 mfa_assurance=True，默认与之一致。
    """
    now, cookie, csrf = datetime.now(UTC), uuid4().hex * 2, uuid4().hex * 2
    with owner() as c:
        version = c.execute("SELECT version FROM iam.admin_users WHERE user_id=%s", (uid,)).fetchone()[0]
    client.app.state.admin_repository.create_session(
        AdminSession(
            session_id=str(uuid4()),
            family_id=str(uuid4()),
            user_id=uid,
            user_version=version,
            token_hash=token_hash(cookie),
            csrf_hash=token_hash(csrf),
            issued_at=now,
            last_seen_at=now,
            idle_expires_at=now + timedelta(minutes=15),
            absolute_expires_at=now + timedelta(hours=1),
            auth_time=now,
            mfa_assurance=assurance,
        )
    )
    client.cookies.clear()
    client.cookies.set("huahai_admin_session", cookie)
    client.headers["X-CSRF-Token"] = csrf
    return client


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
    # 成员电脑影子账号：sms_<64 位十六进制>、只有 VIEWER、关联一个农事成员，按职责派生后台权限。
    uid, login = str(uuid4()), "sms_" + hashlib.sha256(uuid4().bytes).hexdigest()
    with owner() as connection:
        connection.execute("INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,"
                           "status) VALUES(%s,%s,'HTTP授权测试人员',%s,'ACTIVE')",
                           (uid, login, hash_admin_password(uuid4().hex)))
        connection.execute("INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE role_code='VIEWER'", (uid,))
        connection.execute("INSERT INTO farm.business_users(display_name,linked_admin_user_id) "
                           "VALUES('HTTP授权测试人员',%s)", (uid,))
    join(uid, LOCAL_IDS["organization_id"])
    viewer = TestClient(app, base_url="http://127.0.0.1:4192", headers={"Origin": "http://127.0.0.1:4192"})
    clients["viewer"] = sign_in(viewer, uid)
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
    viewer = clients["viewer"]
    company = LOCAL_IDS["organization_id"]
    adjust(uid, company, [
        {"permission_code": "station:update", "allowed": True},
        {"permission_code": "batch:read", "allowed": False}])
    body = {"organization_id": company, "name": "本地权限测试基地", "station_type": "AQUACULTURE"}
    created = viewer.post(P + "/stations", json=body, headers={"Idempotency-Key": str(uuid4())})
    assert created.status_code == 201, created.text
    assert viewer.get(P + "/me").json()["data"]["roles"] == ["VIEWER"]
    assert viewer.get(P + "/batches").status_code == 403
    assert viewer.post(P + "/sensors", json={"gateway_id": str(uuid4()), "metric_code": 41206},
                       headers={"Idempotency-Key": str(uuid4())}).status_code == 403
    body["organization_id"] = LOCAL_IDS["other_organization_id"]
    assert viewer.post(P + "/stations", json=body, headers={"Idempotency-Key": str(uuid4())}).status_code == 403
