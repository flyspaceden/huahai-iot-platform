"""职责设置（第三期 Task 4，只测主流程与权限）。

上半部分：接口层（内存仓库 + 假存储）——谁能读写、Idempotency-Key、跟随项对齐。
下半部分：迁移 016 的数据库函数——只连本机任务专用测试库（.local/farm-dev/owner-dsn），
每个用例在事务内造数、最后回滚；
调用方式与线上一致：真实会话 + iam.authorize_request('surface.backend.access') 拿到本事务 capability，
再以 huahai_admin_login 身份调用 admin_rpc 函数。"""

import hashlib
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.models import AdminUser, SystemRole
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_admin.security import hash_admin_password
from huahai_iot_farm.local_fixture import LOCAL_IDS, seed_local_fixture

ORIGIN = "https://role-settings.test"
P = "/api/iot/admin/v1"
PASSWORD = "local-test-role-settings-password"
ORG = "11111111-2222-4333-8444-555555555555"


class FakeRepo(InMemoryAdminRepository):
    """内存仓库 + 记录职责设置调用（数据库行为由下半部分真库用例覆盖）。"""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.calls = []

    def list_role_definitions(self):
        self.calls.append(("list", {}))
        return {
            "items": [
                {
                    "role_code": "FARMER",
                    "name": "养殖员",
                    "who": "",
                    "device": "",
                    "editable": True,
                    "version": 1,
                    "item_keys": ["repair", "feed"],
                    "people_count": 3,
                    "company_count": 1,
                }
            ]
        }

    def update_role_defaults(self, role_code, **kwargs):
        self.calls.append(("update", dict(kwargs, role_code=role_code)))
        return {"version": 2, "added": ["supplement"], "removed": [], "people_count": 3, "company_count": 1}

    def role_default_events(self, role_code, *, limit):
        self.calls.append(("events", {"role_code": role_code, "limit": limit}))
        return {
            "items": [{"at": "2026-11-24T08:00:00Z", "actor_name": "平台", "added": ["补苗"], "removed": []}]
        }


