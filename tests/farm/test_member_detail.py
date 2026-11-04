"""单成员原地刷新复用原成员读取权限；内存SQL及真实HTTP，不连接业务数据库。"""

import sqlite3
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.permissions import route_permission
from huahai_iot_farm.repository import FarmError
from huahai_iot_farm.service import FarmService


@pytest.fixture
def scene():
    class Tx:
        def __init__(self):
            self.org, self.actor, self.member, self.foreign_org, self.foreign_member = [
                uuid4() for _ in range(5)
            ]
            self.allowed, self.active, self.admin_calls, self.queries = True, True, 0, []
            self.db = sqlite3.connect(":memory:", check_same_thread=False)
            self.db.row_factory = sqlite3.Row
            self.db.execute("ATTACH DATABASE ':memory:' AS farm")
            self.db.executescript("""
                CREATE TABLE farm.company_memberships(membership_id TEXT,organization_id TEXT,
                    user_id TEXT,role_code TEXT,status TEXT,scope_mode TEXT,version INTEGER,joined_at TEXT);
                CREATE TABLE farm.business_users(user_id TEXT,display_name TEXT,linked_admin_user_id TEXT);
            """)
            for member, org, actor, name, admin in [
                (self.member, self.org, self.actor, "张三", None),
                (self.foreign_member, self.foreign_org, uuid4(), "另一公司李四", str(uuid4())),
            ]:
                self.db.execute(
                    "INSERT INTO farm.company_memberships "
                    "VALUES(?,?,?,'FARMER','ACTIVE','SCOPED',3,'2026-10-24')",
                    tuple(map(str, [member, org, actor])),
                )
                self.db.execute("INSERT INTO farm.business_users VALUES(?,?,?)", (str(actor), name, admin))

        def membership(self):
            if not self.active:
                raise FarmError("SCOPE_FORBIDDEN", "成员关系无效", 403)
            return {"user_id": self.actor}

        def require(self, code):
            assert code == "members.read"
            if not self.allowed:
                raise FarmError("SCOPE_FORBIDDEN", "无成员查看权限", 403)

        def admin(self):
            self.admin_calls += 1
            self.membership()

        def one(self, sql, params):
            self.queries.append((sql, params))
            row = self.db.execute(sql.replace("%s", "?"), tuple(map(str, params))).fetchone()
            return dict(row) if row else None

        def page(self, sql, params):
            self.queries.append((sql, params))
            return [dict(row) for row in self.db.execute(sql.replace("%s", "?"), tuple(map(str, params)))]

    tx = Tx()

    class Service:
        context = FarmService.context
        admin_session_cookie_names = ()
        iam_authenticator = None

        def __init__(self):
            self.repository = SimpleNamespace(
                authenticate=lambda _: {
                    "user_id": tx.actor,
                    "organization_id": tx.org,
                    "scope_kind": "COMPANY",
                }
            )

        def run(self, _actor, _org, operation):
            return operation(tx)

    with TestClient(
        install_farm_routes(FastAPI(), service=Service()), headers={"Authorization": "Bearer local"}
    ) as client:
        yield tx, client, f"/api/iot/farm/v1/organizations/{tx.org}/members"
    tx.db.close()


def test_member_detail_reuses_list_projection_and_reads_latest_version(scene):
    tx, client, path = scene
    assert (
        route_permission(path, "GET")
        == route_permission(path + "/" + str(tx.member), "GET")
        == "members.read"
    )
    before = client.get(path).json()["data"]["items"]
    response = client.get(path + "/" + str(tx.member))
    assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
    assert response.json()["data"] == before[0]
    assert response.json()["data"]["display_name"] == "张三"
    assert response.json()["data"]["admin_user_id"] is None
    assert response.json()["data"]["identity_kind"] == "APP_SEPARATE"
    tx.db.execute(
        "UPDATE farm.company_memberships SET version=7,role_code='MANAGER' WHERE membership_id=?",
        (str(tx.member),),
    )
    latest = client.get(path + "/" + str(tx.member)).json()["data"]
    assert latest["version"] == 7 and latest["role_code"] == "MANAGER"
    assert tx.admin_calls == 3


@pytest.mark.parametrize("kind", ["permission", "inactive", "foreign_member", "foreign_url", "missing"])
def test_member_detail_does_not_expand_access_or_disclose_foreign_members(scene, kind):
    tx, client, path = scene
    target, status = path + "/" + str(tx.member), 403
    if kind == "permission":
        tx.allowed = False
    elif kind == "inactive":
        tx.active = False
    elif kind == "foreign_member":
        target, status = path + "/" + str(tx.foreign_member), 404
    elif kind == "foreign_url":
        target = path.replace(str(tx.org), str(tx.foreign_org)) + "/" + str(tx.foreign_member)
    else:
        target, status = path + "/" + str(uuid4()), 404
    response = client.get(target)
    assert response.status_code == status
    assert "李四" not in response.text and str(tx.foreign_org) not in response.text
    if status == 403:
        assert not tx.queries


def test_member_detail_keeps_linked_admin_identity_projection(scene):
    tx, client, path = scene
    admin = str(uuid4())
    tx.db.execute(
        "UPDATE farm.business_users SET linked_admin_user_id=? WHERE user_id=?", (admin, str(tx.actor))
    )
    response = client.get(path + "/" + str(tx.member))
    assert response.status_code == 200
    assert response.json()["data"]["admin_user_id"] == admin
    assert response.json()["data"]["identity_kind"] == "IAM_SEPARATE"
