"""电脑后台微信扫码登录（迁移 017 + 后台 / 小程序两端接口）。只测主流程与安全：
电脑建挑战 → 小程序扫到 → 确认 → 电脑轮询拿到 AUTHENTICATED，会话就是这个人（设备员能加盒子、只看不能）；
不带 / 换 Cookie 轮询 404；过期后 EXPIRED 且扫码 409；别人已扫 → 409；非扫码人确认 → 409；
取消后 CANCELLED；AUTHENTICATED 只取得一次；没有在用公司的人扫 → 403。
后台与小程序各用自己的数据库身份（huahai_admin_login / huahai_farm_runtime）真实连接本机任务专用测试库，
造的人员与系统角色、权限目录会提交（专用库，可随时 live_test_db.sh reset）。"""

import secrets
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.function_permissions import (
    PERMISSION_CATALOG,
    ROLE_DEFAULTS,
    FunctionPermissionService,
)
from huahai_iot_admin.phone_auth import PhoneAuthService, PostgresPhoneStore
from huahai_iot_admin.phone_iam import PhoneIamService, PostgresPhoneIdentityStore
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.security import token_hash
from huahai_iot_farm.local_fixture import LOCAL_IDS, seed_local_fixture

ROOT = Path(__file__).resolve().parents[2]
OWNER_DSN = ROOT / ".local/farm-dev/owner-dsn"
RUNTIME_DSN = ROOT / ".local/farm-dev/runtime-dsn"
ORG, STATION = LOCAL_IDS["organization_id"], LOCAL_IDS["station_id"]
ORIGIN, ADMIN, FARM = "https://qr-login.test", "/api/iot/admin/v1", "/api/iot/farm/v1"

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


@pytest.fixture(scope="module")
def apps(tmp_path_factory):
    with owner() as c:
        seed_local_fixture(c)
        # 线上结构测试库只有表结构：补系统角色、权限目录与角色映射（与 test_role_backend_postgres 相同）。
        c.execute(
            "INSERT INTO iam.roles(role_code,name) VALUES('PLATFORM_SUPER_ADMIN','平台超级管理员'),"
            "('ORG_ADMIN','组织管理员'),('VIEWER','只读用户') ON CONFLICT (role_code) DO NOTHING"
        )
        for item in PERMISSION_CATALOG:
            resource, _, action = item["code"].partition(":")
            c.execute(
                "INSERT INTO iam.permissions(permission_code,resource,action,risk_level,"
                "maker_checker_required) VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (
                    item["code"],
                    resource,
                    action or "access",
                    item["risk_level"],
                    item["maker_checker_required"],
                ),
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

    repo = PostgresAdminRepository(connect_factory=admin_connect)
    otp = PhoneAuthService(PostgresPhoneStore(admin_connect), object(), secrets.token_bytes(32))
    phone_service = PhoneIamService(
        repo, PostgresPhoneIdentityStore(admin_connect, None, repo), otp, clock, require_mfa=False
    )

    def generator(code):
        return None  # 小程序码生成失败（本机无配置）：回落为文本二维码

    admin = create_admin_app(
        repository=repo,
        phone_service=phone_service,
        now=clock,
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False),
        function_permission_service=FunctionPermissionService(repo, clock=clock, require_mfa=False),
        qr_code_generator=generator,
    )

    from huahai_iot_farm.api import install_farm_routes
    from huahai_iot_farm.repository import PostgresFarmRepository
    from huahai_iot_farm.service import FarmService

    farm_service = FarmService(
        PostgresFarmRepository(lambda: psycopg.connect(RUNTIME_DSN.read_text().strip())),
        private_storage_root=tmp_path_factory.mktemp("farm"),
        local_test_mode=True,
    )
    farm = install_farm_routes(FastAPI(), service=farm_service)
    return {"admin": admin, "farm": farm, "farm_service": farm_service, "otp": otp}