def build():
    password_hash = hash_admin_password(PASSWORD)
    users = [
        AdminUser(
            "platform", "platform", "平台超管", password_hash, frozenset({SystemRole.PLATFORM_SUPER_ADMIN})
        ),
        AdminUser(
            "viewer",
            "viewer",
            "查看员",
            password_hash,
            frozenset({SystemRole.VIEWER}),
            organization_scopes=frozenset({ORG}),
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


def put(client, csrf, body, key="key-1", role="FARMER"):
    headers = {"X-CSRF-Token": csrf}
    if key:
        headers["Idempotency-Key"] = key
    return client.put(f"{P}/role-definitions/{role}", json=body, headers=headers)


BODY = {"item_keys": ["feed", "repair", "supplement", "view_readings"], "expected_version": 1}


def test_permission_items_readable_by_any_login_and_mark_followers():
    client, _ = build()
    with client:
        login(client, "viewer")
        response = client.get(P + "/permission-items")
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert len(data["categories"]) == 13 and data["categories"][0] == {
            "id": 1,
            "name": "查看",
            "icon": "eye",
        }
        follower = next(item for item in data["items"] if item["key"] == "ingest_messages")
        assert follower["follows"] == "view_readings"
        assert next(item for item in data["items"] if item["key"] == "supplement") == {
            "key": "supplement",
            "category": 3,
            "label": "补苗",
            "tier": "d",
        }


def test_role_settings_are_platform_only():
    client, repo = build()
    with client:
        csrf = login(client, "viewer")
        assert client.get(P + "/role-definitions").status_code == 403
        denied = put(client, csrf, BODY)
        assert denied.status_code == 403 and denied.json()["error"]["reason_code"] == "ROLE_FORBIDDEN"
        assert client.get(P + "/role-definitions/FARMER/events").status_code == 403
    assert repo.calls == []


def test_platform_update_needs_key_replays_same_command_and_aligns_followers():
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        listed = client.get(P + "/role-definitions")
        assert listed.status_code == 200
        assert listed.json()["data"]["items"][0]["item_keys"] == ["feed", "repair"]  # 按清单顺序
        assert put(client, csrf, BODY, key=None).status_code == 428
        first = put(client, csrf, BODY, key="same")
        assert first.status_code == 200, first.text
        assert first.json()["data"] == {
            "version": 2,
            "added": ["supplement"],
            "removed": [],
            "people_count": 3,
            "company_count": 1,
        }
        put(client, csrf, BODY, key="same")
        assert put(client, csrf, {**BODY, "item_keys": ["no_such_item"]}).status_code == 422
        assert put(client, csrf, BODY, role="NOBODY").status_code == 404
        events = client.get(P + "/role-definitions/FARMER/events?limit=20")
        assert events.status_code == 200 and events.json()["data"]["items"][0]["added"] == ["补苗"]
    (_, a), (_, b) = [call for call in repo.calls if call[0] == "update"]
    assert a["command_id"] == b["command_id"]  # 同一 Idempotency-Key → 同一操作编号
    # 跟随项随所跟的项：带了“看读数和曲线”就带上“查看接入消息与拒绝”
    assert "ingest_messages" in a["item_keys"] and a["item_keys"][0] == "view_readings"


def test_follower_items_never_show_as_separate_changes():
    """F2：初值缺跟随项时，第一次保存会把“查看接入消息与拒绝”一并对齐；
    它不能单独出现在增加 / 收回与修改记录里，
    列表里的默认项也按所跟随的项补齐（卡片计数不因第一次保存多跳一项）。"""
    client, repo = build()
    repo.list_role_definitions = lambda: {"items": [{
        "role_code": "FARMER", "name": "养殖员", "editable": True, "version": 1,
        "item_keys": ["feed", "view_readings"], "people_count": 1, "company_count": 1}]}
    repo.update_role_defaults = lambda role_code, **kwargs: {
        "version": 2, "added": ["ingest_messages", "supplement"], "removed": ["ingest_messages"],
        "people_count": 1, "company_count": 1}
    repo.role_default_events = lambda role_code, *, limit: {"items": [{
        "at": "2026-11-24T08:00:00Z", "actor_name": "平台",
        "added": ["查看接入消息与拒绝", "补苗"], "removed": ["查看接入消息与拒绝"]}]}
    with client:
        csrf = login(client, "platform")
        listed = client.get(P + "/role-definitions").json()["data"]["items"][0]["item_keys"]
        assert sorted(listed) == ["feed", "ingest_messages", "view_readings"]
        saved = put(client, csrf, BODY).json()["data"]
        assert saved["added"] == ["supplement"] and saved["removed"] == []
        event = client.get(P + "/role-definitions/FARMER/events").json()["data"]["items"][0]
        assert event["added"] == ["补苗"] and event["removed"] == []


# ── 迁移 016 的数据库函数 ─────────────────────────────────────────────────────

ROOT = Path(__file__).resolve().parents[2]
DSN_FILE = ROOT / ".local/farm-dev/owner-dsn"
PASSWORD_HASH = "$argon2id$test-only"
LIST = "SELECT admin_rpc.list_role_definitions()"
PREVIEW = "SELECT admin_rpc.preview_role_defaults(%s,%s::text[],%s)"
UPDATE = "SELECT admin_rpc.update_role_defaults(%s,%s::text[],%s,%s,%s)"
EVENTS = "SELECT admin_rpc.list_role_default_events(%s,%s)"


@contextmanager
def database():
    if not DSN_FILE.exists():
        pytest.skip("未起本机专用测试库（scripts/dev/live_test_db.sh up）")
    dsn = DSN_FILE.read_text().strip()
    parsed = psycopg.conninfo.conninfo_to_dict(dsn)
    assert parsed["host"] == "127.0.0.1" and parsed["dbname"] == "huahai_farm_local_20261015"
    with psycopg.connect(dsn) as c:
        try:
            seed_local_fixture(c)
            c.execute(
                "INSERT INTO iam.roles(role_code,name) VALUES('PLATFORM_SUPER_ADMIN','平台超级管理员'),"
                "('VIEWER','只读用户') ON CONFLICT (role_code) DO NOTHING"
            )
            yield c
        finally:
            c.rollback()


def admin_user(c, role):
    uid = uuid4()
    c.execute(
        "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status) "
        "VALUES(%s,%s,'职责设置测试',%s,'ACTIVE')",
        (uid, "role-settings-" + str(uid), PASSWORD_HASH),
    )
    c.execute(
        "INSERT INTO iam.user_roles(user_id,role_id,valid_from) SELECT %s,role_id,now()-interval '1 minute' "
        "FROM iam.roles WHERE role_code=%s",
        (uid, role),
    )
    return uid


def call_as(c, user, sql, params=()):
    """以 user 的真实会话拿本事务 capability，再以 huahai_admin_login 调用 sql（同 011 用例写法）。"""
    c.execute("SET LOCAL session_replication_role=replica")
    c.execute(
        "DELETE FROM iam.request_capabilities "
        "WHERE backend_pid=pg_backend_pid() AND transaction_id=txid_current()"
    )
    c.execute("SET LOCAL session_replication_role=origin")
    token = hashlib.sha256(str(uuid4()).encode()).hexdigest()
    session = uuid4()
    c.execute(
        "INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,user_version,token_hash,"
        "csrf_hash,issued_at,last_seen_at,idle_expires_at,absolute_expires_at,auth_time,mfa_assurance) "
        "SELECT %s,%s,user_id,version,%s,%s,now(),now(),now()+interval '1 hour',"
        "now()+interval '2 hours',now(),'TOTP' FROM iam.admin_users WHERE user_id=%s",
        (session, uuid4(), token, "f" * 64, user),
    )
    c.execute(
        "INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) "
        "VALUES(%s,%s,%s,now())",
        (token, session, "f" * 64),
    )
    c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
    c.execute("SELECT iam.authorize_request(%s,'surface.backend.access',NULL,NULL)", (token,))
    value = c.execute(sql, params).fetchone()[0]
    c.execute("RESET SESSION AUTHORIZATION")
    return value


def rejected(c, user, sql, params=()):
    with pytest.raises(psycopg.Error) as error, c.transaction():
        call_as(c, user, sql, params)
    return str(error.value)


def farmer(c, listed):
    return next(row for row in listed["items"] if row["role_code"] == "FARMER")


def test_postgres_platform_changes_farmer_default_with_version_replay_and_events():
    with database() as c:
        platform = admin_user(c, "PLATFORM_SUPER_ADMIN")
        before = farmer(c, call_as(c, platform, LIST))
        # 本公司再多一位在用养殖员：影响人数 +1
        person = uuid4()
        c.execute(
            "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'职责设置养殖员')", (person,)
        )
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (LOCAL_IDS["organization_id"],))
        c.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
            "VALUES(%s,%s,'FARMER','SCOPED')",
            (LOCAL_IDS["organization_id"], person),
        )
        items = sorted(set(before["item_keys"]) | {"supplement"})
        version = before["version"]

        preview = call_as(c, platform, PREVIEW, ("FARMER", items, version))
        assert preview["added"] == ["supplement"] and preview["version"] == version
        assert preview["people_count"] == before["people_count"] + 1

        command = uuid4()
        saved = call_as(c, platform, UPDATE, ("FARMER", items, version, command, "养殖工"))
        assert saved == {**preview, "version": version + 1}
        assert call_as(c, platform, UPDATE, ("FARMER", items, version, command, "养殖工")) == saved  # 重放
        after = farmer(c, call_as(c, platform, LIST))
        assert (
            after["version"] == version + 1
            and "supplement" in after["item_keys"]
            and after["name"] == "养殖工"
        )
        assert (
            c.execute("SELECT farm.role_allows_farm('FARMER','production.supplement')").fetchone()[0] is True
        )

        # 版本旧 → 冲突；公司超级管理员 → 不可改；非平台 → 拒绝
        assert "VERSION_CONFLICT" in rejected(c, platform, UPDATE, ("FARMER", items, version, uuid4(), None))
        assert "ROLE_NOT_EDITABLE" in rejected(
            c, platform, UPDATE, ("COMPANY_ADMIN", items, 1, uuid4(), None)
        )
        viewer = admin_user(c, "VIEWER")
        assert "ROLE_FORBIDDEN" in rejected(c, viewer, UPDATE, ("FARMER", items, version + 1, uuid4(), None))
        assert "ROLE_FORBIDDEN" in rejected(c, viewer, LIST)

        events = call_as(c, platform, EVENTS, ("FARMER", 20))["items"]
        assert len(events) == 1  # 重放没有再写一次
        assert events[0]["added"] == ["补苗"] and events[0]["removed"] == []
        assert events[0]["renamed"] == {"from": "养殖员", "to": "养殖工"}
        assert events[0]["actor_name"] == "职责设置测试"


def test_permission_items_hide_koi_item_except_for_platform():
    """锦鲤专用项“填手工水质（锦鲤）”只在平台“职责设置”出现；公司侧登录者拿到的清单与改动前一致。"""
    from huahai_iot_farm.permission_items import ITEM_KEYS, KOI_ONLY_ITEMS

    client, _ = build()
    with client:
        login(client, "viewer")
        keys = {item["key"] for item in client.get(P + "/permission-items").json()["data"]["items"]}
        assert keys == ITEM_KEYS - KOI_ONLY_ITEMS
    client, _ = build()
    with client:
        login(client, "platform")
        items = client.get(P + "/permission-items").json()["data"]["items"]
        assert {item["key"] for item in items} == ITEM_KEYS
        assert next(item for item in items if item["key"] == "koi_water")["label"] == "填手工水质（锦鲤）"
