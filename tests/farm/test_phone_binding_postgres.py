"""人员重做：小程序首次登录短信验证手机号（一个手机号一个人）。"""

import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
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


CONFLICT_MESSAGE = "这个手机号已属于另一位用户，请联系管理员"
APPID = "wx0000000000000000"


def owner_dsn():
    from pathlib import Path

    return (Path(__file__).resolve().parents[2] / ".local/farm-dev/owner-dsn").read_text().strip()


def add_membership(user_id, organization_id, role="FARMER"):
    with psycopg.connect(owner_dsn()) as c:
        c.execute("""INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode,status)
            VALUES(%s,%s,%s,'ALL_COMPANY','ACTIVE')""", (organization_id, user_id, role))


def prebuilt_person(phone, organization_id, name="预建王", linked_admin=False):
    """管理员预建的人：有手机号、未验证、没有微信；挂一条公司超管成员关系（与开通公司同形）。"""
    user_id = uuid.uuid4()
    admin_id = None
    with psycopg.connect(owner_dsn()) as c:
        if linked_admin:
            admin_id = c.execute("""INSERT INTO iam.admin_users(login_name,display_name,password_hash,status)
                VALUES(%s,%s,'$argon2id$test','ACTIVE') RETURNING user_id""",
                                 ("sms_test_" + uuid.uuid4().hex, name)).fetchone()[0]
        c.execute("""INSERT INTO farm.business_users(user_id,display_name,phone,linked_admin_user_id)
            VALUES(%s,%s,%s,%s)""", (user_id, name, "+86" + phone, admin_id))
    add_membership(user_id, organization_id, "COMPANY_ADMIN")
    return user_id, admin_id


def person(user_id):
    with psycopg.connect(owner_dsn()) as c:
        c.row_factory = dict_row
        return c.execute("SELECT * FROM farm.business_users WHERE user_id=%s", (user_id,)).fetchone()


def claim_events(*user_ids):
    """认领 / 换绑 / 合并记录（farm.person_claim_events）：涉及这些人的全部行。"""
    with psycopg.connect(owner_dsn()) as c:
        c.row_factory = dict_row
        return c.execute(
            "SELECT * FROM farm.person_claim_events WHERE from_user_id=ANY(%s) OR to_user_id=ANY(%s) "
            "ORDER BY created_at", (list(user_ids), list(user_ids))).fetchall()


def identity_ids(openid):
    with psycopg.connect(owner_dsn()) as c:
        return [row[0] for row in c.execute(
            "SELECT identity_id FROM farm.wechat_identities WHERE openid=%s", (openid,)).fetchall()]


def verify_phone(client, sender, phone, name="示例成员甲"):
    sent = client.post(PREFIX + "/me/phone/codes", json={"phone": phone})
    assert sent.status_code == 200, sent.text
    return client.post(PREFIX + "/me/phone", json={
        "phone": phone, "challenge_id": sent.json()["data"]["challenge_id"], "code": sender.sent[-1]["code"],
        "display_name": name})


def bearer(token):
    return {"Authorization": "Bearer " + token}


def company_ids(client, headers=None):
    response = client.get(PREFIX + "/me/companies", headers=headers or {})
    assert response.status_code == 200, response.text
    return {item["organization_id"] for item in response.json()["data"]["items"]}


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
        "phone": phone, "challenge_id": sent.json()["data"]["challenge_id"], "code": code, "display_name": "示例成员甲"})
    assert bound.status_code == 200, bound.text
    status = client.get(PREFIX + "/me/phone").json()["data"]
    assert status["binding_required"] is False and status["display_name"] == "示例成员甲"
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
    # 新规则：号码属于另一位有历史的人（这里先让第二个人成为公司成员）才拒绝，且不发短信
    _, second, _ = new_wechat_user(app)
    add_membership(second, I["organization_id"], "FARMER")
    b = client_for(app, second)
    taken = b.post(PREFIX + "/me/phone/codes", json={"phone": phone})
    assert taken.status_code == 409 and taken.json()["error"]["reason_code"] == "PHONE_BELONGS_TO_OTHER"
    assert taken.json()["error"]["message"] == CONFLICT_MESSAGE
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


