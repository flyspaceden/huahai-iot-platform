"""仅重用同请求已验证的公司动作投影，撤权和下一请求仍重新授权。"""

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from huahai_iot_admin import (
    AdminSettings, AdminUser, DataTruth, InMemoryAdminRepository,
    OrganizationRecord, StationRecord, SystemRole, create_admin_app, hash_admin_password,
)
from huahai_iot_admin.function_permissions import FunctionPermissionService, MemoryFunctionPermissionStore
from huahai_iot_admin.permission_context import FunctionContext, current_function_context, has_company_full_access, permits_resource, pond_station_access

NOW = datetime(2026, 11, 8, 12, tzinfo=UTC)
ORIGIN = "https://request-state.test"
PASSWORD = "local-only-request-state-password"


@pytest.fixture
def setup():
    password_hash = hash_admin_password(PASSWORD)
    owner = AdminUser("owner", "owner", "公司最高", password_hash, frozenset({SystemRole.ORG_ADMIN}),
                      organization_scopes=frozenset({"a"}), station_scopes=frozenset({"a1"}), mfa_enabled=True)
    member = replace(owner, user_id="member", login_name="member", roles=frozenset({SystemRole.VIEWER}),
                     organization_scopes=frozenset({"a", "b"}))
    orgs = [OrganizationRecord(org, org, "ACTIVE", DataTruth.TEST_ONLY, "TEST_GENERATOR", "本地测试", False)
            for org in ["a", "b"]]
    stations = [StationRecord(station, org, station, station, "ACTIVE", "TEST_GENERATOR", DataTruth.TEST_ONLY,
                              "本地测试", False) for station, org in [("a1", "a"), ("a2", "a"), ("b1", "b")]]
    repo = InMemoryAdminRepository(users=[owner, member], organizations=orgs, stations=stations)
    store = MemoryFunctionPermissionStore(owners={("owner", "a")})

    class CountingService(FunctionPermissionService):
        def require(self, user, code, organization_id=None, *, surface="BACKEND"):
            calls.append((code, organization_id, surface))
            return super().require(user, code, organization_id, surface=surface)

    calls = []
    service = CountingService(repo, store, lambda: NOW)
    for org, allowed in [("a", True), ("b", False)]:
        store.values[("member", org)] = {
            "user_id": "member", "organization_id": org, "version": 1,
            "inherit_role_permissions": False, "surface_mode": "BACKEND_AND_SCREEN",
            "grants": [{"permission_code": "station:read", "allowed": allowed},
                       {"permission_code": "surface.backend.access", "allowed": True}],
        }
    app = create_admin_app(repository=repo, function_permission_service=service, now=lambda: NOW,
                           settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False))
    return app, repo, store, service, calls


def login(app, user):
    c = TestClient(app, base_url=ORIGIN)
    response = c.post("/api/iot/admin/v1/auth/login", headers={"Origin": ORIGIN},
                       json={"login_name": user, "password": PASSWORD})
    assert response.status_code == 200
    return c


def station_ids(response):
    assert response.status_code == 200, response.text
    return {row["station_id"] for row in response.json()["data"]}


def business_calls(calls):
    # 后台入口检查（surface.backend.access）另算，这里只数业务权限的复核次数
    return [call for call in calls if call[0] != "surface.backend.access"]


def test_owner_verified_single_company_state_is_reused_across_auth_worker_and_endpoint(setup):
    app, _, _, _, calls = setup
    with login(app, "owner") as c:
        calls.clear()
        assert station_ids(c.get("/api/iot/admin/v1/stations?organization_id=a")) == {"a1", "a2"}
    assert business_calls(calls) == [("station:read", "a", "BACKEND")]


def test_aggregate_union_does_not_unlock_other_company_or_old_station_limits(setup):
    app, _, _, _, calls = setup
    with login(app, "member") as c:
        calls.clear()
        assert station_ids(c.get("/api/iot/admin/v1/stations")) == {"a1"}
    assert business_calls(calls) == [("station:read", None, "BACKEND"), ("station:read", "b", "BACKEND")]


def test_revoked_grant_is_reloaded_on_next_normal_request(setup):
    app, _, store, _, calls = setup
    with login(app, "member") as c:
        assert station_ids(c.get("/api/iot/admin/v1/stations?organization_id=a")) == {"a1"}
        store.values[("member", "a")]["grants"][0]["allowed"] = False
        calls.clear()
        r = c.get("/api/iot/admin/v1/stations?organization_id=a")
        assert r.status_code == 403 and r.json()["error"]["reason_code"] == "FUNCTION_FORBIDDEN"
        assert business_calls(calls) == [("station:read", "a", "BACKEND")]


def test_owner_cannot_reuse_single_company_proof_for_other_company(setup):
    app, _, _, _, _ = setup
    with login(app, "owner") as c:
        assert station_ids(c.get("/api/iot/admin/v1/stations?organization_id=a")) == {"a1", "a2"}
        r = c.get("/api/iot/admin/v1/stations?organization_id=b")
        assert r.status_code == 403 and r.json()["error"]["reason_code"] == "SCOPE_FORBIDDEN"


def test_helpers_share_only_exact_actor_company_action_and_surface_state(setup):
    _, repo, _, service, calls = setup
    user = repo.get_user("member")
    context = FunctionContext(user.user_id, "station:read", "BACKEND", service)
    marker = current_function_context.set(context)
    try:
        assert permits_resource(user, "a")
        assert not has_company_full_access(user, "a")
        assert pond_station_access(user, "a", "a1") is None
        assert business_calls(calls) == [("station:read", "a", "BACKEND")]
        current_function_context.set(FunctionContext(user.user_id, "sensor:update", "BACKEND", service, context.cache))
        assert not permits_resource(user, "a")
        current_function_context.set(FunctionContext(user.user_id, "station:read", "SCREEN", service, context.cache))
        assert not permits_resource(user, "a")
        other = replace(user, user_id="other", organization_scopes=frozenset({"b"}))
        current_function_context.set(FunctionContext(other.user_id, "station:read", "BACKEND", service, context.cache))
        assert not permits_resource(other, "a")
        assert len(calls) == 4
    finally:
        current_function_context.reset(marker)


def test_surface_deny_is_still_enforced_by_primary_require(setup):
    app, _, store, _, _ = setup
    store.values[("member", "a")]["grants"][1]["allowed"] = False
    with login(app, "member") as c:
        r = c.get("/api/iot/admin/v1/stations?organization_id=a")
        assert r.status_code == 403 and r.json()["error"]["reason_code"] == "FUNCTION_FORBIDDEN"
