"""平台后台作物管理接口（只测主流程与权限）。

内存仓库 + 假存储：只平台超管、Idempotency-Key、请求体先校验再进库、低温判断标记、错误码与文案。
数据库函数本身由迁移 081 的数据库测试覆盖。"""

import uuid

import pytest
from fastapi.testclient import TestClient

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import AdminUser, SystemRole
from huahai_iot_admin.permission_routes import route_permission
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_admin.security import hash_admin_password

ORIGIN = "https://crop-admin.test"
P = "/api/iot/admin/v1"
PASSWORD = "local-test-crop-admin-password"
ORG = "11111111-2222-4333-8444-555555555555"
NEW = "c_0123456789ab"


def _crop(code, name, *, builtin=False, status="ACTIVE", sort_order=100, version=1, field_count=0):
    return {"crop_code": code, "name": name, "builtin": builtin, "status": status, "sort_order": sort_order,
            "version": version, "field_count": field_count}


class FakeRepo(InMemoryAdminRepository):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.calls = []
        self.fail_with = None

    def _record(self, name, *args):
        self.calls.append((name, args))
        if self.fail_with:
            raise MetadataRepositoryError(409, self.fail_with, "db")

    def crop_list(self):
        self._record("crop_list")
        return {"items": [
            _crop("lychee", "荔枝", builtin=True, sort_order=10, field_count=2),
            _crop("agarwood", "沉香", builtin=True, sort_order=40),
            _crop(NEW, "白菜"),
        ]}

    def crop_create(self, name, command_value):
        self._record("crop_create", name, command_value)
        return _crop(NEW, name)

    def crop_update(self, crop_code, patch, expected_version, command_value):
        self._record("crop_update", crop_code, patch, expected_version, command_value)
        return _crop(crop_code, patch.get("name", "白菜"), status=patch.get("status", "ACTIVE"),
                     version=expected_version + 1)

    def crop_delete(self, crop_code, expected_version, command_value):
        self._record("crop_delete", crop_code, expected_version, command_value)
        return {"crop_code": crop_code}


