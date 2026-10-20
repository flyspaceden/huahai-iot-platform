from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from pathlib import Path
import re
from urllib.parse import parse_qs, unquote, urlsplit

from fastapi.testclient import TestClient

from huahai_iot_admin import (
    AdminSettings,
    AdminUser,
    ChangeRequestRecord,
    DataTruth,
    InMemoryAdminRepository,
    OrganizationRecord,
    SystemRole,
    UserStatus,
    create_admin_app,
    generate_totp,
    hash_admin_password,
)
from huahai_iot_admin.api import API_PREFIX
from huahai_iot_admin.models import ChangeRequestStatus
from huahai_iot_admin.security import token_hash

ORIGIN = "https://admin.test"
NOW = datetime(2026, 9, 3, 12, 0, tzinfo=UTC)
PASSWORD = "iam management test password"
SECRET = base64.b32encode(b"iam-management-secret-32-bytes!").decode()


def _admin(identifier: str, role: SystemRole, *, organization: str | None = None) -> AdminUser:
    return AdminUser(
        user_id=identifier,
        login_name=identifier,
        display_name=identifier,
        password_hash=hash_admin_password(PASSWORD),
        roles=frozenset({role}),
        organization_scopes=frozenset({organization}) if organization else frozenset(),
        totp_secret=SECRET,
        mfa_enabled=True,
    )


def _login(client: TestClient, login_name: str) -> str:
    challenge = client.post(
        f"{API_PREFIX}/auth/login",
        headers={"Origin": ORIGIN},
        json={"login_name": login_name, "password": PASSWORD},
    )
    assert challenge.status_code == 200, challenge.text
    verified = client.post(
        f"{API_PREFIX}/auth/mfa/verify",
        headers={"Origin": ORIGIN},
        json={"code": generate_totp(SECRET, at=NOW)},
    )
    assert verified.status_code == 200, verified.text
    return str(verified.json()["data"]["csrf_token"])


def _repo() -> InMemoryAdminRepository:
    org_one = OrganizationRecord(
        "org-one",
        "one",
        "INACTIVE",
        DataTruth.FIELD_UNVERIFIED,
        "ADMIN_MANAGED",
        "unverified",
        False,
    )
    org_two = OrganizationRecord(
        "org-two",
        "two",
        "INACTIVE",
        DataTruth.FIELD_UNVERIFIED,
        "ADMIN_MANAGED",
        "unverified",
        False,
    )
    target = AdminUser(
        user_id="target-one",
        login_name="target-one",
        display_name="target",
        password_hash=hash_admin_password(PASSWORD),
        roles=frozenset(),
        organization_scopes=frozenset({"org-one"}),
        status=UserStatus.PENDING,
    )
    external = AdminUser(
        user_id="target-two",
        login_name="target-two",
        display_name="target two",
        password_hash=hash_admin_password(PASSWORD),
        roles=frozenset(),
        organization_scopes=frozenset({"org-two"}),
        status=UserStatus.PENDING,
    )
    return InMemoryAdminRepository(
        users=[
            _admin("platform-one", SystemRole.PLATFORM_SUPER_ADMIN),
            _admin("platform-two", SystemRole.PLATFORM_SUPER_ADMIN),
            _admin("org-maker", SystemRole.ORG_ADMIN, organization="org-one"),
            _admin("org-checker", SystemRole.ORG_ADMIN, organization="org-one"),
            target,
            external,
        ],
        organizations=[org_one, org_two],
    )


