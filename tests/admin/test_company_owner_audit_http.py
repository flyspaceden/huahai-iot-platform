"""公司最高的有效授权衔接旧角色门禁，不扩大审计数据范围。"""

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from huahai_iot_admin import (
    AdminSettings, AdminUser, InMemoryAdminRepository, SystemRole,
    create_admin_app, hash_admin_password,
)
from huahai_iot_admin.function_permissions import FunctionPermissionService, MemoryFunctionPermissionStore
from huahai_iot_admin.models import SecurityAuditEvent

NOW = datetime(2026, 11, 8, 12, tzinfo=UTC)
ORIGIN = "https://company-audit.test"
PASSWORD = "local-test-company-audit-password"


@pytest.fixture
def audit_setup():
    password_hash = hash_admin_password(PASSWORD)

    def user(name, role, orgs=("org-a",)):
        return AdminUser(name, name, name, password_hash, frozenset({role}),
                         organization_scopes=frozenset(orgs), mfa_enabled=True)

    users = [user("owner", SystemRole.ORG_ADMIN),
             user("multi", SystemRole.VIEWER, ("org-a", "org-b")),
             user("member", SystemRole.VIEWER),
             user("legacy", SystemRole.ORG_ADMIN),
             user("reviewer", SystemRole.REVIEWER),
             user("platform", SystemRole.PLATFORM_SUPER_ADMIN, ()),
             user("auditor", SystemRole.AUDITOR, ())]
    events = [SecurityAuditEvent("fixture-" + name, "fixture-trace", None, "fixture.read", None,
                               "SUCCESS", "OK", NOW, org)
              for name, org in [("a", "org-a"), ("b", "org-b"), ("global", None)]]
    repo = InMemoryAdminRepository(users=users, audit_events=events)
    store = MemoryFunctionPermissionStore(owners={("owner", "org-a"), ("multi", "org-a")})
    functions = FunctionPermissionService(repo, store, lambda: NOW)
    app = create_admin_app(repository=repo, function_permission_service=functions, now=lambda: NOW,
                           settings=AdminSettings(allowed_origins=frozenset({ORIGIN}),
                                                  require_login_mfa=False))
    return app, repo, store, functions


