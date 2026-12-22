"""迁移 151（设备进出库）真库测试：以真实平台超管会话、huahai_admin_login 角色调 admin_rpc.stock_*。

除“两个连接同时出同一台”要提交数据（结束时按编号清掉）外，每条用例都在一个事务里，结束回滚。"""
# ruff: noqa: E501

import base64
import hashlib
import sys
import threading
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "farm"))
from test_insurers_070_postgres import DSN_FILE, _act_as, _admin_user, _strip  # noqa: E402

NEXT = Path(__file__).resolve().parents[2] / "sql/baseline/next"
UP = NEXT / "151_device_stock.sql"
DOWN = NEXT / "rollback/151_device_stock_down.sql"
RECOGNITION = {"recognition_claim", "recognition_file", "recognition_finish"}

pytestmark = pytest.mark.skipif(not DSN_FILE.exists(), reason="未起本机专用测试库")


class Stock:
    """一个连接上的后台操作人；call 出错时只退回这一次调用。"""

    def __init__(self, c, user, session):
        self.c, self.user, self.session = c, user, session

    def call(self, name, *args, key=None, write=True):
        args = [Jsonb(a) if isinstance(a, dict) else a for a in args]
        if write:
            args.append(Jsonb({"command_id": key or str(uuid4())}))
        marks = ",".join(["%s"] * len(args))
        try:
            with self.c.transaction():
                _act_as(self.c, self.user, self.session)
                value = self.c.execute(f"SELECT admin_rpc.stock_{name}({marks})", args).fetchone()[0]
                self.c.execute("RESET ROLE")
                return value
        except psycopg.Error:
            if self.c.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
                self.c.execute("RESET ROLE")
            raise

    def read(self, name, *args):
        return self.call(name, *args, write=False)

    def refused(self, reason, name, *args, **kwargs):
        with pytest.raises(psycopg.Error, match=f"HUAI_REASON:{reason}\\b"):
            self.call(name, *args, **kwargs)

    def model(self, kind, name=None):
        body = {"kind": kind, "name": name or f"{kind}-{uuid4().hex[:8]}", "manufacturer": "供应商甲", "unit": "台"}
        return self.call("model_create", body)["model_id"]

    def in_stock(self, model):
        return next(m["in_stock"] for m in self.read("models")["items"] if m["model_id"] == model)

    def receive(self, *lines, **extra):
        return self.call("purchase_create", receipt(*lines, **extra))

    def ship(self, recipient, *lines, **extra):
        return self.call("shipment_create", shipment(recipient, *lines, **extra))


def receipt(*lines, **extra):
    return {"received_on": "2091-12-14", "supplier": "供应商甲", "contract_no": None, "total_amount": None,
            "note": None, "document_id": None,
            "lines": [{"model_id": m, "quantity": q, "unit_price": p} for m, q, p in lines], **extra}


def shipment(recipient, *lines, **extra):
    return {"recipient": recipient, "method": "RETAIL", "contract_no": None, "shipped_on": "2091-12-15",
            "total_amount": None, "note": None, "document_id": None, "lines": list(lines), **extra}


def device(code, price=None, **extra):
    return {"device_code": code, "unit_price": price, **extra}


def company(c, name):
    org = c.execute("INSERT INTO iot.organizations(name) VALUES(%s) RETURNING organization_id::text",
                    (name + uuid4().hex[:6],)).fetchone()[0]
    c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
    return org


@pytest.fixture
def db():
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        try:
            yield c
        finally:
            c.rollback()


@pytest.fixture
def s(db):
    return Stock(db, *_admin_user(db, "进出库平台超管", platform=True))


