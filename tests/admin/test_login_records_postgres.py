"""电脑登录记录、新电脑提醒、退出其他电脑（迁移 020）。只测主流程与安全：
两台电脑短信登录 → 两条新电脑记录、小程序提醒 2；同一设备 Cookie 再登录不算新电脑；扫码登录不计入提醒；
小程序读一次记录后提醒清零；电脑上“退出其他电脑”保留当前这台；小程序上退出全部电脑；A 读不到 / 退不掉 B 的。
后台与小程序各用自己的数据库身份（huahai_admin_login / huahai_farm_runtime）真实连接本机任务专用测试库。"""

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
from huahai_iot_admin.phone_auth import PhoneAuthService, PostgresPhoneStore, hmac_phone_hash
from huahai_iot_admin.phone_iam import PhoneIamService, PostgresPhoneIdentityStore
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_farm.local_fixture import LOCAL_IDS, seed_local_fixture

ROOT = Path(__file__).resolve().parents[2]
OWNER_DSN = ROOT / ".local/farm-dev/owner-dsn"
RUNTIME_DSN = ROOT / ".local/farm-dev/runtime-dsn"
ORG = LOCAL_IDS["organization_id"]
ORIGIN, ADMIN, FARM = "https://login-records.test", "/api/iot/admin/v1", "/api/iot/farm/v1"
# 后台短信与小程序手机号摘要同一把密钥（与线上同一配置文件）
SECRET = b"login-records-test-only-secret-0000000000"
CHROME_WINDOWS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
DEVICE_COOKIE = "__Host-huai_dev"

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
        seed_local_fixture(c)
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

    sender = Sender()
    repo = PostgresAdminRepository(connect_factory=admin_connect)
    otp = PhoneAuthService(PostgresPhoneStore(admin_connect), sender, SECRET)
    phone_service = PhoneIamService(
        repo, PostgresPhoneIdentityStore(admin_connect, None, repo), otp, clock, require_mfa=False
    )
    admin = create_admin_app(
        repository=repo,
        phone_service=phone_service,
        now=clock,
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False),
        function_permission_service=FunctionPermissionService(repo, clock=clock, require_mfa=False),
        qr_code_generator=lambda code: None,
    )

    from huahai_iot_farm.api import install_farm_routes
    from huahai_iot_farm.phone_binding import LocalTestSender, PhoneBinding
    from huahai_iot_farm.repository import PostgresFarmRepository
    from huahai_iot_farm.service import FarmService

    farm_service = FarmService(
        PostgresFarmRepository(lambda: psycopg.connect(RUNTIME_DSN.read_text().strip())),
        private_storage_root=tmp_path_factory.mktemp("farm"),
        local_test_mode=True,
        phone_binding=PhoneBinding(LocalTestSender(), SECRET),
    )
    farm = install_farm_routes(FastAPI(), service=farm_service)
    return {"admin": admin, "farm": farm, "farm_service": farm_service, "sender": sender}


def person(*, member=True):
    """小程序里的人：手机号已验证、在本公司有在用成员关系（还没有电脑账号）。"""
    phone = "+86139" + "".join(secrets.choice("0123456789") for _ in range(8))
    user_id = uuid4()
    with owner() as c:
        c.execute(
            "INSERT INTO farm.business_users(user_id,display_name,phone,phone_verified_at,status) "
            "VALUES(%s,'登录记录',%s,now(),'ACTIVE')",
            (user_id, phone),
        )
        c.execute(
            "INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,'wx0000000000000000',%s)",
            (user_id, "lr-" + str(user_id)),
        )
        if member:
            c.execute(
                "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode,status) "
                "VALUES(%s,%s,'EQUIPMENT','ALL_COMPANY','ACTIVE')",
                (ORG, user_id),
            )
    return user_id, phone


def miniapp(apps, user_id):
    client = TestClient(apps["farm"])
    client.headers["Authorization"] = (
        "Bearer " + apps["farm_service"].repository.session(user_id)["access_token"]
    )
    return client


def browser(apps, ip):
    """一台电脑：自己的 Cookie、固定 IP 与浏览器信息。"""
    return TestClient(
        apps["admin"], base_url=ORIGIN, client=(ip, 50000),
        headers={"Origin": ORIGIN, "User-Agent": CHROME_WINDOWS},
    )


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
    assert data["status"] == "AUTHENTICATED", data
    pc.headers["X-CSRF-Token"] = data["csrf_token"]


def qr_login(apps, pc, user_id):
    created = pc.post(ADMIN + "/auth/qr/challenges").json()["data"]
    code = created["qr"]["text"].removeprefix("HUAHAI-LOGIN:")
    mini = miniapp(apps, user_id)
    assert mini.post(FARM + f"/me/qr-login/{code}/scan").status_code == 200
    assert mini.post(FARM + f"/me/qr-login/{code}/confirm").status_code == 200
    done = pc.get(ADMIN + f"/auth/qr/challenges/{created['challenge_id']}").json()["data"]
    assert done["status"] == "AUTHENTICATED", done
    pc.headers["X-CSRF-Token"] = done["csrf_token"]


