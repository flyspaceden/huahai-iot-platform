"""设备进出库接口（只测主流程与权限）。

内存仓库 + 假存储：只平台超管、Idempotency-Key、请求体先校验再进库、错误码、文件类型和大小、识别开关。
业务规则由迁移 151 的数据库测试覆盖。"""

import base64
import json
import re
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import AdminUser, SystemRole
from huahai_iot_admin.permission_routes import route_permission
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_admin.security import hash_admin_password
from huahai_iot_admin.stock_admin import _ERRORS, _READS, _WRITES, MAX_FILE_BYTES, PostgresStockStore

ORIGIN = "https://stock-admin.test"
P = "/api/iot/admin/v1"
S = "/stock"
PASSWORD = "local-test-stock-admin-password"
ORG = "11111111-2222-4333-8444-555555555555"
ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
CODE = "B2612-0001"
JPEG = b"\xff\xd8\xff\xe0" + b"j" * 64
ROUTE_MAP = Path(__file__).resolve().parents[2] / "deploy" / "nginx-admin-route-map.conf.example"

RECEIPT = {
    "received_on": "2026-12-21", "supplier": "供应商甲", "contract_no": None, "total_amount": None,
    "note": None, "document_id": None,
    "lines": [{"model_id": ID, "quantity": "2", "unit_price": None, "serials": ["SN-1"]},
              {"model_id": ID, "quantity": "1.5", "unit_price": "0.00"}],
    "aliases": [{"text": "监测设备", "bundle": [{"model_id": ID, "quantity": "1"}]}],
}
SHIPMENT = {
    "recipient": {"customer": {"name": "示例公司", "phone": "13800000000"}}, "method": "RETAIL",
    "contract_no": None, "shipped_on": "2026-12-21", "total_amount": "300.00",
    "note": None, "document_id": None,
    "lines": [{"device_code": CODE, "unit_price": "300.00"},
              {"model_id": ID, "quantity": "3", "unit_price": None}],
}
FILE = {"file_no": 1, "content_type": "image/jpeg", "content_base64": base64.b64encode(JPEG).decode()}
V = {"expected_version": 1}
READS = [
    "/models", "/devices", f"/devices/{CODE}", "/receipts", f"/receipts/{ID}", "/shipments",
    f"/shipments/{ID}", "/customers", "/documents?purpose=RECEIPT", f"/documents/{ID}",
    f"/documents/{ID}/files/1",
]
WRITES = [
    ("POST", "/models", {"kind": "BOX", "name": "盒子", "manufacturer": "厂家甲", "unit": "台"}, 201),
    ("PATCH", f"/models/{ID}", {**V, "status": "DISABLED"}, 200),
    ("POST", f"/models/{ID}/adjustments", {"delta": "-1.5", "reason": "盘点"}, 200),
    ("PATCH", f"/devices/{CODE}", {**V, "factory_serial": None}, 200),
    ("POST", f"/devices/{CODE}/state", {**V, "action": "DAMAGE", "reason": "摔坏"}, 200),
    ("POST", "/receipts", RECEIPT, 201),
    ("PATCH", f"/receipts/{ID}", {**V, "supplier": None}, 200),
    ("POST", f"/receipts/{ID}/void", {**V, "reason": "录错"}, 200),
    ("POST", "/shipments", SHIPMENT, 201),
    ("PATCH", f"/shipments/{ID}", {**V, "document_id": ID}, 200),
    ("POST", f"/shipments/{ID}/void", {**V, "reason": "录错"}, 200),
    ("POST", "/customers", {"name": "客户甲", "phone": None}, 201),
    ("PATCH", f"/customers/{ID}", {**V, "organization_id": ORG}, 200),
    ("POST", "/documents", {"purpose": "RECEIPT"}, 201),
    ("POST", f"/documents/{ID}/files", FILE, 200),
    ("POST", f"/documents/{ID}/submit", V, 200),
    ("POST", f"/documents/{ID}/retry", V, 200),
    ("POST", f"/documents/{ID}/discard", V, 200),
]


class FakeRepo(InMemoryAdminRepository):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.calls = []
        self.fail_with = None

    def stock_call(self, name, *args):
        self.calls.append((name, args))
        if self.fail_with:
            raise MetadataRepositoryError(409, self.fail_with, "db detail")
        if name == "stock_document_file":
            return {"content_type": "image/jpeg", "content_base64": FILE["content_base64"]}
        return {"items": [], "aliases": []}