def test_receive_replay_and_blank_price(s):
    """验收 1；没填的单价和 0 元分开。"""
    box, probe, wire = s.model("BOX"), s.model("PROBE"), s.model("PART")
    body = receipt((box, "2", "300.00"), (probe, "3", None), (wire, "100", "0"))
    body["lines"][0]["serials"] = ["SN-1"]
    key = str(uuid4())
    made = s.call("purchase_create", body, key=key)
    assert s.call("purchase_create", body, key=key) == made
    s.refused("IDEMPOTENCY_KEY_REUSED", "purchase_create", {**body, "note": "改了"}, key=key)

    assert made["receipt_no"] == "JH-20911214-01"
    codes = [line["device_codes"] for line in made["lines"]]
    assert codes == [["B9112-0001", "B9112-0002"], ["T9112-0001", "T9112-0002", "T9112-0003"], []]
    assert [line["unit_price"] for line in made["lines"]] == ["300.00", None, "0.00"]
    assert (made["lines_total"], made["total_complete"], made["total_amount"]) == ("600.00", False, None)
    assert (s.in_stock(box), s.in_stock(probe), s.in_stock(wire)) == ("2", "3", "100")
    assert s.read("device", "B9112-0001")["factory_serial"] == "SN-1"
    blank = s.receive((probe, "1", None))
    assert (blank["receipt_no"], blank["lines_total"]) == ("JH-20911214-02", None)
    assert blank["lines"][0]["device_codes"] == ["T9112-0004"]

    # 补单价；配件盘点
    line = made["lines"][1]["line_id"]
    patched = s.call("purchase_update", made["receipt_id"], {"lines": [{"line_id": line, "unit_price": "10"}]}, 1)
    assert (patched["lines_total"], patched["total_complete"], patched["version"]) == ("630.00", True, 2)
    assert s.call("part_adjust", wire, "-0.5", "盘点")["in_stock"] == "99.5"
    s.refused("STOCK_PART_SHORT", "part_adjust", wire, "-100", "盘点")
    s.refused("VALIDATION_FAILED", "part_adjust", box, "1", "盘点")


def test_ship_then_taken_and_parts(s, db):
    """验收 2（前半）。"""
    box, wire = s.model("BOX"), s.model("PART")
    made = s.receive((box, "2", None), (wire, "100", None))
    first, second = made["lines"][0]["device_codes"]
    a, b = company(db, "示例公司甲"), company(db, "示例公司乙")
    part = {"model_id": wire, "quantity": "60.5", "unit_price": "2.00"}
    out = s.ship({"organization_id": a}, device(first, "500"), part)
    assert out["holder"]["organization_id"] == a and out["lines_total"] == "621.00"
    assert (s.in_stock(box), s.in_stock(wire)) == ("1", "39.5")
    s.refused("STOCK_DEVICE_TAKEN", "shipment_create", shipment({"organization_id": b}, device(second), device(first)))
    s.refused("STOCK_DEVICE_TAKEN", "shipment_create", shipment({"organization_id": b}, device(second), device(second)))
    s.refused("STOCK_PART_SHORT", "shipment_create", shipment({"organization_id": b}, device(second), part))
    assert s.read("device", second)["state"] == "IN_STOCK"
    s.refused("STOCK_CONTRACT_REQUIRED", "shipment_create",
              shipment({"organization_id": b}, device(second), method="CONTRACT"))
    s.refused("STOCK_RECEIPT_IN_USE", "purchase_void", made["receipt_id"], "录错", 1)

    listed = s.read("devices", {"organization_id": a})["items"]
    assert [d["device_code"] for d in listed] == [first] and listed[0]["holder"]["organization_id"] == a


