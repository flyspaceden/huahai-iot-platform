"""收费服务 HTTP 层（假 store，不连库）：令牌检查、请求形状、错误码映射、不透出内部信息。"""

import hashlib

from fastapi.testclient import TestClient

from huahai_billing.app import create_billing_app
from huahai_billing.store import StoreError

TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SHA = hashlib.sha256(TOKEN.encode()).hexdigest()
CALL = {
    "system": "IOT",
    "feature": "KB_RECOGNITION",
    "source_id": "j1",
    "attempt": 1,
    "seq": 1,
    "tenant_id": None,
    "object_ids": [],
    "model": "qwen3.8-flash",
}
VALID_USAGE = {
    **CALL,
    "outcome": "SUCCEEDED",
    "input_tokens": 10,
    "image_tokens": None,
    "output_tokens": 5,
    "calls": None,
    "images": None,
    "seconds": None,
    "occurred_at": "2026-12-08T01:00:00+00:00",
}


class FakeStore:
    def __init__(self):
        self.calls = []

    def authorize(self, sha, request):
        self.calls.append(("authorize", sha, request))
        return {"allowed": True, "mode": "METER_ONLY", "reason": None}

    def record_usage(self, sha, request):
        raise StoreError(422, "BILLING_REQUEST_INVALID")

    def models(self, sha):
        raise RuntimeError("boom: secret dsn")

    def model_save(self, sha, model_code, request):
        self.calls.append(("model_save", sha, model_code, request))
        return {"model_code": model_code}

    def feature_save(self, sha, system, feature, request):
        raise StoreError(403, "BILLING_SCOPE_FORBIDDEN")

    def usage_summary(self, sha, filter):
        self.calls.append(("usage_summary", sha, filter))
        return {"rows": [], "unreported": [], "truncated": False}

    def usage_records(self, sha, filter):
        self.calls.append(("usage_records", sha, filter))
        return {"items": [], "next_before": None}

    def check(self, sha, request):
        self.calls.append(("check", sha, request))
        return {"allowed": True, "mode": "METER_ONLY", "reason": None, "denied_objects": []}

    def tenant_quota(self, sha, tenant_id):
        self.calls.append(("tenant_quota", sha, tenant_id))
        return {"mode": "METER_ONLY", "status": "NONE", "percent": None}

    def order_confirm(self, sha, order_id, request):
        self.calls.append(("order_confirm", sha, order_id, request))
        raise StoreError(409, "BILLING_CONFLICT")


def client(store):
    return TestClient(create_billing_app(store=store))


def test_authorize_passes_token_hash_and_body():
    store = FakeStore()
    r = client(store).post("/v1/authorize", json=CALL, headers=AUTH)
    assert r.status_code == 200 and r.json()["allowed"] is True
    assert store.calls == [("authorize", SHA, CALL)]


def test_missing_or_malformed_token_is_401_without_touching_store():
    store = FakeStore()
    c = client(store)
    for headers in (
        {},
        {"Authorization": "Bearer short"},
        {"Authorization": f"Basic {TOKEN}"},
        {"Authorization": f"Bearer {TOKEN} extra"},
    ):
        r = c.post("/v1/authorize", json={}, headers=headers)
        assert r.status_code == 401 and r.json() == {"error": {"code": "BILLING_UNAUTHORIZED"}}
        r = c.post(
            "/v1/authorize", content=b"{not json", headers={**headers, "Content-Type": "application/json"}
        )
        assert r.status_code == 401
    assert c.get("/v1/admin/models").status_code == 401
    assert store.calls == []


def test_store_errors_map_to_status_and_hide_internals():
    c = client(FakeStore())
    r = c.post("/v1/usage", json={**VALID_USAGE}, headers=AUTH)
    assert r.status_code == 422 and r.json() == {"error": {"code": "BILLING_REQUEST_INVALID"}}
    r = c.put(
        "/v1/admin/features/IOT/KB_RECOGNITION",
        headers=AUTH,
        json={"name": "识别", "payer": "TENANT", "multiplier": "1", "actor": "admin:1"},
    )
    assert r.status_code == 403 and r.json() == {"error": {"code": "BILLING_SCOPE_FORBIDDEN"}}
    r = c.get("/v1/admin/models", headers=AUTH)
    assert r.status_code == 503 and r.json() == {"error": {"code": "BILLING_UNAVAILABLE"}}
    assert "secret" not in r.text


