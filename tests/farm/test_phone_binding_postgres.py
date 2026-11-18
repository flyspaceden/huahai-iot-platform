"""人员重做：小程序首次登录短信验证手机号（一个手机号一个人）。"""

import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_farm_postgres import I, PREFIX, database  # noqa: F401

from huahai_iot_farm.phone_binding import LocalTestSender, PhoneBinding


@pytest.fixture
def phone_app(database, tmp_path):  # noqa: F811
    from fastapi import FastAPI

    from huahai_iot_farm.api import install_farm_routes
    from huahai_iot_farm.repository import PostgresFarmRepository
    from huahai_iot_farm.service import FarmService

    sender = LocalTestSender()
    service = FarmService(PostgresFarmRepository(database), private_storage_root=tmp_path, local_test_mode=True,
                          phone_binding=PhoneBinding(sender, b"x" * 32))
    app = install_farm_routes(FastAPI(), service=service)
    app.state.service = service
    return app, sender


def new_wechat_user(app):
    """模拟一个新的微信用户（与真实微信登录建立的身份同形）。"""
    from pathlib import Path

    owner = (Path(__file__).resolve().parents[2] / ".local/farm-dev/owner-dsn").read_text().strip()
    user_id = uuid.uuid4()
    with psycopg.connect(owner) as c:
        c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'新用户')", (user_id,))
        c.execute("INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,'wx0000000000000000',%s)",
                  (user_id, "openid-" + str(user_id)))
    return None, user_id, None


def client_for(app, user_id):
    client = TestClient(app)
    client.headers["Authorization"] = "Bearer " + app.state.service.repository.session(user_id)["access_token"]
    return client


def fresh_phone():
    return "139" + str(uuid.uuid4().int)[:8]


def test_bind_phone_with_sms_once(phone_app):
    app, sender = phone_app
    _, user_id, _ = new_wechat_user(app)
    client = client_for(app, user_id)
    assert client.get(PREFIX + "/me/phone").json()["data"]["binding_required"] is True
    phone = fresh_phone()
    sent = client.post(PREFIX + "/me/phone/codes", json={"phone": phone})
    assert sent.status_code == 200, sent.text
    code = sender.sent[-1]["code"]
    bound = client.post(PREFIX + "/me/phone", json={
        "phone": phone, "challenge_id": sent.json()["data"]["challenge_id"], "code": code, "display_name": "王小明"})
    assert bound.status_code == 200, bound.text
    status = client.get(PREFIX + "/me/phone").json()["data"]
    assert status["binding_required"] is False and status["display_name"] == "王小明"
    assert status["phone"].endswith(phone[-4:]) and "****" in status["phone"]


def test_wrong_code_is_counted_and_locks_after_five(phone_app):
    app, sender = phone_app
    _, user_id, _ = new_wechat_user(app)
    client = client_for(app, user_id)
    phone = fresh_phone()
    challenge = client.post(PREFIX + "/me/phone/codes", json={"phone": phone}).json()["data"]["challenge_id"]
    real = sender.sent[-1]["code"]
    wrong = "000000" if real != "000000" else "111111"
    for _ in range(5):
        r = client.post(PREFIX + "/me/phone", json={"phone": phone, "challenge_id": challenge, "code": wrong, "display_name": "李四"})
        assert r.status_code == 422 and r.json()["error"]["reason_code"] == "CODE_WRONG"
    locked = client.post(PREFIX + "/me/phone", json={"phone": phone, "challenge_id": challenge, "code": real, "display_name": "李四"})
    assert locked.status_code == 422 and locked.json()["error"]["reason_code"] == "CODE_EXPIRED"


def test_resend_cooldown_and_phone_in_use(phone_app):
    app, sender = phone_app
    _, first, _ = new_wechat_user(app)
    a = client_for(app, first)
    phone = fresh_phone()
    challenge = a.post(PREFIX + "/me/phone/codes", json={"phone": phone}).json()["data"]["challenge_id"]
    again = a.post(PREFIX + "/me/phone/codes", json={"phone": phone})
    assert again.status_code == 429
    a.post(PREFIX + "/me/phone", json={"phone": phone, "challenge_id": challenge, "code": sender.sent[-1]["code"], "display_name": "甲"})
    _, second, _ = new_wechat_user(app)
    b = client_for(app, second)
    taken = b.post(PREFIX + "/me/phone/codes", json={"phone": phone})
    assert taken.status_code == 409 and taken.json()["error"]["reason_code"] == "PHONE_IN_USE"
    assert len([s for s in sender.sent if s["phone"].endswith(phone)]) == 1  # 被占用的号码不再发短信


def test_join_requires_verified_phone_and_uses_it(phone_app):
    app, sender = phone_app
    from pathlib import Path

    owner = (Path(__file__).resolve().parents[2] / ".local/farm-dev/owner-dsn").read_text().strip()
    with psycopg.connect(owner) as c:
        c.execute("""INSERT INTO farm.company_directory_settings(organization_id,public_join_enabled)
            VALUES(%s,true) ON CONFLICT (organization_id) DO UPDATE SET public_join_enabled=true""", (I["organization_id"],))
    _, user_id, _ = new_wechat_user(app)
    client = client_for(app, user_id)
    path = PREFIX + "/companies/" + I["organization_id"] + "/join-requests"
    body = {"client_command_id": str(uuid.uuid4()), "applicant_name": "赵六", "contact_phone": "13000000000"}
    blocked = client.post(path, json=body)
    assert blocked.status_code == 409 and blocked.json()["error"]["reason_code"] == "PHONE_REQUIRED", blocked.text
    phone = fresh_phone()
    challenge = client.post(PREFIX + "/me/phone/codes", json={"phone": phone}).json()["data"]["challenge_id"]
    client.post(PREFIX + "/me/phone", json={"phone": phone, "challenge_id": challenge, "code": sender.sent[-1]["code"], "display_name": "赵六"})
    created = client.post(path, json={**body, "client_command_id": str(uuid.uuid4())})
    assert created.status_code in (200, 201), created.text
    assert created.json()["data"]["contact_phone"] == "+86" + phone  # 以验证过的号码为准


def test_real_name_required():
    from huahai_iot_farm import models as m

    with pytest.raises(ValueError):
        m.PhoneBind(phone="13900000000", challenge_id="x" * 40, code="123456", display_name="新用户")