def test_user_crud_catalog_and_role_change_request_are_safe_and_interactive() -> None:
    repository = _repo()
    app = create_admin_app(
        repository=repository,
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN})),
        now=lambda: NOW,
    )
    paths = app.openapi()["paths"]
    assert set(paths[f"{API_PREFIX}/users"]) == {"get", "post"}
    assert set(paths[f"{API_PREFIX}/users/onboard"]) == {"post"}
    route_map = (Path(__file__).resolve().parents[2] / 'deploy/nginx-admin-route-map.conf.example').read_text()
    matching = [line.strip() for line in route_map.splitlines() if '/users/onboard' in line]
    assert matching == ['"~^POST:/api/iot/admin/v1/users/onboard$" 1;']
    pattern = matching[0].split('"')[1][1:]
    assert re.fullmatch(pattern, f'POST:{API_PREFIX}/users/onboard')
    assert not re.fullmatch(pattern, f'PATCH:{API_PREFIX}/users/onboard')
    assert not re.fullmatch(pattern, f'POST:{API_PREFIX}/users/onboard/extra')
    assert set(paths[f"{API_PREFIX}/users/{{user_id}}"]) == {"get", "patch"}
    assert set(paths[f"{API_PREFIX}/users/{{user_id}}/roles"]) == {"post"}
    assert set(paths[f"{API_PREFIX}/users/{{user_id}}/revoke-sessions"]) == {"post"}
    assert set(paths[f"{API_PREFIX}/roles"]) == {"get"}
    assert set(paths[f"{API_PREFIX}/permissions"]) == {"get"}
    assert not any(path.startswith(f"{API_PREFIX}/roles/") for path in paths)

    with TestClient(app, base_url=ORIGIN) as maker:
        csrf = _login(maker, "org-maker")
        listed = maker.get(f"{API_PREFIX}/users")
        assert listed.status_code == 200
        assert {item["user_id"] for item in listed.json()["data"]} == {
            "org-maker",
            "org-checker",
            "target-one",
        }
        assert PASSWORD not in listed.text and SECRET not in listed.text
        assert "password_hash" not in listed.text and "totp" not in listed.text.lower()

        self_lock = maker.patch(
            f"{API_PREFIX}/users/org-maker",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf, "If-Match": '"1"'},
            json={"target_status": "LOCKED"},
        )
        assert self_lock.status_code == 403
        assert self_lock.json()["error"]["reason_code"] == "USER_SELF_STATUS_CHANGE_FORBIDDEN"
        assert repository.get_user("org-maker").status is UserStatus.ACTIVE

        forbidden = maker.get(f"{API_PREFIX}/users/target-two")
        assert forbidden.status_code == 403

        created = maker.post(
            f"{API_PREFIX}/users",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf, "Idempotency-Key": "create-user"},
            json={
                "login_name": "operator-new",
                "display_name": "New operator",
                "password": "new operator password!",
                "organization_ids": ["org-one"],
                "station_ids": [],
            },
        )
        assert created.status_code == 201, created.text
        assert created.json()["data"]["status"] == "PENDING"
        assert "password" not in created.text.lower()

        requested = maker.post(
            f"{API_PREFIX}/users/target-one/roles",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf, "Idempotency-Key": "role-request"},
            json={
                "role_code": "VIEWER",
                "organization_ids": ["org-one"],
                "station_ids": [],
                "valid_until": (NOW + timedelta(days=1)).isoformat(),
                "reason": "least privilege read access",
                "base_version": 1,
            },
        )
        assert requested.status_code == 201, requested.text
        request_data = requested.json()["data"]
        pending_page = maker.get(f"{API_PREFIX}/change-requests", params={"status": "DRAFT"})
        assert pending_page.status_code == 200, pending_page.text
        pending_item = next(
            item for item in pending_page.json()["data"] if item["request_id"] == request_data["request_id"]
        )
        assert pending_item["payload_hash"] == request_data["payload_hash"]
        assert pending_item["scope_hash"] == request_data["scope_hash"]
        assert pending_item["evidence_hash"] == request_data["object_hash"]
        assert pending_item["intended_applier_id"] == "org-checker"
        submitted = maker.post(
            f"{API_PREFIX}/change-requests/{request_data['request_id']}/submit",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf, "Idempotency-Key": "role-submit"},
        )
        assert submitted.status_code == 200, submitted.text

    with TestClient(app, base_url=ORIGIN) as checker:
        csrf = _login(checker, "org-checker")
        reviewed = checker.post(
            f"{API_PREFIX}/change-requests/{request_data['request_id']}/reviews",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf, "Idempotency-Key": "role-review"},
            json={"decision": "APPROVE", "payload_hash": request_data["payload_hash"]},
        )
        assert reviewed.status_code == 200, reviewed.text
        applied = checker.post(
            f"{API_PREFIX}/change-requests/{request_data['request_id']}/apply",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf, "Idempotency-Key": "role-apply"},
            json={"payload_hash": request_data["payload_hash"]},
        )
        assert applied.status_code == 200, applied.text
        assert applied.json()["data"]["user"]["roles"] == ["VIEWER"]
        stored = repository.get_user("target-one")
        assert stored is not None
        assert dict(stored.role_valid_until)[SystemRole.VIEWER] == NOW + timedelta(days=1)