def alert_count(mini):
    response = mini.get(FARM + "/me")
    assert response.status_code == 200, response.text
    return response.json()["data"]["login_alert_count"]


def logins(pc):
    response = pc.get(ADMIN + "/me/logins")
    assert response.status_code == 200, response.text
    return response.json()["data"]["items"]


def test_new_computer_records_alert_and_reading_clears_it(apps):
    user_id, phone = person()
    mini = miniapp(apps, user_id)
    with browser(apps, "10.1.2.3") as pc1, browser(apps, "10.9.8.7") as pc2, browser(apps, "10.5.5.5") as pc3:
        sms_login(apps, pc1, phone)
        sms_login(apps, pc2, phone)
        first, second = pc1.cookies.get(DEVICE_COOKIE), pc2.cookies.get(DEVICE_COOKIE)
        assert first and second and first != second
        assert alert_count(mini) == 2
        items = logins(pc2)
        assert [i["is_new_device"] for i in items] == [True, True]
        assert [i["is_current"] for i in items] == [True, False]
        assert items[0]["method"] == "SMS" and items[0]["device_label"] == "Chrome · Windows"
        assert items[0]["ip_masked"] == "10.9.*.*" and items[1]["ip_masked"] == "10.1.*.*"
        assert all(i["active"] for i in items)
        me = pc1.get(ADMIN + "/me").json()["data"]
        assert me["phone_masked"] == phone[:6] + "****" + phone[-4:]

        sms_login(apps, pc1, phone)  # 同一台电脑（同一设备 Cookie）再登录：不算新电脑
        assert logins(pc1)[0]["is_new_device"] is False
        qr_login(apps, pc3, user_id)  # 扫码：新电脑但不提醒（本人刚在手机上确认过）
        newest = logins(pc3)[0]
        assert newest["method"] == "QR" and newest["is_new_device"] is True
        assert alert_count(mini) == 2

    read = mini.get(FARM + "/me/logins")
    assert read.status_code == 200, read.text
    items = read.json()["data"]["items"]
    assert len(items) == 4 and all("is_current" not in i for i in items)
    assert alert_count(mini) == 0


def test_computer_signs_out_others_and_keeps_current(apps):
    user_id, phone = person()
    mini = miniapp(apps, user_id)
    with browser(apps, "10.2.0.1") as pc1, browser(apps, "10.2.0.2") as pc2:
        sms_login(apps, pc1, phone)
        sms_login(apps, pc2, phone)
        response = pc2.post(ADMIN + "/auth/sessions/revoke-others")
        assert response.status_code == 200, response.text
        assert response.json()["data"] == {"revoked": 1}
        assert pc1.get(ADMIN + "/me").status_code == 401
        assert pc2.get(ADMIN + "/me").status_code == 200
        assert [i["active"] for i in logins(pc2)] == [True, False]
    assert mini.get(FARM + "/me").status_code == 200  # 小程序会话不受影响


def test_miniapp_signs_out_all_computers(apps):
    user_id, phone = person()
    mini = miniapp(apps, user_id)
    with browser(apps, "10.3.0.1") as pc1, browser(apps, "10.3.0.2") as pc2:
        sms_login(apps, pc1, phone)
        sms_login(apps, pc2, phone)
        response = mini.post(FARM + "/me/computers/sign-out")
        assert response.status_code == 200, response.text
        assert response.json()["data"] == {"revoked": 2}
        assert pc1.get(ADMIN + "/me").status_code == 401
        assert pc2.get(ADMIN + "/me").status_code == 401
    assert mini.get(FARM + "/me").status_code == 200


def test_one_person_cannot_read_or_sign_out_another(apps):
    a, a_phone = person()
    b, b_phone = person()
    with browser(apps, "10.4.0.1") as pc_a, browser(apps, "10.4.0.2") as pc_b:
        sms_login(apps, pc_a, a_phone)
        sms_login(apps, pc_b, b_phone)
        b_login = logins(pc_b)[0]["login_id"]
        assert b_login not in {i["login_id"] for i in logins(pc_a)}
        assert pc_a.post(ADMIN + "/auth/sessions/revoke-others").json()["data"] == {"revoked": 0}
        assert miniapp(apps, a).post(FARM + "/me/computers/sign-out").json()["data"] == {"revoked": 1}
        seen_by_a = miniapp(apps, a).get(FARM + "/me/logins").json()["data"]["items"]
        assert b_login not in {i["login_id"] for i in seen_by_a}
        assert pc_b.get(ADMIN + "/me").status_code == 200
        assert alert_count(miniapp(apps, b)) == 1  # A 读记录不清 B 的提醒
    # 数据库层：小程序身份不能直接读记录表；后台身份拿不出有效令牌就读不到
    denied = psycopg.errors.InsufficientPrivilege
    with psycopg.connect(RUNTIME_DSN.read_text().strip()) as runtime, pytest.raises(denied):
        runtime.execute("SELECT * FROM iam.admin_login_records")
    with psycopg.connect(dsn_as("huahai_admin_login")) as login, pytest.raises(psycopg.errors.RaiseException):
        login.execute("SELECT admin_rpc.my_login_records(%s)", ("0" * 64,))
