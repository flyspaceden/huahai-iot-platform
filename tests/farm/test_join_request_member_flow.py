"""本人申请列表有公司名；已加入后的新申请拒绝，原操作回执不变。"""

from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.repository import Tx
from huahai_iot_farm.service import FarmService


class JoinTx:
    command = Tx.command

    def __init__(self):
        self.actor, self.company = uuid4(), uuid4()
        self.org = None
        self.active = False
        self.receipts, self.requests = {}, []

    def one(self, sql, params):
        if "FROM farm.command_receipts" in sql:
            return self.receipts.get(params[1])
        if "FROM farm.company_directory_settings" in sql:
            return {"organization_id": self.company, "public_join_enabled": True}
        if "FROM farm.company_memberships" in sql:
            assert params == (self.company, self.actor)
            assert "status='ACTIVE'" in sql
            return {"membership_id": uuid4()} if self.active else None
        if "FROM farm.company_join_requests" in sql:
            return deepcopy(next((r for r in self.requests if r["status"] == "PENDING"), None))
        raise AssertionError(sql)

    def execute(self, sql, _params):
        assert "pg_advisory_xact_lock" in sql

    def all(self, sql, _params):
        assert "farm.command_records" in sql
        return []

    def page(self, sql, params):
        assert params == (self.actor,)
        assert "q.user_id=%s" in sql and "LEFT JOIN iot.organizations" in sql
        assert "o.name AS organization_name" in sql
        return [{"request_id": uuid4(), "organization_id": self.company,
                 "organization_name": "申请的公司", "user_id": self.actor,
                 "status": "REJECTED", "version": 2}]

    def insert(self, table, values):
        if table == "command_receipts":
            row = {**values, "response": deepcopy(values["response"].obj)}
            self.receipts[values["client_command_id"]] = row
            return row
        assert table == "company_join_requests"
        row = {"request_id": uuid4(), "status": "PENDING", "version": 1, **values}
        self.requests.append(row)
        return deepcopy(row)


@pytest.fixture
def joined_client():
    tx = JoinTx()

    class Service:
        context = FarmService.context
        admin_session_cookie_names = ()
        iam_authenticator = None
        repository = SimpleNamespace(authenticate=lambda _: {
            "user_id": tx.actor, "organization_id": None, "scope_kind": "GLOBAL"})

        def run(self, _actor, _org, operation):
            return operation(tx)

    app = install_farm_routes(FastAPI(), service=Service())
    with TestClient(app, headers={"Authorization": "Bearer local"}) as client:
        yield client, tx


def test_active_member_new_command_rejected_but_original_receipt_replays(joined_client):
    client, tx = joined_client
    path = f"/api/iot/farm/v1/companies/{tx.company}/join-requests"
    body = {"client_command_id": str(uuid4()), "note": "本人申请"}
    first = client.post(path, json=body)
    assert first.status_code == 201
    tx.active = True
    replay = client.post(path, json=body)
    assert replay.status_code == 201 and replay.json()["data"]["replayed"] is True
    new = client.post(path, json={**body, "client_command_id": str(uuid4())})
    assert new.status_code == 409
    assert new.json()["error"]["reason_code"] == "ALREADY_COMPANY_MEMBER"
    assert len(tx.requests) == len(tx.receipts) == 1


def test_own_application_list_contains_company_name(joined_client):
    client, tx = joined_client
    response = client.get("/api/iot/farm/v1/me/join-requests")
    assert response.status_code == 200
    row = response.json()["data"]["items"][0]
    assert row["organization_name"] == "申请的公司"
    assert row["user_id"] == str(tx.actor)
