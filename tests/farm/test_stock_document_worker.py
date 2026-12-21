"""进出库单据识别进程：领取 → 逐页识别 → 写回（假数据库、假模型；PDF 用真的隔离子进程转图）。"""

from __future__ import annotations

import io
import json
import logging
import threading
from contextlib import contextmanager
from uuid import uuid4

import psycopg
import pytest
from PIL import Image
from psycopg.types.json import Jsonb
from reportlab.pdfgen.canvas import Canvas

from huahai_iot_farm import stock_document_worker as w
from huahai_iot_farm.kb_recognition_provider import KbProviderError
from huahai_iot_farm.stock_document_provider import parse_page

SECRET = "供应商甲"


def _photo(size=(3000, 1500)):
    buffer = io.BytesIO()
    Image.new("L", size, "white").save(buffer, "JPEG")
    return "image/jpeg", buffer.getvalue()


def _pdf(pages, size=(300, 400)):
    buffer = io.BytesIO()
    canvas = Canvas(buffer, pagesize=size)
    for number in range(pages):
        canvas.drawString(10, 30, f"synthetic {number}")
        canvas.showPage()
    canvas.save()
    return w.PDF, buffer.getvalue()


class _Database:
    """假连接：只认三个函数和账号核对，记下调用。"""

    def __init__(self, *files, account=w.LOGIN, saved=True):
        self.files, self.account, self.saved = files, account, saved
        self.job = {
            "document_id": str(uuid4()), "lease_token": str(uuid4()), "purpose": "RECEIPT",
            "attempt_no": 2,
            "files": [{"file_no": n, "content_type": kind, "byte_size": len(raw), "sha256": ""}
                      for n, (kind, raw) in enumerate(files, 1)],
        }
        self.claims, self.finished = 0, []

    @contextmanager
    def connect(self):
        yield self

    @contextmanager
    def cursor(self, row_factory):
        yield self

    def execute(self, query, args=()):
        text = query if isinstance(query, str) else query.as_string(None)
        if "session_user" in text:
            self.row = (self.account, self.account)
        elif text == 'SELECT "stock"."recognition_claim"()':
            self.claims += 1
            self.row = (self.job if self.claims == 1 else None,)
        elif text == 'SELECT "stock"."recognition_file"(%s,%s,%s)':
            self._check_lease(args)
            self.row = (self.files[args[2] - 1][1],)
        elif text == 'SELECT "stock"."recognition_finish"(%s,%s,%s,%s,%s)':
            self._check_lease(args)
            recognized = args[3].obj if isinstance(args[3], Jsonb) else args[3]
            self.finished.append((args[2], recognized, args[4]))
            self.row = (self.saved,)
        return self

    def _check_lease(self, args):
        assert (str(args[0]), str(args[1])) == (self.job["document_id"], self.job["lease_token"])

    def fetchone(self):
        return self.row


class _Provider:
    """每页给一个回答或异常。"""

    def __init__(self, *replies):
        self.replies, self.images = list(replies), []

    def read_page(self, jpeg, purpose):
        assert purpose == "RECEIPT"
        self.images.append(jpeg)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def _page(name="溶氧探头"):
    return parse_page(json.dumps({"party_name": SECRET, "phone": "13800000000",
                                  "unclear": ["lines.0.unit_price"],
                                  "lines": [{"name": name, "quantity": "1"}]}))


def _run(database, provider):
    assert w.run_once(w.StockDocumentRepository(database.connect), provider) is True
    [result] = database.finished
    return result


def test_photo_and_pdf_pages_are_numbered_and_merged():
    database = _Database(_photo(), _pdf(2))
    provider = _Provider(_page("盒子"), _page("探头"), _page("线缆"))
    outcome, recognized, code = _run(database, provider)
    assert (outcome, code) == ("READY", None)
    assert recognized["pages"] == [{"file_no": 1, "page_no": 1, "ok": True},
                                   {"file_no": 2, "page_no": 2, "ok": True},
                                   {"file_no": 2, "page_no": 3, "ok": True}]
    assert [(line["page_no"], line["name"]) for line in recognized["lines"]] == [
        (1, "盒子"), (2, "探头"), (3, "线缆")]
    assert recognized["unclear"] == ["lines.0.unit_price", "lines.1.unit_price", "lines.2.unit_price"]
    with Image.open(io.BytesIO(provider.images[0])) as image:
        assert image.size == (2000, 1000)


def test_pdf_made_from_a_photo_is_shrunk_not_refused():
    provider = _Provider(_page("盒子"))
    assert _run(_Database(_pdf(1, (3024, 4032))), provider)[0] == "READY"
    with Image.open(io.BytesIO(provider.images[0])) as image:
        assert image.width / image.height == pytest.approx(0.75, abs=0.01)
        assert 5_500_000 < image.width * image.height <= 6_000_000