def test_claim_prebuilt_person(phone_app):
    app, sender = phone_app
    phone = fresh_phone()
    prebuilt, _ = prebuilt_person(phone, I["organization_id"])
    _, blank, _ = new_wechat_user(app)
    blank_identities = identity_ids("openid-" + str(blank))
    client = client_for(app, blank)
    claimed = verify_phone(client, sender, phone)
    assert claimed.status_code == 200, claimed.text
    data = claimed.json()["data"]
    assert data["claimed_user_id"] == str(prebuilt) and data["user_id"] == str(prebuilt)
    # 认领留一条只追加记录：空白记录 → 预建人，移动的微信身份
    events = claim_events(blank, prebuilt)
    assert [(e["outcome"], e["from_user_id"], e["to_user_id"]) for e in events] == [
        ("CLAIM", blank, prebuilt)]
    assert events[0]["moved_identity_ids"] == blank_identities and events[0]["removed_identity_ids"] == []
    session = data["session"]
    assert session["access_token"] and session["token_type"] == "Bearer"
    assert session["scope_kind"] == "IDENTITY"
    assert session["user"]["user_id"] == str(prebuilt)
    # 新会话直接看到这家公司；旧（空白记录的）会话立即失效
    assert I["organization_id"] in company_ids(client, bearer(session["access_token"]))
    assert client.get(PREFIX + "/me/phone").status_code == 401
    with psycopg.connect(owner_dsn()) as c:
        rows = c.execute("SELECT user_id,status FROM farm.business_users WHERE phone=%s",
                         ("+86" + phone,)).fetchall()
        assert rows == [(prebuilt, "ACTIVE")]
        moved = c.execute("SELECT user_id FROM farm.wechat_identities WHERE openid=%s",
                          ("openid-" + str(blank),)).fetchone()
        assert moved == (prebuilt,)
        live = c.execute("SELECT count(*) FROM farm.app_sessions WHERE user_id=%s AND revoked_at IS NULL",
                         (blank,)).fetchone()
        assert live == (0,)
    assert person(prebuilt)["phone_verified_at"] is not None
    retired = person(blank)
    assert retired["status"] == "DISABLED" and retired["phone"] is None
    # 旧版小程序不认 data.session：旧令牌 401 后重新微信登录，落到被认领的人身上
    app.state.service.wechat_code_exchange = lambda code: {"appid": APPID, "openid": "openid-" + str(blank)}
    relogin = TestClient(app).post(PREFIX + "/auth/wechat", json={"code": "x"})
    assert relogin.status_code == 200, relogin.text
    assert relogin.json()["data"]["user"]["user_id"] == str(prebuilt)
    relogin_token = relogin.json()["data"]["access_token"]
    assert I["organization_id"] in company_ids(TestClient(app), bearer(relogin_token))


def test_rebind_moves_wechat_and_logs_out_old(phone_app):
    app, sender = phone_app
    phone = fresh_phone()
    prebuilt, _ = prebuilt_person(phone, I["organization_id"])
    _, first_wechat, _ = new_wechat_user(app)
    first = verify_phone(client_for(app, first_wechat), sender, phone)
    assert first.status_code == 200, first.text
    old_token = first.json()["data"]["session"]["access_token"]
    assert TestClient(app).get(PREFIX + "/me/phone", headers=bearer(old_token)).status_code == 200
    # 换了一个新微信，验证同一个手机号
    _, second_wechat, _ = new_wechat_user(app)
    first_identities = identity_ids("openid-" + str(first_wechat))
    second_identities = identity_ids("openid-" + str(second_wechat))
    second = verify_phone(client_for(app, second_wechat), sender, phone)
    assert second.status_code == 200, second.text
    data = second.json()["data"]
    assert data["claimed_user_id"] == str(prebuilt)
    # 第一次是认领，第二次是换绑：各一条；换绑记下被替换掉的原微信身份
    events = claim_events(prebuilt)
    assert [(e["outcome"], e["from_user_id"], e["to_user_id"]) for e in events] == [
        ("CLAIM", first_wechat, prebuilt), ("REBIND", second_wechat, prebuilt)]
    assert events[1]["moved_identity_ids"] == second_identities
    assert events[1]["removed_identity_ids"] == first_identities
    assert I["organization_id"] in company_ids(TestClient(app), bearer(data["session"]["access_token"]))
    # 原来那个微信的旧令牌失效
    assert TestClient(app).get(PREFIX + "/me/phone", headers=bearer(old_token)).status_code == 401
    with psycopg.connect(owner_dsn()) as c:
        identities = c.execute("SELECT openid FROM farm.wechat_identities WHERE user_id=%s",
                               (prebuilt,)).fetchall()
        assert identities == [("openid-" + str(second_wechat),)]  # 一个人同一时间只绑一个微信
    assert person(second_wechat)["status"] == "DISABLED"