@pytest.fixture
def build(monkeypatch):
    def make(role="platform", recognition="true"):
        monkeypatch.setenv("HUAI_STOCK_RECOGNITION_ENABLED", recognition)
        password_hash = hash_admin_password(PASSWORD)
        repo = FakeRepo(users=[
            AdminUser("platform", "platform", "平台超管", password_hash,
                      frozenset({SystemRole.PLATFORM_SUPER_ADMIN})),
            AdminUser("company", "company", "公司管理员", password_hash,
                      frozenset({SystemRole.ORG_ADMIN}), organization_scopes=frozenset({ORG})),
        ])
        app = create_admin_app(repository=repo, settings=AdminSettings(
            allowed_origins=frozenset({ORIGIN}), require_login_mfa=False))
        client = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
        response = client.post(P + "/auth/login", json={"login_name": role, "password": PASSWORD})
        assert response.status_code == 200, response.text
        client.headers["X-CSRF-Token"] = response.json()["data"]["csrf_token"]
        return client, repo

    return make


def send(client, method, path, body=None, key="key-1"):
    return client.request(method, P + S + path, json=body, headers={"Idempotency-Key": key} if key else {})


def reason(response, status):
    assert response.status_code == status, response.text
    return response.json()["error"]["reason_code"]


def test_every_route_is_platform_only(build):
    client, repo = build("company")
    for path in READS:
        assert reason(client.get(P + S + path), 403) == "ROLE_FORBIDDEN"
    for method, path, body, _status in WRITES:
        assert reason(send(client, method, path, body), 403) == "ROLE_FORBIDDEN"
    assert repo.calls == []


def test_every_route_reaches_its_database_function(build):
    client, repo = build()
    for path in READS:
        assert client.get(P + S + path).status_code == 200, path
    for method, path, body, status in WRITES:
        response = send(client, method, path, body)
        assert response.status_code == status, (path, response.text)
    assert [name for name, _args in repo.calls] == [*_READS, *_WRITES]
    for name, args in repo.calls:
        assert len(args) == len({**_READS, **_WRITES}[name]), name
    calls = dict(repo.calls)
    # 没填的单价交给数据库的是 null，填了 0 的是 0
    lines = calls["stock_purchase_create"][0]["lines"]
    assert [line["unit_price"] for line in lines] == [None, "0.00"]
    assert calls["stock_purchase_create"][0]["aliases"] == RECEIPT["aliases"]
    assert calls["stock_shipment_create"][0] == SHIPMENT
    assert calls["stock_purchase_update"][1] == {"supplier": None}
    assert calls["stock_document_file_add"][:4] == (ID, 1, "image/jpeg", JPEG)
    assert calls["stock_document_submit"][1] is True


def test_routes_match_permission_and_nginx_lists(build):
    client, _repo = build()
    routes = {
        (method.upper(), path)
        for path, operations in client.app.openapi()["paths"].items() if path.startswith(P + S + "/")
        for method in operations
    }
    assert len(routes) == len(READS) + len(WRITES)
    assert all(route_permission(path, method).code == "surface.backend.access" for method, path in routes)
    listed = re.findall(r'"~\^([A-Z]+:/api/iot/admin/v1/stock/\S+)\$" 1;', ROUTE_MAP.read_text())
    assert sorted(listed) == sorted(
        f"{method}:" + re.sub(r"\{[^}]+\}", "[A-Za-z0-9_.:-]{1,128}", path) for method, path in routes)


def test_writes_require_idempotency_key_and_reuse_the_command_id(build):
    client, repo = build()
    for method, path, body, _status in WRITES:
        assert reason(send(client, method, path, body, key=None), 428) == "IDEMPOTENCY_KEY_REQUIRED"
    assert repo.calls == []
    for key in ("same", "same", "other"):
        send(client, "POST", "/receipts", RECEIPT, key=key)
    first, again, other = (args[-1]["command_id"] for _name, args in repo.calls)
    assert uuid.UUID(first) and first == again != other


@pytest.mark.parametrize("code", sorted(_ERRORS))
def test_database_reasons_map_to_chinese_copy(build, code):
    client, repo = build()
    repo.fail_with = code
    response = send(client, "POST", "/shipments", SHIPMENT)
    status, message = _ERRORS[code]
    assert reason(response, status) == code
    assert response.json()["error"]["message"] == message


