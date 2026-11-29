"""开通公司 / 公司超级管理员接口、手机号作登录名、短信账号设置登录密码（内存/假仓库）。"""

from datetime import UTC, datetime

from fastapi.testclient import TestClient

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.models import AdminUser, SystemRole
from huahai_iot_admin.phone_auth import MemoryPhoneStore, PhoneAuthService
from huahai_iot_admin.phone_iam import MemoryPhoneIdentityStore, PhoneIamService
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_admin.security import hash_admin_password, verify_admin_password

ORIGIN = "https://company-opening.test"
P = "/api/iot/admin/v1"
SECRET = b"test-only-key-not-production-00000"
PASSWORD = "local-test-company-opening-password"
SMS_PASSWORD = "local-test-sms-account-password"
ORG = "11111111-2222-4333-8444-555555555555"


class Sender:
    def send(self, **kwargs):
        self.code = kwargs["code"]


def phone_hash(phone):
    return PhoneAuthService(MemoryPhoneStore(), Sender(), SECRET).phone_hash(phone)


class FakeRepo(InMemoryAdminRepository):
    """内存仓库 + 记录开通类调用（RPC 行为由真库契约测试覆盖）。"""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.calls = []

    def open_company(self, **kwargs):
        self.calls.append(("open", kwargs))
        return {
            "organization_id": ORG,
            "name": kwargs["name"],
            "status": "ACTIVE",
            "version": 1,
            "super_admin": {"user_id": "person", "display_name": kwargs["display_name"],
                            "phone_masked": kwargs["phone"][:6] + "****" + kwargs["phone"][-4:],
                            "reused": False},
        }

    def add_company_super_admin(self, organization_id, **kwargs):
        self.calls.append(("add", dict(kwargs, organization_id=organization_id)))
        return {"user_id": "person-2", "display_name": kwargs["display_name"],
                "phone_masked": kwargs["phone"][:6] + "****" + kwargs["phone"][-4:], "reused": False}

    def list_company_super_admins(self, organization_id):
        self.calls.append(("list", {"organization_id": organization_id}))
        return {"items": [{"user_id": "person", "display_name": "张开通", "phone_masked": "+86138****1111",
                           "wechat_bound": False, "status": "ACTIVE"}]}


def build(*, sms=True):
    password_hash = hash_admin_password(PASSWORD)
    users = [
        AdminUser("platform", "platform", "平台超管", password_hash,
                  frozenset({SystemRole.PLATFORM_SUPER_ADMIN})),
        AdminUser("viewer", "viewer", "查看员", password_hash, frozenset({SystemRole.VIEWER}),
                  organization_scopes=frozenset({ORG})),
        AdminUser("sms-user", "sms_" + phone_hash("13800001111"), "短信超管",
                  hash_admin_password(SMS_PASSWORD), frozenset({SystemRole.VIEWER}),
                  organization_scopes=frozenset({ORG})),
        # 登录名只是以 sms_ 开头的普通账号（不是短信账号）
        AdminUser("ops", "sms_ops", "运维", password_hash, frozenset({SystemRole.VIEWER}),
                  organization_scopes=frozenset({ORG})),
        AdminUser("company-admin", "company-admin", "公司超管", password_hash, frozenset({SystemRole.ORG_ADMIN}),
                  organization_scopes=frozenset({ORG})),
    ]
    repo = FakeRepo(users=users)
    service = None
    if sms:
        otp = PhoneAuthService(MemoryPhoneStore(), Sender(), SECRET)
        store = MemoryPhoneIdentityStore(repo, lambda: datetime.now(UTC))
        store.identities[phone_hash("13800001111")] = "sms-user"  # 短信账号的手机号身份
        service = PhoneIamService(repo, store, otp, lambda: datetime.now(UTC))
    app = create_admin_app(
        repository=repo, phone_service=service,
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False),
    )
    client = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    client.phone_service = service
    return client, repo


def login(client, name, password=PASSWORD):
    response = client.post(P + "/auth/login", json={"login_name": name, "password": password})
    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "AUTHENTICATED"
    return response.json()["data"]["csrf_token"]


def write(client, csrf, path, body, key="key-1"):
    headers = {"X-CSRF-Token": csrf}
    if key:
        headers["Idempotency-Key"] = key
    return client.post(P + path, json=body, headers=headers)


