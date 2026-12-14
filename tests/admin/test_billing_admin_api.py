"""AI 用量与模型成本接口（8081 转发收费服务，只测主流程与权限）。

内存仓库 + 假收费客户端：谁能访问、Idempotency-Key、actor 由后台填、查询参数白名单、错误映射。
收费服务本身由它自己的测试覆盖。"""

import logging

import pytest
from fastapi.testclient import TestClient

from huahai_billing.client import BillingError
from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.models import AdminUser, DataTruth, OrganizationRecord, SystemRole
from huahai_iot_admin.permission_routes import route_permission
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_admin.security import hash_admin_password

ORIGIN = "https://billing-admin.test"
P = "/api/iot/admin/v1"
PASSWORD = "local-test-billing-admin-password"
ORG = "11111111-2222-4333-8444-555555555555"
MODELS = {"items": [], "unregistered": [{"model_code": "qwen3.8-flash", "calls": 3, "last_seen": None}]}
TIERS = [{"up_to_input_tokens": 32000, "input": "0.8", "output": "2.7"},
         {"up_to_input_tokens": None, "input": "1.2", "output": "4"}]
MODEL_BODY = {"provider": "bailian", "meter_kind": "TOKEN", "display_name": "千问 Max", "tiers": TIERS}
FEATURE_BODY = {"name": "知识库拍照 AI 识别", "payer": "TENANT", "multiplier": 1}
USAGE_QUERY = "from=2026-12-01&to=2026-12-08&feature=KB_RECOGNITION"
KOI_ORG = "22222222-3333-4444-8555-666666666666"
ORDER = "33333333-4444-4555-8666-777777777777"
UNIT = "44444444-5555-4666-8777-888888888888"
KOI_UNIT = "55555555-6666-4777-8888-999999999999"


def _organization(organization_id, name, business_type):
    return OrganizationRecord(organization_id, name, "ACTIVE", DataTruth.TEST_ONLY, "TEST", "测试数据", False,
                              business_type=business_type)


ORGANIZATIONS = (_organization(ORG, "一号渔场", "AQUACULTURE"), _organization(KOI_ORG, "锦鲤园", "KOI"))


def _unit(unit_id, name, unit_type="POND", status="ACTIVE", business_type="AQUACULTURE"):
    return {"unit_id": unit_id, "name": name, "unit_type": unit_type, "area_value": "5.2", "area_unit": "MU",
            "status": status, "business_type": business_type}


UNITS = {
    ORG: [_unit(UNIT, "1号塘"), _unit("field-1", "东边地块", "FIELD"), _unit("coop-1", "鸡舍", "COOP"),
          _unit("old-pond", "停用塘", status="INACTIVE")],
    KOI_ORG: [_unit(KOI_UNIT, "锦鲤池", business_type="KOI")],
}


class FakeBilling:
    def __init__(self, responses=None):
        self.calls = []
        self.fail = None
        self.responses = responses or {}

    def admin(self, method, path, *, query=None, body=None):
        self.calls.append((method, path, query, body))
        if self.fail is not None:
            raise self.fail
        return self.responses.get((method, path), MODELS)


def build(billing=None, *, configured=True, units=None):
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
    billing = billing if billing is not None else FakeBilling()
    company_units = units if units is not None else {}
    lister = company_units if callable(company_units) else (lambda org: company_units.get(org, []))
    app = create_admin_app(
        repository=InMemoryAdminRepository(users=users, organizations=ORGANIZATIONS),
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False),
        billing_client=billing if configured else None,
        billing_company_units=lister,
    )
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}), billing


