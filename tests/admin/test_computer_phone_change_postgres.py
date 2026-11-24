"""电脑后台本人换手机号（第四期 Task 3，A2）：验证器开关关着时不要验证器；关联了人的账号同步农事手机号；
请求里的明文手机号与验证码记录不符 → 拒绝。只测主流程；只连本机任务专用测试库。"""

import hashlib
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from test_phone_api import P, env

from huahai_iot_admin.phone_auth import PhoneAuthError
from huahai_iot_admin.phone_iam import PhoneIamService, PostgresPhoneIdentityStore

ROOT = Path(__file__).resolve().parents[2]
DSN_FILE = ROOT / ".local/farm-dev/owner-dsn"


def phone_hash(phone):
    return hashlib.sha256((phone + "test-only").encode()).hexdigest()


def new_phone():
    return "+86139" + str(uuid4().int)[:8]


def owner():
    dsn = DSN_FILE.read_text().strip()
    assert psycopg.conninfo.conninfo_to_dict(dsn)["dbname"] == "huahai_farm_local_20261015"
    return psycopg.connect(dsn, row_factory=dict_row)


@pytest.mark.skipif(not DSN_FILE.exists(), reason="未起本机专用测试库")
def test_company_super_admin_changes_phone_without_authenticator_and_farm_phone_follows():
    old, new = new_phone(), new_phone()
    token = hashlib.sha256(uuid4().bytes).hexdigest()
    with owner() as c:
        assert c.execute("SELECT iam.mfa_required() AS v").fetchone()["v"] is False
        person = uuid4()
        c.execute(
            "INSERT INTO farm.business_users(user_id,display_name,phone,phone_verified_at) "
            "VALUES(%s,'公司超管',%s,now())",
            (person, old),
        )
        admin_id = c.execute(
            "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status,mfa_status) "
            "VALUES(%s,'公司超管','$argon2id$test','ACTIVE','ENROLLED') RETURNING user_id",
            ("sms_" + phone_hash(old),),
        ).fetchone()["user_id"]
        c.execute(
            "INSERT INTO iam.phone_identities(phone_hash,user_id,password_disabled) VALUES(%s,%s,false)",
            (phone_hash(old), admin_id),
        )
        c.execute(
            "UPDATE farm.business_users SET linked_admin_user_id=%s WHERE user_id=%s", (admin_id, person)
        )
        sid = c.execute(
            "INSERT INTO iam.admin_sessions(session_family_id,user_id,user_version,token_hash,csrf_hash,"
            "idle_expires_at,absolute_expires_at,auth_time,mfa_assurance) SELECT %s,user_id,version,%s,%s,"
            "now()+interval '1 hour',now()+interval '2 hours',now(),'TOTP' FROM iam.admin_users "
            "WHERE user_id=%s RETURNING session_id",
            (uuid4(), token, "f" * 64, admin_id),
        ).fetchone()["session_id"]
        c.execute(
            "INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) "
            "VALUES(%s,%s,%s,now())",
            (token, sid, "f" * 64),
        )
        other = new_phone()
        c.execute("INSERT INTO farm.business_users(display_name,phone) VALUES('别人',%s)", (other,))

    def proof(phone):
        proof_id = uuid4()
        with owner() as c:
            c.execute(
                "INSERT INTO iam.phone_proofs(proof_id,phone_hash,purpose,browser_hash) "
                "VALUES(%s,%s,'CHANGE_PHONE','browser')",
                (proof_id, phone_hash(phone)),
            )
        return {"purpose": "CHANGE_PHONE", "phone_hash": phone_hash(phone), "proof_id": str(proof_id)}

    def connect():
        connection = psycopg.connect(DSN_FILE.read_text().strip(), autocommit=True)
        connection.execute("SET ROLE huahai_admin_login")  # 与线上同一调用角色
        return connection

    def database_error(exc):
        raise exc

    store = PostgresPhoneIdentityStore(connect, None, SimpleNamespace(_raise_database_error=database_error))
    service = PhoneIamService(None, store, SimpleNamespace(store=None), lambda: None, require_mfa=False)
    user = SimpleNamespace(user_id=str(admin_id))

    # 新号已属别的人 → 拒绝，号码不变
    with pytest.raises(PhoneAuthError, match="PHONE_BELONGS_TO_OTHER"):
        service.change_phone(user=user, session_hash=token, proof=proof(other), phone=other)
    # 不要验证器（账号登记过验证器也不要）：换号成功，农事手机号与短信登录名一起换
    assert service.change_phone(user=user, session_hash=token, proof=proof(new), phone=new) == {
        "status": "SIGN_IN_REQUIRED"
    }
    with owner() as c:
        assert (
            c.execute("SELECT phone FROM farm.business_users WHERE user_id=%s", (person,)).fetchone()["phone"]
            == new
        )
        assert c.execute("SELECT login_name FROM iam.admin_users WHERE user_id=%s", (admin_id,)).fetchone()[
            "login_name"
        ] == "sms_" + phone_hash(new)
        assert (
            c.execute("SELECT revoked_at FROM iam.admin_sessions WHERE session_id=%s", (sid,)).fetchone()[
                "revoked_at"
            ]
            is not None
        )


def test_phone_in_request_must_match_the_code_and_is_passed_to_storage():
    client, repo, sender, service = env(high=True)
    seen = []
    original = service.store.identity

    def recording(operation, payload):
        if operation == "change_phone":
            seen.append(payload.get("phone"))
        return original(operation, payload)

    service.store.identity = recording
    repo._users["user"] = replace(repo.get_user("user"), login_name="legacy-admin")
    repo._login_index = {"legacy-admin": "user"}
    with client:
        login = client.post(
            P + "/auth/login", json={"login_name": "legacy-admin", "password": "not-a-real-password"}
        )
        assert login.status_code == 200, login.text
        headers = {"X-CSRF-Token": login.json()["data"]["csrf_token"]}

        def change(code_phone, phone):
            challenge = client.post(
                P + "/auth/sms/challenges",
                headers=headers,
                json={"phone": code_phone, "purpose": "CHANGE_PHONE"},
            )
            assert challenge.status_code == 200, challenge.text
            return client.post(
                P + "/auth/phone/change",
                headers=headers,
                json={
                    "challenge_id": challenge.json()["data"]["challenge_id"],
                    "code": sender.code,
                    "phone": phone,
                },
            )

        mismatch = change("13900139000", "13900139999")
        assert mismatch.status_code == 400 and mismatch.json()["error"]["reason_code"] == "PHONE_MISMATCH"
        assert seen == []
        changed = change("13900139001", "139 0013 9001")
        assert changed.status_code == 200, changed.text  # 验证器开关关着：高角色也不要验证器
    assert seen == ["+8613900139001"]