OPEN_BODY = {"name": "华海测试公司", "super_admin_name": "张开通", "super_admin_phone": "13800001111"}


def test_open_requires_platform_super_admin():
    client, repo = build()
    with client:
        csrf = login(client, "viewer")
        response = write(client, csrf, "/organizations/open", OPEN_BODY)
        assert response.status_code == 403, response.text
        assert response.json()["error"]["reason_code"] == "ROLE_FORBIDDEN"
    assert repo.calls == []


def test_open_requires_csrf_and_idempotency_key():
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        assert client.post(P + "/organizations/open", json=OPEN_BODY,
                           headers={"Idempotency-Key": "k"}).status_code == 403
        missing = write(client, csrf, "/organizations/open", OPEN_BODY, key=None)
        assert missing.status_code == 428
        assert missing.json()["error"]["reason_code"] == "IDEMPOTENCY_KEY_REQUIRED"
    assert repo.calls == []


def test_open_normalizes_phone_and_passes_hash():
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        first = write(client, csrf, "/organizations/open", OPEN_BODY, key="same-key")
        assert first.status_code == 200, first.text
        assert first.json()["data"]["organization_id"] == ORG
        assert first.json()["data"]["super_admin"]["phone_masked"] == "+86138****1111"
        second = write(client, csrf, "/organizations/open",
                       dict(OPEN_BODY, super_admin_phone="+86 138-0000-1111"), key="same-key")
        assert second.status_code == 200, second.text
    (_, a), (_, b) = repo.calls
    assert a["phone"] == b["phone"] == "+8613800001111"
    assert a["phone_hash"] == b["phone_hash"] == phone_hash("13800001111")
    # 同一个 Idempotency-Key → 同一个操作编号（数据库按它重放，不会开通两次）
    assert a["command_id"] == b["command_id"]
    assert a["name"] == "华海测试公司" and a["display_name"] == "张开通"
    # 影子账号随机口令每次新算，只交摘要
    assert a["password_hash"].startswith("$argon2id$") and a["password_hash"] != b["password_hash"]


def test_open_rejects_non_mainland_phone():
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        response = write(client, csrf, "/organizations/open", dict(OPEN_BODY, super_admin_phone="12345678"))
        assert response.status_code == 422
        assert response.json()["error"]["reason_code"] == "PHONE_INVALID"
    assert repo.calls == []


def test_open_without_sms_config_returns_503():
    client, repo = build(sms=False)
    with client:
        csrf = login(client, "platform")
        response = write(client, csrf, "/organizations/open", OPEN_BODY)
        assert response.status_code == 503
        assert response.json()["error"] == {"reason_code": "SMS_UNAVAILABLE",
                                            "message": "短信服务未配置，暂时不能开通"}
        added = write(client, csrf, f"/organizations/{ORG}/super-admins",
                      {"name": "李", "phone": "13900001111"})
        assert added.status_code == 503
        assert added.json()["error"]["reason_code"] == "SMS_UNAVAILABLE"
    assert repo.calls == []


def test_super_admins_list_and_add():
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        listed = client.get(P + f"/organizations/{ORG}/super-admins")
        assert listed.status_code == 200, listed.text
        assert listed.json()["data"]["items"][0]["display_name"] == "张开通"
        added = write(client, csrf, f"/organizations/{ORG}/super-admins",
                      {"name": "李加入", "phone": "139 0000 1111"})
        assert added.status_code == 200, added.text
        assert added.json()["data"]["display_name"] == "李加入"
        assert write(client, csrf, f"/organizations/{ORG}/super-admins",
                     {"name": "李加入", "phone": "13900001111"}, key=None).status_code == 428
    kind, call = repo.calls[-1]
    assert kind == "add" and call["organization_id"] == ORG
    assert call["phone"] == "+8613900001111" and call["phone_hash"] == phone_hash("13900001111")


def test_add_super_admin_disabled_account_message():
    """要复用的后台账号已停用 / 锁定：409 + 中文说明（不出现“后台账号”等用词）。"""
    from huahai_iot_admin.metadata_repository import MetadataRepositoryError

    client, repo = build()

    def unavailable(organization_id, **kwargs):
        raise MetadataRepositoryError(409, "ADMIN_ACCOUNT_UNAVAILABLE", "unavailable")

    repo.add_company_super_admin = unavailable
    with client:
        csrf = login(client, "platform")
        response = write(client, csrf, f"/organizations/{ORG}/super-admins",
                         {"name": "李", "phone": "13900001111"})
        assert response.status_code == 409, response.text
        assert response.json()["error"] == {
            "reason_code": "ADMIN_ACCOUNT_UNAVAILABLE",
            "message": "这个手机号对应的账号已停用，暂时不能设为超级管理员",
        }


