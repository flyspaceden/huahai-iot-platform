"""真实范围路由的回执与原命令重放；内存事务，不连接数据库。"""

from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.member_authority import SUPER_ADMIN, Authority


class ReceiptTx:
    def __init__(self):
        self.org, self.actor, self.member, self.unit = uuid4(), uuid4(), uuid4(), uuid4()
        self.now = datetime(2026, 10, 24, 11, 1, tzinfo=UTC)
        self.version, self.scopes, self.receipts, self.insert_count = 7, [], {}, 0
        self.warehouse = uuid4()
        self.confirmations = 0
        self.target_user = uuid4()
        # 第四期闸门（member_authority）：本用例只测回执，按公司超级管理员身份放行
        self._member_authority = Authority(SUPER_ADMIN, frozenset(), True, None)

    def require(self, permission):
        assert permission == "members.scope_manage"

    def admin(self):
        pass

    def one(self, query, params=()):
        if "SELECT * FROM farm.company_memberships" in query:
            assert params == (self.org, self.member)
            return {"version": self.version, "status": "ACTIVE", "scope_mode": "SCOPED", "role_code": "FARMER",
                    "membership_id": self.member, "user_id": self.target_user}
        if "UPDATE farm.company_memberships" in query:
            assert params == (self.org, self.member, self.version)
            self.version += 1
            return {"version": self.version, "scope_mode": "SCOPED"}
        if "SELECT 1 FROM farm.warehouses" in query:
            assert params == (self.org, str(self.warehouse))
            return {"exists": True}
        assert "SELECT 1 FROM farm.production_units" in query
        assert params == (self.org, str(self.unit))
        return {"exists": True}

    def all(self, query, params=()):
        assert "FROM farm.member_scopes" in query and params == (self.org, self.member)
        return [
            deepcopy(row)
            for row in self.scopes
            if row.get("valid_until") is None or row["valid_until"] > self.now
        ]

    def execute(self, query, params=()):
        if "pg_advisory_xact_lock" in query:
            return
        if "SET pond_scope_confirmed_at=now()" in query:
            assert params == (self.org, self.member)
            self.confirmations += 1
            return
        assert "UPDATE farm.member_scopes" in query

    def insert(self, table, row):
        assert table == "member_scopes"
        self.insert_count += 1
        self.scopes.append({"scope_id": uuid4(), **row})

    def command(self, namespace, body, apply):
        assert namespace == f"scopes:{self.member}"
        key = body.client_command_id
        content = body.model_dump(mode="json")
        if key not in self.receipts:
            self.receipts[key] = (content, deepcopy(apply()))
        previous, receipt = self.receipts[key]
        assert previous == content
        return deepcopy(receipt)


class ReceiptService:
    def __init__(self, tx):
        self.tx = tx

    def context(self, _request, organization_id, write):
        assert organization_id == self.tx.org and write
        return {"user_id": self.tx.actor}

    def run(self, _actor, organization_id, callback):
        assert organization_id == self.tx.org
        return callback(self.tx)


def test_expired_scope_is_confirmed_in_applied_receipt_and_replayed_without_rewriting():
    tx = ReceiptTx()
    accepted = [
        {
            "unit_id": str(tx.unit),
            "valid_from": "2026-10-24T10:00:00Z",
            "valid_until": "2026-10-24T11:00:00Z",
        },
        {
            "unit_id": str(tx.unit),
            "valid_from": "2026-10-25T00:00:00Z",
            "valid_until": "2026-11-01T00:00:00Z",
        },
    ]
    body = {"client_command_id": str(uuid4()), "expected_version": 7, "scopes": accepted}
    path = f"/api/iot/farm/v1/organizations/{tx.org}/members/{tx.member}/scopes"
    with TestClient(install_farm_routes(FastAPI(), service=ReceiptService(tx))) as client:
        first = client.put(path, json=body)
        assert first.status_code == 200, first.text
        receipt = first.json()["data"]
        assert receipt["membership_id"] == str(tx.member) and receipt["version"] == 8
        assert receipt["applied_scopes"] == accepted
        assert len(receipt["scopes"]) == 1
        assert datetime.fromisoformat(receipt["scopes"][0]["valid_until"]) == datetime.fromisoformat(
            accepted[1]["valid_until"]
        )
        assert len(tx.scopes) == 2 and tx.insert_count == 2
        assert tx.scopes[0]["valid_until"] < tx.now
        replay = client.put(path, json=body)
        assert replay.status_code == 200 and replay.json()["data"] == receipt
        assert tx.insert_count == 2 and tx.version == 8 and tx.confirmations == 1


def test_empty_scope_replacement_has_explicit_empty_applied_receipt():
    tx = ReceiptTx()
    path = f"/api/iot/farm/v1/organizations/{tx.org}/members/{tx.member}/scopes"
    with TestClient(install_farm_routes(FastAPI(), service=ReceiptService(tx))) as client:
        response = client.put(
            path, json={"client_command_id": str(uuid4()), "expected_version": 7, "scopes": []}
        )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["applied_scopes"] == []
    assert response.json()["data"]["scopes"] == []


def test_unchanged_pond_and_new_warehouse_dont_confirm_pond_scope():
    tx = ReceiptTx()
    tx.scopes = [
        {
            "scope_id": uuid4(),
            "unit_id": tx.unit,
            "valid_from": tx.now,
            "valid_until": None,
        }
    ]
    path = f"/api/iot/farm/v1/organizations/{tx.org}/members/{tx.member}/scopes"
    with TestClient(install_farm_routes(FastAPI(), service=ReceiptService(tx))) as client:
        for scopes in (
            [{"unit_id": str(tx.unit)}],
            [{"unit_id": str(tx.unit)}, {"warehouse_id": str(tx.warehouse)}],
        ):
            response = client.put(
                path,
                json={
                    "client_command_id": str(uuid4()),
                    "expected_version": tx.version,
                    "scopes": scopes,
                },
            )
            assert response.status_code == 200, response.text
        assert tx.confirmations == 0
        assert tx.insert_count == 1