def test_two_connections_ship_same_device():
    """验收 2（后半）：两人同时出同一台，只有一张单成功。"""
    dsn = DSN_FILE.read_text().strip()
    with psycopg.connect(dsn) as c:
        person = _admin_user(c, "并发平台超管", platform=True)
        # 会话要提交，换掉固定的令牌，免得和别的用例撞
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("UPDATE iam.admin_sessions SET token_hash=%s WHERE session_id=%s",
                  (hashlib.sha256(uuid4().bytes).hexdigest(), person[1]))
        c.execute("SET LOCAL session_replication_role=origin")
        s = Stock(c, *person)
        org, model = company(c, "并发公司"), s.model("BOX")
        # 用别的用例不会用到的月份，清理时按它删
        code = s.receive((model, "1", None), received_on="2093-01-01")["lines"][0]["device_codes"][0]
        c.commit()
    results, barrier = [], threading.Barrier(2)

    def ship():
        with psycopg.connect(dsn) as c:
            c.isolation_level = psycopg.IsolationLevel.SERIALIZABLE
            barrier.wait(10)
            try:
                Stock(c, *person).ship({"organization_id": org}, device(code), shipped_on="2093-01-01")
                c.commit()
                results.append("OK")
            except psycopg.errors.SerializationFailure:
                results.append("CONFLICT")
            except psycopg.Error as exc:
                results.append("CONFLICT" if "STOCK_DEVICE_TAKEN" in str(exc) else str(exc))

    try:
        threads = [threading.Thread(target=ship) for _ in range(2)]
        [t.start() for t in threads]
        [t.join(30) for t in threads]
        assert sorted(results) == ["CONFLICT", "OK"]
        with psycopg.connect(dsn) as c:
            assert c.execute("SELECT count(*) FROM stock.shipments WHERE organization_id=%s", (org,)).fetchone()[0] == 1
    finally:
        with psycopg.connect(dsn) as c:
            users = [str(person[0])]
            c.execute("SET LOCAL session_replication_role=replica")
            for statement in (
                "DELETE FROM stock.shipment_lines WHERE model_id=%(m)s",
                "DELETE FROM stock.shipments WHERE organization_id=%(o)s",
                "DELETE FROM stock.devices WHERE model_id=%(m)s",
                "DELETE FROM stock.receipts WHERE receipt_id IN "
                "(SELECT receipt_id FROM stock.receipt_lines WHERE model_id=%(m)s)",
                "DELETE FROM stock.receipt_lines WHERE model_id=%(m)s",
                "DELETE FROM stock.models WHERE model_id=%(m)s",
                "DELETE FROM stock.counters WHERE key IN ('B9301','JH-20930101','CK-20930101')",
                "DELETE FROM stock.change_log WHERE actor_id=ANY(%(u)s::uuid[])",
                "DELETE FROM iot.audit_logs WHERE actor_id=ANY(%(u)s)",
                "DELETE FROM iam.idempotency_requests WHERE actor_id=ANY(%(u)s::uuid[])",
                "DELETE FROM iam.request_capabilities WHERE actor_id=ANY(%(u)s::uuid[])",
                "DELETE FROM iam.admin_sessions WHERE user_id=ANY(%(u)s::uuid[])",
                "DELETE FROM iam.user_roles WHERE user_id=ANY(%(u)s::uuid[])",
                "DELETE FROM iam.admin_users WHERE user_id=ANY(%(u)s::uuid[])",
                "DELETE FROM iot.organizations WHERE organization_id=%(o)s",
            ):
                c.execute(statement, {"m": model, "o": org, "u": users})


def test_void_replace_and_states(s, db):
    """验收 3（台账部分）：作废、换新、报损、报废。"""
    box = s.model("BOX")
    made = s.receive((box, "3", None))
    old, new, spare = made["lines"][0]["device_codes"]
    a, b = {"organization_id": company(db, "示例公司甲")}, {"organization_id": company(db, "示例公司乙")}
    first = s.ship(a, device(old))
    swap = shipment(a, device(new, replaces_code=old), method="REPLACE")
    s.refused("STOCK_REPLACED_INVALID", "shipment_create", {**swap, "recipient": b})
    # 同一张单里刚出的设备不能当被换下的旧设备
    s.refused("STOCK_REPLACED_INVALID", "shipment_create",
              shipment(a, device(new), device(spare, replaces_code=new), method="REPLACE"))
    replaced = s.call("shipment_create", swap)
    detail = s.read("device", old)
    assert (detail["state"], detail["state_reason"]) == ("SCRAPPED", "换新")
    s.refused("STOCK_SHIPMENT_IN_USE", "shipment_void", first["shipment_id"], "开错", 1)
    blocked = s.read("shipment", first["shipment_id"])
    assert (blocked["can_void"], blocked["void_blockers"]) == (False, [old])
    blocked = s.read("purchase", made["receipt_id"])
    assert (blocked["can_void"], blocked["void_blockers"]) == (False, [old, new])

    voided = s.call("shipment_void", replaced["shipment_id"], "开错", 1)
    assert (voided["status"], voided["void_reason"], voided["can_void"]) == ("VOID", "开错", False)
    assert s.read("device", new)["state"] == "IN_STOCK" and s.read("device", new)["holder"] is None
    detail = s.read("device", old)
    assert detail["state"] == "SHIPPED"
    assert [h["action"] for h in detail["history"]] == ["UNDO_REPLACED", "REPLACED", "SHIP", "RECEIVE"]
    s.call("shipment_void", first["shipment_id"], "开错", 1)
    assert s.in_stock(box) == "3"
    s.ship(b, device(old))  # 作废后能再出

    version = s.read("device", spare)["version"]
    broken = s.call("device_state", spare, "DAMAGE", "摔坏", version)
    assert (broken["state"], broken["state_reason"]) == ("DAMAGED", "摔坏")
    s.refused("STOCK_DEVICE_TAKEN", "shipment_create", shipment(b, device(spare)))
    s.refused("VERSION_CONFLICT", "device_state", spare, "UNDO_DAMAGE", "标错", version)
    assert s.call("device_state", spare, "UNDO_DAMAGE", "标错", version + 1)["state"] == "IN_STOCK"
    version = s.read("device", old)["version"]
    assert s.call("device_state", old, "SCRAP", "坏了", version)["state"] == "SCRAPPED"
    assert s.call("device_state", old, "UNDO_SCRAP", "标错", version + 1)["state"] == "SHIPPED"

    other = s.receive((box, "1", None))
    gone = s.call("purchase_void", other["receipt_id"], "录错", 1)
    assert gone["status"] == "VOID" and s.read("device", gone["lines"][0]["device_codes"][0])["state"] == "VOID"
    assert s.receive((box, "1", None))["lines"][0]["device_codes"] == ["B9112-0005"]  # 作废的编号不再用