def test_password_login_accepts_phone():
    client, _ = build()
    with client:
        for name in ("13800001111", "+8613800001111", "138 0000 1111", "+86 138-0000-1111"):
            response = client.post(P + "/auth/login", json={"login_name": name, "password": SMS_PASSWORD})
            assert response.status_code == 200, (name, response.text)
            assert response.json()["data"]["user"]["user_id"] == "sms-user"
        wrong = client.post(P + "/auth/login", json={"login_name": "13800001111", "password": "wrong-pass"})
        assert wrong.status_code == 401
        assert wrong.json()["error"]["reason_code"] == "AUTH_INVALID_CREDENTIALS"


def test_password_login_follows_phone_change():
    """手机号 + 密码登录以手机号身份为准：换号后新号能登录，旧号不能。"""
    client, _ = build()
    with client:
        identities = client.phone_service.store.identities
        identities[phone_hash("13900002222")] = identities.pop(phone_hash("13800001111"))
        by_new = client.post(P + "/auth/login",
                             json={"login_name": "139 0000 2222", "password": SMS_PASSWORD})
        assert by_new.status_code == 200, by_new.text
        assert by_new.json()["data"]["user"]["user_id"] == "sms-user"
        by_old = client.post(P + "/auth/login", json={"login_name": "13800001111", "password": SMS_PASSWORD})
        assert by_old.status_code == 401


def test_password_login_phone_failures_share_one_lock():
    client, _ = build()
    with client:
        names = ["13800001111", "+8613800001111", "138 0000 1111", "+86 138-0000-1111", "13800001111"]
        for name in names:
            client.post(P + "/auth/login", json={"login_name": name, "password": "wrong-pass"})
        locked = client.post(P + "/auth/login", json={"login_name": "13800001111", "password": SMS_PASSWORD})
        assert locked.status_code == 429
        assert locked.json()["error"]["reason_code"] == "AUTH_LOGIN_TEMPORARILY_LOCKED"


def test_password_login_rejects_raw_sms_login_name():
    client, _ = build()
    with client:
        response = client.post(P + "/auth/login", json={"login_name": "sms_" + phone_hash("13800001111"),
                                                       "password": SMS_PASSWORD})
        assert response.status_code == 401
        assert response.json()["error"]["reason_code"] == "AUTH_INVALID_CREDENTIALS"


def test_password_login_phone_without_sms_config_is_plain_login_name():
    client, _ = build(sms=False)
    with client:
        response = client.post(P + "/auth/login",
                               json={"login_name": "13800001111", "password": SMS_PASSWORD})
        assert response.status_code == 401


def test_me_reports_password_settable():
    client, _ = build()
    with client:
        login(client, "viewer")
        assert client.get(P + "/me").json()["data"]["password_settable"] is False
    client, _ = build()
    with client:
        login(client, "13800001111", SMS_PASSWORD)
        me = client.get(P + "/me").json()["data"]
        assert me["password_settable"] is True
        assert "sms_" not in str(me)
    client, _ = build()
    with client:
        login(client, "sms_ops")  # 只是以 sms_ 开头的普通账号
        assert client.get(P + "/me").json()["data"]["password_settable"] is False


