from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from fastapi import Request
from fastapi.testclient import TestClient

from huahai_iot_admin.api import SESSION_COOKIE, AdminSettings, create_admin_app
from huahai_iot_admin.models import AdminSession, AdminUser, SystemRole
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_admin.security import hash_admin_password, token_hash


def test_farm_bridge_keeps_existing_iam_session_csrf_origin_and_expiry(monkeypatch):
    from huahai_iot_farm import api
    monkeypatch.setattr(api, "install_farm_routes", lambda app, service: None)
    now = datetime.now(UTC)
    user = AdminUser(str(uuid4()), "farm-bridge", "Farm bridge", hash_admin_password("test-only-password"),
                     frozenset({SystemRole.ORG_ADMIN}), organization_scopes=frozenset({"org", "expired"}),
                     station_scopes=frozenset({"old-station"}),
                     organization_scope_valid_until=(("expired", now - timedelta(seconds=1)),),
                     station_scope_valid_until=(("old-station", now - timedelta(seconds=1)),))
    repo = InMemoryAdminRepository(users=[user])
    token, csrf = uuid4().hex, uuid4().hex
    repo.create_session(AdminSession(uuid4().hex, uuid4().hex, user.user_id, user.version,
                                    token_hash(token), token_hash(csrf), now, now,
                                    now + timedelta(hours=1), now + timedelta(hours=8), now, True))
    service = SimpleNamespace()
    origin = "https://farm.local.test"
    app = create_admin_app(repository=repo, settings=AdminSettings(allowed_origins=frozenset({origin})),
                           now=lambda: now, farm_service=service)
    @app.api_route("/farm-bridge-probe", methods=["GET", "POST"])
    def probe(request: Request):
        return service.iam_authenticator(request, request.method == "POST")

    client = TestClient(app, base_url=origin)
    assert client.get("/farm-bridge-probe").status_code == 401
    client.cookies.set(SESSION_COOKIE, token)
    scopes = client.get("/farm-bridge-probe").json()
    assert scopes["admin_user_id"] == user.user_id
    assert isinstance(scopes["admin_session_id"], str) and scopes["admin_session_id"]
    assert scopes["organization_ids"] == ["org"] and scopes["station_ids"] == []
    assert client.post("/farm-bridge-probe", headers={"Origin": origin}).status_code == 403
    assert client.post("/farm-bridge-probe", headers={"Origin": "https://other.test", "X-CSRF-Token": csrf}).status_code == 403
    assert client.post("/farm-bridge-probe", headers={"Origin": origin, "X-CSRF-Token": csrf}).status_code == 200


def test_farm_routes_are_opt_in():
    app = create_admin_app()
    assert not any(getattr(route, "path", "").startswith("/api/iot/farm/") for route in app.routes)