def test_bad_bodies_and_ids_never_reach_the_database(build):
    client, repo = build()
    line = {"model_id": ID, "quantity": "1", "unit_price": None}
    for body in (
        {**RECEIPT, "extra": 1},
        {**RECEIPT, "received_on": "2026-02-30"},
        {**RECEIPT, "total_amount": "-1.00"},
        {**RECEIPT, "total_amount": "1.005"},
        {**RECEIPT, "total_amount": 300},
        {**RECEIPT, "lines": []},
        {**RECEIPT, "lines": [line] * 51},
        *({**RECEIPT, "lines": [{**line, "quantity": bad}]} for bad in ("0", "0.00", "-1", "1.234", "NaN")),
    ):
        assert reason(send(client, "POST", "/receipts", body), 422) == "REQUEST_INVALID", body
    both = {"organization_id": ORG, "customer_id": ID}
    assert send(client, "POST", "/shipments", {**SHIPMENT, "recipient": both}).status_code == 422
    assert reason(send(client, "PATCH", f"/receipts/{ID}", V), 422) == "VALIDATION_FAILED"
    assert client.get(P + S + "/devices?limit=501").status_code == 422
    for path in ("/receipts/x", "/shipments/x", "/devices/x", "/documents/x", f"/documents/{ID}/files/11"):
        assert reason(client.get(P + S + path), 404) == "RESOURCE_NOT_FOUND"
    assert repo.calls == []


def test_file_type_and_size_are_checked(build):
    client, repo = build()

    def upload(content, content_type="image/jpeg", file_no=1):
        encoded = base64.b64encode(content).decode()
        return send(client, "POST", f"/documents/{ID}/files",
                    {"file_no": file_no, "content_type": content_type, "content_base64": encoded})

    assert reason(upload(JPEG, "image/png"), 422) == "STOCK_DOCUMENT_TYPE"
    assert reason(upload(b"GIF89a", "image/gif"), 422) == "STOCK_DOCUMENT_TYPE"
    assert reason(upload(JPEG, file_no=11), 422) == "STOCK_DOCUMENT_LIMIT"
    assert reason(upload(JPEG.ljust(MAX_FILE_BYTES + 1, b"j")), 422) == "STOCK_DOCUMENT_LIMIT"
    assert repo.calls == []
    assert upload(JPEG.ljust(MAX_FILE_BYTES, b"j")).status_code == 200
    assert upload(b"%PDF-1.7\n", "application/pdf").status_code == 200


def test_file_bytes_are_returned_inline_without_cache(build):
    client, _repo = build()
    response = client.get(P + S + f"/documents/{ID}/files/1")
    assert response.content == JPEG
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-disposition"] == "inline"


def test_recognition_switch(build):
    client, repo = build(recognition="false")
    assert client.get(P + S + "/models").json()["data"]["recognition_enabled"] is False
    assert send(client, "POST", f"/documents/{ID}/submit", V).status_code == 200
    assert repo.calls[-1][1][1] is False
    assert reason(send(client, "POST", f"/documents/{ID}/retry", V), 409) == "STOCK_RECOGNITION_OFF"
    assert repo.calls[-1][0] == "stock_document_submit"
    client, _repo = build(recognition="true")
    assert client.get(P + S + "/models").json()["data"]["recognition_enabled"] is True


def test_phone_and_file_stay_out_of_audit(build):
    client, repo = build()
    send(client, "POST", "/shipments", SHIPMENT)
    send(client, "POST", f"/documents/{ID}/files", FILE)
    for _name, args in repo.calls:
        text = json.dumps(args[-1], ensure_ascii=False)
        assert "13800000000" not in text and FILE["content_base64"] not in text


def test_postgres_store_retries_only_rolled_back_writes():
    class Conflict(Exception):
        sqlstate = "40001"

    class Repo:
        statements = []

        def _protected_rpc(self, action, statement, params, *, write):
            self.statements.append(statement)
            if len(self.statements) == 1:
                raise MetadataRepositoryError(409, "SERIALIZATION_CONFLICT", "db") from Conflict()
            raise MetadataRepositoryError(409, "STOCK_DEVICE_TAKEN", "db")

    with pytest.raises(MetadataRepositoryError) as caught:
        PostgresStockStore(Repo()).stock_call("stock_shipment_create", SHIPMENT, {})
    assert caught.value.reason_code == "STOCK_DEVICE_TAKEN"
    assert Repo.statements == ["SELECT admin_rpc.stock_shipment_create(%s::jsonb,%s::jsonb)"] * 2