def test_customer_linked_to_company(s, db):
    """验收 4（到“关联后算这家公司的”）；改动记录里电话只留后四位。"""
    code = s.receive((s.model("PROBE"), "1", None))["lines"][0]["device_codes"][0]
    out = s.ship({"customer": {"name": "示例客户", "phone": "13800000000"}}, device(code))
    customer = out["holder"]["customer_id"]
    assert out["holder"] == {"organization_id": None, "customer_id": customer, "name": "示例客户"}
    org = company(db, "示例公司甲")
    assert s.read("devices", {"organization_id": org})["items"] == []
    linked = s.call("customer_update", customer, {"organization_id": org}, 1)
    assert (linked["organization_id"], linked["device_count"], linked["phone"]) == (org, 1, "13800000000")
    assert [d["device_code"] for d in s.read("devices", {"organization_id": org})["items"]] == [code]
    assert s.read("devices", {"q": "示例客户"})["items"][0]["holder"]["customer_id"] == customer
    db.execute("UPDATE iot.organizations SET status='SUSPENDED' WHERE organization_id=%s", (org,))
    key, body = str(uuid4()), {"name": "示例客户二", "phone": "13800000001"}
    other = s.call("customer_create", body, key=key)
    assert s.call("customer_create", body, key=key) == other
    # 完整电话只在客户表里，幂等记录不留
    assert db.execute("SELECT count(*) FROM iam.idempotency_requests WHERE response_ref::text LIKE '%%13800000001%%'"
                      ).fetchone()[0] == 0
    s.refused("RESOURCE_NOT_FOUND", "customer_update", other["customer_id"], {"organization_id": org}, 1)

    logged = db.execute("SELECT string_agg(coalesce(before::text,'')||after::text,'') FROM stock.change_log "
                        "WHERE actor_id=%s", (s.user,)).fetchone()[0]
    assert "13800000000" not in logged and "****0000" in logged
    with pytest.raises(psycopg.Error, match="immutable"), db.transaction():
        db.execute("DELETE FROM stock.change_log")


def test_devices_and_receipts_paging(s, db):
    box = s.model("BOX")
    db.execute("INSERT INTO stock.counters VALUES('B9112',9997)")
    codes = s.receive((box, "5", None))["lines"][0]["device_codes"]
    assert codes[1:4] == ["B9112-9999", "B9112-10000", "B9112-10001"]
    seen, after = [], None
    while True:
        page = s.read("devices", {"model_id": box, "state": "IN_STOCK", "after": after, "limit": 2})
        seen += [d["device_code"] for d in page["items"]]
        after = page["next"]
        if after is None:
            break
    assert seen == codes
    s.receive((box, "1", None))
    first = s.read("purchases", None, 1, None)
    second = s.read("purchases", first["next"], 1, None)
    assert [first["items"][0]["receipt_no"], second["items"][0]["receipt_no"]] == ["JH-20911214-02", "JH-20911214-01"]


