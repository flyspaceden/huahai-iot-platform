"""平台后台保险公司接口（只测主流程与权限）。

内存仓库 + 假存储：谁能读写、Idempotency-Key、手机号规范化、授权请求体先校验再进库、错误码映射。
数据库函数本身由迁移 070 的数据库测试覆盖。"""

import uuid

from fastapi.testclient import TestClient

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import AdminUser, SystemRole
from huahai_iot_admin.permission_routes import route_permission
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_admin.security import hash_admin_password

ORIGIN = "https://insurer-admin.test"
P = "/api/iot/admin/v1"
PASSWORD = "local-test-insurer-admin-password"
ORG = "11111111-2222-4333-8444-555555555555"
INSURER = "22222222-3333-4444-8555-666666666666"
STATION = "33333333-4444-4555-8666-777777777777"
OTHER_INSURER = "44444444-5555-4666-8777-888888888888"
MEMBER = "55555555-6666-4777-8888-999999999999"
GRANT_ID = "66666666-7777-4888-8999-aaaaaaaaaaaa"
DISPLAY = "77777777-8888-4999-8aaa-bbbbbbbbbbbb"
SCREEN_PASSWORD = "Screen-pass-12"


class FakeRepo(InMemoryAdminRepository):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.calls = []
        self.fail_with = None

    def _record(self, name, *args):
        self.calls.append((name, args))
        if self.fail_with:
            raise MetadataRepositoryError(409, self.fail_with, "db")

    def insurer_list(self):
        self._record("insurer_list")
        return {"items": []}

    def insurer_create(self, name, note, command_value):
        self._record("insurer_create", name, note, command_value)
        return {"insurer_id": INSURER, "name": name, "status": "ACTIVE", "note": note, "version": 1}

    def insurer_member_add(self, insurer_id, display_name, phone, command_value):
        self._record("insurer_member_add", insurer_id, display_name, phone, command_value)
        return {"insurer_member_id": str(uuid.uuid4()), "user_id": "u1", "display_name": display_name,
                "phone": phone, "status": "ACTIVE", "wechat_bound": False}

    def insurer_grant_save(self, insurer_id, grant_id, body, expected_version, command_value):
        self._record("insurer_grant_save", insurer_id, grant_id, body, expected_version, command_value)
        return {"grant_id": str(uuid.uuid4()), "categories": body["categories"], "version": 1}

    # 人员 MEMBER、授权 GRANT_ID 只属于保险公司 INSURER。
    def insurer_member_list(self, insurer_id):
        self._record("insurer_member_list", insurer_id)
        items = [self._member(wechat_bound=True)] if insurer_id == INSURER else []
        return {"items": items}

    def insurer_grant_list(self, insurer_id):
        self._record("insurer_grant_list", insurer_id)
        return {"items": [{"grant_id": GRANT_ID, "version": 3}] if insurer_id == INSURER else []}

    def insurer_member_update(self, member_id, patch, command_value):
        self._record("insurer_member_update", member_id, patch, command_value)
        return self._member(wechat_bound=True)

    def insurer_member_unbind_wechat(self, member_id, command_value):
        self._record("insurer_member_unbind_wechat", member_id, command_value)
        return self._member(wechat_bound=False)

    def insurer_grant_revoke(self, grant_id, expected_version, command_value):
        self._record("insurer_grant_revoke", grant_id, expected_version, command_value)
        return {"grant_id": grant_id, "state": "REVOKED", "version": expected_version + 1}

    # 大屏幕账号 DISPLAY 只属于保险公司 INSURER（第 5 期）。
    def insurer_display_list(self, insurer_id):
        self._record("insurer_display_list", insurer_id)
        return {"items": [self._display()] if insurer_id == INSURER else []}

    def insurer_display_create(self, insurer_id, name, login_name, password_hash, command_value):
        self._record("insurer_display_create", insurer_id, name, login_name, password_hash, command_value)
        return self._display(name=name, login_name=login_name)

    def insurer_display_update(self, account_id, patch, expected_version, command_value):
        self._record("insurer_display_update", account_id, patch, expected_version, command_value)
        return self._display()

    def insurer_display_set_password(self, account_id, password_hash, command_value):
        self._record("insurer_display_set_password", account_id, password_hash, command_value)
        return self._display()

    @staticmethod
    def _display(name="会议室大屏", login_name="pingan_screen"):
        return {"display_account_id": DISPLAY, "insurer_id": INSURER, "name": name, "login_name": login_name,
                "status": "ACTIVE", "last_login_at": None, "version": 1}

    @staticmethod
    def _member(*, wechat_bound):
        return {"insurer_member_id": MEMBER, "user_id": "u1", "display_name": "陈经理",
                "phone": "+8613800135501", "status": "ACTIVE", "wechat_bound": wechat_bound}


