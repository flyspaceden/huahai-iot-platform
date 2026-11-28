"""平台开关接口（全平台“详细用药”开关，只测主流程与权限）。

内存仓库 + 假存储：谁能读写、Idempotency-Key、原因校验、参数原样传给迁移 047 的两个数据库函数。
数据库函数本身由 tests/farm/test_platform_drug_detail_047_postgres.py 覆盖。"""

import uuid

from fastapi.testclient import TestClient

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import AdminUser, SystemRole
from huahai_iot_admin.permission_routes import route_permission
from huahai_iot_admin.platform_settings import PostgresPlatformSettings
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_admin.security import hash_admin_password

ORIGIN = "https://platform-settings.test"
P = "/api/iot/admin/v1"
PUT_PATH = P + "/platform-settings/pathogen-drug-detail"
PASSWORD = "local-test-platform-settings-password"
ORG = "11111111-2222-4333-8444-555555555555"
STATE = {
    "items": [
        {
            "key": "pathogen_drug_detail",
            "enabled": False,
            "version": 1,
            "updated_at": None,
            "updated_by_name": None,
        }
    ],
    "events": [],
}


class FakeRepo(InMemoryAdminRepository):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.calls = []
        self.fail_with = None

    def get_platform_settings(self):
        self.calls.append(("get", {}))
        return STATE

    def set_platform_setting(self, key, **kwargs):
        self.calls.append(("set", dict(kwargs, key=key)))
        if self.fail_with:
            raise MetadataRepositoryError(409, self.fail_with, "db")
        return {**STATE, "items": [{**STATE["items"][0], "enabled": kwargs["enabled"], "version": 2}]}


def build():
    password_hash = hash_admin_password(PASSWORD)
    users = [
        AdminUser("platform", "platform", "平台超管", password_hash, frozenset({SystemRole.PLATFORM_SUPER_ADMIN})),
        AdminUser(
            "company", "company", "公司管理员", password_hash,
            frozenset({SystemRole.ORG_ADMIN}), organization_scopes=frozenset({ORG}),
        ),
        AdminUser(
            "viewer", "viewer", "查看员", password_hash,
            frozenset({SystemRole.VIEWER}), organization_scopes=frozenset({ORG}),
        ),
    ]
    repo = FakeRepo(users=users)
    app = create_admin_app(
        repository=repo, settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False)
    )
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}), repo


def login(client, name):
    response = client.post(P + "/auth/login", json={"login_name": name, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return response.json()["data"]["csrf_token"]


def put(client, csrf, body, key="key-1"):
    headers = {"X-CSRF-Token": csrf}
    if key:
        headers["Idempotency-Key"] = key
    return client.put(PUT_PATH, json=body, headers=headers)


BODY = {"enabled": True, "expected_version": 1, "reason": "小程序服务类目已确认"}


def test_platform_settings_are_platform_only():
    for name in ("viewer", "company"):
        client, repo = build()
        with client:
            csrf = login(client, name)
            got = client.get(P + "/platform-settings")
            assert got.status_code == 403 and got.json()["error"]["reason_code"] == "ROLE_FORBIDDEN"
            denied = put(client, csrf, BODY)
            assert denied.status_code == 403 and denied.json()["error"]["reason_code"] == "ROLE_FORBIDDEN"
        assert repo.calls == []


def test_platform_get_and_put_pass_through_to_rpc():
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        got = client.get(P + "/platform-settings")
        assert got.status_code == 200, got.text
        assert got.json()["data"] == STATE

        assert put(client, csrf, BODY, key=None).status_code == 428
        for reason in ("", "   ", "字" * 201):
            assert put(client, csrf, {**BODY, "reason": reason}).status_code == 422
        assert put(client, csrf, {**BODY, "enabled": "yes"}).status_code == 422
        assert put(client, csrf, {**BODY, "expected_version": 2**63}).status_code == 422
        assert [c for c in repo.calls if c[0] == "set"] == []

        first = put(client, csrf, {**BODY, "reason": "  " + BODY["reason"] + " "}, key="same")
        assert first.status_code == 200, first.text
        assert first.json()["data"]["items"][0] == {**STATE["items"][0], "enabled": True, "version": 2}
        assert put(client, csrf, BODY, key="same").status_code == 200
        assert put(client, csrf, BODY, key="other").status_code == 200
        assert put(client, csrf, {**BODY, "reason": "字" * 200}, key="max").status_code == 200

    a, b, c, _ = [call for _, call in repo.calls if _ == "set"]
    assert a["key"] == "pathogen_drug_detail"
    assert (a["enabled"], a["expected_version"], a["reason"]) == (True, 1, BODY["reason"])
    command = a["command_value"]
    assert set(command) == {"command_id", "audit_event"}  # 迁移 047 的 command_value 约定
    assert uuid.UUID(command["command_id"]) and command["audit_event"]["trace_id"] == command["command_id"]
    # 同一 Idempotency-Key → 同一操作编号；换一个 key → 新操作编号
    assert b["command_value"]["command_id"] == command["command_id"]
    assert c["command_value"]["command_id"] != command["command_id"]


def test_database_reason_codes_map_to_http_status():
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        for reason_code, status in (
            ("ROLE_FORBIDDEN", 403), ("VERSION_CONFLICT", 409), ("SETTING_UNCHANGED", 409),
            ("VALIDATION_FAILED", 422), ("RESOURCE_NOT_FOUND", 404),
        ):
            repo.fail_with = reason_code
            response = put(client, csrf, BODY, key=reason_code)
            assert response.status_code == status
            assert response.json()["error"]["reason_code"] == reason_code


def test_postgres_store_calls_fixed_rpcs_with_exact_params():
    class Repo:
        def __init__(self):
            self.calls = []

        def _protected_rpc(self, action, statement, params=(), *, write=False):
            self.calls.append((action, statement, params, write))
            return STATE

    repo = Repo()
    store = PostgresPlatformSettings(repo)
    assert store.get_platform_settings() == STATE
    command = {"command_id": str(uuid.uuid4())}
    store.set_platform_setting(
        "pathogen_drug_detail", enabled=True, expected_version=3, reason="原因", command_value=command
    )
    (a_action, a_sql, a_params, a_write), (b_action, b_sql, b_params, b_write) = repo.calls
    assert (a_action, a_sql, a_params, a_write) == (
        "surface.backend.access", "SELECT admin_rpc.get_platform_settings()", (), False,
    )
    assert b_action == "surface.backend.access" and b_write is True
    assert b_sql == "SELECT admin_rpc.set_platform_setting(%s,%s,%s,%s,%s::jsonb)"
    assert b_params[:4] == ("pathogen_drug_detail", True, 3, "原因")
    assert b_params[4].obj == command


def test_route_permission_requires_backend_access():
    for method, path in (("GET", P + "/platform-settings"), ("PUT", PUT_PATH)):
        assert route_permission(path, method).code == "surface.backend.access"