def test_expired_role_and_scope_stop_same_memory_session_authorization() -> None:
    current = [NOW]
    expiring = AdminUser(
        user_id="expiring",
        login_name="expiring",
        display_name="expiring",
        password_hash=hash_admin_password(PASSWORD),
        roles=frozenset({SystemRole.VIEWER}),
        organization_scopes=frozenset({"org-one"}),
        role_valid_until=((SystemRole.VIEWER, NOW + timedelta(seconds=1)),),
        organization_scope_valid_until=(("org-one", NOW + timedelta(seconds=1)),),
    )
    repository = _repo()
    repository._users[expiring.user_id] = expiring
    repository._login_index[expiring.login_name] = expiring.user_id
    app = create_admin_app(
        repository=repository,
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN})),
        now=lambda: current[0],
    )
    with TestClient(app, base_url=ORIGIN) as client:
        login = client.post(
            f"{API_PREFIX}/auth/login",
            headers={"Origin": ORIGIN},
            json={"login_name": "expiring", "password": PASSWORD},
        )
        assert login.status_code == 200
        assert client.get(f"{API_PREFIX}/organizations/org-one").status_code == 200
        current[0] += timedelta(seconds=2)
        denied = client.get(f"{API_PREFIX}/organizations/org-one")
        assert denied.status_code == 403
        assert denied.json()["error"]["reason_code"] == "SCOPE_FORBIDDEN"


def test_change_request_http_keyset_is_bounded_without_cross_tenant_leakage() -> None:
    repository = _repo()
    for index in range(205):
        request_id = f"request-{index:04d}"
        repository._change_requests[request_id] = ChangeRequestRecord(
            request_id=request_id,
            action="gateway.activate",
            object_type="gateway",
            object_id=f"gateway-{index:04d}",
            organization_id="org-one",
            station_id=None,
            payload={"target_status": "ACTIVE"},
            payload_hash="a" * 64,
            scope_hash="b" * 64,
            object_hash="c" * 64,
            base_version=1,
            status=ChangeRequestStatus.PENDING_REVIEW,
            created_by="org-maker",
            expires_at=NOW + timedelta(hours=1),
            intended_applier_id="org-checker",
        )
    repository._change_requests["request-cross-tenant"] = ChangeRequestRecord(
        request_id="request-cross-tenant",
        action="iam.role.assign",
        object_type="admin_user",
        object_id="target-two",
        organization_id="org-two",
        station_id=None,
        payload={
            "role_code": "VIEWER",
            "organization_ids": ["org-two"],
            "station_ids": [],
            "valid_until": None,
            "reason": "other tenant",
        },
        payload_hash="d" * 64,
        scope_hash="e" * 64,
        object_hash="f" * 64,
        base_version=1,
        status=ChangeRequestStatus.PENDING_REVIEW,
        created_by="platform-one",
        expires_at=NOW + timedelta(hours=1),
        intended_applier_id="platform-two",
    )
    app = create_admin_app(
        repository=repository,
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN})),
        now=lambda: NOW,
    )
    with TestClient(app, base_url=ORIGIN) as client:
        _login(client, "org-maker")
        first = client.get(f"{API_PREFIX}/change-requests", params={"limit": 200})
        assert first.status_code == 200
        assert len(first.json()["data"]) == 200
        cursor = first.headers["X-Next-Cursor"]
        second = client.get(f"{API_PREFIX}/change-requests", params={"limit": 200, "cursor": cursor})
        assert second.status_code == 200
        assert len(second.json()["data"]) == 5
        ids = [item["request_id"] for item in first.json()["data"] + second.json()["data"]]
        assert len(ids) == len(set(ids)) == 205
        assert "request-cross-tenant" not in ids
        detail = client.get(f"{API_PREFIX}/change-requests/request-cross-tenant")
        assert detail.status_code == 403
        assert detail.json()["error"]["reason_code"] == "SCOPE_FORBIDDEN"