def build():
    password_hash = hash_admin_password(PASSWORD)
    users = [
        AdminUser(
            "platform", "platform", "平台超管", password_hash, frozenset({SystemRole.PLATFORM_SUPER_ADMIN}),
        ),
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


def post(client, csrf, path, body, key="key-1"):
    headers = {"X-CSRF-Token": csrf}
    if key:
        headers["Idempotency-Key"] = key
    return client.post(P + path, json=body, headers=headers)


GRANT = {
    "organization_id": ORG,
    "scope": {"mode": "STATIONS", "station_ids": [STATION], "unit_ids": []},
    "categories": ["WEATHER", "READINGS"],
    "valid_from": "2026-12-01",
    "valid_until": "2027-11-30",
    "note": None,
}


def test_insurer_routes_are_platform_only():
    for name in ("viewer", "company"):
        client, repo = build()
        with client:
            csrf = login(client, name)
            got = client.get(P + "/insurers")
            assert got.status_code == 403 and got.json()["error"]["reason_code"] == "ROLE_FORBIDDEN"
            denied = post(client, csrf, "/insurers", {"name": "保险公司甲"})
            assert denied.status_code == 403 and denied.json()["error"]["reason_code"] == "ROLE_FORBIDDEN"
        assert repo.calls == []


def test_create_insurer_passes_name_and_command_value():
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        response = post(client, csrf, "/insurers", {"name": "保险公司甲"})
        assert response.status_code == 201, response.text
    [(name, (insurer_name, note, command))] = repo.calls
    assert (name, insurer_name, note) == ("insurer_create", "保险公司甲", None)
    assert uuid.UUID(command["command_id"]) and command["audit_event"]["trace_id"] == command["command_id"]


def test_write_requires_idempotency_key():
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        assert post(client, csrf, "/insurers", {"name": "保险公司甲"}, key=None).status_code == 428
    assert repo.calls == []


def test_add_member_normalizes_phone_and_maps_errors():
    client, repo = build()
    path = f"/insurers/{INSURER}/members"
    with client:
        csrf = login(client, "platform")
        response = post(client, csrf, path, {"display_name": "陈经理", "phone": "13800135501"})
        assert response.status_code == 201, response.text
        assert response.json()["data"]["phone"] == "13800135501"
        assert repo.calls[0][1][:3] == (INSURER, "陈经理", "+8613800135501")

        repo.fail_with = "PHONE_BELONGS_TO_FARM"
        conflict = post(client, csrf, path, {"display_name": "陈经理", "phone": "13800135501"}, key="k2")
        assert conflict.status_code == 409
        assert conflict.json()["error"]["reason_code"] == "PHONE_BELONGS_TO_FARM"


def test_grant_body_is_validated_before_db():
    client, repo = build()
    path = f"/insurers/{INSURER}/grants"
    with client:
        csrf = login(client, "platform")
        for bad in (
            {**GRANT, "categories": ["PROFILE", "FOO"]},
            {**GRANT, "valid_from": "2027-12-01"},
            {**GRANT, "valid_until": "2027/11/30"},
        ):
            response = post(client, csrf, path, bad)
            assert response.status_code == 422, response.text
            assert response.json()["error"]["reason_code"] == "VALIDATION_FAILED"
        assert repo.calls == []

        ok = post(client, csrf, path, GRANT)
        assert ok.status_code == 201, ok.text
    [(name, (insurer_id, grant_id, body, expected_version, _command))] = repo.calls
    assert (name, insurer_id, grant_id, expected_version) == ("insurer_grant_save", INSURER, None, None)
    assert body["categories"] == ["PROFILE", "READINGS", "WEATHER"]
    assert body["scope"] == GRANT["scope"] and body["valid_from"] == "2026-12-01"


def test_catalog_lists_ten_categories_and_four_presets():
    client, _repo = build()
    with client:
        login(client, "platform")
        response = client.get(P + "/insurers/catalog")
        assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert len(data["categories"]) == 10  # 148 加了摄像头照片（CAMERA）
    assert data["categories"][0]["code"] == "PROFILE" and data["categories"][0]["required"] is True
    assert [preset["code"] for preset in data["presets"]] == ["BASIC", "UNDERWRITING", "RISK", "ALL"]
    codes = {item["code"] for item in data["categories"]}
    assert set(data["presets"][-1]["categories"]) == codes - {"CAMERA"}  # “全部”也不带摄像头照片


def test_route_permission_registered():
    assert route_permission(P + "/insurers", "GET").code == "surface.backend.access"
    assert route_permission(P + f"/insurers/{INSURER}/grants", "POST").code == "surface.backend.access"


WRITES = {"insurer_member_update", "insurer_member_unbind_wechat", "insurer_grant_revoke"}


def test_unbind_wechat_calls_rpc_with_command_value():
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        response = post(client, csrf, f"/insurers/{INSURER}/members/{MEMBER}/unbind-wechat", {})
        assert response.status_code == 200, response.text
        assert response.json()["data"]["wechat_bound"] is False
        assert response.json()["data"]["phone"] == "13800135501"
        path = f"/insurers/{INSURER}/members/{MEMBER}/unbind-wechat"
        assert post(client, csrf, path, {}, key=None).status_code == 428
    [(name, (member_id, command))] = [call for call in repo.calls if call[0] in WRITES]
    assert (name, member_id) == ("insurer_member_unbind_wechat", MEMBER)
    assert uuid.UUID(command["command_id"]) and command["audit_event"]["trace_id"] == command["command_id"]
    assert command["audit_event"]["action"] == "insurer.member.unbind_wechat"


def test_member_and_grant_must_belong_to_insurer_in_path():
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        headers = {"X-CSRF-Token": csrf, "Idempotency-Key": "k-patch"}
        patched = client.patch(P + f"/insurers/{OTHER_INSURER}/members/{MEMBER}",
                               json={"status": "SUSPENDED"}, headers=headers)
        unbound = post(client, csrf, f"/insurers/{OTHER_INSURER}/members/{MEMBER}/unbind-wechat", {})
        revoked = post(client, csrf, f"/insurers/{OTHER_INSURER}/grants/{GRANT_ID}/revoke",
                       {"expected_version": 3})
        for response in (patched, unbound, revoked):
            assert response.status_code == 404, response.text
            assert response.json()["error"]["reason_code"] == "RESOURCE_NOT_FOUND"
        assert not [call for call in repo.calls if call[0] in WRITES]

        # 路径里的保险公司对了，就照常写。
        ok = client.patch(P + f"/insurers/{INSURER}/members/{MEMBER}", json={"status": "SUSPENDED"},
                          headers={**headers, "Idempotency-Key": "k-patch-2"})
        assert ok.status_code == 200, ok.text
        ok = post(client, csrf, f"/insurers/{INSURER}/grants/{GRANT_ID}/revoke", {"expected_version": 3})
        assert ok.status_code == 200, ok.text
    written = [call[0] for call in repo.calls if call[0] in WRITES]
    assert written == ["insurer_member_update", "insurer_grant_revoke"]


# ---- 第 5 期：保险公司的大屏幕账号 ----

DISPLAY_PATH = f"/insurers/{INSURER}/display-accounts"
DISPLAY_CALLS = {"insurer_display_list", "insurer_display_create", "insurer_display_update",
                 "insurer_display_set_password"}


def display_requests(client, csrf, insurer=INSURER):
    base = f"/insurers/{insurer}/display-accounts"
    headers = {"X-CSRF-Token": csrf, "Idempotency-Key": "k-display"}
    return [
        client.get(P + base),
        post(client, csrf, base,
             {"name": "会议室大屏", "login_name": "pingan_screen", "password": SCREEN_PASSWORD}),
        client.patch(P + f"{base}/{DISPLAY}", json={"name": "新名称", "expected_version": 1},
                     headers=headers),
        post(client, csrf, f"{base}/{DISPLAY}/password", {"password": SCREEN_PASSWORD}, key="k-display-pw"),
    ]


def test_display_account_routes_are_platform_only():
    client, repo = build()
    with client:
        csrf = login(client, "company")
        for response in display_requests(client, csrf):
            assert response.status_code == 403, response.text
            assert response.json()["error"]["reason_code"] == "ROLE_FORBIDDEN"
    assert repo.calls == []


def test_create_display_account_hashes_password():
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        body = {"name": " 会议室大屏 ", "login_name": "pingan_screen", "password": SCREEN_PASSWORD}
        created = post(client, csrf, DISPLAY_PATH, body)
        assert created.status_code == 201, created.text
        assert created.json()["data"]["display_account_id"] == DISPLAY

        short = post(client, csrf, DISPLAY_PATH, {**body, "password": "1234567"}, key="k-short")
        assert short.status_code == 422 and short.json()["error"]["reason_code"] == "PASSWORD_TOO_SHORT"
        spaced = post(client, csrf, DISPLAY_PATH, {**body, "password": "abc defgh"}, key="k-space")
        assert spaced.status_code == 422 and spaced.json()["error"]["reason_code"] == "PASSWORD_POLICY"
        bad_name = post(client, csrf, DISPLAY_PATH, {**body, "login_name": "sms_screen"}, key="k-login")
        assert bad_name.status_code == 422 and bad_name.json()["error"]["reason_code"] == "LOGIN_NAME_INVALID"

        repo.fail_with = "LOGIN_NAME_TAKEN"
        taken = post(client, csrf, DISPLAY_PATH, body, key="k-taken")
        assert taken.status_code == 409 and taken.json()["error"]["message"] == "这个登录账号已经被占用"
    created_calls = [args for name, args in repo.calls if name == "insurer_display_create"]
    insurer_id, name, login_name, password_hash, command = created_calls[0]
    assert (insurer_id, name, login_name) == (INSURER, "会议室大屏", "pingan_screen")
    assert password_hash.startswith("$argon2id$") and SCREEN_PASSWORD not in password_hash
    # 审计原样写入 command_value：里面不能有明文密码
    assert SCREEN_PASSWORD not in repr(command) and password_hash not in repr(command)
    # 密码不合规的请求没有进库
    assert len(created_calls) == 2


def test_display_account_must_belong_to_insurer_in_path():
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        _listed, _created, patched, reset = display_requests(client, csrf, insurer=OTHER_INSURER)
        for response in (patched, reset):
            assert response.status_code == 404, response.text
            assert response.json()["error"]["reason_code"] == "RESOURCE_NOT_FOUND"
        written = {"insurer_display_update", "insurer_display_set_password"}
        assert not [c for c in repo.calls if c[0] in written]

        headers = {"X-CSRF-Token": csrf, "Idempotency-Key": "k-ok"}
        ok = client.patch(P + f"{DISPLAY_PATH}/{DISPLAY}",
                          json={"status": "SUSPENDED", "expected_version": 1}, headers=headers)
        assert ok.status_code == 200, ok.text
        ok = post(client, csrf, f"{DISPLAY_PATH}/{DISPLAY}/password", {"password": SCREEN_PASSWORD},
                  key="k-ok2")
        assert ok.status_code == 200, ok.text
    writes = [(name, args) for name, args in repo.calls
              if name in {"insurer_display_update", "insurer_display_set_password"}]
    assert writes[0] == ("insurer_display_update", (DISPLAY, {"status": "SUSPENDED"}, 1, writes[0][1][3]))
    assert writes[1][0] == "insurer_display_set_password" and writes[1][1][1].startswith("$argon2id$")
    assert SCREEN_PASSWORD not in repr(writes[1][1][2])


def test_insurer_managed_account_maps_to_409_with_chinese_hint():
    """077 的通用账号管理拦截：数据库报 INSURER_MANAGED_ACCOUNT → 409、提示到“保险公司”页管理。"""
    import psycopg
    import pytest

    from huahai_iot_admin.postgres_repository import PostgresAdminRepository

    with pytest.raises(MetadataRepositoryError) as caught:
        PostgresAdminRepository._raise_database_error(psycopg.Error("HUAI_REASON:INSURER_MANAGED_ACCOUNT"))
    assert caught.value.status_code == 409
    assert caught.value.reason_code == "INSURER_MANAGED_ACCOUNT"
    assert caught.value.message == "这是保险公司的账号，请到“保险公司”页管理。"
