"""平台后台作物管理接口 × 迁移 097 的真库对接。

接口层（install_crop_routes + PostgresCropStore）照常经 HTTP 调用；
仓库的 _protected_rpc 接到本机测试库的一个事务上：
每次调用以真实平台超管的会话拿本事务授权、以 huahai_admin_login 调 admin_rpc.crop_*，
数据库报错按线上同一套 _raise_database_error 映射。整条用例结束回滚，不留数据。
走一遍“新加白菜 → 改名 → 停用 → 有地块在用时删除被拒 → 删掉没人用的”。"""

import sys
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.models import AdminUser, SystemRole
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_admin.security import hash_admin_password

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "farm"))
from test_field_097_postgres import insert_profile, make_unit  # noqa: E402
from test_insurers_070_postgres import DSN_FILE, _act_as, _admin_user  # noqa: E402

ORIGIN = "https://crop-admin.test"
P = "/api/iot/admin/v1"
PASSWORD = "local-test-crop-admin-password"
CROP_KEYS = {"crop_code", "name", "builtin", "status", "sort_order", "version", "field_count",
             "has_cold_rule"}

pytestmark = pytest.mark.skipif(not DSN_FILE.exists(), reason="未起本机专用测试库")


class TxRepository(InMemoryAdminRepository):
    """登录用内存仓库；作物管理的固定 RPC 接到真实测试库的同一个事务。"""

    def __init__(self, c, db_user, db_session, **kwargs):
        super().__init__(**kwargs)
        self.c, self.db_user, self.db_session = c, db_user, db_session
        self.calls = []

    def _protected_rpc(self, action, statement, params=(), *, write=False, **_):
        self.calls.append((action, statement, write))
        try:
            with self.c.transaction():
                _act_as(self.c, self.db_user, self.db_session)
                value = self.c.execute(statement, params).fetchone()[0]
                self.c.execute("RESET ROLE")
                return value
        except psycopg.Error as exc:
            self.c.execute("RESET ROLE")
            PostgresAdminRepository._raise_database_error(exc)


@pytest.fixture
def api():
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        try:
            if c.execute("SELECT to_regprocedure('admin_rpc.crop_list()')").fetchone()[0] is None:
                pytest.skip("本机测试库未执行 097")
            db_user, db_session = _admin_user(c, "作物对接平台超管", platform=True)
            c.execute("RESET ROLE")
            user = AdminUser("platform", "platform", "平台超管", hash_admin_password(PASSWORD),
                             frozenset({SystemRole.PLATFORM_SUPER_ADMIN}))
            repo = TxRepository(c, db_user, db_session, users=[user])
            app = create_admin_app(
                repository=repo,
                settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False),
            )
            client = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
            with client:
                login = client.post(P + "/auth/login", json={"login_name": "platform", "password": PASSWORD})
                assert login.status_code == 200, login.text
                yield client, login.json()["data"]["csrf_token"], c, repo
        finally:
            c.rollback()


def _write(client, csrf, method, path, body, key):
    return client.request(method, P + path, json=body,
                          headers={"X-CSRF-Token": csrf, "Idempotency-Key": key})


def _data(response, status=200):
    assert response.status_code == status, response.text
    return response.json()["data"]


def _refused(response, reason, message=None):
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["reason_code"] == reason
    assert message is None or error["message"] == message


def _listed(client):
    return {item["crop_code"]: item for item in _data(client.get(P + "/crops"))["items"]}


def test_create_rename_disable_and_delete_against_097(api):
    client, csrf, c, repo = api

    listed = _listed(client)
    assert all(set(item) == CROP_KEYS for item in listed.values())
    builtins = ("lychee", "longan", "cherry_tomato", "agarwood")
    assert [listed[code]["has_cold_rule"] for code in builtins] == [True, True, True, False]

    made = _data(_write(client, csrf, "POST", "/crops", {"name": "白菜"}, "k-create"), 201)
    assert set(made) == CROP_KEYS
    assert (made["name"], made["builtin"], made["status"], made["version"]) == ("白菜", False, "ACTIVE", 1)
    assert made["has_cold_rule"] is False
    code = made["crop_code"]
    # 同一个 Key 重放第一次的结果；换 Key 再建同名 → 409
    again = _data(_write(client, csrf, "POST", "/crops", {"name": "白菜"}, "k-create"), 201)
    assert again["crop_code"] == code
    _refused(_write(client, csrf, "POST", "/crops", {"name": "白菜"}, "k-create-2"),
             "CROP_NAME_TAKEN", "已经有同名作物")

    path = f"/crops/{code}"
    body = {"expected_version": 1, "name": "大白菜"}
    renamed = _data(_write(client, csrf, "PATCH", path, body, "k-rename"))
    assert (renamed["name"], renamed["version"]) == ("大白菜", 2) and set(renamed) == CROP_KEYS
    _refused(_write(client, csrf, "PATCH", path, {"expected_version": 1, "name": "小白菜"}, "k-stale"),
             "VERSION_CONFLICT")
    _refused(_write(client, csrf, "PATCH", "/crops/lychee", {"expected_version": 1, "name": "妃子笑"}, "k-b"),
             "CROP_BUILTIN", "内置作物不能改名或删除，可以停用")

    body = {"expected_version": 2, "status": "DISABLED"}
    disabled = _data(_write(client, csrf, "PATCH", path, body, "k-disable"))
    assert (disabled["status"], disabled["version"]) == ("DISABLED", 3)

    # 有地块在用：只能停用，不能删
    insert_profile(c, make_unit(c, "FIELD"), crop_code=code)
    _refused(_write(client, csrf, "POST", f"{path}/delete", {"expected_version": 3}, "k-delete-used"),
             "CROP_IN_USE", "还有地块在用这个作物，只能停用")
    assert _listed(client)[code]["field_count"] == 1

    unused = _data(_write(client, csrf, "POST", "/crops", {"name": "菜心"}, "k-create-3"), 201)
    deleted = _data(_write(client, csrf, "POST", f"/crops/{unused['crop_code']}/delete",
                           {"expected_version": 1}, "k-delete"))
    assert deleted == {"crop_code": unused["crop_code"], "deleted": True}
    assert unused["crop_code"] not in _listed(client)

    # 全程都经过真实的固定 RPC，写操作都标记为写
    writes = {statement.split("(")[0]: write for _, statement, write in repo.calls}
    assert writes == {"SELECT admin_rpc.crop_list": False, "SELECT admin_rpc.crop_create": True,
                      "SELECT admin_rpc.crop_update": True, "SELECT admin_rpc.crop_delete": True}