@pytest.fixture(autouse=True)
def fresh_create_budget(apps):
    """每 IP 每分钟 20 次创建的限流按测试客户端地址累计；每个用例前清零，避免连续重跑被限流。"""
    apps["admin"].state.admin_repository.clear_login_failures("qr-create:testclient")


def person(role="EQUIPMENT", *, verified=True, member=True):
    """小程序里的人：手机号已验证、在本公司有在用成员关系（还没有电脑账号）。"""
    phone = "+86139" + "".join(secrets.choice("0123456789") for _ in range(8))
    user_id = uuid4()
    with owner() as c:
        c.execute(
            "INSERT INTO farm.business_users(user_id,display_name,phone,phone_verified_at,status) "
            "VALUES(%s,%s,%s,%s,'ACTIVE')",
            (user_id, "扫码" + role, phone, datetime.now(UTC) if verified else None),
        )
        c.execute(
            "INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,'wx0000000000000000',%s)",
            (user_id, "qr-" + str(user_id)),
        )
        if member:
            c.execute(
                "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode,status) "
                "VALUES(%s,%s,%s,'ALL_COMPANY','ACTIVE')",
                (ORG, user_id, role),
            )
    return user_id, phone


def miniapp(apps, user_id):
    client = TestClient(apps["farm"])
    client.headers["Authorization"] = (
        "Bearer " + apps["farm_service"].repository.session(user_id)["access_token"]
    )
    return client


def browser(apps):
    return TestClient(apps["admin"], base_url=ORIGIN, headers={"Origin": ORIGIN})


def create(client):
    response = client.post(ADMIN + "/auth/qr/challenges")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["poll_after_ms"] == 1500 and data["qr"]["kind"] == "text"
    code = data["qr"]["text"].removeprefix("HUAHAI-LOGIN:")
    assert len(code) == 8
    return data["challenge_id"], code


def poll(client, challenge_id):
    return client.get(ADMIN + f"/auth/qr/challenges/{challenge_id}")


def act(client, code, step):
    return client.post(FARM + f"/me/qr-login/{code}/{step}")


def sql_allows(raw_session, action):
    """SQL 层：拿浏览器拿到的会话走 iam.authorize_request（事务回滚，不留 capability）。"""
    with owner() as c:
        try:
            with c.transaction(force_rollback=True):
                c.execute("SELECT set_config('farm.request_unit_id',%s,true)", (LOCAL_IDS["unit_a_id"],))
                c.execute("SET LOCAL SESSION AUTHORIZATION huahai_admin_login")  # 随回滚恢复
                c.execute(
                    "SELECT iam.authorize_request(%s,%s,%s,%s)",
                    (token_hash(raw_session), action, ORG, STATION),
                )
            return True
        except psycopg.errors.RaiseException as error:
            return str(error).split("HUAI_REASON:", 1)[-1].split(":")[0].splitlines()[0].strip()