def test_set_password_only_for_sms_accounts():
    client, repo = build()
    with client:
        csrf = login(client, "viewer")
        denied = write(client, csrf, "/auth/password/set", {"new_password": "brand-new-pass"})
        assert denied.status_code == 403
        assert denied.json()["error"]["reason_code"] == "AUTH_PASSWORD_SET_FORBIDDEN"
    assert verify_admin_password(repo.get_user("viewer").password_hash, PASSWORD)

    client, repo = build()
    with client:
        csrf = login(client, "sms_ops")
        denied = write(client, csrf, "/auth/password/set", {"new_password": "brand-new-pass"})
        assert denied.status_code == 403
        assert denied.json()["error"]["reason_code"] == "AUTH_PASSWORD_SET_FORBIDDEN"
    assert verify_admin_password(repo.get_user("ops").password_hash, PASSWORD)
    # 仓库层也只认 sms_<64 位十六进制>
    import pytest

    from huahai_iot_admin.metadata_repository import MetadataRepositoryError

    with pytest.raises(MetadataRepositoryError):
        repo.set_own_password_without_old(user_id="ops", new_password_hash=hash_admin_password("x" * 12),
                                          at=datetime.now(UTC), audit_event=None)

    client, repo = build()
    other = TestClient(client.app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    with client, other:
        login(other, "13800001111", SMS_PASSWORD)  # 另一台电脑上的登录
        csrf = login(client, "13800001111", SMS_PASSWORD)
        short = write(client, csrf, "/auth/password/set", {"new_password": "1234567"})
        assert short.status_code == 422
        assert short.json()["error"]["reason_code"] == "AUTH_PASSWORD_POLICY"
        spaced = write(client, csrf, "/auth/password/set", {"new_password": "has space 123"})
        assert spaced.status_code == 422
        no_key = write(client, csrf, "/auth/password/set", {"new_password": "12345678"}, key=None)
        assert no_key.status_code == 428
        done = write(client, csrf, "/auth/password/set", {"new_password": "12345678"})
        assert done.status_code == 200, done.text
        assert done.json()["data"]["status"] == "PASSWORD_SET"
        assert done.json()["data"]["revoked_sessions"] == 1
        # 本次登录继续有效；其他电脑上的登录已退出
        assert client.get(P + "/me").status_code == 200
        assert other.get(P + "/me").status_code == 401
        assert login(other, "13800001111", "12345678")
    assert verify_admin_password(repo.get_user("sms-user").password_hash, "12345678")
    assert any(event.action == "auth.password.set" for event in repo.list_audit_events())


def test_route_permissions_for_new_routes():
    from huahai_iot_admin.permission_routes import route_permission

    assert route_permission(P + "/organizations/open", "POST").code == "organization:update"
    assert route_permission(P + "/organizations/{organization_id}/super-admins", "GET").code == (
        "iam:permissions:manage")
    assert route_permission(P + "/organizations/{organization_id}/super-admins", "POST").code == (
        "iam:permissions:manage")
    assert route_permission(P + "/auth/password/set", "POST") is None


def test_open_company_insurer_phone_message():
    """负责人手机号是保险公司在用人员（071 的 PHONE_BELONGS_TO_INSURER）：409 + 中文说明。"""
    from huahai_iot_admin.metadata_repository import MetadataRepositoryError

    client, repo = build()

    def insurer(**kwargs):
        raise MetadataRepositoryError(409, "PHONE_BELONGS_TO_INSURER", "insurer")

    repo.open_company = insurer
    with client:
        csrf = login(client, "platform")
        response = write(client, csrf, "/organizations/open", OPEN_BODY)
        assert response.status_code == 409, response.text
        assert response.json()["error"] == {
            "reason_code": "PHONE_BELONGS_TO_INSURER",
            "message": "这个手机号已经是保险公司的人",
        }


def test_add_super_admin_insurer_phone_hidden_from_company_admin():
    """加公司超管时手机号是保险公司在用人员：公司超管只看到“不能添加”，平台超管照旧看到原因。"""
    from huahai_iot_admin.metadata_repository import MetadataRepositoryError

    client, repo = build()

    def insurer(organization_id, **kwargs):
        raise MetadataRepositoryError(409, "PHONE_BELONGS_TO_INSURER", "insurer")

    repo.add_company_super_admin = insurer
    with client:
        csrf = login(client, "company-admin")
        response = write(client, csrf, f"/organizations/{ORG}/super-admins",
                         {"name": "李", "phone": "13900001111"})
        assert response.status_code == 409, response.text
        assert response.json()["error"] == {
            "reason_code": "PHONE_NOT_ADDABLE",
            "message": "这个手机号不能添加，请联系平台",
        }
        assert "保险" not in response.text and "INSURER" not in response.text
    with client:
        csrf = login(client, "platform")
        response = write(client, csrf, f"/organizations/{ORG}/super-admins",
                         {"name": "李", "phone": "13900001111"}, key="key-2")
        assert response.status_code == 409, response.text
        assert response.json()["error"]["reason_code"] == "PHONE_BELONGS_TO_INSURER"
