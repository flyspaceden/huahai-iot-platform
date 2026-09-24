from __future__ import annotations

import base64
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from huahai_iot_admin import (
    AdminSettings,
    AdminUser,
    InMemoryAdminRepository,
    SystemRole,
    create_admin_app,
    generate_totp,
    hash_admin_password,
)
from huahai_iot_admin.api import API_PREFIX, SESSION_COOKIE
from huahai_iot_admin.models import AdminSession, SessionState
from huahai_iot_admin.security import token_hash, verify_admin_password

ORIGIN = "https://admin.test"
NOW = datetime(2026, 9, 2, 12, 0, tzinfo=UTC)
PASSWORD = "correct horse battery staple"
TOTP_SECRET = base64.b32encode(b"phase1-test-totp-secret").decode("ascii")


def _settings() -> AdminSettings:
    return AdminSettings(allowed_origins=frozenset({ORIGIN}))


def _high_privilege_user() -> AdminUser:
    return AdminUser(
        user_id="super-1",
        login_name="platform-admin",
        display_name="平台管理员",
        password_hash=hash_admin_password(PASSWORD),
        roles=frozenset({SystemRole.PLATFORM_SUPER_ADMIN}),
        totp_secret=TOTP_SECRET,
        mfa_enabled=True,
    )


def _viewer_user() -> AdminUser:
    return AdminUser(
        user_id="viewer-1",
        login_name="viewer",
        display_name="只读用户",
        password_hash=hash_admin_password(PASSWORD),
        roles=frozenset({SystemRole.VIEWER}),
        organization_scopes=frozenset({"demo-org-wuhan"}),
        station_scopes=frozenset({"aquaculture_station_01"}),
    )


