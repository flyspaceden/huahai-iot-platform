from uuid import uuid4

import pytest

from huahai_iot_farm import quality_report_models as models
from huahai_iot_farm import quality_reports as reports
from huahai_iot_farm.repository import FarmError


def setup(monkeypatch, linked=False):
    actor, batch, asset, doc, old = map(str, [uuid4() for _ in range(5)])
    before = {"document_id": doc, "unit_id": None, "batch_id": batch, "unit_ids": [old], "current_version": 1}
    calls = []

    class Tx:
        org = "org"

        def __init__(self):
            self.actor = actor
            self.inserted = []

        def require(self, code):
            assert code == reports.LAB_EDIT

        def membership(self):
            return {"status": "ACTIVE"}

        def permissions(self):
            return {reports.LAB_EDIT}

        def one(self, sql, params=()):
            if "farm.media_assets" in sql:
                return {"asset_id": asset, "uploaded_by": actor, "upload_purpose": "LAB_REPORT"}
            if "UPDATE farm.lab_documents" in sql:
                return {"document_id": doc}
            raise AssertionError(sql)

        def all(self, sql, params=()):
            return [{"unit_ids": ["other-base"]}] if linked else []

        def command(self, route, body, callback):
            return callback()

        def insert(self, table, body):
            self.inserted.append((table, body))
            return body

    tx = Tx()
    monkeypatch.setattr(reports, "lab_document", lambda *args: before)
    monkeypatch.setattr(reports, "unit_scope", lambda tx, ids, **kwargs: calls.append(list(ids)))
    body = models.LabSave(
        client_command_id=uuid4(),
        expected_version=1,
        batch_id=batch,
        asset_id=asset,
        title="更正旧资料",
        status="INACTIVE",
    )
    return tx, body, before, calls


def test_cancelled_same_association_edit_uses_frozen_units_not_empty_current_batch(monkeypatch):
    tx, body, before, calls = setup(monkeypatch)
    monkeypatch.setattr(
        reports, "batch_units", lambda *args, **kwargs: pytest.fail("旧关联元信息更正不应重新猜取消批次来源")
    )
    result = reports.save_lab(tx, body, before["document_id"])
    assert result["version"] == 2 and calls[0] == before["unit_ids"]
    payload = next(row["payload"].obj for table, row in tx.inserted if table == "lab_document_versions")
    assert payload["unit_ids"] == before["unit_ids"] and payload["batch_id"] == str(body.batch_id)


def test_linked_original_owner_still_needs_current_read_scope(monkeypatch):
    tx, body, before, calls = setup(monkeypatch, linked=True)
    monkeypatch.setattr(reports, "_can_scope", lambda *args, **kwargs: False)
    monkeypatch.setattr(reports, "batch_units", lambda *args, **kwargs: pytest.fail("同关联不应读取空来源"))
    with pytest.raises(FarmError) as error:
        reports.save_lab(tx, body, before["document_id"])
    assert error.value.status == 404 and tx.inserted == []


def test_new_target_scope_checked_after_original_scope(monkeypatch):
    tx, body, before, calls = setup(monkeypatch)
    replacement = str(uuid4())
    body = body.model_copy(update={"unit_id": replacement, "batch_id": None})

    def scope(tx, ids, **kwargs):
        calls.append(list(ids))
        if list(map(str, ids)) == [replacement]:
            raise FarmError("SCOPE_FORBIDDEN", "新目标未授权", 403)

    monkeypatch.setattr(reports, "unit_scope", scope)
    with pytest.raises(FarmError):
        reports.save_lab(tx, body, before["document_id"])
    assert calls[0] == before["unit_ids"] and tx.inserted == []