def test_claim_and_rebind_use_submitted_wechat_nickname_as_name(phone_app):
    """首登姓名一键填入微信昵称：认领 / 换绑后人员姓名改为这次提交的昵称（不再保留开通时填的姓名）。"""
    app, sender = phone_app
    phone = fresh_phone()
    prebuilt, _ = prebuilt_person(phone, I["organization_id"], name="开通时填的名")
    _, first_wechat, _ = new_wechat_user(app)
    claimed = verify_phone(client_for(app, first_wechat), sender, phone, name="小明🌾")
    assert claimed.status_code == 200, claimed.text
    data = claimed.json()["data"]
    assert data["display_name"] == "小明🌾" and data["session"]["user"]["display_name"] == "小明🌾"
    assert person(prebuilt)["display_name"] == "小明🌾"
    _, second_wechat, _ = new_wechat_user(app)
    rebound = verify_phone(client_for(app, second_wechat), sender, phone, name="新手机上的昵称")
    assert rebound.status_code == 200, rebound.text
    assert rebound.json()["data"]["display_name"] == "新手机上的昵称"
    assert person(prebuilt)["display_name"] == "新手机上的昵称"


def test_merge_member_with_history_into_prebuilt(phone_app):
    app, sender = phone_app
    phone = fresh_phone()
    prebuilt, admin_id = prebuilt_person(phone, I["other_organization_id"], linked_admin=True)
    _, member, _ = new_wechat_user(app)
    add_membership(member, I["organization_id"], "FARMER")  # 老成员：在公司 A，但没验证过手机号
    client = client_for(app, member)
    merged = verify_phone(client, sender, phone, name="李老成员")
    assert merged.status_code == 200, merged.text
    data = merged.json()["data"]
    assert "session" not in data and data.get("claimed_user_id") is None
    assert data["user_id"] == str(member)
    events = claim_events(prebuilt, member)
    assert [(e["outcome"], e["from_user_id"], e["to_user_id"]) for e in events] == [
        ("MERGE", prebuilt, member)]
    assert events[0]["moved_admin_user_id"] == admin_id and len(events[0]["moved_membership_ids"]) == 1
    # 会话不变：同一个令牌同时看到 A、B 两家公司
    assert {I["organization_id"], I["other_organization_id"]} <= company_ids(client)
    me = person(member)
    assert me["phone"] == "+86" + phone and me["phone_verified_at"] is not None
    assert me["linked_admin_user_id"] == admin_id and me["status"] == "ACTIVE"
    shell = person(prebuilt)
    assert shell["status"] == "DISABLED" and shell["phone"] is None and shell["linked_admin_user_id"] is None
    with psycopg.connect(owner_dsn()) as c:
        left = c.execute("SELECT count(*) FROM farm.company_memberships WHERE user_id=%s",
                         (prebuilt,)).fetchone()
        assert left == (0,)


def test_conflict_when_both_have_history(phone_app):
    app, sender = phone_app
    # 情况一：号码属于另一位已验证、绑着微信的人；当前人是公司成员
    phone = fresh_phone()
    _, owner_of_phone, _ = new_wechat_user(app)
    assert verify_phone(client_for(app, owner_of_phone), sender, phone).status_code == 200
    _, member, _ = new_wechat_user(app)
    add_membership(member, I["organization_id"], "FARMER")
    client = client_for(app, member)
    challenge = client.post(PREFIX + "/me/phone/codes", json={"phone": phone})
    assert challenge.status_code == 409, challenge.text
    assert challenge.json()["error"]["reason_code"] == "PHONE_BELONGS_TO_OTHER"
    assert challenge.json()["error"]["message"] == CONFLICT_MESSAGE
    # 情况二：号码属于预建但已有历史的人（有加入申请）；验证码已发出后才出现冲突也拒绝，且不改任何数据
    phone = fresh_phone()
    prebuilt, _ = prebuilt_person(phone, I["other_organization_id"])
    _, member2, _ = new_wechat_user(app)
    add_membership(member2, I["organization_id"], "FARMER")
    client = client_for(app, member2)
    sent = client.post(PREFIX + "/me/phone/codes", json={"phone": phone})
    assert sent.status_code == 200, sent.text
    with psycopg.connect(owner_dsn()) as c:
        c.execute("""INSERT INTO farm.company_join_requests(organization_id,user_id,status)
            VALUES(%s,%s,'REJECTED')""", (I["organization_id"], prebuilt))
    rejected = client.post(PREFIX + "/me/phone", json={
        "phone": phone, "challenge_id": sent.json()["data"]["challenge_id"], "code": sender.sent[-1]["code"],
        "display_name": "张三"})
    assert rejected.status_code == 409, rejected.text
    assert rejected.json()["error"]["reason_code"] == "PHONE_BELONGS_TO_OTHER"
    assert rejected.json()["error"]["message"] == CONFLICT_MESSAGE
    assert person(prebuilt)["status"] == "ACTIVE" and person(member2)["phone"] is None