def _login(client: TestClient, login_name: str) -> dict[str, object]:
    response = client.post(
        f"{API_PREFIX}/auth/login",
        headers={"Origin": ORIGIN},
        json={"login_name": login_name, "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_password_only_policy_authenticates_high_privilege_user_without_mfa_step() -> None:
    user = _high_privilege_user()
    repository = InMemoryAdminRepository.demo(users=[user])
    settings = AdminSettings(
        allowed_origins=frozenset({ORIGIN}),
        require_login_mfa=False,
    )
    app = create_admin_app(repository=repository, settings=settings, now=lambda: NOW)

    with TestClient(app, base_url=ORIGIN) as client:
        authenticated = client.post(
            f"{API_PREFIX}/auth/login",
            headers={"Origin": ORIGIN},
            json={"login_name": user.login_name, "password": PASSWORD},
        )
        assert authenticated.status_code == 200, authenticated.text
        data = authenticated.json()["data"]
        assert data["status"] == "AUTHENTICATED"
        assert data["user"]["mfa_assurance_required"] is False
        assert client.cookies.get(SESSION_COOKIE)

        me = client.get(f"{API_PREFIX}/me")
        assert me.status_code == 200, me.text
        assert me.json()["data"]["mfa_assurance"] is True
        assert me.json()["data"]["mfa_assurance_required"] is False


def test_argon2id_json_login_totp_and_replay_protection() -> None:
    user = _high_privilege_user()
    assert user.password_hash.startswith("$argon2id$")
    repository = InMemoryAdminRepository.demo(users=[user])
    app = create_admin_app(repository=repository, settings=_settings(), now=lambda: NOW)

    with TestClient(app, base_url=ORIGIN) as client:
        missing_origin = client.post(
            f"{API_PREFIX}/auth/login",
            json={"login_name": user.login_name, "password": PASSWORD},
        )
        assert missing_origin.status_code == 403
        assert missing_origin.json()["error"]["reason_code"] == "ORIGIN_REQUIRED"

        wrong = client.post(
            f"{API_PREFIX}/auth/login",
            headers={"Origin": ORIGIN},
            json={"login_name": user.login_name, "password": "not-the-password"},
        )
        assert wrong.status_code == 401
        assert wrong.json()["error"]["reason_code"] == "AUTH_INVALID_CREDENTIALS"
        assert PASSWORD not in wrong.text
        assert TOTP_SECRET not in wrong.text

        challenge = _login(client, user.login_name)
        assert challenge["status"] == "MFA_REQUIRED"
        assert client.cookies.get(SESSION_COOKIE) is None

        invalid = client.post(
            f"{API_PREFIX}/auth/mfa/verify",
            headers={"Origin": ORIGIN},
            json={"code": "000000"},
        )
        assert invalid.status_code == 401
        assert invalid.json()["error"]["reason_code"] == "AUTH_MFA_CODE_INVALID"

        verified = client.post(
            f"{API_PREFIX}/auth/mfa/verify",
            headers={"Origin": ORIGIN},
            json={"code": generate_totp(TOTP_SECRET, at=NOW)},
        )
        assert verified.status_code == 200
        assert verified.json()["data"]["status"] == "AUTHENTICATED"
        assert verified.json()["data"]["user"]["mfa_assurance_required"] is True
        set_cookie = verified.headers.get("set-cookie", "")
        assert "Secure" in set_cookie
        assert "HttpOnly" in set_cookie
        assert "SameSite=strict" in set_cookie
        assert "Domain=" not in set_cookie
        assert verified.headers["cache-control"] == "no-store"
        assert verified.headers["x-content-type-options"] == "nosniff"
        assert client.get(f"{API_PREFIX}/me").status_code == 200

        csrf = verified.json()["data"]["csrf_token"]
        logged_out = client.post(
            f"{API_PREFIX}/auth/logout",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
        )
        assert logged_out.status_code == 200

        assert _login(client, user.login_name)["status"] == "MFA_REQUIRED"
        replayed = client.post(
            f"{API_PREFIX}/auth/mfa/verify",
            headers={"Origin": ORIGIN},
            json={"code": generate_totp(TOTP_SECRET, at=NOW)},
        )
        assert replayed.status_code == 409
        assert replayed.json()["error"]["reason_code"] == "AUTH_MFA_CODE_REPLAYED"
        assert TOTP_SECRET not in replayed.text


def test_csrf_origin_rotation_old_token_reuse_revokes_session_family() -> None:
    repository = InMemoryAdminRepository.demo(users=[_viewer_user()])
    app = create_admin_app(repository=repository, settings=_settings(), now=lambda: NOW)

    with TestClient(app, base_url=ORIGIN) as client:
        login_data = _login(client, "viewer")
        csrf = str(login_data["csrf_token"])
        old_token = client.cookies.get(SESSION_COOKIE)
        assert old_token

        missing_csrf = client.post(f"{API_PREFIX}/auth/refresh", headers={"Origin": ORIGIN})
        assert missing_csrf.status_code == 403
        assert missing_csrf.json()["error"]["reason_code"] == "CSRF_REQUIRED"

        wrong_origin = client.post(
            f"{API_PREFIX}/auth/refresh",
            headers={"Origin": "https://evil.example", "X-CSRF-Token": csrf},
        )
        assert wrong_origin.status_code == 403
        assert wrong_origin.json()["error"]["reason_code"] == "ORIGIN_DENIED"

        refreshed = client.post(
            f"{API_PREFIX}/auth/refresh",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
        )
        assert refreshed.status_code == 200
        assert refreshed.json()["data"]["csrf_token"] != csrf
        new_token = client.cookies.get(SESSION_COOKIE)
        assert new_token and new_token != old_token

        with TestClient(app, base_url=ORIGIN) as stale_client:
            reused = stale_client.get(
                f"{API_PREFIX}/me",
                headers={"Cookie": f"{SESSION_COOKIE}={old_token}"},
            )
        assert reused.status_code == 401
        assert reused.json()["error"]["reason_code"] == "AUTH_SESSION_TOKEN_REUSED"

        family_revoked = client.get(f"{API_PREFIX}/me")
        assert family_revoked.status_code == 401
        assert family_revoked.json()["error"]["reason_code"] == "AUTH_SESSION_REVOKED"


def test_explicit_revoke_all_invalidates_captured_session() -> None:
    repository = InMemoryAdminRepository.demo(users=[_viewer_user()])
    app = create_admin_app(repository=repository, settings=_settings(), now=lambda: NOW)
    with TestClient(app, base_url=ORIGIN) as client:
        login_data = _login(client, "viewer")
        captured = client.cookies.get(SESSION_COOKIE)
        revoked = client.post(
            f"{API_PREFIX}/auth/sessions/revoke-all",
            headers={
                "Origin": ORIGIN,
                "X-CSRF-Token": str(login_data["csrf_token"]),
            },
        )
        assert revoked.status_code == 200
        assert revoked.json()["data"]["revoked_sessions"] == 1

    with TestClient(app, base_url=ORIGIN) as replay_client:
        denied = replay_client.get(
            f"{API_PREFIX}/me",
            headers={"Cookie": f"{SESSION_COOKIE}={captured}"},
        )
    assert denied.status_code == 401
    assert denied.json()["error"]["reason_code"] == "AUTH_SESSION_REVOKED"

def test_optional_password_change_requires_current_strong_new_and_revokes_every_session() -> None:
    user = _viewer_user()
    repository = InMemoryAdminRepository.demo(users=[user])
    app = create_admin_app(repository=repository, settings=_settings(), now=lambda: NOW)
    new_password = "Fresh-Admin-Password-2026!"

    with TestClient(app, base_url=ORIGIN) as first, TestClient(app, base_url=ORIGIN) as second:
        first_data = _login(first, user.login_name)
        _login(second, user.login_name)
        assert first.get(f"{API_PREFIX}/me").status_code == 200
        assert first.get(f"{API_PREFIX}/organizations").status_code == 200

        wrong_current = first.post(
            f"{API_PREFIX}/auth/password/change",
            headers={"Origin": ORIGIN, "X-CSRF-Token": str(first_data["csrf_token"])},
            json={"current_password": "wrong", "new_password": new_password},
        )
        assert wrong_current.status_code == 401

        weak = first.post(
            f"{API_PREFIX}/auth/password/change",
            headers={"Origin": ORIGIN, "X-CSRF-Token": str(first_data["csrf_token"])},
            json={"current_password": PASSWORD, "new_password": "123456"},
        )
        assert weak.status_code == 422
        assert weak.json()["error"]["reason_code"] == "AUTH_PASSWORD_POLICY"

        changed = first.post(
            f"{API_PREFIX}/auth/password/change",
            headers={"Origin": ORIGIN, "X-CSRF-Token": str(first_data["csrf_token"])},
            json={"current_password": PASSWORD, "new_password": new_password},
        )
        assert changed.status_code == 200
        assert changed.json()["data"]["status"] == "PASSWORD_CHANGED_SIGN_IN_REQUIRED"
        assert changed.json()["data"]["revoked_sessions"] == 2
        assert second.get(f"{API_PREFIX}/me").status_code == 401
        updated = repository.get_user(user.user_id)
        assert updated is not None
        assert updated.version == user.version + 1
        assert verify_admin_password(updated.password_hash, new_password)
        events = repository.list_audit_events()
        assert any(
            event.action == "auth.password.change"
            and event.reason_code == "AUTH_PASSWORD_CHANGED"
            and event.result == "SUCCESS"
            for event in events
        )

        old_login = first.post(
            f"{API_PREFIX}/auth/login",
            headers={"Origin": ORIGIN},
            json={"login_name": user.login_name, "password": PASSWORD},
        )
        assert old_login.status_code == 401
        new_login = first.post(
            f"{API_PREFIX}/auth/login",
            headers={"Origin": ORIGIN},
            json={"login_name": user.login_name, "password": new_password},
        )
        assert new_login.status_code == 200
def test_same_origin_bootstrap_restores_session_and_rotates_csrf() -> None:
    repository = InMemoryAdminRepository.demo(users=[_viewer_user()])
    app = create_admin_app(repository=repository, settings=_settings(), now=lambda: NOW)
    with TestClient(app, base_url=ORIGIN) as client:
        login_data = _login(client, "viewer")
        original_csrf = str(login_data["csrf_token"])
        restored = client.post(
            f"{API_PREFIX}/auth/session/bootstrap",
            headers={"Origin": ORIGIN},
        )
        assert restored.status_code == 200
        restored_data = restored.json()["data"]
        assert restored_data["user"]["display_name"] == "只读用户"
        assert restored_data["csrf_token"] != original_csrf

        old_csrf_denied = client.post(
            f"{API_PREFIX}/auth/logout",
            headers={"Origin": ORIGIN, "X-CSRF-Token": original_csrf},
        )
        assert old_csrf_denied.status_code == 403
        signed_out = client.post(
            f"{API_PREFIX}/auth/logout",
            headers={"Origin": ORIGIN, "X-CSRF-Token": restored_data["csrf_token"]},
        )
        assert signed_out.status_code == 200


def test_repeated_login_failure_is_temporarily_throttled() -> None:
    repository = InMemoryAdminRepository.demo(users=[_viewer_user()])
    app = create_admin_app(repository=repository, settings=_settings(), now=lambda: NOW)
    with TestClient(app, base_url=ORIGIN) as client:
        for attempt in range(5):
            denied = client.post(
                f"{API_PREFIX}/auth/login",
                headers={"Origin": ORIGIN},
                json={"login_name": "viewer", "password": "wrong-password"},
            )
            expected = 429 if attempt == 4 else 401
            assert denied.status_code == expected
        locked = client.post(
            f"{API_PREFIX}/auth/login",
            headers={"Origin": ORIGIN},
            json={"login_name": "viewer", "password": PASSWORD},
        )
    assert locked.status_code == 429
    assert locked.json()["error"]["reason_code"] == "AUTH_LOGIN_TEMPORARILY_LOCKED"
    assert PASSWORD not in locked.text


def test_mfa_challenge_locks_after_bounded_failures() -> None:
    user = _high_privilege_user()
    repository = InMemoryAdminRepository.demo(users=[user])
    app = create_admin_app(repository=repository, settings=_settings(), now=lambda: NOW)
    actual = generate_totp(TOTP_SECRET, at=NOW)
    wrong = "000000" if actual != "000000" else "000001"
    with TestClient(app, base_url=ORIGIN) as client:
        _login(client, user.login_name)
        for attempt in range(5):
            denied = client.post(
                f"{API_PREFIX}/auth/mfa/verify",
                headers={"Origin": ORIGIN},
                json={"code": wrong},
            )
            assert denied.status_code == (429 if attempt == 4 else 401)
        assert denied.json()["error"]["reason_code"] == "AUTH_MFA_TEMPORARILY_LOCKED"
        blocked = client.post(
            f"{API_PREFIX}/auth/mfa/verify",
            headers={"Origin": ORIGIN},
            json={"code": actual},
        )
    assert blocked.status_code == 401
    assert blocked.json()["error"]["reason_code"] == "AUTH_MFA_CHALLENGE_INVALID"

    with TestClient(app, base_url=ORIGIN) as retry_client:
        new_challenge = retry_client.post(
            f"{API_PREFIX}/auth/login",
            headers={"Origin": ORIGIN},
            json={"login_name": user.login_name, "password": PASSWORD},
        )
    assert new_challenge.status_code == 429
    assert new_challenge.json()["error"]["reason_code"] == "AUTH_MFA_TEMPORARILY_LOCKED"


def test_second_concurrent_rotation_revokes_the_winning_session_family() -> None:
    user = _viewer_user()
    repository = InMemoryAdminRepository.demo(users=[user])
    raw = "old-session-token"
    issued = NOW
    session = AdminSession(
        session_id="session-1",
        family_id="family-1",
        user_id=user.user_id,
        user_version=user.version,
        token_hash=token_hash(raw),
        csrf_hash=token_hash("csrf-old"),
        issued_at=issued,
        last_seen_at=issued,
        idle_expires_at=issued + timedelta(minutes=15),
        absolute_expires_at=issued + timedelta(hours=8),
        auth_time=issued,
        mfa_assurance=False,
    )
    repository.create_session(session)
    first = repository.resolve_session(token_hash(raw), NOW)
    second = repository.resolve_session(token_hash(raw), NOW)
    assert first.state is second.state is SessionState.ACTIVE
    replacement = replace(
        session,
        token_hash=token_hash("new-session-token"),
        csrf_hash=token_hash("csrf-new"),
        rotated_from_hash=token_hash(raw),
    )
    assert repository.rotate_session(token_hash(raw), replacement, NOW) == "ROTATED"
    assert repository.rotate_session(token_hash(raw), replacement, NOW) == "REUSED"
    assert repository.resolve_session(token_hash("new-session-token"), NOW).state is SessionState.REVOKED


def test_out_of_order_session_activity_keeps_monotonic_idle_expiry() -> None:
    user = _viewer_user()
    repository = InMemoryAdminRepository.demo(users=[user])
    original = AdminSession(
        session_id="out-of-order-session",
        family_id="out-of-order-family",
        user_id=user.user_id,
        user_version=user.version,
        token_hash=token_hash("first-token"),
        csrf_hash=token_hash("first-csrf"),
        issued_at=NOW,
        last_seen_at=NOW,
        idle_expires_at=NOW + timedelta(minutes=15),
        absolute_expires_at=NOW + timedelta(hours=8),
        auth_time=NOW,
        mfa_assurance=False,
    )
    repository.create_session(original)
    later = NOW + timedelta(minutes=2)
    earlier = NOW + timedelta(minutes=1)
    repository.touch_session(original.session_id, later, later + timedelta(minutes=15))
    touched = repository.touch_session(original.session_id, earlier, earlier + timedelta(minutes=15))
    assert touched is not None
    assert touched.last_seen_at == later
    assert touched.idle_expires_at == later + timedelta(minutes=15)
    repository.replace_session_csrf(original.session_id, token_hash("second-csrf"), earlier)
    replacement = replace(
        original,
        token_hash=token_hash("second-token"),
        csrf_hash=token_hash("second-csrf"),
        last_seen_at=earlier,
        idle_expires_at=earlier + timedelta(minutes=15),
        rotated_from_hash=original.token_hash,
    )
    assert repository.rotate_session(original.token_hash, replacement, earlier) == "ROTATED"
    current = repository.resolve_session(replacement.token_hash, later).session
    assert current is not None
    assert current.last_seen_at == later
    assert current.idle_expires_at == later + timedelta(minutes=15)
    assert current.idle_expires_at <= current.absolute_expires_at