def test_low_privilege_user_can_enroll_totp_with_password_reauth_and_one_time_codes() -> None:
    low_user = AdminUser(
        user_id="low-user",
        login_name="low-user",
        display_name="low user",
        password_hash=hash_admin_password(PASSWORD),
        roles=frozenset({SystemRole.VIEWER}),
        organization_scopes=frozenset({"org-one"}),
    )
    organization = OrganizationRecord(
        "org-one",
        "one",
        "INACTIVE",
        DataTruth.FIELD_UNVERIFIED,
        "ADMIN_MANAGED",
        "unverified",
        False,
    )
    repository = InMemoryAdminRepository(users=[low_user], organizations=[organization])
    app = create_admin_app(
        repository=repository,
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN})),
        now=lambda: NOW,
    )
    with TestClient(app, base_url=ORIGIN) as client:
        login = client.post(
            f"{API_PREFIX}/auth/login",
            headers={"Origin": ORIGIN},
            json={"login_name": "low-user", "password": PASSWORD},
        )
        csrf = login.json()["data"]["csrf_token"]
        wrong = client.post(
            f"{API_PREFIX}/auth/mfa/enroll/start",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
            json={"password": "wrong password"},
        )
        assert wrong.status_code == 401
        started = client.post(
            f"{API_PREFIX}/auth/mfa/enroll/start",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
            json={"password": PASSWORD},
        )
        assert started.status_code == 200, started.text
        secret = started.json()["data"]["secret"]
        restarted = client.post(
            f"{API_PREFIX}/auth/mfa/enroll/start",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
            json={"password": PASSWORD},
        )
        assert restarted.status_code == 200
        restarted_data = restarted.json()["data"]
        replacement_secret = restarted_data["secret"]
        assert replacement_secret != secret
        parsed_uri = urlsplit(restarted_data["otpauth_uri"])
        assert parsed_uri.scheme == "otpauth" and parsed_uri.netloc == "totp"
        assert unquote(parsed_uri.path) == "/华海AI农业物联网管理后台:low-user"
        query = parse_qs(parsed_uri.query)
        assert query["issuer"] == ["华海AI农业物联网管理后台"]
        assert query["secret"] == [replacement_secret]
        old_secret = client.post(
            f"{API_PREFIX}/auth/mfa/enroll/confirm",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
            json={"code": generate_totp(secret, at=NOW)},
        )
        assert old_secret.status_code == 401
        confirmed = client.post(
            f"{API_PREFIX}/auth/mfa/enroll/confirm",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
            json={"code": generate_totp(replacement_secret, at=NOW)},
        )
        assert confirmed.status_code == 200, confirmed.text
        codes = confirmed.json()["data"]["recovery_codes"]
        assert len(codes) == len(set(codes)) == 8
        assert client.get(f"{API_PREFIX}/me").status_code == 401
        stored = repository.get_user("low-user")
        assert stored is not None and stored.mfa_enabled and stored.version == 2
        assert all(code not in repr(repository._recovery_codes) for code in codes)
        assert replacement_secret not in repr(repository.list_audit_events())

        challenge = client.post(
            f"{API_PREFIX}/auth/login",
            headers={"Origin": ORIGIN},
            json={"login_name": "low-user", "password": PASSWORD},
        )
        assert challenge.json()["data"]["status"] == "MFA_REQUIRED"
        wrong = client.post(
            f"{API_PREFIX}/auth/mfa/recovery/verify",
            headers={"Origin": ORIGIN},
            json={"recovery_code": "wrong-recovery-code"},
        )
        assert wrong.status_code == 401
        assert wrong.json()["error"]["reason_code"] == "AUTH_MFA_RECOVERY_INVALID"
        recovered = client.post(
            f"{API_PREFIX}/auth/mfa/recovery/verify",
            headers={"Origin": ORIGIN},
            json={"recovery_code": codes[0]},
        )
        assert recovered.status_code == 200
        assert recovered.json()["data"]["status"] == "AUTHENTICATED"
        assert client.get(f"{API_PREFIX}/me").status_code == 200

        client.post(
            f"{API_PREFIX}/auth/login",
            headers={"Origin": ORIGIN},
            json={"login_name": "low-user", "password": PASSWORD},
        )
        replay = client.post(
            f"{API_PREFIX}/auth/mfa/recovery/verify",
            headers={"Origin": ORIGIN},
            json={"recovery_code": codes[0]},
        )
        assert replay.status_code == 401
        hashed_expired = token_hash(codes[1])
        repository._recovery_codes["low-user"][hashed_expired] = (
            NOW - timedelta(seconds=1),
            None,
        )
        expired = client.post(
            f"{API_PREFIX}/auth/mfa/recovery/verify",
            headers={"Origin": ORIGIN},
            json={"recovery_code": codes[1]},
        )
        assert expired.status_code == 401
        other_code = "other-user-recovery"
        repository._recovery_codes["other-user"] = {token_hash(other_code): (NOW + timedelta(days=1), None)}
        cross_user = client.post(
            f"{API_PREFIX}/auth/mfa/recovery/verify",
            headers={"Origin": ORIGIN},
            json={"recovery_code": other_code},
        )
        assert cross_user.status_code == 401
        assert all(code not in repr(repository.list_audit_events()) for code in codes)