def test_unknown_field_is_422():
    store = FakeStore()
    c = client(store)
    r = c.post("/v1/authorize", json={**CALL, "extra": 1}, headers=AUTH)
    assert r.status_code == 422 and r.json() == {"error": {"code": "BILLING_REQUEST_INVALID"}}
    r = c.put(
        "/v1/admin/models/m1",
        json={"provider": "p", "meter_kind": "TOKEN", "display_name": "d", "actor": "a", "price": 1},
        headers=AUTH,
    )
    assert r.status_code == 422
    assert store.calls == []


def test_model_save_passes_actor_and_only_sent_fields():
    store = FakeStore()
    body = {
        "provider": "bailian",
        "meter_kind": "TOKEN",
        "display_name": "通义",
        "actor": "admin:1",
        "tiers": [{"up_to_input_tokens": None, "input": "0.8", "output": "2.7"}],
    }
    r = client(store).put("/v1/admin/models/qwen3.8-flash", json=body, headers=AUTH)
    assert r.status_code == 200
    assert store.calls == [("model_save", SHA, "qwen3.8-flash", body)]


def test_usage_summary_rejects_range_over_92_days():
    store = FakeStore()
    c = client(store)
    for query in (
        "from=2026-01-01&to=2026-04-03",
        "from=2026-02-02&to=2026-02-01",
        "from=2026-02-30&to=2026-03-01",
        "to=2026-03-01",
    ):
        r = c.get(f"/v1/admin/usage/summary?{query}", headers=AUTH)
        assert r.status_code == 422 and r.json() == {"error": {"code": "BILLING_REQUEST_INVALID"}}
    assert (
        c.get("/v1/admin/usage/records?from=2026-01-01&to=2026-01-02&limit=201", headers=AUTH).status_code
        == 422
    )
    assert store.calls == []
    r = c.get("/v1/admin/usage/summary?from=2026-01-01&to=2026-04-02&feature=KB_RECOGNITION", headers=AUTH)
    assert r.status_code == 200
    r = c.get("/v1/admin/usage/records?from=2026-01-01&to=2026-01-02", headers=AUTH)
    assert r.status_code == 200
    assert store.calls == [
        ("usage_summary", SHA, {"from": "2026-01-01", "to": "2026-04-02", "feature": "KB_RECOGNITION"}),
        ("usage_records", SHA, {"from": "2026-01-01", "to": "2026-01-02", "limit": 50}),
    ]


def test_check_forwards_only_sent_fields():
    store = FakeStore()
    body = {"system": "IOT", "feature": "KB_RECOGNITION", "tenant_id": "org-1", "object_ids": ["p1"]}
    r = client(store).post("/v1/check", json=body, headers=AUTH)
    assert r.status_code == 200 and r.json()["denied_objects"] == []
    r = client(store).post("/v1/check", json={"system": "IOT", "feature": "KB_RECOGNITION"}, headers=AUTH)
    assert r.status_code == 200
    assert store.calls == [
        ("check", SHA, body),
        ("check", SHA, {"system": "IOT", "feature": "KB_RECOGNITION"}),
    ]


def test_tenant_quota_forwards_path_and_rejects_bad_id():
    store = FakeStore()
    c = client(store)
    r = c.get("/v1/tenants/org-1/quota", headers=AUTH)
    assert r.status_code == 200 and r.json()["status"] == "NONE"
    r = c.get("/v1/tenants/org.1/quota", headers=AUTH)
    assert r.status_code == 422 and r.json() == {"error": {"code": "BILLING_REQUEST_INVALID"}}
    assert store.calls == [("tenant_quota", SHA, "org-1")]


def test_order_confirm_maps_conflict_to_409():
    store = FakeStore()
    c = client(store)
    order_id = "0b6f4f3e-1a2b-4c3d-8e9f-0a1b2c3d4e5f"
    body = {"paid_fen": 26000, "actor": "admin:1"}
    r = c.post(f"/v1/admin/orders/{order_id}/confirm", json=body, headers=AUTH)
    assert r.status_code == 409 and r.json() == {"error": {"code": "BILLING_CONFLICT"}}
    # 订单号不是 UUID、金额不是整数 → 422，不碰 store
    assert c.post("/v1/admin/orders/not-a-uuid/confirm", json=body, headers=AUTH).status_code == 422
    assert (
        c.post(
            f"/v1/admin/orders/{order_id}/confirm", json={**body, "paid_fen": 1.5}, headers=AUTH
        ).status_code
        == 422
    )
    assert store.calls == [("order_confirm", SHA, order_id, body)]


def test_health_needs_no_token():
    store = FakeStore()
    r = client(store).get("/v1/health")
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert store.calls == []


def test_docs_are_disabled():
    c = client(FakeStore())
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert c.get(path, headers=AUTH).status_code == 404
