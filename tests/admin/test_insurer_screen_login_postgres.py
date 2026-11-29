"""保险公司查看授权第 3 期 Task 3：保险人员扫码登录电脑，保险电脑账号只能进保险接口。

后台（huahai_admin_login）与农事（huahai_farm_runtime）都真实连接本机任务专用测试库（已执行 070–075）；
保险公司和人用 insurer_scene 造（提交进库），扫码走真实小程序接口。只测主流程与安全边界：
登录后的用户信息是 INSURER_SCREEN、只放行登录信息 / 续期 / 退出 / 保险接口、其他一律 403 INSURER_SCREEN_ONLY，
按“账号登记在 iam.insurer_screen_accounts”判断（与登录方式无关）；
人员停用后不会退回普通后台账号；养殖成员不受影响。"""

import secrets
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.function_permissions import (
    PERMISSION_CATALOG,
    ROLE_DEFAULTS,
    FunctionPermissionService,
)
from huahai_iot_admin.models import AdminSession
from huahai_iot_admin.phone_auth import PhoneAuthService, PostgresPhoneStore, hmac_phone_hash
from huahai_iot_admin.phone_iam import PhoneIamService, PostgresPhoneIdentityStore
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.security import token_hash

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "farm"))
from insurer_scene import as_platform, ins, scene  # noqa: E402, F401
from test_insurers_070_postgres import _cmd  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
OWNER_DSN = ROOT / ".local/farm-dev/owner-dsn"
RUNTIME_DSN = ROOT / ".local/farm-dev/runtime-dsn"
ORIGIN, ADMIN, FARM = "https://insurer-screen.test", "/api/iot/admin/v1", "/api/iot/farm/v1"
SECRET = b"insurer-screen-test-only-secret-000000000"
SESSION_COOKIE = "__Host-huai_admin_session"

pytestmark = pytest.mark.skipif(
    not OWNER_DSN.exists() or not RUNTIME_DSN.exists(),
    reason="未起本机专用测试库（scripts/dev/live_test_db.sh up）",
)


def owner():
    dsn = OWNER_DSN.read_text().strip()
    parsed = conninfo_to_dict(dsn)
    assert parsed["host"] == "127.0.0.1" and parsed["dbname"] == "huahai_farm_local_20261015"
    return psycopg.connect(dsn)


def dsn_as(user):
    parsed = conninfo_to_dict(OWNER_DSN.read_text().strip())
    parsed["user"] = user
    return make_conninfo(**parsed)


class Sender:
    code = None

    def send(self, **kwargs):
        self.code = kwargs["code"]


@pytest.fixture(scope="module")
def apps(tmp_path_factory):
    with owner() as c:
        # 线上结构测试库只有表结构：补系统角色、权限目录与角色映射（与 test_qr_login_postgres 相同）。
        c.execute(
            "INSERT INTO iam.roles(role_code,name) VALUES('PLATFORM_SUPER_ADMIN','平台超级管理员'),"
            "('ORG_ADMIN','组织管理员'),('VIEWER','只读用户') ON CONFLICT (role_code) DO NOTHING"
        )
        for item in PERMISSION_CATALOG:
            resource, _, action = item["code"].partition(":")
            c.execute(
                "INSERT INTO iam.permissions(permission_code,resource,action,risk_level,"
                "maker_checker_required) VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (item["code"], resource, action or "access", item["risk_level"],
                 item["maker_checker_required"]),
            )
            c.execute(
                "INSERT INTO iam.function_permission_catalog(permission_code,label,group_code,platform_only) "
                "VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (item["code"], item["label"], item["group"], item["platform_only"]),
            )
        c.execute(
            "INSERT INTO iam.role_permissions(role_id,permission_id) SELECT r.role_id,p.permission_id "
            "FROM iam.roles r,iam.permissions p WHERE r.role_code='VIEWER' AND p.permission_code=ANY(%s) "
            "ON CONFLICT DO NOTHING",
            (list(ROLE_DEFAULTS["VIEWER"]),),
        )

    def clock():
        return datetime.now(UTC)

    def admin_connect():
        return psycopg.connect(dsn_as("huahai_admin_login"))

    from huahai_iot_farm.repository import PostgresFarmRepository
    from huahai_iot_farm.service import FarmService

    sender = Sender()
    repo = PostgresAdminRepository(connect_factory=admin_connect)
    otp = PhoneAuthService(PostgresPhoneStore(admin_connect), sender, SECRET)
    phone_service = PhoneIamService(
        repo, PostgresPhoneIdentityStore(admin_connect, None, repo), otp, clock, require_mfa=False
    )
    permissions = FunctionPermissionService(repo, clock=clock, require_mfa=False)
    admin = create_admin_app(
        repository=repo,
        phone_service=phone_service,
        now=clock,
        settings=AdminSettings(
            allowed_origins=frozenset({ORIGIN}), require_login_mfa=False, screens_enabled=True
        ),
        function_permission_service=permissions,
        qr_code_generator=lambda code: None,
        # 电脑会话调农事接口（/api/iot/farm/v1/…）经 farm_iam_authenticator → require_session
        farm_service=FarmService(
            PostgresFarmRepository(lambda: psycopg.connect(RUNTIME_DSN.read_text().strip())),
            private_storage_root=tmp_path_factory.mktemp("farm"),
            local_test_mode=True,
        ),
    )
    # 不带功能权限服务、也不带农事的部署（HUAI_FARM_ENABLED 不为 true 时就是这样）：扫码照装
    bare = create_admin_app(
        repository=repo,
        phone_service=phone_service,
        now=clock,
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False),
        qr_code_generator=lambda code: None,
    )
    return {"admin": admin, "bare": bare, "repo": repo, "permissions": permissions, "sender": sender,
            "clock": clock}