def login(client, name):
    response = client.post(P + "/auth/login", json={"login_name": name, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return response.json()["data"]["csrf_token"]


def put(client, csrf, path, body, key="key-1", method="PUT"):
    headers = {"X-CSRF-Token": csrf}
    if key:
        headers["Idempotency-Key"] = key
    return client.request(method, P + path, json=body, headers=headers)


def post(client, csrf, path, body, key="key-1"):
    return put(client, csrf, path, body, key=key, method="POST")


def test_platform_admin_reads_models():
    client, billing = build()
    with client:
        login(client, "platform")
        response = client.get(P + "/billing/models")
    assert response.status_code == 200, response.text
    assert response.json()["data"] == MODELS
    assert [(m, p) for m, p, _q, _b in billing.calls] == [("GET", "/v1/admin/models")]


def test_company_and_viewer_are_forbidden():
    for name in ("company", "viewer"):
        client, billing = build()
        with client:
            csrf = login(client, name)
            responses = [
                client.get(P + "/billing/models"),
                client.get(P + "/billing/features"),
                client.get(P + "/billing/usage/summary?" + USAGE_QUERY),
                client.get(P + "/billing/usage/records?" + USAGE_QUERY),
                put(client, csrf, "/billing/models/qwen4-max", MODEL_BODY),
                put(client, csrf, "/billing/features/KB_RECOGNITION", FEATURE_BODY),
            ]
        for response in responses:
            assert response.status_code == 403, (name, response.text)
            assert response.json()["error"]["reason_code"] == "ROLE_FORBIDDEN"
        assert billing.calls == []


def test_model_save_forwards_actor_and_requires_idempotency_key():
    client, billing = build()
    with client:
        csrf = login(client, "platform")
        assert put(client, csrf, "/billing/models/qwen4-max", MODEL_BODY, key=None).status_code == 428
        assert billing.calls == []
        response = put(client, csrf, "/billing/models/qwen4-max", {**MODEL_BODY, "actor": "someone-else"})
        assert response.status_code == 422  # 页面不能自带 actor
        response = put(client, csrf, "/billing/models/qwen4-max", MODEL_BODY)
    assert response.status_code == 200, response.text
    [(method, path, _query, body)] = billing.calls
    assert (method, path) == ("PUT", "/v1/admin/models/qwen4-max")
    assert body["actor"] == "platform"
    assert body["tiers"] == TIERS
    assert body == {**MODEL_BODY, "actor": "platform"}


def test_feature_save_uses_iot_system():
    client, billing = build()
    with client:
        csrf = login(client, "platform")
        response = put(client, csrf, "/billing/features/KB_RECOGNITION", FEATURE_BODY)
    assert response.status_code == 200, response.text
    [(method, path, _query, body)] = billing.calls
    assert (method, path) == ("PUT", "/v1/admin/features/IOT/KB_RECOGNITION")
    assert body == {**FEATURE_BODY, "actor": "platform"}


def test_feature_save_rejects_nan_and_infinite_multiplier():
    client, billing = build()
    with client:
        csrf = login(client, "platform")
        headers = {"X-CSRF-Token": csrf, "Content-Type": "application/json"}
        responses = []
        for index, literal in enumerate(("NaN", "Infinity", "-Infinity")):
            raw = '{"name": "知识库拍照 AI 识别", "payer": "TENANT", "multiplier": ' + literal + "}"
            responses.append(client.put(
                P + "/billing/features/KB_RECOGNITION", content=raw.encode(),
                headers={**headers, "Idempotency-Key": f"nan-{index}"},
            ))
    for response in responses:
        assert response.status_code == 422, response.text
    assert billing.calls == []


def test_usage_summary_forwards_only_known_query():
    client, billing = build()
    with client:
        login(client, "platform")
        assert client.get(P + "/billing/usage/summary?" + USAGE_QUERY + "&evil=1").status_code == 422
        assert billing.calls == []
        response = client.get(P + "/billing/usage/summary?" + USAGE_QUERY)
        assert response.status_code == 200, response.text
        records = client.get(P + "/billing/usage/records?" + USAGE_QUERY + "&limit=50")
        assert records.status_code == 200, records.text
    (_m1, path1, query1, _b1), (_m2, path2, query2, _b2) = billing.calls
    assert path1 == "/v1/admin/usage/summary"
    assert query1 == {"from": "2026-12-01", "to": "2026-12-08", "feature": "KB_RECOGNITION"}
    assert path2 == "/v1/admin/usage/records"
    assert query2 == {**query1, "limit": "50"}


def test_unconfigured_returns_503():
    client, _billing = build(configured=False)
    with client:
        login(client, "platform")
        response = client.get(P + "/billing/models")
    assert response.status_code == 503
    assert response.json()["error"]["reason_code"] == "BILLING_UNAVAILABLE"


def test_billing_error_mapping():
    client, billing = build()
    with client:
        csrf = login(client, "platform")
        billing.fail = BillingError(422, "BILLING_REQUEST_INVALID")
        invalid = put(client, csrf, "/billing/models/qwen4-max", MODEL_BODY)
        billing.fail = BillingError(503, "BILLING_UNAVAILABLE")
        down = client.get(P + "/billing/features")
        billing.fail = BillingError(401, "BILLING_UNAUTHORIZED")
        unauthorized = client.get(P + "/billing/features")
    assert invalid.status_code == 422
    assert invalid.json()["error"]["reason_code"] == "BILLING_REQUEST_INVALID"
    for response in (down, unauthorized):
        assert response.status_code == 503
        assert response.json()["error"]["reason_code"] == "BILLING_UNAVAILABLE"


def test_route_permission_requires_backend_access():
    for method, path in (("GET", P + "/billing/models"), ("PUT", P + "/billing/features/KB_RECOGNITION")):
        assert route_permission(path, method).code == "surface.backend.access"


TOKEN_TEXT = "a" * 64


def _bad_billing_env(kind, tmp_path):
    token = tmp_path / "billing-admin.token"
    token.write_text(TOKEN_TEXT)
    token.chmod(0o600)
    loose = tmp_path / "loose.token"
    loose.write_text(TOKEN_TEXT)
    loose.chmod(0o644)
    short = tmp_path / "short.token"
    short.write_text("short")
    short.chmod(0o600)
    url = "http://127.0.0.1:8096"
    return {
        "url_only": {"HUAI_ADMIN_BILLING_URL": url},
        "token_only": {"HUAI_ADMIN_BILLING_TOKEN_FILE": str(token)},
        "bad_url": {"HUAI_ADMIN_BILLING_URL": "http://10.0.0.1:8096",
                    "HUAI_ADMIN_BILLING_TOKEN_FILE": str(token)},
        "missing_token_file": {"HUAI_ADMIN_BILLING_URL": url,
                               "HUAI_ADMIN_BILLING_TOKEN_FILE": str(tmp_path / "missing.token")},
        "loose_permissions": {"HUAI_ADMIN_BILLING_URL": url, "HUAI_ADMIN_BILLING_TOKEN_FILE": str(loose)},
        "invalid_token": {"HUAI_ADMIN_BILLING_URL": url, "HUAI_ADMIN_BILLING_TOKEN_FILE": str(short)},
    }[kind]


def test_production_billing_unset_is_unconfigured(monkeypatch):
    from huahai_iot_admin import production

    monkeypatch.delenv("HUAI_ADMIN_BILLING_URL", raising=False)
    monkeypatch.delenv("HUAI_ADMIN_BILLING_TOKEN_FILE", raising=False)
    assert production._billing_admin_client() is None


def test_production_billing_valid_config_builds_client(monkeypatch, tmp_path):
    from huahai_billing.client import BillingClient
    from huahai_iot_admin import production

    for key, value in _bad_billing_env("token_only", tmp_path).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("HUAI_ADMIN_BILLING_URL", "http://127.0.0.1:8096")
    assert isinstance(production._billing_admin_client(), BillingClient)


@pytest.mark.parametrize(
    "kind", ["url_only", "token_only", "bad_url", "missing_token_file", "loose_permissions", "invalid_token"]
)
def test_production_billing_misconfig_does_not_stop_8081(kind, monkeypatch, tmp_path, caplog):
    from huahai_iot_admin import production

    monkeypatch.delenv("HUAI_ADMIN_BILLING_URL", raising=False)
    monkeypatch.delenv("HUAI_ADMIN_BILLING_TOKEN_FILE", raising=False)
    for key, value in _bad_billing_env(kind, tmp_path).items():
        monkeypatch.setenv(key, value)
    with caplog.at_level(logging.ERROR, logger="huahai_iot_admin.production"):
        billing_client = production._billing_admin_client()
    assert billing_client is None
    assert "admin billing disabled" in caplog.text
    assert TOKEN_TEXT not in caplog.text and str(tmp_path) not in caplog.text
    client, _billing = build(configured=False)
    with client:
        login(client, "platform")  # 其余后台功能照常
        response = client.get(P + "/billing/models")
    assert response.status_code == 503
    assert response.json()["error"]["reason_code"] == "BILLING_UNAVAILABLE"


# ---- 第二期：AI 会员平台管理 ----

CATEGORY_BODY = {"name": "鱼塘", "unit_size": "1", "unit_measure": "MU", "monthly_price_fen": 1000,
                 "multiplier": 1, "enabled": True, "apply_now": True, "expected_version": 1}
OBJECT_BODY = {"category_code": "FISH", "area_value": "5.2", "area_unit": "MU", "reason": "现场核定",
               "expected_version": 0}


def test_membership_routes_are_platform_only():
    client, billing = build(units=UNITS)
    with client:
        csrf = login(client, "company")
        responses = [
            client.get(P + "/billing/settings"),
            put(client, csrf, "/billing/settings/ENFORCEMENT_MODE", {"value": "ENFORCE", "reason": "上线"}),
            put(client, csrf, "/billing/categories/FISH", CATEGORY_BODY),
            client.get(P + "/billing/tenants"),
            client.get(P + f"/billing/tenants/{ORG}/objects"),
            put(client, csrf, f"/billing/tenants/{ORG}/objects/{UNIT}", OBJECT_BODY),
            post(client, csrf, f"/billing/tenants/{ORG}/orders", {"kind": "OPEN", "cycle": "YEAR"}),
            post(client, csrf, f"/billing/orders/{ORDER}/confirm", {}),
            post(client, csrf, "/billing/grants", {"scope": "ALL_ACTIVE", "kind": "EXTEND_DAYS", "days": 7,
                                                   "campaign": "春节", "reason": "活动"}),
        ]
    for response in responses:
        assert response.status_code == 403, response.text
        assert response.json()["error"]["reason_code"] == "ROLE_FORBIDDEN"
    assert billing.calls == []


def test_setting_save_forwards_login_user_as_actor():
    client, billing = build()
    with client:
        csrf = login(client, "platform")
        body = {"value": "OBSERVE", "reason": "先观察一周"}
        assert put(client, csrf, "/billing/settings/ENFORCEMENT_MODE", {**body, "actor": "someone-else"}) \
            .status_code == 422
        assert put(client, csrf, "/billing/settings/ENFORCEMENT_MODE", body, key=None).status_code == 428
        response = put(client, csrf, "/billing/settings/ENFORCEMENT_MODE", body)
        category = put(client, csrf, "/billing/categories/FISH", CATEGORY_BODY, key="key-2")
    assert response.status_code == 200, response.text
    assert category.status_code == 200, category.text
    [(m1, p1, _q1, b1), (m2, p2, _q2, b2)] = billing.calls
    assert (m1, p1, b1) == ("PUT", "/v1/admin/settings/ENFORCEMENT_MODE", {**body, "actor": "platform"})
    assert (m2, p2, b2) == ("PUT", "/v1/admin/categories/FISH", {**CATEGORY_BODY, "actor": "platform"})


def test_order_confirm_requires_idempotency_key_and_maps_conflict():
    client, billing = build()
    with client:
        csrf = login(client, "platform")
        missing = post(client, csrf, f"/billing/orders/{ORDER}/confirm", {"paid_fen": 900}, key=None)
        assert billing.calls == []
        billing.fail = BillingError(409, "BILLING_NOT_VERIFIED")
        conflict = post(client, csrf, f"/billing/orders/{ORDER}/confirm", {"paid_fen": 900, "reason": "少付"})
        billing.fail = BillingError(404, "BILLING_NOT_FOUND")
        missing_order = post(client, csrf, f"/billing/orders/{ORDER}/cancel", {})
    assert missing.status_code == 428
    assert conflict.status_code == 409
    assert conflict.json()["error"]["reason_code"] == "BILLING_NOT_VERIFIED"
    assert missing_order.status_code == 404
    assert missing_order.json()["error"]["reason_code"] == "BILLING_NOT_FOUND"
    (_m, path, _q, body), (_m2, cancel_path, _q2, cancel_body) = billing.calls
    assert (path, body) == (f"/v1/admin/orders/{ORDER}/confirm",
                            {"paid_fen": 900, "reason": "少付", "actor": "platform"})
    assert (cancel_path, cancel_body) == (f"/v1/admin/orders/{ORDER}/cancel",
                                          {"actor": "platform", "actor_kind": "PLATFORM"})


def test_object_save_only_for_units_of_that_company():
    client, billing = build(units=UNITS)
    with client:
        csrf = login(client, "platform")
        foreign = put(client, csrf, f"/billing/tenants/{ORG}/objects/{KOI_UNIT}", OBJECT_BODY)
        assert billing.calls == []
        named = put(client, csrf, f"/billing/tenants/{ORG}/objects/{UNIT}",
                    {**OBJECT_BODY, "display_name": "页面改的名"})
        response = put(client, csrf, f"/billing/tenants/{ORG}/objects/{UNIT.upper()}", OBJECT_BODY)
    assert foreign.status_code == 404
    assert foreign.json()["error"]["reason_code"] == "BILLING_NOT_FOUND"
    assert named.status_code == 422
    assert response.status_code == 200, response.text
    [(method, path, _query, body)] = billing.calls
    assert (method, path) == ("PUT", f"/v1/admin/tenants/{ORG}/objects/{UNIT}")
    assert body == {**OBJECT_BODY, "display_name": "1号塘", "actor": "platform"}


def test_objects_merge_units_with_suggested_category():
    verified = {"object_id": UNIT, "status": "VERIFIED", "category_code": "FISH", "units": 6, "version": 1}
    gone = {**verified, "object_id": "deleted-pond", "units": 1}
    billing = FakeBilling({
        ("GET", f"/v1/admin/tenants/{ORG}/objects"): {"items": [verified, gone]},
        ("GET", f"/v1/admin/tenants/{KOI_ORG}/objects"): {"items": []},
    })
    client, _billing = build(billing, units=UNITS)
    with client:
        login(client, "platform")
        response = client.get(P + f"/billing/tenants/{ORG}/objects")
        koi = client.get(P + f"/billing/tenants/{KOI_ORG}/objects")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    by_unit = {item["unit_id"]: item for item in data["items"]}
    assert by_unit[UNIT]["billing"] == verified and by_unit[UNIT]["suggested_category"] == "FISH"
    assert by_unit["field-1"]["billing"] is None and by_unit["field-1"]["suggested_category"] is None
    assert data["unmatched"] == [gone]
    assert koi.json()["data"]["items"][0]["suggested_category"] == "KOI"


def test_tenants_list_adds_company_names_and_unverified_count():
    row = {"tenant_id": ORG, "status": "ACTIVE", "expires_at": None, "entitled_objects": 1,
           "verified_objects": 1, "percent": 10, "pending_orders": [], "unverified_hint": False}
    units = {**UNITS, ORG: [*UNITS[ORG], _unit("retired-pond", "判停用的塘")]}
    billing = FakeBilling({
        ("GET", "/v1/admin/tenants"): {"items": [row]},
        ("GET", f"/v1/admin/tenants/{ORG}/objects"): {"items": [
            {"object_id": UNIT, "status": "VERIFIED"}, {"object_id": "retired-pond", "status": "RETIRED"},
        ]},
    })
    client, _billing = build(billing, units=units)
    with client:
        login(client, "platform")
        response = client.get(P + "/billing/tenants")
    assert response.status_code == 200, response.text
    items = {item["tenant_id"]: item for item in response.json()["data"]["items"]}
    # 一号渔场：1 号塘已核定、判停用的塘已处理，东边地块没核定；鸡舍不算、停用塘不算
    assert items[ORG]["organization_name"] == "一号渔场"
    assert items[ORG]["unverified_count"] == 1 and items[ORG]["percent"] == 10
    # 锦鲤园收费服务还不认识：照样列出，状态 NONE，锦鲤池没核定
    assert items[KOI_ORG]["status"] == "NONE" and items[KOI_ORG]["unverified_count"] == 1
    assert items[KOI_ORG]["organization_name"] == "锦鲤园"


def test_platform_order_create_with_confirm_uses_stable_command_id():
    order = {"order_id": ORDER, "status": "PENDING"}
    billing = FakeBilling({
        ("POST", f"/v1/admin/tenants/{ORG}/orders"): order,
        ("POST", f"/v1/admin/orders/{ORDER}/confirm"): {**order, "status": "ACTIVE"},
    })
    client, _billing = build(billing)
    with client:
        csrf = login(client, "platform")
        body = {"kind": "OPEN", "cycle": "YEAR", "object_ids": [UNIT], "confirm": True}
        assert post(client, csrf, f"/billing/tenants/{ORG}/orders", body, key=None).status_code == 428
        first = post(client, csrf, f"/billing/tenants/{ORG}/orders", body, key="open-1")
        again = post(client, csrf, f"/billing/tenants/{ORG}/orders", body, key="open-1")
    assert first.status_code == 200, first.text
    assert first.json()["data"]["status"] == "ACTIVE"
    create1, confirm1, create2, _confirm2 = billing.calls
    assert create1[1] == f"/v1/admin/tenants/{ORG}/orders"
    assert create1[3]["actor"] == "platform" and create1[3]["actor_kind"] == "PLATFORM"
    assert "confirm" not in create1[3]
    assert create1[3]["command_id"] == create2[3]["command_id"]  # 重试同一个编号，收费服务只建一张
    assert confirm1[1:] == (f"/v1/admin/orders/{ORDER}/confirm", None, {"actor": "platform"})
    assert again.status_code == 200


def test_tenants_list_degrades_one_failing_company():
    def units(organization_id):
        if organization_id == KOI_ORG:
            raise RuntimeError("farm down")
        return UNITS[organization_id]

    client, _billing = build(FakeBilling({("GET", "/v1/admin/tenants"): {"items": []}}), units=units)
    with client:
        login(client, "platform")
        response = client.get(P + "/billing/tenants")
    assert response.status_code == 200, response.text
    items = {item["tenant_id"]: item for item in response.json()["data"]["items"]}
    assert items[ORG]["unverified_count"] == 2
    assert items[KOI_ORG]["unverified_count"] is None and items[KOI_ORG]["organization_name"] == "锦鲤园"


def test_order_create_without_order_id_is_guarded_503():
    billing = FakeBilling({("POST", f"/v1/admin/tenants/{ORG}/orders"): {"status": "PENDING"}})
    client, _billing = build(billing)
    with client:
        csrf = login(client, "platform")
        response = post(client, csrf, f"/billing/tenants/{ORG}/orders",
                        {"kind": "OPEN", "cycle": "MONTH", "confirm": True})
    assert response.status_code == 503
    assert response.json()["error"]["reason_code"] == "BILLING_UNAVAILABLE"
    assert [path for _m, path, _q, _b in billing.calls] == [f"/v1/admin/tenants/{ORG}/orders"]
