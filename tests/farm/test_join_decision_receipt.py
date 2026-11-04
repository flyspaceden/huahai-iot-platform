"""批准响应仅附当前成员ID；原Tx.command回执重放不补写旧结果或自动授权。"""

from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.repository import FarmError, Tx, digest, serializable
from huahai_iot_farm.service import FarmService


@pytest.mark.parametrize("lost_management", [False, True])
def test_join_approval_returns_member_id_once_replays_old_receipts_without_backfill_or_grants(lost_management):
    class MemoryTx:
        command = Tx.command

        def __init__(self):
            self.org, self.actor, self.applicant, self.member = [uuid4() for _ in range(4)]
            self.receipts, self.requests, self.members, self.sql = {}, {}, {}, []
            self.approvals, self.scope_closures = 0, 0
            self.permission_checks = 0

        def membership(self):
            return {"status": "ACTIVE"}

        def require(self, code):
            assert code == "members.join_review"
            self.permission_checks += 1
            if lost_management and self.permission_checks >= 2:
                raise FarmError("SCOPE_FORBIDDEN", "最高负责人资格已撤销", 403)

        def admin(self):
            self.membership()

        def execute(self, sql, params):
            self.sql.append(sql)
            if sql.startswith("UPDATE farm.member_scopes"):
                assert params == (self.org, self.member)
                self.scope_closures += 1
            else:
                assert sql.startswith("SELECT pg_advisory_xact_lock")

        def one(self, sql, params):
            self.sql.append(sql)
            if "FROM farm.command_receipts" in sql:
                return self.receipts.get(params[1])
            if sql.startswith("UPDATE farm.company_join_requests"):
                decision, actor, note, org, request_id, version = params
                row = self.requests.get(request_id)
                assert org == self.org and actor == self.actor
                if not row or row["version"] != version or row["status"] != "PENDING":
                    return None
                row.update(status=decision, decision_note=note, version=version + 1)
                return deepcopy(row)
            if "FROM farm.company_memberships" in sql:
                return None
            assert sql.startswith("INSERT INTO farm.company_memberships")
            assert params[:2] == (self.org, self.applicant) and "'SCOPED'" in sql
            self.members[self.member] = {"role_code": params[2], "scope_mode": "SCOPED"}
            self.approvals += 1
            return {"membership_id": self.member}

        def all(self, sql, params):
            assert "farm.command_records" in sql
            return []

        def insert(self, table, values):
            assert table == "command_receipts"
            row = {**values, "response": deepcopy(values["response"].obj)}
            self.receipts[values["client_command_id"]] = row
            return row

    tx = MemoryTx()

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

    app = install_farm_routes(FastAPI(), service=Service())
    with TestClient(app, headers={"Authorization": "Bearer local"}) as client:

        def send(decision, *, old_receipt=None):
            request_id, command_id = uuid4(), uuid4()
            tx.requests[request_id] = {
                "request_id": request_id,
                "organization_id": tx.org,
                "user_id": tx.applicant,
                "status": "PENDING",
                "version": 1,
            }
            body = {
                "client_command_id": str(command_id),
                "expected_version": 1,
                "reason": "核对申请",
                "decision": decision,
                "role_code": "FARMER",
            }
            route = f"decide:{request_id}"
            path = f"/api/iot/farm/v1/organizations/{tx.org}/join-requests/{request_id}/decision"
            if old_receipt is not None:
                tx.receipts[command_id] = {
                    "receipt_id": uuid4(),
                    "response": old_receipt,
                    "payload_hash": digest({"route": route, "payload": body}),
                }
            first = client.post(path, json=body)
            if lost_management:
                assert first.status_code == 403
                assert not tx.receipts and tx.approvals == tx.scope_closures == 0
                assert tx.requests[request_id]["status"] == "PENDING"
                return None
            assert first.status_code == 200, first.text
            saved = deepcopy(tx.receipts[command_id])
            replay = client.post(path, json=body)
            assert replay.status_code == 200, replay.text
            assert replay.json()["data"] == {**first.json()["data"], "replayed": True}
            assert tx.receipts[command_id] == saved
            if decision == "APPROVED":
                omit_role = {key: value for key, value in body.items() if key != "role_code"}
                role_changed = client.post(path, json=omit_role)
                assert role_changed.status_code == (200 if old_receipt is not None else 409)
            conflict = client.post(path, json={**body, "reason": "另一个内容"})
            assert conflict.status_code == 409
            return first.json()["data"]

        approved = send("APPROVED")
        if lost_management:
            return
        assert approved["membership_id"] == str(tx.member)
        assert tx.approvals == 1 and tx.scope_closures == 0
        assert tx.members[tx.member] == {"role_code": "FARMER", "scope_mode": "SCOPED"}
        rejected = send("REJECTED")
        assert "membership_id" not in rejected
        old = serializable({"status": "APPROVED", "version": 2, "receipt_id": uuid4(), "replayed": False})
        legacy = send("APPROVED", old_receipt=old)
        assert "membership_id" not in legacy and legacy["replayed"] is True
        assert tx.approvals == 1 and tx.scope_closures == 0
        assert not any(
            "INSERT INTO farm.member_scopes" in sql or "member_permission_overrides" in sql for sql in tx.sql
        )
