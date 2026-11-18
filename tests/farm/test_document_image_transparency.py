"""资料整理保留透明像素，不能把照片中的真实黑色当成透明。"""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from PIL import Image
from pypdf import PdfReader
import pytest

from huahai_iot_farm import media


@pytest.mark.parametrize("mode", ["RGBA", "RGB"])
def test_document_job_retains_alpha_and_opaque_black(tmp_path, monkeypatch, mode):
    asset_id, job_id, actor, company = [str(uuid4()) for _ in range(4)]
    image = Image.new(mode, (16, 16), (0, 0, 0, 0) if mode == "RGBA" else (0, 0, 0))
    if mode == "RGBA":
        image.putpixel((8, 8), (0, 0, 0, 255))
    image.save(tmp_path / asset_id, format="PNG")
    asset = {"asset_id": asset_id, "content_type": "image/png"}
    started = datetime.now(UTC)

    class JobTx:
        org = company

        def membership(self):
            return {"status": "ACTIVE"}

        def require(self, code):
            assert code == "documents.create"

        def one(self, sql, params):
            if "SELECT * FROM farm.document_jobs" in sql:
                return {"state": "QUEUED"}
            if "RETURNING started_at" in sql:
                return {"started_at": started}
            assert "SELECT 1 FROM farm.document_jobs" in sql
            return {"found": True}

        def all(self, sql, params):
            assert "farm.document_job_items" in sql
            return [{"asset_id": asset_id}]

        def insert(self, table, values):
            assert table == "media_assets"
            self.result = values

        def execute(self, sql, params):
            assert "state='SUCCEEDED'" in sql

    tx = JobTx()
    tx.actor = actor
    monkeypatch.setattr(media, "asset_access", lambda _tx, identifier: asset if identifier == asset_id else None)
    service = SimpleNamespace(private_storage_root=tmp_path, run=lambda _actor, _company, work: work(tx))
    media.execute_job(service, {"user_id": actor}, company, job_id, "document")
    result = tmp_path / str(tx.result["asset_id"])
    reader = PdfReader(result)
    assert len(reader.pages) == 1 and tx.result["content_type"] == "application/pdf"
    objects = reader.pages[0]["/Resources"]["/XObject"].get_object()
    bitmap = next(item.get_object() for item in objects.values() if item.get_object()["/Subtype"] == "/Image")
    assert bitmap.get_data()[(8 * 16 + 8) * 3:(8 * 16 + 8) * 3 + 3] == b"\x00\x00\x00"
    if mode == "RGBA":
        assert "/SMask" in bitmap
        alpha = bitmap["/SMask"].get_object().get_data()
        assert alpha[0] == 0 and alpha[8 * 16 + 8] == 255
    else:
        assert "/SMask" not in bitmap
