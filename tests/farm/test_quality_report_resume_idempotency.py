"""原编号续存重用真正的Tx.command，与页面按钮是否点过无关。"""

from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pytest

from huahai_iot_farm import media, models, quality_reports
from huahai_iot_farm import quality_report_models as report_models
from huahai_iot_farm.repository import FarmError, Tx, fail


class ReceiptTx(Tx):
    def __init__(self):
        super().__init__(None, uuid4(), uuid4())
        self.receipts, self.asset = {}, None
        self.grants = {"lab.edit"}
        self.allowed_units = {"original"}
        self.locks = []

    def membership(self):
        return {"status": "ACTIVE"}

    def require(self, code):
        if code not in self.grants:
            fail("SCOPE_FORBIDDEN", "操作权限已撤销", 403)

    def resource(self, kind, identity):
        if str(identity) not in self.allowed_units:
            fail()
        return {"unit_id": identity}

    def execute(self, sql, params=()):
        if "pg_advisory_xact_lock" in sql:
            self.locks.append(params[0])
        elif "SET upload_state='VERIFIED'" in sql:
            self.asset.update(upload_state="VERIFIED", sha256=params[0])
        elif "upload_expires_at" not in sql:
            raise AssertionError(sql)

    def one(self, sql, params=()):
        if "farm.command_receipts" in sql:
            return self.receipts.get(str(params[1]))
        if "farm.media_assets" in sql:
            return self.asset
        raise AssertionError(sql)

    def all(self, sql, params=()):
        assert "farm.command_records" in sql
        return []

    def insert(self, table, value):
        if table == "command_receipts":
            self.receipts[str(value["client_command_id"])] = {**value, "response": value["response"].obj}
        elif table == "media_assets":
            self.asset = {"asset_id": uuid4(), "upload_state": "PENDING", **value}
            return self.asset
        else:
            raise AssertionError(table)
        return value


def lab_command(monkeypatch):
    tx = ReceiptTx()
    body = report_models.LabSave(client_command_id=uuid4(), unit_id=uuid4(), asset_id=uuid4(), title="原保存")
    current = {"unit_ids": ["original"]}
    monkeypatch.setattr(quality_reports, "lab_detail", lambda *args: {"document": current})
    calls = []

    def apply():
        calls.append(True)
        return {"document_id": str(uuid4()), "version": 1}

    return tx, body, current, calls, apply


def test_original_uuid_returns_same_business_result_without_reexecuting(monkeypatch):
    tx, body, _, calls, apply = lab_command(monkeypatch)
    first = tx.command("lab-documents", body, apply)
    again = tx.command("lab-documents", body, apply)
    assert len(calls) == 1 and len(tx.receipts) == 1
    assert again["document_id"] == first["document_id"] and again["receipt_id"] == first["receipt_id"]
    assert again["replayed"] is True and tx.locks[0] == tx.locks[1]


def test_original_uuid_with_changed_content_cannot_be_new_save(monkeypatch):
    tx, body, _, calls, apply = lab_command(monkeypatch)
    tx.command("lab-documents", body, apply)
    with pytest.raises(FarmError) as error:
        tx.command("lab-documents", body.model_copy(update={"title": "改写内容"}), apply)
    assert error.value.code == "COMMAND_PAYLOAD_CONFLICT" and len(calls) == 1


def test_saved_document_moved_outside_current_write_scope_does_not_replay_or_duplicate(monkeypatch):
    tx, body, current, calls, apply = lab_command(monkeypatch)
    tx.command("lab-documents", body, apply)
    current["unit_ids"] = ["no-longer-authorized"]
    with pytest.raises(FarmError) as error:
        tx.command("lab-documents", body, apply)
    assert error.value.status == 404 and len(calls) == 1 and len(tx.receipts) == 1


def test_revoked_action_cannot_replay_original_success(monkeypatch):
    tx, body, _, calls, apply = lab_command(monkeypatch)
    tx.command("lab-documents", body, apply)
    tx.grants.clear()
    with pytest.raises(FarmError) as error:
        tx.command("lab-documents", body, apply)
    assert error.value.status == 403 and len(calls) == 1


def test_same_lab_asset_and_complete_uuid_reuse_verified_original(tmp_path):
    tx = ReceiptTx()
    content = b"%PDF-1.4\nOnly local synthetic original\n"
    digest = sha256(content).hexdigest()
    ticket = models.UploadTicket(
        client_asset_id=uuid4(),
        content_type="application/pdf",
        byte_size=len(content),
        sha256=digest,
        purpose="LAB_REPORT",
    )
    service = SimpleNamespace(private_storage_root=tmp_path)
    first = media.ticket(tx, ticket, service)
    same = media.ticket(tx, ticket, service)
    assert first["asset_id"] == same["asset_id"]
    (tmp_path / str(first["asset_id"])).write_bytes(content)
    body = models.MediaComplete(client_command_id=uuid4(), sha256=digest)
    complete = media.complete(tx, first["asset_id"], body, service)
    repeated = media.complete(tx, first["asset_id"], body, service)
    assert repeated["replayed"] and repeated["receipt_id"] == complete["receipt_id"]
    assert len(tx.receipts) == 1 and tx.asset["upload_state"] == "VERIFIED"
    assert (tmp_path / str(first["asset_id"])).read_bytes() == content
    with pytest.raises(FarmError) as error:
        media.ticket(tx, ticket.model_copy(update={"sha256": "a" * 64}), service)
    assert error.value.code == "COMMAND_PAYLOAD_CONFLICT"