def login(app, name):
    client = TestClient(app, base_url=ORIGIN)
    response = client.post("/api/iot/admin/v1/auth/login", headers={"Origin": ORIGIN},
                           json={"login_name": name, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return client


def fixture_ids(response):
    assert response.status_code == 200, response.text
    return {row["event_id"] for row in response.json()["data"] if row["event_id"].startswith("fixture-")}


@pytest.mark.parametrize("query", ["", "?organization_id=org-a"])
def test_company_owner_without_explicit_grants_reads_only_own_company(audit_setup, query):
    app, repo, _, functions = audit_setup
    owner = repo.get_user("owner")
    effective = functions.effective(owner, "org-a")
    assert effective["is_company_permission_owner"] and not effective["grants"]
    assert "audit:read" in effective["effective_permissions"]
    with login(app, "owner") as client:
        assert fixture_ids(client.get("/api/iot/admin/v1/audit-logs" + query)) == {"fixture-a"}
    assert repo.get_user("owner").roles == frozenset({SystemRole.ORG_ADMIN})
    assert not repo.get_user("owner").has_global_read_scope


def test_one_company_owner_does_not_unlock_other_company_in_aggregate(audit_setup):
    app, _, _, _ = audit_setup
    with login(app, "multi") as client:
        assert fixture_ids(client.get("/api/iot/admin/v1/audit-logs")) == {"fixture-a"}
        response = client.get("/api/iot/admin/v1/audit-logs?organization_id=org-b")
        assert response.status_code == 403
        assert response.json()["error"]["reason_code"] == "FUNCTION_FORBIDDEN"


def test_owner_cross_company_and_unauthenticated_requests_stay_denied(audit_setup):
    app, _, _, _ = audit_setup
    with login(app, "owner") as client:
        response = client.get("/api/iot/admin/v1/audit-logs?organization_id=org-b")
        assert response.status_code == 403
        assert response.json()["error"]["reason_code"] == "SCOPE_FORBIDDEN"
    with TestClient(app) as client:
        assert client.get("/api/iot/admin/v1/audit-logs").status_code == 401


def test_removed_owner_appointment_is_rechecked_on_next_request(audit_setup):
    app, _, store, _ = audit_setup
    with login(app, "owner") as client:
        assert fixture_ids(client.get("/api/iot/admin/v1/audit-logs")) == {"fixture-a"}
        store.owners.clear()
        response = client.get("/api/iot/admin/v1/audit-logs")
        assert response.status_code == 403
        assert response.json()["error"]["reason_code"] == "FUNCTION_FORBIDDEN"


@pytest.mark.parametrize("name", ["member", "legacy"])
def test_ordinary_member_or_legacy_company_role_without_audit_grant_stays_denied(audit_setup, name):
    app, _, _, _ = audit_setup
    with login(app, name) as client:
        response = client.get("/api/iot/admin/v1/audit-logs")
        assert response.status_code == 403
        assert response.json()["error"]["reason_code"] == "FUNCTION_FORBIDDEN"


def test_ordinary_explicit_audit_grant_keeps_company_and_global_event_boundary(audit_setup):
    app, _, store, _ = audit_setup
    store.values[("member", "org-a")] = {
        "user_id": "member", "organization_id": "org-a", "version": 1,
        "surface_mode": "BACKEND_AND_SCREEN",
        "grants": [{"permission_code": "audit:read", "allowed": True}],
    }
    with login(app, "member") as client:
        assert fixture_ids(client.get("/api/iot/admin/v1/audit-logs")) == {"fixture-a"}


@pytest.mark.parametrize("name, expected", [
    ("owner", {"fixture-a", "fixture-a-1", "fixture-a-2"}),
    ("member", {"fixture-a-1"}),
])
def test_company_owner_bypasses_only_own_legacy_station_limit(audit_setup, name, expected):
    app, repo, store, _ = audit_setup
    repo._users[name] = replace(repo.get_user(name), station_scopes=frozenset({"station-1"}),
                                station_scope_restricted=True)
    if name == "member":
        store.values[(name, "org-a")] = {
            "user_id": name, "organization_id": "org-a", "version": 1,
            "surface_mode": "BACKEND_AND_SCREEN",
            "grants": [{"permission_code": "audit:read", "allowed": True}],
        }
    for event_id, org, station in [("fixture-a-1", "org-a", "station-1"),
                                    ("fixture-a-2", "org-a", "station-2"),
                                    ("fixture-b-1", "org-b", "station-1")]:
        repo.record_security_event(SecurityAuditEvent(event_id, "fixture-trace", None, "fixture.read", None,
                                   "SUCCESS", "OK", NOW, org, station))
    with login(app, name) as client:
        assert fixture_ids(client.get("/api/iot/admin/v1/audit-logs")) == expected
        assert fixture_ids(client.get("/api/iot/admin/v1/audit-logs?station_id=station-1")) == {"fixture-a-1"}


def test_large_audit_list_does_not_repeat_company_full_access_lookup(audit_setup, monkeypatch):
    from huahai_iot_admin import permission_context

    app, repo, _, _ = audit_setup
    repo._users["owner"] = replace(repo.get_user("owner"), station_scopes=frozenset({"station-1"}))
    for index in range(200):
        repo.record_security_event(SecurityAuditEvent("fixture-many-" + str(index), "fixture-trace", None,
                                   "fixture.read", None, "SUCCESS", "OK", NOW, "org-a", "station-2"))
    original = permission_context.has_company_full_access
    lookups = []

    def tracked(user, organization_id):
        lookups.append(organization_id)
        return original(user, organization_id)

    monkeypatch.setattr(permission_context, "has_company_full_access", tracked)
    with login(app, "owner") as client:
        response = client.get("/api/iot/admin/v1/audit-logs?limit=200")
        assert response.status_code == 200
        assert len(response.json()["data"]) == 200
    assert lookups == ["org-a"]


def test_legacy_read_baseline_without_auditor_role_or_explicit_grant_is_unchanged(audit_setup):
    app, repo, _, functions = audit_setup
    assert "audit:read" in functions.effective(repo.get_user("reviewer"))["effective_permissions"]
    with login(app, "reviewer") as client:
        response = client.get("/api/iot/admin/v1/audit-logs")
        assert response.status_code == 403
        assert response.json()["error"]["reason_code"] == "ROLE_FORBIDDEN"


@pytest.mark.parametrize("name", ["platform", "auditor"])
def test_existing_platform_and_global_auditor_behavior_is_preserved(audit_setup, name):
    app, _, _, _ = audit_setup
    with login(app, name) as client:
        assert fixture_ids(client.get("/api/iot/admin/v1/audit-logs")) == {
            "fixture-a", "fixture-b", "fixture-global",
        }
