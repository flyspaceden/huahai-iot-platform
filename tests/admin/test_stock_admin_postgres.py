"""进出库后台接口 × 迁移 151 的真库对接（写法照 test_crop_admin_postgres.py，整条用例结束回滚）。

全程经 HTTP 走“建型号 → 传单据 → 进货 → 出库 → 作废”，核对返回形状、文件字节和错误码对应。"""

import base64
import re

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_crop_admin_postgres import TxRepository
from test_device_stock_151_postgres import company
from test_insurers_070_postgres import DSN_FILE, _admin_user

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.models import AdminUser, SystemRole
from huahai_iot_admin.security import hash_admin_password
from huahai_iot_admin.stock_admin import _ERRORS

ORIGIN = "https://stock-admin.test"
S = "/api/iot/admin/v1/stock"
PASSWORD = "local-test-stock-admin-password"
JPEG = b"\xff\xd8\xff\xe0" + bytes(range(256)) * 40

pytestmark = pytest.mark.skipif(not DSN_FILE.exists(), reason="未起本机专用测试库")

# 计划“接口约定”里的类型：普通值写类型，列表写 [元素]，对象写字典；TEXT 是 string|null
TEXT = (str, type(None))
MODEL = {"model_id": str, "kind": str, "name": str, "manufacturer": str, "unit": str, "status": str,
         "version": int, "in_stock": str, "shipped": str, "damaged": int}
HOLDER = {"organization_id": TEXT, "customer_id": TEXT, "name": str}
DEVICE = {"device_code": str, "model_id": str, "model_name": str, "kind": str, "factory_serial": TEXT,
          "state": str, "state_reason": TEXT, "holder": HOLDER, "version": int}
DETAIL = {
    **DEVICE,
    "receipt": {"receipt_id": str, "receipt_no": str, "received_on": str, "supplier": TEXT,
                "unit_price": TEXT},
    "shipment": {"shipment_id": str, "shipment_no": str, "shipped_on": str, "method": str,
                 "unit_price": TEXT},
    "history": [{"at": str, "actor_name": TEXT, "action": str, "reason": TEXT,
                 "before": (dict, type(None)), "after": (dict, type(None))}],
}
ROW = {"contract_no": TEXT, "status": str, "version": int, "summary": [{"model_name": str, "quantity": str}],
       "lines_total": TEXT, "total_complete": bool, "total_amount": TEXT}
FULL = {"note": TEXT, "document_id": TEXT, "void_reason": TEXT, "can_void": bool,
        "void_blockers": list}
LINE = {"line_id": str, "model_id": str, "model_name": str, "kind": str, "quantity": str, "unit_price": TEXT}
RECEIPT_ROW = {**ROW, "receipt_id": str, "receipt_no": str, "received_on": str, "supplier": TEXT}
RECEIPT = {**RECEIPT_ROW, **FULL, "lines": [{**LINE, "device_codes": list, "serials": list}]}
SHIPMENT_ROW = {**ROW, "shipment_id": str, "shipment_no": str, "shipped_on": str, "holder": HOLDER,
                "method": str}
SHIPMENT = {**SHIPMENT_ROW, **FULL, "lines": [{**LINE, "device_code": TEXT, "replaces_code": TEXT}]}
CUSTOMER = {"customer_id": str, "name": str, "phone": TEXT, "organization_id": TEXT,
            "organization_name": TEXT, "device_count": int, "version": int}
DOC = {"document_id": str, "purpose": str, "state": str, "error_code": TEXT, "version": int,
       "created_at": str, "created_by_name": TEXT,
       "files": [{"file_no": int, "content_type": str, "byte_size": int}]}
DOC_DETAIL = {
    **DOC, "recognized": (dict, type(None)),
    "used_by": [{"no": str, "id": str, "status": str, "lines": [{"model_id": str, "quantity": str}]}],
    "duplicates": [{"reason": str, "no": str, "id": str, "on": str}],
}


def shaped(value, shape, where="data"):
    """键一个不多一个不少，类型对得上；列表至少有一项才算核对过。"""
    if isinstance(shape, dict):
        assert isinstance(value, dict) and set(value) == set(shape), (where, value)
        for key, inner in shape.items():
            shaped(value[key], inner, f"{where}.{key}")
    elif isinstance(shape, list):
        assert isinstance(value, list) and value, where
        for item in value:
            shaped(item, shape[0], where + "[]")
    else:
        kinds = shape if isinstance(shape, tuple) else (shape,)
        assert type(value) in kinds, (where, value)
    return value


