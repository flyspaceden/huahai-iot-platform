"""短信登录在开关关闭时与密码登录一致：不要求验证器、允许多公司；开关打开时保持原行为。"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from fastapi.testclient import TestClient

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.models import AdminUser, ChangeRequestStatus, SystemRole, UserStatus
from huahai_iot_admin.phone_auth import MemoryPhoneStore, PhoneAuthService
from huahai_iot_admin.phone_iam import MemoryPhoneIdentityStore, PhoneIamService
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_admin.security import hash_admin_password, token_hash

ORIGIN = "https://phone.test"
P = "/api/iot/admin/v1"


class Sender:
    def send(self, **kwargs):
        self.code = kwargs["code"]


def env(*, require_mfa, role=SystemRole.VIEWER, orgs=("company",), enrolled=False):
    def clock():
        return datetime.now(UTC)

    sender = Sender()
    otp = PhoneAuthService(MemoryPhoneStore(), sender, b"test-only-key-not-production-00000")
    user = AdminUser(
        "user",
        "sms_" + otp.phone_hash("13800138000"),
        "人员",
        hash_admin_password("not-a-real-password"),
        frozenset({role}),
        organization_scopes=frozenset(orgs),
        status=UserStatus.ACTIVE,
        mfa_enabled=enrolled,
        totp_secret="JBSWY3DPEHPK3PXP" if enrolled else None,
    )
    repo = InMemoryAdminRepository(users=[user])
    repo._change_requests["request"] = SimpleNamespace(
        request_id="request", object_id=user.user_id, status=ChangeRequestStatus.APPLIED
    )
    store = MemoryPhoneIdentityStore(repo, clock)
    store.identity(
        "invite",
        {
            "phone_hash": otp.phone_hash("13800138000"),
            "user_id": user.user_id,
            "change_request_id": "request",
            "accepted": True,
            "expires_at": (clock() + timedelta(days=1)).timestamp(),
        },
    )
    for row in store.invitations.values():
        row["accepted"] = True
    service = PhoneIamService(repo, store, otp, clock)
    app = create_admin_app(
        repository=repo,
        phone_service=service,
        now=clock,
        settings=AdminSettings(
            allowed_origins=frozenset({ORIGIN}), require_login_mfa=require_mfa, screens_enabled=True
        ),
    )
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}), repo, sender, service


def sms_login(client, sender):
    challenge = client.post(P + "/auth/sms/challenges", json={"phone": "13800138000"})
    assert challenge.status_code == 200, challenge.text
    return client.post(
        P + "/auth/sms/verify",
        json={"challenge_id": challenge.json()["data"]["challenge_id"], "code": sender.code},
    )


def session_of(client, repo):
    return repo.resolve_session(
        token_hash(client.cookies.get("__Host-huai_admin_session")), datetime.now(UTC)
    )


def test_sms_login_issues_full_assurance_when_mfa_off():
    client, repo, sender, _ = env(require_mfa=False)
    with client:
        result = sms_login(client, sender)
        assert result.status_code == 200, result.text
        assert result.json()["data"]["status"] == "AUTHENTICATED"
        assert session_of(client, repo).session.mfa_assurance is True


def test_sms_login_org_admin_without_mfa_when_off():
    client, repo, sender, _ = env(require_mfa=False, role=SystemRole.ORG_ADMIN)
    with client:
        result = sms_login(client, sender)
        assert result.status_code == 200, result.text
        assert result.json()["data"]["status"] == "AUTHENTICATED"
        assert not client.cookies.get("__Host-huai_admin_mfa")
        assert session_of(client, repo).session.mfa_assurance is True


def test_sms_login_multi_company_allowed():
    client, repo, sender, service = env(require_mfa=False, orgs=("company", "company2"))
    with client:
        result = sms_login(client, sender)
        assert result.status_code == 200, result.text
        assert result.json()["data"]["status"] == "AUTHENTICATED"
        assert session_of(client, repo).session.mfa_assurance is True


def test_sms_login_unchanged_when_mfa_on():
    # 查看员：低保证会话
    client, repo, sender, _ = env(require_mfa=True)
    with client:
        result = sms_login(client, sender)
        assert result.json()["data"]["status"] == "AUTHENTICATED"
        assert session_of(client, repo).session.mfa_assurance is False
    # 高权限角色未登记验证器：不得直接签发会话
    client, repo, sender, _ = env(require_mfa=True, role=SystemRole.ORG_ADMIN)
    with client:
        result = sms_login(client, sender)
        assert result.json()["data"]["status"] == "ONBOARDING_REQUIRED"
        assert result.json()["data"]["mfa_enrollment_required"] is True
        assert not client.cookies.get("__Host-huai_admin_session")
    # 多公司非平台用户仍被拒绝
    client, repo, sender, _ = env(require_mfa=True, orgs=("company", "company2"))
    with client:
        result = sms_login(client, sender)
        assert result.status_code == 403
        assert "PHONE_PLATFORM_REVIEW_REQUIRED" in result.text


def test_sms_login_enrolled_high_role_gets_mfa_challenge_when_mfa_on():
    client, repo, sender, _ = env(require_mfa=True, role=SystemRole.ORG_ADMIN, enrolled=True)
    with client:
        result = sms_login(client, sender)
        assert result.status_code == 200, result.text
        assert result.json()["data"]["status"] == "MFA_REQUIRED"
        assert client.cookies.get("__Host-huai_admin_mfa")
        assert not client.cookies.get("__Host-huai_admin_session")
        assert not repo._sessions