def test_request_code_allowed_for_claimable_phone(phone_app):
    app, sender = phone_app
    phone = fresh_phone()
    prebuilt_person(phone, I["organization_id"])
    _, blank, _ = new_wechat_user(app)
    sent = client_for(app, blank).post(PREFIX + "/me/phone/codes", json={"phone": phone})
    assert sent.status_code == 200, sent.text
    assert sender.sent[-1]["phone"] == "+86" + phone


def test_merge_refused_when_same_company(phone_app):
    """预建空壳与当前人在同一家公司都有成员关系：无法合并（宁可拒绝也不静默合并）。"""
    app, sender = phone_app
    phone = fresh_phone()
    prebuilt, _ = prebuilt_person(phone, I["organization_id"])
    _, member, _ = new_wechat_user(app)
    add_membership(member, I["organization_id"], "FARMER")
    refused = client_for(app, member).post(PREFIX + "/me/phone/codes", json={"phone": phone})
    assert refused.status_code == 409 and refused.json()["error"]["reason_code"] == "PHONE_BELONGS_TO_OTHER"
    assert person(prebuilt)["status"] == "ACTIVE"


def test_phone_claim_functions_contract():
    with psycopg.connect(owner_dsn()) as c:
        rows = c.execute("""SELECT p.proname, p.proowner::regrole::text, p.prosecdef, p.proconfig,
                   array(SELECT a.grantee::regrole::text FROM aclexplode(p.proacl) a ORDER BY 1)
            FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname='farm'
              AND p.proname IN ('phone_claim_outcome','claim_person_by_phone','phone_in_use_by_other')
            ORDER BY 1""").fetchall()
        names = [r[0] for r in rows]
        assert names == ["claim_person_by_phone", "phone_claim_outcome", "phone_in_use_by_other"]
        for _, owner, definer, config, grantees in rows:
            assert owner == "huahai_owner" and definer and config == ["search_path=pg_catalog"]
            assert grantees == ["huahai_farm_runtime", "huahai_owner"]  # PUBLIC 无执行权
        assert c.execute("SELECT has_table_privilege('huahai_farm_runtime','farm.wechat_identities','DELETE')"
                         ).fetchone() == (False,)
        bypass = c.execute("SELECT rolbypassrls FROM pg_roles WHERE rolname='huahai_farm_runtime'").fetchone()
        assert bypass == (False,)


def test_claim_requires_sms_proof_in_database():
    """不经过短信验证直接调用认领函数：数据库自己拒绝（PHONE_PROOF_REQUIRED），不改任何数据。"""
    phone = fresh_phone()
    prebuilt, _ = prebuilt_person(phone, I["organization_id"])
    blank = uuid.uuid4()
    with psycopg.connect(owner_dsn()) as c:
        c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'新用户')", (blank,))
        c.execute("INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,%s,%s)",
                  (blank, APPID, "openid-" + str(blank)))
    with psycopg.connect(owner_dsn()) as c:
        c.execute("SELECT set_config('farm.actor_id',%s,true)", (str(blank),))
        c.execute("SET ROLE huahai_farm_runtime")
        assert c.execute("SELECT farm.phone_claim_outcome(%s)", ("+86" + phone,)).fetchone() == ("CLAIM",)
        with pytest.raises(psycopg.errors.RaiseException, match="PHONE_PROOF_REQUIRED"):
            c.execute("SELECT farm.claim_person_by_phone(%s)", ("+86" + phone,))
        c.rollback()
        # 验证码发了但没用掉（未消费）也不行
        c.execute("SELECT set_config('farm.actor_id',%s,true)", (str(blank),))
        c.execute("""INSERT INTO farm.phone_bind_challenges(
                challenge_id,user_id,phone,code_hash,expires_at,delivered)
            VALUES(%s,%s,%s,'x',now()+interval '5 minutes',true)""", (uuid.uuid4().hex, blank, "+86" + phone))
        c.execute("SET ROLE huahai_farm_runtime")
        with pytest.raises(psycopg.errors.RaiseException, match="PHONE_PROOF_REQUIRED"):
            c.execute("SELECT farm.claim_person_by_phone(%s)", ("+86" + phone,))
        c.rollback()
    assert person(prebuilt)["phone_verified_at"] is None and person(blank)["status"] == "ACTIVE"
    assert claim_events(blank, prebuilt) == []