@pytest.fixture(autouse=True)
def fresh_create_budget(apps):
    apps["repo"].clear_login_failures("qr-create:testclient")


def browser(apps, app="admin"):
    return TestClient(apps[app], base_url=ORIGIN, headers={"Origin": ORIGIN})


def verify_phone(user_id):
    with owner() as c:
        c.execute("UPDATE farm.business_users SET phone_verified_at=now() WHERE user_id=%s", (user_id,))


def phone_of(user_id):
    with owner() as c:
        return c.execute("SELECT phone FROM farm.business_users WHERE user_id=%s", (user_id,)).fetchone()[0]


def qr_login(pc, mini):
    """电脑建挑战 → 小程序扫、确认 → 电脑轮询得到 AUTHENTICATED；返回轮询结果。"""
    created = pc.post(ADMIN + "/auth/qr/challenges")
    assert created.status_code == 200, created.text
    created = created.json()["data"]
    code = created["qr"]["text"].removeprefix("HUAHAI-LOGIN:")
    assert mini.post(FARM + f"/me/qr-login/{code}/scan").status_code == 200
    assert mini.post(FARM + f"/me/qr-login/{code}/confirm").status_code == 200
    done = pc.get(ADMIN + f"/auth/qr/challenges/{created['challenge_id']}")
    assert done.status_code == 200, done.text
    data = done.json()["data"]
    assert data["status"] == "AUTHENTICATED", data
    pc.headers["X-CSRF-Token"] = data["csrf_token"]
    return data


def sms_login(apps, pc, phone):
    with owner() as c:  # 同一手机号 60 秒内只发一次：把上一条验证码挪到 61 秒前
        c.execute(
            "UPDATE iam.phone_challenges SET created_at=created_at-interval '61 seconds' WHERE phone_hash=%s",
            (hmac_phone_hash(SECRET, phone),),
        )
    challenge = pc.post(ADMIN + "/auth/sms/challenges", json={"phone": phone})
    assert challenge.status_code == 200, challenge.text
    verified = pc.post(ADMIN + "/auth/sms/verify", json={
        "challenge_id": challenge.json()["data"]["challenge_id"], "code": apps["sender"].code,
        "phone": phone})
    assert verified.status_code == 200, verified.text
    data = verified.json()["data"]
    if data["status"] == "AUTHENTICATED":
        pc.headers["X-CSRF-Token"] = data["csrf_token"]
    return data


def direct_session(apps, account):
    """不经扫码、直接给这个电脑账号签一个会话（等同别的登录方式拿到的会话），返回 Cookie 值。"""
    user, now, raw = apps["repo"].get_user(str(account)), apps["clock"](), secrets.token_urlsafe(32)
    apps["repo"].create_session(AdminSession(
        session_id=uuid.uuid4().hex, family_id=uuid.uuid4().hex, user_id=user.user_id,
        user_version=user.version,
        token_hash=token_hash(raw), csrf_hash=token_hash(secrets.token_urlsafe(32)), issued_at=now,
        last_seen_at=now, idle_expires_at=now + timedelta(hours=1),
        absolute_expires_at=now + timedelta(hours=2),
        auth_time=now, mfa_assurance=False,
    ))
    return raw


def account_of(person):
    with owner() as c:
        return c.execute(
            "SELECT admin_user_id FROM iam.insurer_screen_accounts WHERE user_id=%s", (person,)
        ).fetchone()[0]


def denied(response):
    assert response.status_code == 403, response.text
    return response.json()["error"]["reason_code"]