class Api:
    def __init__(self, client):
        self.client, self.count = client, 0

    def get(self, path, shape):
        response = self.client.get(S + path)
        assert response.status_code == 200, response.text
        return shaped(response.json()["data"], shape)

    def send(self, method, path, body, key=None):
        self.count += 1
        return self.client.request(method, S + path, json=body,
                                   headers={"Idempotency-Key": key or f"key-{self.count}"})

    def ok(self, method, path, body, shape, status=200, key=None):
        response = self.send(method, path, body, key)
        assert response.status_code == status, response.text
        return shaped(response.json()["data"], shape)

    def refused(self, method, path, body, code):
        response = self.send(method, path, body)
        error = response.json()["error"]
        assert (response.status_code, error["message"]) == _ERRORS[code] and error["reason_code"] == code


@pytest.fixture
def api(monkeypatch):
    monkeypatch.delenv("HUAI_STOCK_RECOGNITION_ENABLED", raising=False)
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        try:
            person = _admin_user(c, "进出库对接平台超管", platform=True)
            user = AdminUser("platform", "platform", "平台超管", hash_admin_password(PASSWORD),
                             frozenset({SystemRole.PLATFORM_SUPER_ADMIN}))
            app = create_admin_app(
                repository=TxRepository(c, *person, users=[user]),
                settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False),
            )
            with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
                login = client.post("/api/iot/admin/v1/auth/login",
                                    json={"login_name": "platform", "password": PASSWORD})
                assert login.status_code == 200, login.text
                client.headers["X-CSRF-Token"] = login.json()["data"]["csrf_token"]
                yield Api(client), c
        finally:
            c.rollback()


