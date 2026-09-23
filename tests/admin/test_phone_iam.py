from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from huahai_iot_admin.models import AdminUser, ChangeRequestStatus, SystemRole, UserStatus
from huahai_iot_admin.phone_auth import (
    MemoryPhoneStore,
    PhoneAuthError,
    PhoneAuthService,
    UnavailableSmsSender,
)
from huahai_iot_admin.phone_iam import MemoryPhoneIdentityStore, PhoneIamService
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_admin.security import generate_totp


def setup(role=SystemRole.VIEWER):
    now = datetime.now(UTC)
    user = AdminUser(
        "user",
        "sms_test",
        "test",
        "disabled",
        frozenset({role}),
        frozenset({"org"}),
        status=UserStatus.PENDING,
    )
    repo = InMemoryAdminRepository(users=[user])
    change = SimpleNamespace(request_id="change", object_id="user", status=ChangeRequestStatus.DRAFT)
    repo._change_requests["change"] = change
    store = MemoryPhoneIdentityStore(repo, lambda: now)
    otp = PhoneAuthService(MemoryPhoneStore(), UnavailableSmsSender(), b"x" * 32)
    service = PhoneIamService(repo, store, otp, lambda: now)
    invitation = store.identity(
        "invite",
        dict(
            phone_hash=otp.phone_hash("13800138000"),
            user_id="user",
            change_request_id="change",
            expires_at=(now + timedelta(days=1)).timestamp(),
        ),
    )
    otp.store.proofs["test-proof"] = dict(
        phone_hash=otp.phone_hash("13800138000"),
        purpose="LOGIN",
        browser_hash=otp.digest("browser", "b" * 32),
        expires_at=now.timestamp() + 300,
        consumed=False,
    )
    begin = service.begin(otp.phone_hash("13800138000"), "b" * 32, proof_id="test-proof")
    return service, store, repo, change, invitation, begin["token"]


def test_accept_never_applies_permission_and_pending_cannot_complete():
    service, store, repo, change, invitation, token = setup()
    assert not store.guard_role_apply("change")
    with pytest.raises(PhoneAuthError, match="ONBOARDING_REQUIRED"):
        service.complete(token, "b" * 32)
    state = service.accept(token, "b" * 32, invitation["invitation_id"])
    assert state["status"] == "ONBOARDING_REQUIRED"
    assert change.status is ChangeRequestStatus.DRAFT
    assert store.guard_role_apply("change")
    change.status = ChangeRequestStatus.APPLIED
    with pytest.raises(PhoneAuthError, match="ONBOARDING_REQUIRED"):
        service.complete(token, "b" * 32)
    repo._users["user"] = replace(repo.get_user("user"), status=UserStatus.ACTIVE)
    assert service.complete(token, "b" * 32).user_id == "user"
    with pytest.raises(PhoneAuthError, match="ONBOARDING_EXPIRED"):
        service.complete(token, "b" * 32)


def test_pending_mfa_enrollment_does_not_issue_business_session():
    service, store, repo, change, invitation, token = setup(SystemRole.ORG_ADMIN)
    service.accept(token, "b" * 32, invitation["invitation_id"])
    change.status = ChangeRequestStatus.APPLIED
    secret = service.mfa_start(token, "b" * 32)["secret"]
    result = service.mfa_confirm(token, "b" * 32, generate_totp(secret, at=service.clock()))
    assert not result["mfa_enrollment_required"]
    assert result["status"] == "ONBOARDING_REQUIRED"
    assert not repo._sessions
    assert repo.get_user("user").mfa_enabled


def test_restricted_token_is_bound_to_browser_and_expired_roles_cannot_complete():
    service, store, repo, change, invitation, token = setup()
    with pytest.raises(PhoneAuthError, match="ONBOARDING_EXPIRED"):
        service.status(token, "other-browser")
    service.accept(token, "b" * 32, invitation["invitation_id"])
    change.status = ChangeRequestStatus.APPLIED
    repo._users["user"] = replace(
        repo.get_user("user"),
        status=UserStatus.ACTIVE,
        role_valid_until=((SystemRole.VIEWER, service.clock() - timedelta(seconds=1)),),
    )
    with pytest.raises(PhoneAuthError, match="ONBOARDING_REQUIRED"):
        service.complete(token, "b" * 32)


def test_mfa_confirmation_cannot_confirm_replaced_enrollment():
    service, store, repo, change, invitation, token = setup(SystemRole.ORG_ADMIN)
    service.accept(token, "b" * 32, invitation["invitation_id"])
    change.status = ChangeRequestStatus.APPLIED
    service.mfa_start(token, "b" * 32)
    credential = service._credential(token, "b" * 32)
    _, old_id = store.pending_secret(credential)
    service.mfa_start(token, "b" * 32)
    result = store.identity("mfa_confirm", dict(credential, counter=123, enrollment_id=old_id))
    assert result["error"] == "AUTH_MFA_CODE_INVALID"
    assert not repo.get_user("user").mfa_enabled
