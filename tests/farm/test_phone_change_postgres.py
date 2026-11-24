"""本人换手机号（第四期 Task 3，F14 / F15）：小程序换号后电脑登录跟着换；新号属于别人被拒；
已验证过的人不能再走首次绑定改号。只测主流程；只连本机任务专用测试库。"""

from uuid import uuid4

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from people_scene import OWNER_DSN, PREFIX, RUNTIME_DSN, data, error, new_phone, owner

from huahai_iot_admin.phone_auth import hmac_phone_hash
from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.phone_binding import LocalTestSender, PhoneBinding
from huahai_iot_farm.repository import PostgresFarmRepository
from huahai_iot_farm.service import FarmService

SECRET = b"p4-phone-change-test-only-secret"


@pytest.fixture
def app(tmp_path):
    if not OWNER_DSN.exists() or not RUNTIME_DSN.exists():
        pytest.skip("未起本机专用测试库")

    def runtime():
        return psycopg.connect(RUNTIME_DSN.read_text().strip())

    sender = LocalTestSender()
    service = FarmService(
        PostgresFarmRepository(runtime),
        private_storage_root=tmp_path,
        local_test_mode=True,
        phone_binding=PhoneBinding(sender, SECRET),
    )
    application = install_farm_routes(FastAPI(), service=service)
    application.state.sender, application.state.repository = sender, service.repository
    return application


def person(c, org, phone, *, role="FARMER", shadow=False, owner_of=False):
    user = uuid4()
    c.execute(
        "INSERT INTO farm.business_users(user_id,display_name,phone,phone_verified_at) "
        "VALUES(%s,'换号人员',%s,now())",
        (user, phone),
    )
    c.execute(
        "INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,'wx-p4-change',%s)",
        (user, "openid-" + user.hex),
    )
    member = c.execute(
        "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
        "VALUES(%s,%s,%s,'ALL_COMPANY') RETURNING membership_id",
        (org, user, role),
    ).fetchone()
    if owner_of:
        c.execute(
            "INSERT INTO farm.company_permission_owners(organization_id,user_id,membership_id,state,version,"
            "appointed_by) VALUES(%s,%s,%s,'ACTIVE',1,%s)",
            (org, user, member["membership_id"], user),
        )
    admin_id = None
    if shadow:
        hashed = hmac_phone_hash(SECRET, phone)
        admin_id = c.execute(
            "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
            "VALUES(%s,'换号人员','$argon2id$test','ACTIVE') RETURNING user_id",
            ("sms_" + hashed,),
        ).fetchone()["user_id"]
        c.execute(
            "INSERT INTO iam.phone_identities(phone_hash,user_id,password_disabled) VALUES(%s,%s,false)",
            (hashed, admin_id),
        )
        c.execute("UPDATE farm.business_users SET linked_admin_user_id=%s WHERE user_id=%s", (admin_id, user))
    return user, admin_id


def find_by_phone_hash(phone):
    """电脑“手机号 + 短信 / 密码”登录查人的入口（只授 huahai_admin_login）。"""
    with owner() as c:
        c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
        found = c.execute(
            "SELECT admin_rpc.find_user_by_phone_hash(%s) AS v", (hmac_phone_hash(SECRET, phone),)
        ).fetchone()["v"]
        c.execute("RESET SESSION AUTHORIZATION")
    return found and found["user_id"]


def test_change_phone_moves_computer_login_and_refuses_taken_numbers(app):
    org = uuid4()
    old, new, taken = new_phone(), new_phone(), new_phone()
    with owner() as c:
        c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'换号公司')", (org,))
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
        me, admin_id = person(c, org, old, shadow=True)
        boss, _ = person(c, org, new_phone(), role="COMPANY_ADMIN", owner_of=True)
        person(c, org, taken)  # 另一位有历史的在用成员
    client = TestClient(
        app, headers={"Authorization": "Bearer " + app.state.repository.session(me)["access_token"]}
    )
    assert find_by_phone_hash(old) == str(admin_id)

    # 已验证过手机号的人再走首次绑定 → 409，不静默改号改名
    refused = client.post(
        PREFIX + "/me/phone",
        json={"phone": new, "challenge_id": "x" * 40, "code": "123456", "display_name": "改名"},
    )
    assert error(refused, 409) == "PHONE_ALREADY_VERIFIED"

    sent = data(client.post(PREFIX + "/me/phone/codes", json={"phone": new}))
    changed = data(
        client.post(
            PREFIX + "/me/phone/change",
            json={
                "phone": new,
                "challenge_id": sent["challenge_id"],
                "code": app.state.sender.sent[-1]["code"],
            },
        )
    )
    assert changed["phone_verified"] is True and changed["phone_masked"] == new[:6] + "****" + new[-4:]

    # 电脑：新号能找到同一个账号，旧号找不到；人员名单显示新号
    assert find_by_phone_hash(new) == str(admin_id) and find_by_phone_hash(old) is None
    with owner() as c:
        assert (
            c.execute("SELECT phone FROM farm.business_users WHERE user_id=%s", (me,)).fetchone()["phone"]
            == new
        )
        assert c.execute("SELECT login_name FROM iam.admin_users WHERE user_id=%s", (admin_id,)).fetchone()[
            "login_name"
        ] == "sms_" + hmac_phone_hash(SECRET, new)
    boss_client = TestClient(
        app, headers={"Authorization": "Bearer " + app.state.repository.session(boss, org)["access_token"]}
    )
    listed = {
        row["user_id"]: row for row in data(boss_client.get(f"{PREFIX}/organizations/{org}/members"))["items"]
    }
    assert listed[str(me)]["phone_masked"].endswith(new[-4:])

    # 新号属于另一位有历史的人 → 拒绝（连验证码都不发）
    assert (
        error(client.post(PREFIX + "/me/phone/codes", json={"phone": taken}), 409) == "PHONE_BELONGS_TO_OTHER"
    )
