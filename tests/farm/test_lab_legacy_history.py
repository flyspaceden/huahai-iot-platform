from types import SimpleNamespace
from uuid import uuid4

from huahai_iot_farm import lab_documents, quality_reports


def test_old_single_sample_history_keeps_its_own_schema_and_original_after_current_multisample_upgrade(
    monkeypatch
):
    doc, old_asset, new_asset, unit = uuid4(), uuid4(), uuid4(), uuid4()
    header = {"document_id": doc, "model_version": 2, "current_version": 3,
              "unit_ids": [unit], "unit_id": None, "batch_id": None}
    old = {"document_id": doc, "version": 1, "asset_id": old_asset,
           "payload": {"title": "旧版原件", "asset_id": str(old_asset), "unit_id": str(unit),
                       "batch_id": None, "sample": {"sample_number": "旧样本"}, "results": []}}

    def one(sql, args):
        assert "FROM farm.lab_document_versions" in sql and args[2] == 1
        return old

    monkeypatch.setattr(quality_reports, "lab_document", lambda *_: header)
    monkeypatch.setattr(
        quality_reports, "permissions", lambda *_: {"can_edit_lab": True, "can_read_lab": False}
    )
    monkeypatch.setattr(
        quality_reports, "lab_version", lambda _, row: {**row["payload"], "version": row["version"]}
    )
    monkeypatch.setattr(
        lab_documents, "read_version", lambda *_: (_ for _ in ()).throw(AssertionError("不投影旧历史"))
    )
    result = quality_reports.lab_detail(SimpleNamespace(org=uuid4(), one=one), doc, 1)
    assert result["version"]["asset_id"] == str(old_asset) != str(new_asset)
    assert result["version"]["sample"]["sample_number"] == "旧样本" and "samples" not in result["version"]
    assert result["is_historical"] and not result["permissions"]["can_edit_lab"]
    assert result["permissions"]["can_read_lab"] and result["can_open_original"]
    assert result["legacy_sample_id"] == str(lab_documents.legacy_sample_id(doc))