def test_models_and_aliases(s):
    name = "ED2 盒子" + uuid4().hex[:6]
    box, probe = s.model("BOX", name), s.model("PROBE")
    taken = {"kind": "BOX", "name": name.replace("ED2 ", "ｅｄ２"), "manufacturer": "供应商甲", "unit": "台"}
    s.refused("STOCK_MODEL_TAKEN", "model_create", taken)
    text = "监测设备 A" + uuid4().hex[:6]
    s.receive((box, "1", None), aliases=[{"text": text, "model_id": box}])
    bundle = [{"model_id": box, "quantity": "1"}, {"model_id": probe, "quantity": "2"}]
    s.receive((box, "1", None), aliases=[{"text": text.replace(" ", ""), "bundle": bundle}])
    mine = [a for a in s.read("models")["aliases"] if a["text"].startswith("监测设备A")]
    assert mine == [{"text": text.replace(" ", ""), "bundle": bundle}]
    s.call("model_update", box, {"status": "DISABLED"}, 1)
    s.refused("STOCK_MODEL_DISABLED", "purchase_create", receipt((box, "1", None)))


@pytest.mark.parametrize("change", [
    {"received_on": "2091-02-30"}, {"received_on": 5}, {"total_amount": 12}, {"total_amount": "1.234"},
    {"total_amount": "-1"}, {"document_id": "abc"}, {"supplier": "甲" * 129}, {"lines": []}, {"lines": "x"},
    {"lines": [1]}, {"多余": 1}, {"line": {"quantity": "1.5"}}, {"line": {"quantity": "0"}},
    {"line": {"quantity": "501"}}, {"line": {"quantity": 1}}, {"line": {"unit_price": "NaN"}},
    {"line": {"serials": ["a", "b"]}}, {"line": {"model_id": None}, "code": "RESOURCE_NOT_FOUND"},
])
def test_bad_receipt_input(s, change):
    change = dict(change)
    code, line = change.pop("code", "VALIDATION_FAILED"), change.pop("line", {})
    body = receipt((s.model("BOX"), "1", None))
    body["lines"][0].update(line)
    s.refused(code, "purchase_create", {**body, **change})