def test_unified_creation_by_named_admin_is_active_and_rolls_back_bad_scope():
    from dataclasses import replace
    from huahai_iot_admin.models import StationRecord
    repository = _repo()
    repository._users['platform-one'] = replace(repository._users['platform-one'], login_name='admin')
    repository._login_index['admin'] = 'platform-one'
    repository._stations['test-base'] = StationRecord('test-base','org-one','BASE-1','Synthetic','ACTIVE','ADMIN_MANAGED',DataTruth.FIELD_UNVERIFIED,'unverified',False)
    app = create_admin_app(repository=repository,settings=AdminSettings(allowed_origins=frozenset({ORIGIN})),now=lambda: NOW)
    with TestClient(app,base_url=ORIGIN) as client:
        csrf = _login(client,'admin')
        payload = dict(login_name='new-viewer',display_name='New viewer',password='123456',organization_ids=['org-one'],station_ids=['test-base'],role_code='VIEWER',reason='Test access')
        headers = {'Origin':ORIGIN,'X-CSRF-Token':csrf,'Idempotency-Key':'unified-create-1'}
        response = client.post(API_PREFIX+'/users/onboard',json=payload,headers=headers)
        assert response.status_code == 201,response.text
        data = response.json()['data']
        assert data['user']['status']=='ACTIVE' and data['user']['roles']==['VIEWER']
        assert data['user']['station_scopes']==['test-base']
        assert data['role_assignment']['status']=='APPLIED'
        replay = client.post(API_PREFIX+'/users/onboard',json=payload,headers=headers)
        assert replay.json()['data']==data
        assert replay.headers['Idempotency-Replayed']=='true'
        bad = client.post(API_PREFIX+'/users/onboard',json=dict(payload,login_name='bad-scope-user',station_ids=['missing-base']),headers=dict(headers,**{'Idempotency-Key':'unified-bad-scope'}))
        assert bad.status_code in (403,422)
        assert repository.find_user_by_login('bad-scope-user') is None
        invalid_password = client.post(API_PREFIX+'/users/onboard',json=dict(payload,login_name='invalid-password',password='      '),headers=dict(headers,**{'Idempotency-Key':'unified-bad-password'}))
        assert invalid_password.status_code == 422
        assert repository.find_user_by_login('invalid-password') is None