def build():
    password_hash = hash_admin_password(PASSWORD)
    users = [
        AdminUser("platform", "platform", "平台超管", password_hash,
                  frozenset({SystemRole.PLATFORM_SUPER_ADMIN})),
        AdminUser("company", "company", "公司管理员", password_hash,
                  frozenset({SystemRole.ORG_ADMIN}), organization_scopes=frozenset({ORG})),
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


def send(client, csrf, method, path, body=None, key="key-1", params=None):
    headers = {"X-CSRF-Token": csrf}
    if key:
        headers["Idempotency-Key"] = key
    return client.request(method, P + path, json=body, headers=headers, params=params)


def requests_of(client, csrf):
    return [
        client.get(P + "/crops"),
        send(client, csrf, "POST", "/crops", {"name": "白菜"}),
        send(client, csrf, "PATCH", f"/crops/{NEW}", {"expected_version": 1, "name": "大白菜"}),
        send(client, csrf, "POST", f"/crops/{NEW}/delete", {"expected_version": 1}),
    ]


def test_crop_routes_are_platform_only():
    client, repo = build()
    with client:
        csrf = login(client, "company")
        for response in requests_of(client, csrf):
            assert response.status_code == 403, response.text
            assert response.json()["error"]["reason_code"] == "ROLE_FORBIDDEN"
    assert repo.calls == []
    assert route_permission(P + "/crops", "GET").code == "surface.backend.access"
    assert route_permission(P + "/crops/{crop_code}/delete", "POST").code == "surface.backend.access"


def test_list_marks_crops_with_a_cold_rule():
    client, _repo = build()
    with client:
        login(client, "platform")
        response = client.get(P + "/crops")
        assert response.status_code == 200, response.text
    items = {item["crop_code"]: item for item in response.json()["data"]["items"]}
    assert items["lychee"]["has_cold_rule"] is True and items["lychee"]["field_count"] == 2
    assert items["agarwood"]["has_cold_rule"] is False
    assert items[NEW]["has_cold_rule"] is False
    assert set(items[NEW]) == {"crop_code", "name", "builtin", "status", "sort_order", "version",
                               "field_count", "has_cold_rule"}


def test_create_rename_disable_delete():
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        created = send(client, csrf, "POST", "/crops", {"name": " 白菜 "})
        assert created.status_code == 201, created.text
        assert created.json()["data"]["has_cold_rule"] is False
        rename = {"expected_version": 1, "name": "大白菜"}
        renamed = send(client, csrf, "PATCH", f"/crops/{NEW}", rename, key="k2")
        assert renamed.status_code == 200 and renamed.json()["data"]["name"] == "大白菜"
        disabled = send(client, csrf, "PATCH", "/crops/lychee", {"expected_version": 1, "status": "DISABLED"},
                        key="k3")
        assert disabled.status_code == 200 and disabled.json()["data"]["has_cold_rule"] is True
        deleted = send(client, csrf, "POST", f"/crops/{NEW}/delete", {"expected_version": 2}, key="k4")
        assert deleted.status_code == 200, deleted.text
    (create, (name, command)), rename, disable, delete = repo.calls
    assert (create, name) == ("crop_create", "白菜")
    assert uuid.UUID(command["command_id"]) and command["audit_event"]["trace_id"] == command["command_id"]
    assert command["audit_event"]["action"] == "crop.create"
    assert rename[1][:3] == (NEW, {"name": "大白菜"}, 1)
    assert disable[1][:3] == ("lychee", {"status": "DISABLED"}, 1)
    assert delete[0] == "crop_delete" and delete[1][:2] == (NEW, 2)
    assert delete[1][2]["audit_event"]["action"] == "crop.delete"


@pytest.mark.parametrize(
    ("reason", "status", "message"),
    [
        ("CROP_NAME_TAKEN", 409, "已经有同名作物"),
        ("CROP_BUILTIN", 409, "内置作物不能改名或删除，可以停用"),
        ("CROP_IN_USE", 409, "还有地块在用这个作物，只能停用"),
        ("VERSION_CONFLICT", 409, "内容已被别人修改，请刷新后再试"),
        ("RESOURCE_NOT_FOUND", 404, "没有找到，可能已被删除"),
    ],
)
def test_database_reasons_map_to_chinese_copy(reason, status, message):
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        repo.fail_with = reason
        response = send(client, csrf, "POST", f"/crops/{NEW}/delete", {"expected_version": 1})
    assert response.status_code == status, response.text
    assert response.json()["error"]["reason_code"] == reason
    assert response.json()["error"]["message"] == message


def test_writes_require_idempotency_key():
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        for method, path, body, params in (
            ("POST", "/crops", {"name": "白菜"}, None),
            ("PATCH", f"/crops/{NEW}", {"expected_version": 1, "name": "大白菜"}, None),
            ("POST", f"/crops/{NEW}/delete", {"expected_version": 1}, None),
        ):
            response = send(client, csrf, method, path, body, key=None, params=params)
            assert response.status_code == 428, response.text
    assert repo.calls == []


def test_invalid_bodies_are_rejected_before_db():
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        for method, path, body, params in (
            ("POST", "/crops", {"name": "   "}, None),
            ("POST", "/crops", {"name": "字" * 21}, None),
            ("POST", "/crops", {"name": "白菜", "builtin": True}, None),
            ("PATCH", f"/crops/{NEW}", {"expected_version": 1}, None),
            ("PATCH", f"/crops/{NEW}", {"expected_version": 1, "status": "DELETED"}, None),
            ("PATCH", f"/crops/{NEW}", {"expected_version": 1, "sort_order": -1}, None),
            ("PATCH", f"/crops/{NEW}", {"expected_version": 1, "sort_order": 1_000_000_000}, None),
            ("PATCH", f"/crops/{NEW}", {"expected_version": 1, "crop_code": "rice"}, None),
            ("PATCH", f"/crops/{NEW}", {"name": "大白菜"}, None),
            ("POST", f"/crops/{NEW}/delete", {}, None),
            ("POST", f"/crops/{NEW}/delete", {"expected_version": 0}, None),
        ):
            response = send(client, csrf, method, path, body, params=params)
            assert response.status_code == 422, (body, response.text)
    assert repo.calls == []