def test_document_recognition_flow(s, db):
    def worker(sql, *args):
        """识别账号调一次；报错只退回这一次。"""
        try:
            with db.transaction():
                db.execute("SET LOCAL ROLE huahai_stock_recognition")
                value = db.execute(sql, args).fetchone()[0]
                db.execute("RESET ROLE")
                return value
        except psycopg.Error:
            db.execute("RESET ROLE")
            raise

    def finish(job, outcome, value=None, error=None):
        return worker("SELECT stock.recognition_finish(%s,%s,%s,%s,%s)", job["document_id"], job["lease_token"],
                      outcome, Jsonb(value) if value else None, error)

    def upload(content, purpose="RECEIPT", recognize=True):
        doc = s.call("document_create", purpose)["document_id"]
        s.refused("VALIDATION_FAILED", "document_submit", doc, recognize, 1)
        s.call("document_file_add", doc, 1, "image/png", content)
        return doc, s.call("document_submit", doc, recognize, 1)

    db.execute("UPDATE stock.documents SET state='DISCARDED',lease_token=NULL,lease_until=NULL "
               "WHERE state IN ('QUEUED','RUNNING')")  # 只在本事务里，免得领到别人的
    content = b"\x89PNG" + bytes(200)
    doc, queued = upload(content)
    assert (queued["state"], queued["files"]) == (
        "QUEUED", [{"file_no": 1, "content_type": "image/png", "byte_size": 204}])
    s.refused("STOCK_DOCUMENT_STATE", "document_file_add", doc, 2, "image/png", content)
    job = worker("SELECT stock.recognition_claim()")
    assert (job["document_id"], job["attempt_no"]) == (doc, 1)
    assert job["files"] == [{"file_no": 1, "content_type": "image/png", "byte_size": 204,
                             "sha256": hashlib.sha256(content).hexdigest()}]
    assert worker("SELECT stock.recognition_claim()") is None
    assert bytes(worker("SELECT stock.recognition_file(%s,%s,1)", doc, job["lease_token"])) == content
    with pytest.raises(psycopg.Error, match="STOCK_DOCUMENT_STATE"):
        worker("SELECT stock.recognition_file(%s,%s,1)", doc, str(uuid4()))
    assert finish({**job, "lease_token": str(uuid4())}, "READY", {"lines": []}) is False

    # 租约过期 → 失败，不自动重领；人工重试后是第 2 次
    db.execute("UPDATE stock.documents SET lease_until=now()-interval '1 second' WHERE document_id=%s", (doc,))
    assert worker("SELECT stock.recognition_claim()") is None
    failed = s.read("document", doc)
    assert (failed["state"], failed["error_code"]) == ("FAILED", "STOCK_RECOGNITION_INTERRUPTED")
    assert finish(job, "READY", {"lines": []}) is False
    s.call("document_retry", doc, failed["version"])
    job = worker("SELECT stock.recognition_claim()")
    assert job["attempt_no"] == 2
    found = {"party_name": "供应商甲", "contract_no": "HT-" + uuid4().hex[:6], "lines": [], "unclear": ["lines"]}
    assert finish(job, "READY", found) is True
    ready = s.read("document", doc)
    assert (ready["state"], ready["recognized"], ready["duplicates"]) == ("READY", found, [])
    file = s.read("document_file", doc, 1)
    assert base64.b64decode(file["content_base64"], validate=True) == content
    listed = {d["document_id"]: d["party_name"] for d in s.read("documents", "RECEIPT")["items"]}
    assert listed[doc] == "供应商甲"

    # 开单用掉；能再开；用途不同不能混用
    box = s.model("BOX")
    made = s.receive((box, "2", None), document_id=doc, contract_no=found["contract_no"])
    s.receive((box, "1", None), document_id=doc)
    same = s.read("purchases", None, 50, f" {found['contract_no'].lower()} ")["items"]
    assert [r["receipt_id"] for r in same] == [made["receipt_id"]]
    used = s.read("document", doc)
    assert used["state"] == "USED" and len(used["used_by"]) == 2
    assert used["used_by"][0]["lines"] == [{"model_id": box, "quantity": "2"}]
    code = made["lines"][0]["device_codes"][0]
    org = {"organization_id": company(db, "示例公司甲")}
    s.refused("VALIDATION_FAILED", "shipment_create", shipment(org, device(code), document_id=doc))

    # 同一张照片再传：提示开过的单；识别中也能直接用，迟到的结果丢掉
    again, _ = upload(content)
    job = worker("SELECT stock.recognition_claim()")
    reasons = [(d["reason"], d["no"]) for d in s.read("document", again)["duplicates"]]
    assert reasons == [("FILE", "JH-20911214-01"), ("FILE", "JH-20911214-02")]
    s.receive((box, "1", None), document_id=again)
    assert finish(job, "READY", found) is False
    assert s.read("document", again)["state"] == "USED"

    # 识别中能丢弃；识别关着直接待核对，出库后能补传原件
    drop, _ = upload(b"drop")
    job = worker("SELECT stock.recognition_claim()")
    running = s.read("document", drop)
    assert s.call("document_discard", drop, running["version"])["state"] == "DISCARDED"
    assert finish(job, "FAILED", error="STOCK_DOCUMENT_UNREADABLE") is False
    out = s.ship(org, device(code))
    extra, plain = upload(b"contract", "SHIPMENT", recognize=False)
    assert plain["state"] == "READY"
    assert s.call("shipment_update", out["shipment_id"], {"document_id": extra}, 1)["document_id"] == extra
    # 补传时不送识别：有文件的草稿能直接关联，空的不行
    out = s.ship(org, device(made["lines"][0]["device_codes"][1]))
    draft = s.call("document_create", "SHIPMENT")["document_id"]
    s.refused("STOCK_DOCUMENT_STATE", "shipment_update", out["shipment_id"], {"document_id": draft}, 1)
    s.call("document_file_add", draft, 1, "image/jpeg", b"later")
    assert s.call("shipment_update", out["shipment_id"], {"document_id": draft}, 1)["document_id"] == draft
    assert worker("SELECT stock.recognition_claim()") is None


def test_only_platform_admin(db):
    """非平台超管调每个函数都是 ROLE_FORBIDDEN。"""
    user, session = _admin_user(db, "进出库普通账号", platform=False)
    functions = db.execute(
        "SELECT p.oid::regprocedure::text, p.pronargs FROM pg_proc p WHERE p.pronamespace='admin_rpc'::regnamespace "
        "AND p.proname LIKE 'stock\\_%'").fetchall()
    assert len(functions) == 29
    for signature, count in functions:
        name = signature.split("(")[0]
        types = signature.split("(")[1].rstrip(")").split(",") if count else []
        args = ",".join(f"NULL::{t}" for t in types)
        with pytest.raises(psycopg.Error, match="HUAI_REASON:ROLE_FORBIDDEN"), db.transaction():
            _act_as(db, user, session)
            db.execute(f"SELECT {name}({args})")
        db.execute("RESET ROLE")