def test_partial_failure_marks_only_that_page_and_logs_no_content(caplog):
    caplog.set_level(logging.INFO)
    database = _Database(_photo(), _photo(), (w.PDF, b"%PDF-broken"))
    provider = _Provider(KbProviderError("KB_RECOGNITION_PROVIDER_TIMEOUT", True), _page())
    outcome, recognized, code = _run(database, provider)
    assert (outcome, code, len(provider.images)) == ("READY", None, 2)
    assert [page["ok"] for page in recognized["pages"]] == [False, True, False]
    assert "PROVIDER_TIMEOUT" in caplog.text
    for private in (SECRET, "溶氧探头", "13800000000", database.job["lease_token"], "/"):
        assert private not in caplog.text


def test_metering_uses_attempt_from_claim(monkeypatch):
    calls = []

    @contextmanager
    def record(feature, **identity):
        calls.append((feature, identity))
        yield

    monkeypatch.setattr(w, "billing_call", record)
    database = _Database(_photo())
    _run(database, _Provider(_page()))
    source = f"{database.job['document_id']}:1"
    assert calls == [("STOCK_DOCUMENT", {"tenant_id": None, "source_id": source, "attempt": 2})]


def test_every_page_failed():
    provider = _Provider(KbProviderError("KB_RECOGNITION_PROVIDER_FAILED", True))
    assert _run(_Database(_photo()), provider) == ("FAILED", None, "STOCK_RECOGNITION_FAILED")


def test_nothing_readable_never_calls_the_model():
    # 第三个文件 3 页，但数页失败：不能只读第一页当成全部
    database = _Database(_photo((10_000, 5_001)), (w.PDF, b"%PDF-broken"), _pdf(3))
    provider = _Provider()
    count = w._pdf_page_count

    def fail_on_third(content):
        if content == database.files[2][1]:
            raise w.EvidenceError("PDF_UNSAFE")
        return count(content)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(w, "_pdf_page_count", fail_on_third)
        assert _run(database, provider) == ("FAILED", None, "STOCK_DOCUMENT_UNREADABLE")
    assert provider.images == []


@pytest.mark.parametrize("saved", [True, False])
def test_finish_is_retried_without_calling_the_model_again(monkeypatch, caplog, saved):
    caplog.set_level(logging.INFO)
    waits = []
    monkeypatch.setattr(w.time, "sleep", waits.append)
    database, provider = _Database(_photo(), saved=saved), _Provider(_page())
    repository = w.StockDocumentRepository(database.connect)
    finish, attempts = repository.finish, []

    def flaky(*args):
        attempts.append(args)
        if len(attempts) < 3:
            raise psycopg.OperationalError("connection lost")
        return finish(*args)

    repository.finish = flaky
    assert w.run_once(repository, provider) is True
    assert len(attempts) == 3 and len(waits) == 2 and len(provider.images) == 1
    assert database.finished[0][0] == "READY"
    assert ("READY OK" if saved else "READY ALREADY_FINISHED") in caplog.text
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


def test_finish_stops_retrying_when_lease_ends(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(w.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(w.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    repository = w.StockDocumentRepository(_Database(_photo()).connect)

    def down(*_args):
        raise psycopg.OperationalError("connection lost")

    repository.finish = down
    with pytest.raises(psycopg.OperationalError):
        w.run_once(repository, _Provider(_page()))
    assert w.LEASE_SECONDS - 2 * w.FINISH_RETRY_SECONDS <= now[0] < w.LEASE_SECONDS


def test_too_many_pages_calls_nothing():
    provider = _Provider()
    assert _run(_Database(_photo(), _pdf(10)), provider) == ("FAILED", None, "STOCK_DOCUMENT_PAGES")
    assert provider.images == []


def test_short_lease_stops_calling_and_keeps_what_was_read(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(w.time, "monotonic", lambda: now[0])

    class Slow(_Provider):
        def read_page(self, jpeg, purpose):
            now[0] += w.LEASE_SECONDS - w.MIN_LEASE_FOR_PAGE + 1
            return super().read_page(jpeg, purpose)

    provider = Slow(_page(), _page())
    outcome, recognized, _ = _run(_Database(_photo(), _photo()), provider)
    assert outcome == "READY" and len(provider.images) == 1
    assert [page["ok"] for page in recognized["pages"]] == [True, False]


def test_wrong_account_and_switch_off():
    with pytest.raises(RuntimeError):
        w.StockDocumentRepository(_Database(account="huahai_farm_runtime").connect).verify_account()
    database, stopping = _Database(_photo()), threading.Event()
    stopping.set()
    w.StockDocumentRepository(database.connect).verify_account()
    w.run_forever(w.StockDocumentRepository(database.connect), None, stopping)
    assert database.claims == 0