def test_claim_functions_fail_closed_without_bypass_owner():
    """属主不是超级用户也没有 BYPASSRLS 时，两个函数直接拒绝（CLAIM_UNAVAILABLE），不在看不全时判定。"""
    with psycopg.connect(owner_dsn()) as c:
        for sig in ("farm.phone_claim_outcome(text)", "farm.claim_person_by_phone(text)"):
            definition = c.execute("SELECT pg_get_functiondef(%s::regprocedure)", (sig,)).fetchone()[0]
            assert "rolbypassrls" in definition and "CLAIM_UNAVAILABLE" in definition
        _, blank, _ = new_wechat_user(None)
        try:
            # 仅本事务内：把属主换成普通运行角色（无超级用户、无 BYPASSRLS），随后回滚
            c.execute("ALTER FUNCTION farm.phone_claim_outcome(text) OWNER TO huahai_farm_runtime")
            c.execute("ALTER FUNCTION farm.claim_person_by_phone(text) OWNER TO huahai_farm_runtime")
            c.execute("SELECT set_config('farm.actor_id',%s,true)", (str(blank),))
            with pytest.raises(psycopg.errors.RaiseException, match="CLAIM_UNAVAILABLE"), c.transaction():
                c.execute("SELECT farm.phone_claim_outcome(%s)", ("+86" + fresh_phone(),))
            with pytest.raises(psycopg.errors.RaiseException, match="CLAIM_UNAVAILABLE"), c.transaction():
                c.execute("SELECT farm.claim_person_by_phone(%s)", ("+86" + fresh_phone(),))
        finally:
            c.rollback()
        owners = c.execute("""SELECT p.proowner::regrole::text FROM pg_proc p
            WHERE p.oid IN ('farm.phone_claim_outcome(text)'::regprocedure,
                            'farm.claim_person_by_phone(text)'::regprocedure)""").fetchall()
        assert owners == [("huahai_owner",), ("huahai_owner",)]


def test_person_claim_events_append_only_contract():
    with psycopg.connect(owner_dsn()) as c:
        assert c.execute("""SELECT c.relowner::regrole::text, c.relrowsecurity, c.relforcerowsecurity
            FROM pg_class c WHERE c.oid='farm.person_claim_events'::regclass""").fetchone() == (
            "huahai_owner", True, True)
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            assert c.execute(
                "SELECT has_table_privilege('huahai_farm_runtime','farm.person_claim_events',%s)",
                (privilege,),
            ).fetchone() == (False,)
        trigger = c.execute("""SELECT pg_get_triggerdef(t.oid) FROM pg_trigger t
            WHERE t.tgrelid='farm.person_claim_events'::regclass AND NOT t.tgisinternal""").fetchall()
        assert len(trigger) == 1 and "BEFORE DELETE OR UPDATE" in trigger[0][0]
        assert "farm.reject_history_mutation()" in trigger[0][0]
        # 不建外键：不会让当事人在“有历史”的外键扫描里被算作有历史
        assert c.execute("""SELECT count(*) FROM pg_constraint
            WHERE conrelid='farm.person_claim_events'::regclass AND contype='f'""").fetchone() == (0,)
        try:
            row = c.execute("""INSERT INTO farm.person_claim_events(outcome,from_user_id,to_user_id)
                VALUES('CLAIM',gen_random_uuid(),gen_random_uuid()) RETURNING event_id""").fetchone()
            with pytest.raises(psycopg.errors.RaiseException, match="immutable history"), c.transaction():
                c.execute("UPDATE farm.person_claim_events SET outcome='MERGE' WHERE event_id=%s", row)
            with pytest.raises(psycopg.errors.RaiseException, match="immutable history"), c.transaction():
                c.execute("DELETE FROM farm.person_claim_events WHERE event_id=%s", row)
        finally:
            c.rollback()


def test_claim_refusals_map_to_chinese_errors():
    """数据库拒绝认领（属主不能绕过行级策略 / 没有短信证明）时给中文业务错误，不是 500。"""
    from huahai_iot_farm import phone_binding
    from huahai_iot_farm.repository import FarmError

    class Refusing:
        def __init__(self, reason):
            self.reason = reason

        def one(self, sql, params=()):
            raise psycopg.errors.RaiseException("HUAI_REASON:" + self.reason)

    with pytest.raises(FarmError) as error:
        phone_binding.claim_outcome(Refusing("CLAIM_UNAVAILABLE"), "+8613900000000")
    assert (error.value.code, error.value.status) == ("CLAIM_UNAVAILABLE", 503)
    assert error.value.message == "暂时无法核对这个手机号，请稍后再试"


def test_real_name_required():
    from huahai_iot_farm import models as m

    with pytest.raises(ValueError):
        m.PhoneBind(phone="13900000000", challenge_id="x" * 40, code="123456", display_name="新用户")