def test_table_and_function_grants(db):
    """验收 12：后台、公司侧、识别账号都不能直接读表；识别账号只有三个函数。"""
    relations = [r[0] for r in db.execute(
        "SELECT oid::regclass::text FROM pg_class WHERE relnamespace='stock'::regnamespace "
        "AND relkind IN ('r','v')").fetchall()]
    assert len(relations) == 16
    for role in ("huahai_farm_runtime", "huahai_admin_login", "huahai_stock_recognition"):
        for relation in relations:
            assert not db.execute("SELECT has_table_privilege(%s,%s,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE')",
                                  (role, relation)).fetchone()[0], (role, relation)
        with pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
            db.execute(f"SET LOCAL ROLE {role}")
            db.execute("SELECT * FROM stock.receipts")
        db.execute("RESET ROLE")
        allowed = {r[0] for r in db.execute(
            "SELECT proname FROM pg_proc WHERE (pronamespace='stock'::regnamespace OR "
            "(pronamespace='admin_rpc'::regnamespace AND proname LIKE 'stock\\_%%')) "
            "AND has_function_privilege(%s,oid,'EXECUTE')", (role,)).fetchall()}
        if role == "huahai_stock_recognition":
            assert allowed == RECOGNITION
        elif role == "huahai_farm_runtime":
            assert allowed == set()
        else:
            assert len(allowed) == 29 and all(name.startswith("stock_") for name in allowed)


def test_roll_back_and_run_again(s, db):
    up, down = _strip(UP.read_text()), _strip(DOWN.read_text())
    s.receive((s.model("BOX"), "1", None))
    with pytest.raises(psycopg.Error, match="151 回退被拒绝"), db.transaction():
        db.execute(down)
    db.execute("SET LOCAL session_replication_role=replica")
    for table in ("shipment_lines", "devices", "receipt_lines", "shipments", "receipts"):
        db.execute(f"DELETE FROM stock.{table}")
    db.execute("SET LOCAL session_replication_role=origin")
    db.execute(down)
    db.execute(down)
    assert db.execute("SELECT to_regnamespace('stock'), to_regprocedure('admin_rpc.stock_models()'), "
                      "(SELECT count(*) FROM pg_roles WHERE rolname='huahai_stock_recognition')").fetchone() == (
        None, None, 0)
    db.execute(up)
    db.execute(up)
    assert s.receive((s.model("BOX"), "1", None))["lines"][0]["device_codes"] == ["B9112-0001"]


def test_startup_checks_are_unchanged(db):
    """后台启动时查的 admin_rpc.*_contract_status()，执行 151 前后必须一字不差，否则新旧代码都起不来。"""
    up, down = _strip(UP.read_text()), _strip(DOWN.read_text())

    def statuses():
        names = [r[0] for r in db.execute(
            "SELECT proname FROM pg_proc WHERE pronamespace='admin_rpc'::regnamespace AND pronargs=0 "
            "AND proname LIKE '%contract\\_status' ORDER BY 1").fetchall()]
        return {n: db.execute(f"SELECT admin_rpc.{n}()").fetchone()[0] for n in names}

    db.execute(down)
    before = statuses()
    assert {"phase4_contract_status", "phase5_contract_status"} <= set(before)
    assert before["phase4_contract_status"]["receipt_rpc_present"] is False
    db.execute(up)
    assert statuses() == before


def test_api_calls_match_the_database(db):
    """接口里写死的函数名和参数类型，数据库里都要有，一个不多一个不少。"""
    from huahai_iot_admin.stock_admin import _READS, _WRITES

    calls = {**_READS, **_WRITES}
    for name, kinds in calls.items():
        assert db.execute("SELECT to_regprocedure(%s)", (f"admin_rpc.{name}({','.join(kinds)})",)).fetchone()[0], name
    assert {r[0] for r in db.execute("SELECT proname FROM pg_proc WHERE pronamespace='admin_rpc'::regnamespace "
                                     "AND proname LIKE 'stock\\_%'").fetchall()} == set(calls)