@pytest.mark.parametrize("role,can_add_box", [("EQUIPMENT", True), ("OBSERVER", False)])
def test_scan_confirm_then_browser_gets_session_of_same_person(apps, role, can_add_box):
    user_id, phone = person(role)
    with browser(apps) as pc:
        challenge_id, code = create(pc)
        assert poll(pc, challenge_id).json()["data"] == {"status": "PENDING"}
        mini = miniapp(apps, user_id)
        scanned = act(mini, code, "scan")
        assert scanned.status_code == 200, scanned.text
        assert scanned.json()["data"]["status"] == "SCANNED"
        assert scanned.json()["data"]["display_name"] == "扫码" + role
        assert poll(pc, challenge_id).json()["data"] == {"status": "SCANNED", "display_name": "扫码" + role}
        confirmed = act(mini, code, "confirm")
        assert confirmed.status_code == 200 and confirmed.json()["data"] == {"status": "CONFIRMED"}

        done = poll(pc, challenge_id)
        assert done.status_code == 200, done.text
        data = done.json()["data"]
        assert data["status"] == "AUTHENTICATED" and data["csrf_token"]
        # 同一个人：电脑账号就是这个人的成员影子账号（与短信登录同一个 ensure_member_shadow_account）
        with owner() as c:
            (linked,) = c.execute(
                "SELECT linked_admin_user_id FROM farm.business_users WHERE user_id=%s", (user_id,)
            ).fetchone()
            (login,) = c.execute(
                "SELECT login_name FROM iam.admin_users WHERE user_id=%s", (linked,)
            ).fetchone()
        assert data["user"]["user_id"] == str(linked) and login == "sms_" + apps["otp"].phone_hash(phone)
        assert pc.get(ADMIN + "/me").status_code == 200
        raw = pc.cookies.get("__Host-huai_admin_session")
        python_ok = "gateway:create" in data["user"]["function_access"]["effective_permissions"]
        assert python_ok is can_add_box
        assert (sql_allows(raw, "gateway.create") is True) is can_add_box
        assert sql_allows(raw, "gateway.read") is True

        # 只能取得一次
        again = poll(pc, challenge_id)
        assert again.status_code == 200 and again.json()["data"] == {"status": "EXPIRED"}
        with owner() as c:
            (status,) = c.execute(
                "SELECT status FROM iam.qr_login_challenges WHERE challenge_id=%s", (challenge_id,)
            ).fetchone()
        assert status == "CONSUMED"
        assert act(mini, code, "scan").status_code == 409


def test_poll_requires_the_same_browser_cookie(apps):
    user_id, _ = person()
    with browser(apps) as pc, browser(apps) as other, browser(apps) as anonymous:
        challenge_id, code = create(pc)
        create(other)  # 另一个浏览器拿到自己的 Cookie
        mini = miniapp(apps, user_id)
        assert act(mini, code, "scan").status_code == 200
        assert act(mini, code, "confirm").status_code == 200
        for client in (anonymous, other):
            response = poll(client, challenge_id)
            assert response.status_code == 404 and response.json()["error"]["reason_code"] == "QR_NOT_FOUND"
            assert not client.cookies.get("__Host-huai_admin_session")
        # 原浏览器仍可取得
        assert poll(pc, challenge_id).json()["data"]["status"] == "AUTHENTICATED"


def test_expired_challenge_cannot_be_scanned_or_used(apps):
    user_id, _ = person()
    with browser(apps) as pc:
        challenge_id, code = create(pc)
        with owner() as c:  # 时钟推进 121 秒
            c.execute(
                "UPDATE iam.qr_login_challenges SET created_at=created_at-interval '121 seconds',"
                "expires_at=expires_at-interval '121 seconds' WHERE challenge_id=%s",
                (challenge_id,),
            )
        assert poll(pc, challenge_id).json()["data"] == {"status": "EXPIRED"}
        scanned = act(miniapp(apps, user_id), code, "scan")
        assert scanned.status_code == 409
        assert scanned.json()["error"] == {
            "reason_code": "QR_UNAVAILABLE",
            "message": "二维码已失效，请在电脑上刷新",
        }


def test_confirmed_after_expiry_issues_no_session(apps):
    user_id, _ = person()
    with browser(apps) as pc:
        challenge_id, code = create(pc)
        mini = miniapp(apps, user_id)
        assert act(mini, code, "scan").status_code == 200
        assert act(mini, code, "confirm").status_code == 200
        with owner() as c:
            c.execute(
                "UPDATE iam.qr_login_challenges SET created_at=created_at-interval '121 seconds',"
                "expires_at=expires_at-interval '121 seconds' WHERE challenge_id=%s",
                (challenge_id,),
            )
        assert poll(pc, challenge_id).json()["data"] == {"status": "EXPIRED"}
        assert not pc.cookies.get("__Host-huai_admin_session")


def test_only_the_first_scanner_can_scan_confirm_or_cancel(apps):
    first, _ = person()
    second, _ = person()
    with browser(apps) as pc:
        challenge_id, code = create(pc)
        assert act(miniapp(apps, first), code, "scan").status_code == 200
        other = miniapp(apps, second)
        for step in ("scan", "confirm", "cancel"):
            response = act(other, code, step)
            assert response.status_code == 409, (step, response.text)
            assert response.json()["error"]["reason_code"] == "QR_UNAVAILABLE"
        assert poll(pc, challenge_id).json()["data"]["status"] == "SCANNED"