BACKEND_ROUTES = [
    ("GET", ADMIN + "/organizations"),
    ("GET", ADMIN + "/users"),
    ("GET", ADMIN + "/screens"),
    ("GET", ADMIN + "/insurers"),
    ("GET", FARM + "/me/companies"),
]


def insurer_access(ins):  # noqa: F811
    return {
        "surface_mode": "INSURER_SCREEN", "effective_permissions": [], "route_permissions": [],
        "insurer": {"insurer_id": ins.insurer["insurer_id"], "name": ins.insurer["name"]},
        "insurer_account": "PERSON",
    }


def test_insurer_person_qr_login_lands_on_insurer_surface(apps, ins):  # noqa: F811
    verify_phone(ins.person)
    with browser(apps) as pc:
        data = qr_login(pc, ins.client)
        assert data["user"]["function_access"] == insurer_access(ins)
        with owner() as c:
            (account,) = c.execute(
                "SELECT admin_user_id FROM iam.insurer_screen_accounts WHERE user_id=%s", (ins.person,)
            ).fetchone()
            assert c.execute("SELECT count(*) FROM iam.user_organization_scopes WHERE user_id=%s",
                             (account,)).fetchone()[0] == 0
        assert data["user"]["user_id"] == str(account)
        me = pc.get(ADMIN + "/me")
        assert me.status_code == 200 and me.json()["data"]["function_access"] == insurer_access(ins)


def test_insurer_account_reaches_only_insurer_routes(apps, ins):  # noqa: F811
    verify_phone(ins.person)
    with browser(apps) as pc:
        qr_login(pc, ins.client)
        assert pc.get(ADMIN + "/me").status_code == 200
        assert pc.get(ADMIN + "/me/logins").status_code == 200
        # 刷新页面恢复会话、定时续期都要能用
        boot = pc.post(ADMIN + "/auth/session/bootstrap")
        assert boot.status_code == 200, boot.text
        assert boot.json()["data"]["user"]["function_access"]["surface_mode"] == "INSURER_SCREEN"
        pc.headers["X-CSRF-Token"] = boot.json()["data"]["csrf_token"]
        refreshed = pc.post(ADMIN + "/auth/refresh")
        assert refreshed.status_code == 200, refreshed.text
        pc.headers["X-CSRF-Token"] = refreshed.json()["data"]["csrf_token"]

        insurer = pc.get(FARM + "/insurer/me")  # 农事侧怎么认电脑会话由 Task 2 做；后台入口不能拦它
        assert insurer.status_code in (200, 404), insurer.text

        for method, path in BACKEND_ROUTES:
            assert denied(pc.request(method, path)) == "INSURER_SCREEN_ONLY", path
        # 不能给自己设电脑密码、退出其他电脑（/auth/ 下的其他带会话接口同样不放行）
        for path, body in (("/auth/password/set", {"new_password": "abcdefgh123"}),
                           ("/auth/sessions/revoke-others", {})):
            response = pc.post(ADMIN + path, json=body,
                               headers={"Idempotency-Key": "insurer-" + path})
            assert denied(response) == "INSURER_SCREEN_ONLY", path

        out = pc.post(ADMIN + "/auth/logout")
        assert out.status_code == 200, out.text
        assert pc.get(ADMIN + "/me").status_code == 401


def test_insurer_account_never_falls_back_to_backend(apps, ins):  # noqa: F811
    verify_phone(ins.person)
    with browser(apps) as pc:
        qr_login(pc, ins.client)
        as_platform(ins, "SELECT admin_rpc.insurer_member_update(%s,%s::jsonb,%s::jsonb)",
                    (ins.member["insurer_member_id"], '{"status":"SUSPENDED"}', _cmd()))
        assert pc.get(ADMIN + "/me").status_code == 401

        # 即使手工保留会话（另签一个没被作废的会话）：仍是保险大屏账号、读不到保险公司，后台接口仍 403
        account = account_of(ins.person)
        pc.cookies.set(SESSION_COOKIE, direct_session(apps, account))
        me = pc.get(ADMIN + "/me")
        assert me.status_code == 200, me.text
        access = me.json()["data"]["function_access"]
        assert access == {**insurer_access(ins), "insurer": None}
        user = apps["repo"].get_user(str(account))
        assert apps["permissions"].effective(user)["surface_mode"] == "INSURER_SCREEN"
        for method, path in BACKEND_ROUTES:
            assert denied(pc.request(method, path)) == "INSURER_SCREEN_ONLY", path


def test_unbind_wechat_revokes_insurer_screen_sessions(apps, ins):  # noqa: F811
    """平台“解除微信绑定”（076 版）：这个人之前扫码登录的保险电脑会话一并作废（需库里已执行 076）。"""
    verify_phone(ins.person)
    with browser(apps) as pc:
        qr_login(pc, ins.client)
        assert pc.get(ADMIN + "/me").status_code == 200
        as_platform(ins, "SELECT admin_rpc.insurer_member_unbind_wechat(%s,%s::jsonb)",
                    (ins.member["insurer_member_id"], _cmd()))
        assert pc.get(ADMIN + "/me").status_code == 401


