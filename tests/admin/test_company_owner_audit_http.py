"""公司最高的有效授权衔接旧角色门禁，不扩大审计数据范围。"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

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


@pytest.mark.parametrize("name", ["owner", "multi"])
def test_company_owner_no_longer_reads_audit_logs(audit_setup, name):
    """审计查看（audit:*）自第三期起只给平台：公司超级管理员也不再自动有，本公司、汇总都拒绝。"""
    app, repo, _, functions = audit_setup
    effective = functions.effective(repo.get_user(name), "org-a")
    assert effective["is_company_permission_owner"] and not effective["grants"]
    assert "audit:read" not in effective["effective_permissions"]
    with login(app, name) as client:
        for query in ("", "?organization_id=org-a"):
            response = client.get("/api/iot/admin/v1/audit-logs" + query)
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


def test_explicit_audit_grant_keeps_legacy_station_limit(audit_setup):
    app, repo, store, _ = audit_setup
    name, expected = "member", {"fixture-a-1"}
    repo._users[name] = replace(repo.get_user(name), station_scopes=frozenset({"station-1"}),
                                station_scope_restricted=True)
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


def test_audit_pages_filter_inside_own_scope(audit_setup):
    """按页码翻、按动作 / 结果 / 日期 / 关键字筛；总数在响应头里，只数看得到的。"""
    app, repo, store, _ = audit_setup
    store.values[("member", "org-a")] = {
        "user_id": "member", "organization_id": "org-a", "version": 1, "surface_mode": "BACKEND_AND_SCREEN",
        "grants": [{"permission_code": "audit:read", "allowed": True}],
    }
    for number in range(3):
        for org in ("org-a", "org-b"):
            repo.record_security_event(SecurityAuditEvent(
                f"fixture-page-{org}-{number}", "fixture-trace", "巡检账号",
                "fixture.page" + ("|/api/iot/admin/v1/stations" if number == 2 else ""), None,
                "DENIED", "NOPE", NOW - timedelta(days=number), org))
    with login(app, "member") as client:
        def page(query):
            response = client.get("/api/iot/admin/v1/audit-logs?action=fixture.page&" + query)
            rows = response.json()["data"]
            assert {row["action"] for row in rows} <= {"fixture.page"}, "带接口地址的也按动作名筛、只给动作名"
            return [row["event_id"][-1] for row in rows], response.headers["X-Total-Count"]

        assert page("limit=2") == (["0", "1"], "3") and page("limit=2&offset=2") == (["2"], "3")
        assert page("limit=2&oldest_first=true") == (["2", "1"], "3")
        assert page("q=巡检&result=DENIED&date_to=2026-11-07") == (["1", "2"], "2")
        assert page("q=org-b") == ([], "0")
        assert page("actor=巡检账号")[1] == "3" and page("actor=巡检") == ([], "0"), "操作人只认整个编号"


def test_owner_holding_legacy_reviewer_role_still_cannot_read_audit(audit_setup):
    """超管任命的衔接只对非平台专属码生效：同时有旧 REVIEWER（基线含 audit:read）的超管仍不能读审计。"""
    app, repo, store, functions = audit_setup
    repo._users["owner"] = replace(repo.get_user("owner"), roles=frozenset({SystemRole.REVIEWER}))
    effective = functions.effective(repo.get_user("owner"), "org-a")
    assert effective["is_company_permission_owner"] and "audit:read" in effective["effective_permissions"]
    with login(app, "owner") as client:
        for query in ("", "?organization_id=org-a"):
            response = client.get("/api/iot/admin/v1/audit-logs" + query)
            assert response.status_code == 403
            assert response.json()["error"]["reason_code"] == "ROLE_FORBIDDEN"