def test_model_receipt_shipment_void_over_http(api):
    http, c = api
    org = company(c, "示例公司")

    def model(kind, unit):
        body = {"kind": kind, "name": f"对接{kind}", "manufacturer": "供应商甲", "unit": unit}
        return http.ok("POST", "/models", body, MODEL, 201)["model_id"]

    box, wire = model("BOX", "台"), model("PART", "米")
    same = {"kind": "BOX", "name": "对接BOX", "manufacturer": "供应商甲", "unit": "台"}
    http.refused("POST", "/models", same, "STOCK_MODEL_TAKEN")

    # 单据：传上去、取回来字节一致；识别关着直接到 READY
    doc = http.ok("POST", "/documents", {"purpose": "RECEIPT"}, {**DOC, "files": list}, 201)
    path = f"/documents/{doc['document_id']}"
    file = {"file_no": 1, "content_type": "image/jpeg", "content_base64": base64.b64encode(JPEG).decode()}
    doc = http.ok("POST", path + "/files", file, DOC)
    got = http.client.get(S + path + "/files/1")
    assert (got.status_code, got.content, got.headers["content-type"]) == (200, JPEG, "image/jpeg")
    http.refused("POST", path + "/submit", {"expected_version": 99}, "VERSION_CONFLICT")
    assert http.ok("POST", path + "/submit", {"expected_version": doc["version"]}, DOC)["state"] == "READY"
    http.get("/documents?purpose=RECEIPT", {"items": [{**DOC, "party_name": TEXT}]})

    # 进货；同一个 Idempotency-Key 重发不多一张单
    body = {
        "received_on": "2091-12-14", "supplier": "供应商甲", "contract_no": None, "total_amount": None,
        "note": "", "document_id": doc["document_id"],
        "lines": [{"model_id": box, "quantity": "2", "unit_price": "300.00", "serials": ["SN-1"]},
                  {"model_id": wire, "quantity": "10.5", "unit_price": None}],
        "aliases": [{"text": "对接盒子", "model_id": box},
                    {"text": "对接套装", "bundle": [{"model_id": box, "quantity": "1"}]}],
    }
    made = http.ok("POST", "/receipts", body, RECEIPT, 201, key="receipt")
    assert http.ok("POST", "/receipts", body, RECEIPT, 201, key="receipt") == made
    assert [line["unit_price"] for line in made["lines"]] == ["300.00", None] and made["note"] is None
    receipt = f"/receipts/{made['receipt_id']}"
    assert http.get(receipt, RECEIPT) == made
    assert made["lines"][0]["serials"] == ["SN-1"]
    http.get("/receipts?limit=1", {"items": [RECEIPT_ROW], "next": TEXT})
    first, second = made["lines"][0]["device_codes"]
    detail = http.get(path, {**DOC_DETAIL, "duplicates": list})
    assert detail["state"] == "USED" and detail["used_by"][0]["id"] == made["receipt_id"]

    listed = http.client.get(S + "/models").json()["data"]
    assert set(listed) == {"items", "aliases", "recognition_enabled"}
    assert listed["recognition_enabled"] is False
    stock = {m["model_id"]: shaped(m, MODEL)["in_stock"] for m in listed["items"]}
    assert (stock[box], stock[wire]) == ("2", "10.5")
    aliases = {a["text"]: a for a in listed["aliases"]}
    assert [aliases[a["text"]] for a in body["aliases"]] == body["aliases"]

    # 出库给新零售客户，再关联公司
    out = {
        "recipient": {"customer": {"name": "客户甲", "phone": "13800000000"}}, "method": "RETAIL",
        "contract_no": None, "shipped_on": "2091-12-15", "total_amount": "500.00", "note": None,
        "document_id": None,
        "lines": [{"device_code": first, "unit_price": "500"}, {"model_id": wire, "quantity": "0.5",
                                                                "unit_price": None}],
    }
    shipped = http.ok("POST", "/shipments", out, SHIPMENT, 201)
    shipment = f"/shipments/{shipped['shipment_id']}"
    assert http.get(shipment, SHIPMENT) == shipped
    http.get("/shipments", {"items": [SHIPMENT_ROW], "next": TEXT})
    http.refused("POST", "/shipments", out, "STOCK_DEVICE_TAKEN")
    http.refused("POST", "/shipments", {**out, "method": "CONTRACT"}, "STOCK_CONTRACT_REQUIRED")
    http.refused("POST", receipt + "/void", {"reason": "录错", "expected_version": 1}, "STOCK_RECEIPT_IN_USE")
    customer = f"/customers/{shipped['holder']['customer_id']}"
    linked = http.ok("PATCH", customer, {"organization_id": org, "expected_version": 1}, CUSTOMER)
    assert (linked["organization_id"], linked["device_count"]) == (org, 1)
    http.get("/customers", {"items": [CUSTOMER]})
    page = http.get(f"/devices?organization_id={org}&q={first}&limit=1", {"items": [DEVICE], "next": TEXT})
    assert [d["device_code"] for d in page["items"]] == [first]
    http.get(f"/devices/{first}", DETAIL)

    # 作废出库 → 设备回库 → 作废进货
    version = http.get(shipment, SHIPMENT)["version"]
    gone = http.ok("POST", shipment + "/void", {"reason": "开错", "expected_version": version}, SHIPMENT)
    assert (gone["status"], gone["void_reason"]) == ("VOID", "开错")
    back = http.get(f"/devices/{first}", {**DETAIL, "holder": type(None), "shipment": type(None)})
    assert back["state"] == "IN_STOCK"
    gone = http.ok("POST", receipt + "/void", {"reason": "录错", "expected_version": 1}, RECEIPT)
    assert gone["status"] == "VOID"
    assert http.client.get(S + f"/devices/{second}").json()["data"]["state"] == "VOID"

    missing = http.client.get(S + "/receipts/" + org)
    assert missing.status_code == 404
    assert missing.json()["error"]["message"] == _ERRORS["RESOURCE_NOT_FOUND"][1]


def test_every_database_reason_has_status_and_copy(api):
    """进出库函数和它们共用的四个函数里写的每个原因，接口都有对应的状态码和中文。"""
    _http, c = api
    rows = c.execute(
        "SELECT p.oid::regproc::text, pg_get_functiondef(p.oid) FROM pg_proc p "
        "JOIN pg_namespace n ON n.oid=p.pronamespace WHERE p.prokind='f' AND ("
        "n.nspname='stock' AND p.proname NOT LIKE 'recognition%%' OR n.nspname='admin_rpc' AND (p.proname "
        "LIKE 'stock\\_%%' OR p.proname=ANY(%s)))",
        (["role_settings_actor", "insurer_command_key", "begin_idempotent_write",
          "finish_idempotent_write"],),
    ).fetchall()
    reasons = {code for _name, text in rows for code in re.findall(r"HUAI_REASON:([A-Z0-9_]+)", text)}
    assert "STOCK_DEVICE_TAKEN" in reasons and "IDEMPOTENCY_KEY_REUSED" in reasons
    assert reasons <= set(_ERRORS), reasons - set(_ERRORS)
