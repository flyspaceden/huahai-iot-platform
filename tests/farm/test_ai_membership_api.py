"""公司侧“AI 会员”接口（无库）：成员能看概况但看不到点数和待确认订单，办理只限最高权限，
提交订单时操作人取登录用户、tenant_id 取路径公司，别家公司的单元一律 404。"""

import json
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.permissions import route_permission
from huahai_iot_farm.repository import FarmError

ORG = str(uuid4())
BASE = f"/api/iot/farm/v1/organizations/{ORG}/ai-membership"
ME = str(uuid4())
MINE = str(uuid4())
ELSEWHERE = str(uuid4())
ORDER_ID = str(uuid4())
CANCELLED_ID = str(uuid4())
ACTIVE_ID = str(uuid4())

QUOTA = {
    "mode": "ENFORCE", "status": "ACTIVE", "expires_at": "2027-01-08T16:00:00Z", "days_left": 31,
    "percent": 42, "warn": False, "resets_at": "2026-12-13T16:00:00Z", "entitled_object_ids": [MINE],
    "bonus_notice": False, "used_points": "123.4", "total_points": "300",
}
ORDER = {
    "order_id": ORDER_ID, "order_no": "AI20261208001", "tenant_id": ORG, "kind": "OPEN", "cycle": "MONTH",
    "status": "PENDING", "list_fen": 1000, "discount_fen": 0, "promotion_name": None, "payable_fen": 1000,
    "paid_fen": None, "covers_from": None, "covers_until": None, "hold_until": "2026-12-15T16:00:00Z",
    "addon_ratio": None, "created_by_kind": "COMPANY", "created_at": "2026-12-08T08:00:00Z",
    "confirmed_at": None, "weekly_points": "46.15",
    "items": [{"object_id": MINE, "display_name": "1号塘", "category_code": "FISH", "area_value": "1",
               "area_unit": "MU", "units": 1, "unit_price_fen": 1000, "subtotal_fen": 1000}],
}


class FakeGate:
    def __init__(self, quota=QUOTA):
        self._quota = quota
        self.calls = []

    def quota(self, tenant_id):
        self.calls.append(("QUOTA", tenant_id, None))
        return self._quota

    def admin(self, method, path, *, query=None, body=None):
        self.calls.append((method, path, query or body))
        if path == "/v1/admin/orders":
            items = [ORDER, {**ORDER, "order_id": CANCELLED_ID, "status": "CANCELLED"},
                     {**ORDER, "order_id": ACTIVE_ID, "status": "ACTIVE"}]
            wanted = (query or {}).get("status")
            return {"items": [o for o in items if wanted is None or o["status"] == wanted]}
        if path.endswith("/orders") and method == "POST":
            return ORDER
        if path.endswith("/cancel"):
            return {**ORDER, "status": "CANCELLED"}
        if path.endswith("/objects"):
            return {"items": [{"object_id": MINE, "display_name": "1号塘", "category_code": "FISH",
                               "area_value": "1.5", "area_unit": "MU", "units": 2, "status": "VERIFIED",
                               "version": 1, "entitled_until": "2027-01-08T16:00:00Z"}]}
        if path == "/v1/admin/categories":
            return {"items": [{"category_code": "FISH", "name": "鱼塘", "monthly_price_fen": 1000,
                               "weekly_points_per_unit": "46.1538"}]}
        raise AssertionError(f"不应调用 {method} {path}")


class FakeTx:
    def __init__(self, *, owner, role="FARMER"):
        self.actor, self.org = ME, ORG
        self.owner = owner
        self.role = role

    def membership(self):
        return {"role_code": self.role, "scope_mode": "ALL_COMPANY"}

    def is_company_permission_owner(self):
        return self.owner

    def all(self, sql, params=()):
        assert "farm.production_units" in sql
        units = [
            {"unit_id": MINE, "name": "1号塘", "station_name": "东平基地", "unit_type": "POND",
             "area_value": "1.5", "area_unit": "MU"},
            {"unit_id": str(uuid4()), "name": "东地块", "station_name": "西平基地", "unit_type": "FIELD",
             "area_value": "3", "area_unit": "MU"},
        ]
        wanted = params[-1] if "unit_id=ANY" in sql else None
        return [u for u in units if wanted is None or u["unit_id"] in wanted]


def make_client(*, owner, gate, role="FARMER"):
    tx = FakeTx(owner=owner, role=role)
    service = SimpleNamespace(
        context=lambda request, organization_id=None, write=False: {"user_id": ME},
        run=lambda actor, org, operation: operation(tx),
        ai_gate=gate,
    )
    return TestClient(install_farm_routes(FastAPI(), service=service))


def test_member_sees_overview_without_points_or_pending_orders():
    gate = FakeGate()
    response = make_client(owner=False, gate=gate).get(BASE)
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["can_manage"] is False and data["status"] == "ACTIVE" and data["percent"] == 42
    assert data["entitled_count"] == 1 and data["unavailable"] is False
    assert "pending_orders" not in data
    assert "points" not in json.dumps(data)
    assert all(call[0] == "QUOTA" for call in gate.calls)


