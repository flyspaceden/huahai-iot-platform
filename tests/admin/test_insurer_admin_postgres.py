"""平台后台保险公司接口 × 迁移 070 的真库对接（第 1 期 Task 7 Step 3）。

接口层（install_insurer_routes + PostgresInsurerStore）照常经 HTTP 调用；仓库的 _protected_rpc 接到本机测试库的
一个事务上：每次调用以真实平台超管的会话拿本事务授权、以 huahai_admin_login 调 admin_rpc.insurer_*，
数据库报错按线上同一套 _raise_database_error 映射。整条用例结束回滚，不留数据。
走一遍“建保险公司 → 加人 → 读可选范围 → 新建授权 → 读矩阵 → 收回”，逐步核对返回字段与“数据结构”一节一致。"""

import sys
from datetime import date, timedelta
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
from test_insurers_070_postgres import (  # noqa: E402
    DSN_FILE,
    ROOT,
    _act_as,
    _admin_user,
    _company,
    _owner_tx,
    _strip,
)

ORIGIN = "https://insurer-admin.test"
P = "/api/iot/admin/v1"
PASSWORD = "local-test-insurer-admin-password"
UP_077 = ROOT / "sql/baseline/next/077_insurer_display_accounts.sql"

INSURER_KEYS = {"insurer_id", "name", "status", "note", "version", "member_count", "grant_count", "unit_count",
                "next_expiry", "next_expiry_in_days"}
MEMBER_KEYS = {"insurer_member_id", "user_id", "display_name", "phone", "status", "wechat_bound"}
GRANT_KEYS = {"grant_id", "organization", "scope", "categories", "valid_from", "valid_until", "state",
              "expires_in_days", "note", "version"}

pytestmark = pytest.mark.skipif(not DSN_FILE.exists(), reason="未起本机专用测试库")


class TxRepository(InMemoryAdminRepository):
    """登录用内存仓库；保险公司的固定 RPC 接到真实测试库的同一个事务。"""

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
    with _owner_tx() as c:
        # 事务里重跑 070 会把 077 改过的 insurer_json 换回 070 原文：再跑一次 077（可重复执行），Insurer 带剩余天数
        c.execute(_strip(UP_077.read_text()))
        farm = _company(c, "对接养殖", units=2)
        db_user, db_session = _admin_user(c, "对接平台超管", platform=True)
        c.execute("RESET ROLE")
        user = AdminUser("platform", "platform", "平台超管", hash_admin_password(PASSWORD),
                         frozenset({SystemRole.PLATFORM_SUPER_ADMIN}))
        repo = TxRepository(c, db_user, db_session, users=[user])
        app = create_admin_app(
            repository=repo, settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False)
        )
        client = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
        with client:
            login = client.post(P + "/auth/login", json={"login_name": "platform", "password": PASSWORD})
            assert login.status_code == 200, login.text
            csrf = login.json()["data"]["csrf_token"]
            yield client, csrf, farm, repo


def _write(client, csrf, method, path, body, key):
    response = client.request(method, P + path, json=body,
                              headers={"X-CSRF-Token": csrf, "Idempotency-Key": key})
    return response


def _data(response, status=200):
    assert response.status_code == status, response.text
    return response.json()["data"]


