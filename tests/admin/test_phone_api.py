"""验证短信证明不能绕开人员开通、MFA 或现有会话边界。"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from fastapi.testclient import TestClient

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.models import AdminUser, ChangeRequestStatus, SystemRole, UserStatus
from huahai_iot_admin.phone_auth import MemoryPhoneStore, PhoneAuthService
from huahai_iot_admin.phone_iam import MemoryPhoneIdentityStore, PhoneIamService
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_admin.security import generate_totp, hash_admin_password, token_hash

ORIGIN = "https://phone.test"
P = "/api/iot/admin/v1"


class Sender:
    def send(self, **kwargs):
        self.code = kwargs["code"]


def env(*, ready=True, high=False):
    def clock():
        return datetime.now(UTC)

    sender = Sender()
    otp = PhoneAuthService(MemoryPhoneStore(), sender, b"test-only-key-not-production-00000")
    role = SystemRole.ORG_ADMIN if high else SystemRole.VIEWER
    user = AdminUser(
        "user",
        "sms_" + otp.phone_hash("13800138000"),
        "人员",
        hash_admin_password("not-a-real-password"),
        frozenset({role}) if ready else frozenset(),
        organization_scopes=frozenset({"company"}),
        status=UserStatus.ACTIVE if ready else UserStatus.PENDING,
        mfa_enabled=high,
        totp_secret="JBSWY3DPEHPK3PXP" if high else None,
    )
    repo = InMemoryAdminRepository(users=[user])
    repo._change_requests["request"] = SimpleNamespace(
        request_id="request",
        object_id=user.user_id,
        status=ChangeRequestStatus.APPLIED if ready else ChangeRequestStatus.DRAFT,
    )
    store = MemoryPhoneIdentityStore(repo, clock)
    store.identity(
        "invite",
        {
            "phone_hash": otp.phone_hash("13800138000"),
            "user_id": user.user_id,
            "change_request_id": "request",
            "accepted": ready,
            "expires_at": (clock() + timedelta(days=1)).timestamp(),
        },
    )
    for row in store.invitations.values():
        row["accepted"] = ready
    service = PhoneIamService(repo, store, otp, clock)
    app = create_admin_app(
        repository=repo,
        phone_service=service,
        now=clock,
        settings=AdminSettings(
            allowed_origins=frozenset({ORIGIN}), require_login_mfa=False, screens_enabled=True
        ),
    )
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}), repo, sender, service


def sms_login(client, sender):
    challenge = client.post(P + "/auth/sms/challenges", json={"phone": "13800138000"})
    assert challenge.status_code == 200, challenge.text
    assert sender.code not in challenge.text
    return client.post(
        P + "/auth/sms/verify",
        json={"challenge_id": challenge.json()["data"]["challenge_id"], "code": sender.code},
    )


def test_phone_viewer_issues_full_assurance_session_when_mfa_off_and_reserved_password_disabled():
    client, repo, sender, _ = env()
    with client:
        result = sms_login(client, sender)
        assert result.status_code == 200, result.text
        assert result.json()["data"]["status"] == "AUTHENTICATED"
        session = repo.resolve_session(
            token_hash(client.cookies.get("__Host-huai_admin_session")), datetime.now(UTC)
        )
        assert session.session.mfa_assurance is True
        assert client.get(P + "/me").status_code == 200
        user = repo.get_user("user")
        password = client.post(
            P + "/auth/login", json={"login_name": user.login_name, "password": "not-a-real-password"}
        )
        assert password.status_code == 401
        assert (
            client.post(
                P + "/auth/sms/challenges", json={"phone": "13900139000", "purpose": "CHANGE_PHONE"}
            ).status_code
            == 403
        )


def test_pending_phone_cannot_use_limited_cookie_as_business_session():
    client, repo, sender, _ = env(ready=False)
    with client:
        result = sms_login(client, sender)
        assert result.status_code == 200, result.text
        assert result.json()["data"]["status"] == "ONBOARDING_REQUIRED"
        assert client.cookies.get("__Host-huai_phone_onboarding")
        assert not client.cookies.get("__Host-huai_admin_session")
        assert client.get(P + "/me").status_code == 401
        assert client.post(P + "/auth/phone-onboarding/complete").status_code == 400
        invitation = result.json()["data"]["invitations"][0]["invitation_id"]
        assert client.post(P + f"/auth/phone-invitations/{invitation}/accept").status_code == 200
        assert not repo._sessions


def test_sms_high_role_without_authenticator_logs_in_when_mfa_off():
    # 开关关闭时短信登录与密码登录一致，不再要求验证器（开关打开的行为见 test_phone_login_policy）。
    client, repo, sender, _ = env(high=True)
    with client:
        result = sms_login(client, sender)
        assert result.status_code == 200, result.text
        assert result.json()["data"]["status"] == "AUTHENTICATED"
        assert not client.cookies.get("__Host-huai_admin_mfa")
        assert client.cookies.get("__Host-huai_admin_session")


def test_sms_browser_binding_origin_and_unconfigured_provider():
    client, _, sender, _ = env()
    with client:
        assert (
            client.post(
                P + "/auth/sms/challenges",
                json={"phone": "13800138000"},
                headers={"Origin": "https://other.test"},
            ).status_code
            == 403
        )
        result = client.post(P + "/auth/sms/challenges", json={"phone": "13800138000"})
        challenge = result.json()["data"]["challenge_id"]
        client.cookies.clear()
        assert (
            client.post(
                P + "/auth/sms/verify", json={"challenge_id": challenge, "code": sender.code}
            ).status_code
            == 401
        )
    app = create_admin_app(settings=AdminSettings(allowed_origins=frozenset({ORIGIN})))
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as unavailable:
        assert unavailable.post(P + "/auth/sms/challenges", json={"phone": "13800138000"}).status_code == 503


def test_disabled_phone_account_does_not_receive_session():
    client, repo, sender, _ = env()
    repo._users["user"] = replace(repo.get_user("user"), status=UserStatus.DISABLED)
    with client:
        assert sms_login(client, sender).status_code == 403
        assert not repo._sessions


def test_legacy_password_assurance_cannot_replace_independent_phone_change_mfa():
    client, repo, sender, service = env(high=True)
    repo._users["user"] = replace(repo.get_user("user"), login_name="legacy-admin")
    repo._login_index = {"legacy-admin": "user"}
    with client:
        login = client.post(
            P + "/auth/login", json={"login_name": "legacy-admin", "password": "not-a-real-password"}
        )
        assert login.status_code == 200, login.text
        headers = {"X-CSRF-Token": login.json()["data"]["csrf_token"]}
        old_session = client.cookies.get("__Host-huai_admin_session")
        challenge = client.post(
            P + "/auth/sms/challenges",
            headers=headers,
            json={"phone": "13900139000", "purpose": "CHANGE_PHONE"},
        )
        body = {"challenge_id": challenge.json()["data"]["challenge_id"], "code": sender.code}
        denied = client.post(P + "/auth/phone/change", headers=headers, json=body)
        assert denied.status_code == 403, denied.text
        assert denied.json()["error"]["reason_code"] == "MFA_CODE_REQUIRED"
        body["mfa_code"] = generate_totp(repo.get_user("user").totp_secret, at=datetime.now(UTC))
        changed = client.post(P + "/auth/phone/change", headers=headers, json=body)
        assert changed.status_code == 200, changed.text
        assert changed.json()["data"]["status"] == "SIGN_IN_REQUIRED"
        assert not client.cookies.get("__Host-huai_admin_session")
        assert repo.resolve_session(token_hash(old_session), datetime.now(UTC)).state.value == "REVOKED"
        assert service.store.identities[service.otp.phone_hash("13900139000")] == "user"