def test_owner_overview_includes_pending_orders_without_points():
    gate = FakeGate()
    data = make_client(owner=True, gate=gate).get(BASE).json()["data"]
    assert data["can_manage"] is True and [o["order_id"] for o in data["pending_orders"]] == [ORDER_ID]
    assert ("GET", "/v1/admin/orders", {"tenant_id": ORG, "status": "PENDING"}) in gate.calls
    assert "points" not in json.dumps(data)


def test_overview_when_billing_unreachable_is_not_an_error():
    response = make_client(owner=False, gate=FakeGate(quota=None)).get(BASE)
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["status"] is None and data["unavailable"] is True


def test_member_cannot_manage():
    client = make_client(owner=False, gate=FakeGate())
    body = {"client_command_id": str(uuid4()), "kind": "OPEN", "cycle": "MONTH", "object_ids": [MINE]}
    for method, path, payload in [
        ("POST", BASE + "/orders", body),
        ("GET", BASE + "/orders", None),
        ("GET", BASE + "/objects", None),
        ("POST", BASE + "/quote", {"kind": "OPEN", "cycle": "MONTH", "object_ids": [MINE]}),
        ("POST", f"{BASE}/orders/{ORDER_ID}/cancel", {}),
    ]:
        response = client.request(method, path, json=payload)
        assert response.status_code == 403, path
        assert response.json()["error"]["reason_code"] == "SCOPE_FORBIDDEN"


def test_owner_order_forwards_company_actor_and_path_tenant():
    gate = FakeGate()
    command = str(uuid4())
    response = make_client(owner=True, gate=gate).post(
        BASE + "/orders",
        json={"client_command_id": command, "kind": "OPEN", "cycle": "YEAR", "object_ids": [MINE]},
    )
    assert response.status_code == 201
    assert "points" not in json.dumps(response.json()["data"])
    [(method, path, sent)] = [c for c in gate.calls if c[1].endswith("/orders") and c[0] == "POST"]
    assert path == f"/v1/admin/tenants/{ORG}/orders"
    assert sent == {"kind": "OPEN", "cycle": "YEAR", "object_ids": [MINE], "command_id": command,
                    "actor": ME, "actor_kind": "COMPANY"}


def test_owner_order_with_other_company_unit_is_404():
    gate = FakeGate()
    response = make_client(owner=True, gate=gate).post(
        BASE + "/orders",
        json={"client_command_id": str(uuid4()), "kind": "OPEN", "cycle": "MONTH",
              "object_ids": [MINE, ELSEWHERE]},
    )
    assert response.status_code == 404
    assert gate.calls == []


def test_owner_objects_mark_unverified_without_price():
    data = make_client(owner=True, gate=FakeGate()).get(BASE + "/objects").json()["data"]
    pond, field = data["items"]
    assert pond["verified"] is True and pond["monthly_fen"] == 2000 and pond["category_name"] == "鱼塘"
    assert pond["entitled"] is True and pond["units"] == 2
    assert [item["station_name"] for item in data["items"]] == ["东平基地", "西平基地"]
    assert field["verified"] is False and field["monthly_fen"] is None and field["category_code"] is None
    assert "points" not in json.dumps(data)


def test_cancel_only_own_pending_order():
    gate = FakeGate()
    client = make_client(owner=True, gate=gate)
    assert client.post(f"{BASE}/orders/{uuid4()}/cancel", json={}).status_code == 404
    response = client.post(f"{BASE}/orders/{ORDER_ID}/cancel", json={})
    assert response.status_code == 200 and response.json()["data"]["status"] == "CANCELLED"
    [(_, path, sent)] = [c for c in gate.calls if c[1].endswith("/cancel")]
    assert path == f"/v1/admin/orders/{ORDER_ID}/cancel"
    assert sent == {"actor": ME, "actor_kind": "COMPANY"}
    # 重试取消：已取消的原样返回，不再转给收费服务；已生效的不能取消
    retried = client.post(f"{BASE}/orders/{CANCELLED_ID}/cancel", json={})
    assert retried.status_code == 200 and retried.json()["data"]["order_id"] == CANCELLED_ID
    assert retried.json()["data"]["status"] == "CANCELLED"
    assert len([c for c in gate.calls if c[1].endswith("/cancel")]) == 1
    assert client.post(f"{BASE}/orders/{ACTIVE_ID}/cancel", json={}).status_code == 404


def test_insurer_view_sees_nothing():
    gate = FakeGate()
    client = make_client(owner=False, gate=gate, role="INSURER_VIEWER")
    assert client.get(BASE).status_code == 404
    assert client.get(BASE + "/orders").status_code == 404
    assert gate.calls == []


def test_route_permission_leaves_ai_membership_to_transaction():
    assert route_permission(BASE, "GET") is None
    assert route_permission(BASE + "/orders", "POST") is None


def test_unconfigured_gate_overview_still_answers():
    service_gate = None
    response = make_client(owner=True, gate=service_gate).get(BASE)
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["unavailable"] is True and data["pending_orders"] is None


def test_billing_failure_on_manage_route_is_503():
    class Down(FakeGate):
        def admin(self, method, path, *, query=None, body=None):
            raise FarmError("BILLING_UNAVAILABLE", "收费服务暂时不可用", 503)

    response = make_client(owner=True, gate=Down()).get(BASE + "/orders")
    assert response.status_code == 503
