"""进出库单据识别进程真库测试（迁移 151）：以识别账号的权限领取、读文件、写回；模型用假传输。

进程的每次调用都走同一个连接里的保存点，整条用例结束回滚，不留数据。"""

from __future__ import annotations

import io
import json
import logging
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest
from PIL import Image
from reportlab.pdfgen.canvas import Canvas

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "admin"))
from test_device_stock_151_postgres import DSN_FILE, db, s  # noqa: E402, F401
from test_stock_document_provider import _content, _line, _provider, _reply  # noqa: E402

from huahai_iot_farm import stock_document_worker as w  # noqa: E402

pytestmark = pytest.mark.skipif(not DSN_FILE.exists(), reason="未起本机专用测试库")


@pytest.fixture
def repository(db):  # noqa: F811
    db.execute("UPDATE stock.documents SET state='DISCARDED',lease_token=NULL,lease_until=NULL "
               "WHERE state IN ('QUEUED','RUNNING')")  # 只在本事务里，免得领到别人的

    @contextmanager
    def connect():
        try:
            with db.transaction():
                db.execute("SET LOCAL ROLE huahai_stock_recognition")
                yield db
        finally:
            db.execute("RESET ROLE")
            db.execute("SET LOCAL statement_timeout = 0")

    return w.StockDocumentRepository(connect)


def _photo():
    buffer = io.BytesIO()
    Image.new("RGB", (300, 200), "white").save(buffer, "JPEG")
    return "image/jpeg", buffer.getvalue()


def _pdf(pages):
    buffer = io.BytesIO()
    canvas = Canvas(buffer, pagesize=(300, 400))
    for number in range(pages):
        canvas.drawString(10, 30, f"synthetic {number}")
        canvas.showPage()
    canvas.save()
    return w.PDF, buffer.getvalue()


def _queue(s, *files):  # noqa: F811
    doc = s.call("document_create", "RECEIPT")["document_id"]
    for number, (content_type, content) in enumerate(files, 1):
        s.call("document_file_add", doc, number, content_type, content)
    assert s.call("document_submit", doc, True, 1)["state"] == "QUEUED"
    return doc


def test_claim_read_and_write_back(s, repository, tmp_path):  # noqa: F811
    doc = _queue(s, _photo(), _pdf(2))
    pages = iter([
        _content(contract_no=None, unclear=["contract_no", "lines.0.unit_price"]),
        "不是 JSON",
        _content(lines=[_line(name="线缆", unit_price=None, amount=None, serials=["SN-1"])]),
    ])
    calls = []

    def transport(_endpoint, _token, body, _timeout):
        calls.append(json.loads(body))
        return _reply(next(pages))

    assert w.run_once(repository, _provider(tmp_path, transport)) is True
    assert len(calls) == 3
    saved = s.read("document", doc)
    assert (saved["state"], saved["error_code"]) == ("READY", None)
    assert saved["recognized"] == {
        "party_name": "供应商甲", "contact_name": None, "phone": "13800000000", "contract_no": "HT-001",
        "document_date": "2026-12-01", "total_amount": "600.00",
        "lines": [
            {"page_no": 1, "name": "溶氧探头", "kind": "PROBE", "manufacturer": None, "quantity": "2",
             "unit": "只", "unit_price": "300.00", "amount": "600.00", "serials": []},
            {"page_no": 3, "name": "线缆", "kind": "PROBE", "manufacturer": None, "quantity": "2",
             "unit": "只", "unit_price": None, "amount": None, "serials": ["SN-1"]},
        ],
        "unclear": ["lines.0.unit_price"],
        "pages": [{"file_no": 1, "page_no": 1, "ok": True}, {"file_no": 2, "page_no": 2, "ok": False},
                  {"file_no": 2, "page_no": 3, "ok": True}],
    }
    assert w.run_once(repository, None) is False


def test_expired_lease_is_not_reclaimed_until_someone_retries(s, db, repository):  # noqa: F811
    doc = _queue(s, _photo())
    job = repository.claim()
    assert (job["document_id"], job["attempt_no"]) == (doc, 1)
    db.execute("UPDATE stock.documents SET lease_until=now()-interval '1 second' WHERE document_id=%s",
               (doc,))
    with pytest.raises(w.DocumentGone):
        repository.file(job, 1)
    assert repository.claim() is None
    failed = s.read("document", doc)
    assert (failed["state"], failed["error_code"]) == ("FAILED", "STOCK_RECOGNITION_INTERRUPTED")
    s.call("document_retry", doc, failed["version"])
    again = repository.claim()
    assert (again["document_id"], again["attempt_no"]) == (doc, 2)


@pytest.mark.parametrize("photos", [1, 3])
def test_document_used_while_reading(s, repository, tmp_path, caplog, photos):  # noqa: F811
    """只有一页：写回得到 false；多页：读下一页时发现，不再调模型。两种都接着做下一份。"""
    caplog.set_level(logging.INFO)
    model = s.model("BOX")
    doc = _queue(s, *[_photo()] * photos)
    calls = []

    def transport(*_args):
        calls.append(1)
        if len(calls) == 1:
            s.receive((model, "1", None), document_id=doc)
        return _reply(_content())

    provider = _provider(tmp_path, transport)
    assert w.run_once(repository, provider) is True
    used = s.read("document", doc)
    assert (used["state"], used["recognized"], len(calls)) == ("USED", None, 1)
    assert ("LEASE_LOST" if photos == 1 else "no longer ours") in caplog.text
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]

    following = _queue(s, _photo())
    assert w.run_once(repository, provider) is True
    assert s.read("document", following)["state"] == "READY"