def test_cancel_on_phone_shows_cancelled(apps):
    user_id, _ = person()
    with browser(apps) as pc:
        challenge_id, code = create(pc)
        mini = miniapp(apps, user_id)
        assert act(mini, code, "scan").status_code == 200
        cancelled = act(mini, code, "cancel")
        assert cancelled.status_code == 200 and cancelled.json()["data"] == {"status": "CANCELLED"}
        assert poll(pc, challenge_id).json()["data"] == {"status": "CANCELLED"}
        assert act(mini, code, "confirm").status_code == 409
        assert poll(pc, challenge_id).json()["data"] == {"status": "CANCELLED"}
        assert not pc.cookies.get("__Host-huai_admin_session")


@pytest.mark.parametrize("verified,member", [(True, False), (False, True)])
def test_person_without_company_or_verified_phone_cannot_scan(apps, verified, member):
    user_id, _ = person(verified=verified, member=member)
    with browser(apps) as pc:
        challenge_id, code = create(pc)
        response = act(miniapp(apps, user_id), code, "scan")
        assert response.status_code == 403
        assert response.json()["error"] == {
            "reason_code": "QR_NOT_ALLOWED",
            "message": "请先在小程序里加入公司",
        }
        assert poll(pc, challenge_id).json()["data"] == {"status": "PENDING"}


def test_wxacode_image_when_generator_available(apps):
    """配置了小程序码能力时返回 PNG（scene=短码）；生成失败回落文本（见上面各用例）。"""
    import base64

    png = b"\x89PNG\r\n\x1a\n" + b"0" * 16
    seen = []
    image_app = create_admin_app(
        repository=apps["admin"].state.admin_repository,
        now=lambda: datetime.now(UTC),
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False),
        qr_code_generator=lambda code: seen.append(code) or png,
    )
    with TestClient(image_app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        response = client.post(ADMIN + "/auth/qr/challenges")
    assert response.status_code == 200, response.text
    qr = response.json()["data"]["qr"]
    assert qr["kind"] == "wxacode" and len(seen) == 1 and len(seen[0]) == 8
    assert base64.b64decode(qr["image_base64"]) == png


def test_permanent_refusal_finishes_the_challenge(apps):
    """确认后电脑账号不可用（403 QR_ACCOUNT_UNAVAILABLE）：挑战当下结束，
    之后再轮询是 EXPIRED，不再反复尝试建账号。"""
    user_id, _ = person()
    mini = miniapp(apps, user_id)
    with browser(apps) as pc:  # 先正常扫一次，建出这个人的电脑账号
        challenge_id, code = create(pc)
        assert act(mini, code, "scan").status_code == 200 and act(mini, code, "confirm").status_code == 200
        assert poll(pc, challenge_id).json()["data"]["status"] == "AUTHENTICATED"
    with owner() as c:
        c.execute(
            "UPDATE iam.admin_users SET status='DISABLED' WHERE user_id="
            "(SELECT linked_admin_user_id FROM farm.business_users WHERE user_id=%s)",
            (user_id,),
        )
    with browser(apps) as pc:
        challenge_id, code = create(pc)
        assert act(mini, code, "scan").status_code == 200 and act(mini, code, "confirm").status_code == 200
        refused = poll(pc, challenge_id)
        assert refused.status_code == 403
        assert refused.json()["error"]["reason_code"] == "QR_ACCOUNT_UNAVAILABLE"
        with owner() as c:
            (status,) = c.execute(
                "SELECT status FROM iam.qr_login_challenges WHERE challenge_id=%s", (challenge_id,)
            ).fetchone()
        assert status == "EXPIRED"
        assert poll(pc, challenge_id).json()["data"] == {"status": "EXPIRED"}
        assert not pc.cookies.get("__Host-huai_admin_session")