def test_insurer_account_by_other_login_is_still_insurer_only(apps, ins):  # noqa: F811
    """按“账号登记在 iam.insurer_screen_accounts”判断，不按登录方式：短信登录、别的方式拿到的会话一样。"""
    verify_phone(ins.person)
    with browser(apps) as pc:
        qr_login(pc, ins.client)  # 先扫码建出保险电脑账号
        assert pc.post(ADMIN + "/auth/logout").status_code == 200
    account = account_of(ins.person)
    with browser(apps) as pc:
        sms = sms_login(apps, pc, phone_of(ins.person))
        if sms["status"] == "AUTHENTICATED":
            assert sms["user"]["function_access"] == insurer_access(ins)
        else:  # 现状：短信登录对没有公司范围的账号停在 ONBOARDING_REQUIRED，不签发会话
            assert sms["status"] == "ONBOARDING_REQUIRED" and not pc.cookies.get(SESSION_COOKIE)
            pc.cookies.set(SESSION_COOKIE, direct_session(apps, account))
        me = pc.get(ADMIN + "/me")
        assert me.status_code == 200 and me.json()["data"]["function_access"] == insurer_access(ins)
        for method, path in BACKEND_ROUTES:
            assert denied(pc.request(method, path)) == "INSURER_SCREEN_ONLY", path


def test_insurer_gate_does_not_depend_on_function_permission_service(apps, ins):  # noqa: F811
    verify_phone(ins.person)
    with browser(apps, "bare") as pc:
        qr_login(pc, ins.client)
        assert pc.get(ADMIN + "/me").status_code == 200
        response = pc.post(ADMIN + "/auth/password/set", json={"new_password": "abcdefgh123"},
                           headers={"Idempotency-Key": "insurer-bare-password"})
        assert denied(response) == "INSURER_SCREEN_ONLY"
        assert denied(pc.get(ADMIN + "/organizations")) == "INSURER_SCREEN_ONLY"
        assert pc.post(ADMIN + "/auth/logout").status_code == 200


def test_insurer_with_old_backend_account_is_refused(apps, ins):  # noqa: F811
    """保险在用人员关联着一个有公司范围的旧后台账号（不是成员影子账号，ensure_insurer 返回空）：
    扫码不能回落到这个旧账号进完整后台。"""
    verify_phone(ins.person)
    with owner() as c:
        old = c.execute(
            "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
            "VALUES(%s,'旧后台账号','$argon2id$test','ACTIVE') RETURNING user_id",
            ("sms_" + secrets.token_hex(32),),
        ).fetchone()[0]
        c.execute("INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles "
                  "WHERE role_code='ORG_ADMIN'", (old,))
        c.execute("INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
                  (old, ins.org))
        c.execute("UPDATE farm.business_users SET linked_admin_user_id=%s WHERE user_id=%s",
                  (old, ins.person))
    with browser(apps) as pc:
        created = pc.post(ADMIN + "/auth/qr/challenges").json()["data"]
        code = created["qr"]["text"].removeprefix("HUAHAI-LOGIN:")
        assert ins.client.post(FARM + f"/me/qr-login/{code}/scan").status_code == 200
        assert ins.client.post(FARM + f"/me/qr-login/{code}/confirm").status_code == 200
        done = pc.get(ADMIN + f"/auth/qr/challenges/{created['challenge_id']}")
        assert denied(done) == "QR_ACCOUNT_UNAVAILABLE"
        assert not pc.cookies.get(SESSION_COOKIE)
    with owner() as c:
        sessions = c.execute("SELECT count(*) FROM iam.admin_sessions WHERE user_id=%s", (old,)).fetchone()[0]
        assert sessions == 0


def test_farm_member_qr_login_unchanged(apps, ins):  # noqa: F811
    member = ins.s.ids.people["超管"]
    verify_phone(member)
    with browser(apps) as pc:
        data = qr_login(pc, ins.farm)
        access = data["user"]["function_access"]
        assert access["surface_mode"] == "BACKEND_AND_SCREEN" and "insurer" not in access
        assert "surface.backend.access" in access["effective_permissions"] and access["route_permissions"]
        with owner() as c:
            assert c.execute("SELECT count(*) FROM iam.insurer_screen_accounts WHERE admin_user_id=%s",
                             (data["user"]["user_id"],)).fetchone()[0] == 0
        response = pc.get(ADMIN + "/organizations")
        assert response.status_code == 200, response.text
