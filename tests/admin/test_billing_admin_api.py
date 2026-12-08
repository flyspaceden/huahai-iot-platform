"""AI 用量与模型成本接口（8081 转发收费服务，只测主流程与权限）。

内存仓库 + 假收费客户端：谁能访问、Idempotency-Key、actor 由后台填、查询参数白名单、错误映射。
收费服务本身由它自己的测试覆盖。"""

import logging

import pytest
from fastapi.testclient import TestClient

from huahai_billing.client import BillingError
from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.models import AdminUser, SystemRole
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


class FakeBilling:
    def __init__(self):
        self.calls = []
        self.fail = None

    def admin(self, method, path, *, query=None, body=None):
        self.calls.append((method, path, query, body))
        if self.fail is not None:
            raise self.fail
        return MODELS


def build(billing=None, *, configured=True):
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
    app = create_admin_app(
        repository=InMemoryAdminRepository(users=users),
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False),
        billing_client=billing if configured else None,
    )
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}), billing


def login(client, name):
    response = client.post(P + "/auth/login", json={"login_name": name, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return response.json()["data"]["csrf_token"]


def put(client, csrf, path, body, key="key-1"):
    headers = {"X-CSRF-Token": csrf}
    if key:
        headers["Idempotency-Key"] = key
    return client.put(P + path, json=body, headers=headers)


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