def test_create_member_grant_matrix_revoke_against_070(api):
    client, csrf, farm, repo = api
    today = date.today()

    insurer = _data(_write(client, csrf, "POST", "/insurers", {"name": "对接保险", "note": "联调"}, "k-create"), 201)
    assert set(insurer) == INSURER_KEYS
    assert (insurer["status"], insurer["version"], insurer["member_count"], insurer["unit_count"]) == (
        "ACTIVE", 1, 0, 0)
    assert insurer["next_expiry"] is None
    iid = insurer["insurer_id"]
    # 同一个 Key 重放第一次的结果
    again = _data(_write(client, csrf, "POST", "/insurers", {"name": "对接保险", "note": "联调"}, "k-create"), 201)
    assert again["insurer_id"] == iid

    member = _data(_write(client, csrf, "POST", f"/insurers/{iid}/members",
                          {"display_name": "查勘员", "phone": "13900135599"}, "k-member"), 201)
    assert set(member) == MEMBER_KEYS
    assert (member["phone"], member["status"], member["wechat_bound"]) == ("13900135599", "ACTIVE", False)
    members = _data(client.get(P + f"/insurers/{iid}/members"))["items"]
    assert [set(m) for m in members] == [MEMBER_KEYS] and members[0]["phone"] == "13900135599"
    renamed = _data(_write(client, csrf, "PATCH", f"/insurers/{iid}/members/{member['insurer_member_id']}",
                           {"display_name": "查勘主管"}, "k-member-rename"))
    assert renamed["display_name"] == "查勘主管" and set(renamed) == MEMBER_KEYS

    options = _data(client.get(P + "/insurers/grant-options", params={"organization_id": farm.org}))
    assert set(options) == {"organization", "stations"}
    assert set(options["organization"]) == {"id", "name"} and options["organization"]["id"] == farm.org
    [station] = options["stations"]
    assert set(station) == {"station_id", "name", "units"} and station["station_id"] == farm.station
    assert {u["unit_id"] for u in station["units"]} == set(farm.units)
    assert all(set(u) == {"unit_id", "name", "code", "unit_type"} for u in station["units"])

    body = {"organization_id": farm.org,
            "scope": {"mode": "UNITS", "station_ids": [], "unit_ids": [farm.units[0]]},
            "categories": ["READINGS", "WEATHER"],
            "valid_from": (today - timedelta(days=1)).isoformat(),
            "valid_until": (today + timedelta(days=30)).isoformat(),
            "note": "保单 P-1"}
    grant = _data(_write(client, csrf, "POST", f"/insurers/{iid}/grants", body, "k-grant"), 201)
    assert set(grant) == GRANT_KEYS
    assert grant["organization"] == {"id": farm.org, "name": options["organization"]["name"]}
    assert set(grant["scope"]) == {"mode", "stations", "units"} and grant["scope"]["mode"] == "UNITS"
    [unit] = grant["scope"]["units"]
    assert set(unit) == {"unit_id", "name", "unit_type", "station_id", "station_name"}
    assert unit["unit_id"] == farm.units[0]
    assert grant["categories"] == ["PROFILE", "READINGS", "WEATHER"]  # 接口层补上“基本档案”，库按固定顺序存
    assert (grant["valid_from"], grant["valid_until"]) == (body["valid_from"], body["valid_until"])
    assert grant["state"] == "ACTIVE" and grant["expires_in_days"] is not None and grant["version"] == 1

    station_grant = _data(_write(client, csrf, "POST", f"/insurers/{iid}/grants", {
        **body, "scope": {"mode": "STATIONS", "station_ids": [farm.station], "unit_ids": []},
        "categories": ["PROFILE"], "valid_from": (today + timedelta(days=5)).isoformat()}, "k-grant-2"), 201)
    assert station_grant["state"] == "PENDING" and station_grant["expires_in_days"] is None
    assert [set(s) for s in station_grant["scope"]["stations"]] == [{"station_id", "name"}]

    grants = _data(client.get(P + f"/insurers/{iid}/grants"))["items"]
    assert {g["grant_id"] for g in grants} == {grant["grant_id"], station_grant["grant_id"]}
    assert all(set(g) == GRANT_KEYS for g in grants)

    matrix = _data(client.get(P + f"/insurers/{iid}/unit-matrix"))
    [group] = matrix["groups"]
    assert set(group) == {"organization", "station", "units"}
    assert group["organization"]["id"] == farm.org and group["station"]["station_id"] == farm.station
    cells = {u["unit_id"]: u for u in group["units"]}
    assert set(cells) == set(farm.units)
    assert all(set(u) == {"unit_id", "name", "unit_type", "active", "pending", "valid_until"} for u in cells.values())
    assert cells[farm.units[0]]["active"] == ["PROFILE", "READINGS", "WEATHER"]
    assert cells[farm.units[1]]["active"] == [] and cells[farm.units[1]]["pending"] == ["PROFILE"]

    listed = _data(client.get(P + "/insurers"))["items"]
    mine = next(i for i in listed if i["insurer_id"] == iid)
    assert set(mine) == INSURER_KEYS
    assert (mine["member_count"], mine["grant_count"], mine["unit_count"]) == (1, 2, 2)
    assert mine["next_expiry"] == body["valid_until"]

    revoked = _data(_write(client, csrf, "POST", f"/insurers/{iid}/grants/{grant['grant_id']}/revoke",
                           {"expected_version": grant["version"]}, "k-revoke"))
    assert revoked["state"] == "REVOKED" and revoked["version"] == 2 and set(revoked) == GRANT_KEYS
    # 已收回的再收回按原样返回（070 的设计）；未收回的带旧版本号 → 409
    assert _data(_write(client, csrf, "POST", f"/insurers/{iid}/grants/{grant['grant_id']}/revoke",
                        {"expected_version": 1}, "k-revoke-again"))["state"] == "REVOKED"
    stale = _write(client, csrf, "POST", f"/insurers/{iid}/grants/{station_grant['grant_id']}/revoke",
                   {"expected_version": 9}, "k-revoke-stale")
    assert stale.status_code == 409 and stale.json()["error"]["reason_code"] == "VERSION_CONFLICT"
    after = _data(client.get(P + f"/insurers/{iid}/unit-matrix"))["groups"][0]["units"]
    assert {u["unit_id"]: u["active"] for u in after}[farm.units[0]] == []

    updated = _data(_write(client, csrf, "PATCH", f"/insurers/{iid}",
                           {"note": "改备注", "expected_version": insurer["version"]}, "k-update"))
    assert updated["note"] == "改备注" and updated["version"] == 2 and set(updated) == INSURER_KEYS

    # 全程都经过真实的固定 RPC，写操作都标记为写
    assert {statement.split("(")[0] for _, statement, _ in repo.calls} >= {
        "SELECT admin_rpc.insurer_create", "SELECT admin_rpc.insurer_member_add",
        "SELECT admin_rpc.insurer_grant_save", "SELECT admin_rpc.insurer_unit_matrix",
        "SELECT admin_rpc.insurer_grant_revoke", "SELECT admin_rpc.insurer_grant_options"}
    assert all(write for _, statement, write in repo.calls
               if any(w in statement for w in ("create", "add", "save", "revoke", "update")))
