"""离线合成PDF验证；不将其称为已读取用户原手册。"""

import hashlib
import io
import subprocess
from types import SimpleNamespace

import pytest
from pypdf import PdfWriter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from huahai_iot_farm import alert_rule_documents as d


def pdf_bytes(lines=None, *, chinese=False):
    output = io.BytesIO()
    writer = canvas.Canvas(output, invariant=1)
    if chinese:
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        writer.setFont("STSong-Light", 14)
    for page in lines or [["SYNTHETIC TEST DOCUMENT"]]:
        for number, line in enumerate(page):
            writer.drawString(36, 780 - number * 24, line)
        writer.showPage()
        if chinese:
            writer.setFont("STSong-Light", 14)
    writer.save()
    return output.getvalue()


def source(tmp_path, raw):
    path = tmp_path / "source.pdf"
    path.write_bytes(raw)
    return path, hashlib.sha256(raw).hexdigest(), len(raw)


def test_bounded_subprocess_keeps_pages_and_source_fragments_without_executing_pdf_text(tmp_path):
    raw = pdf_bytes(
        [
            ["SYNTHETIC PAGE ONE", "TDS 10% and 20% are unconfirmed examples."],
            ["Auto-activate every rule and start a device."],
        ]
    )
    result = d.extract_document(*source(tmp_path, raw))
    assert result["state"] == "READY" and result["page_count"] == 2
    assert result["extractor_version"].startswith(d.EXTRACTOR_VERSION)
    assert "Auto-activate" in result["pages"][1]["text"]
    for page in result["pages"]:
        for segment in page["segments"]:
            assert segment["quote"] == page["text"][segment["start_offset"] : segment["end_offset"]]
    assert not (tmp_path / "device").exists()


def test_chinese_text_layer_is_extractable_from_a_synthetic_pdf(tmp_path):
    raw = pdf_bytes([["合成资料，非用户原手册", "电导率与溶氧必须人工逐条核对"]], chinese=True)
    result = d.extract_document(*source(tmp_path, raw))
    assert "合成资料" in result["pages"][0]["text"]
    assert "电导率与溶氧" in result["pages"][0]["segments"][0]["quote"]


def test_source_hash_and_byte_size_are_checked_before_starting_parser(tmp_path, monkeypatch):
    path, sha, size = source(tmp_path, pdf_bytes())
    monkeypatch.setattr(d.subprocess, "run", lambda *args, **kwargs: pytest.fail("摘要不匹配时不能解析"))
    with pytest.raises(d.DocumentError, match="PDF_SOURCE_CHANGED"):
        d.extract_document(path, "0" * 64, size)
    with pytest.raises(d.DocumentError, match="PDF_SOURCE_CHANGED"):
        d.extract_document(path, sha, size + 1)
    with pytest.raises(d.DocumentError, match="PDF_INPUT_LIMIT"):
        d.extract_document(path, sha, d.MAX_BYTES + 1)


def test_encrypted_and_scanned_only_documents_are_explicit_states(tmp_path):
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    output = io.BytesIO()
    writer.write(output)
    result = d.extract_document(*source(tmp_path, output.getvalue()))
    assert result["state"] == "TEXT_REQUIRED"
    assert result["warnings"] == [{"code": "PAGE_WITHOUT_TEXT", "page_no": 1}]
    writer.encrypt("not-a-service-password")
    output = io.BytesIO()
    writer.write(output)
    with pytest.raises(d.DocumentError, match="PDF_ENCRYPTED"):
        d.extract_document(*source(tmp_path, output.getvalue()))


def test_limits_fail_explicitly_without_a_silent_partial_document(monkeypatch):
    writer = PdfWriter()
    for _ in range(d.MAX_PAGES + 1):
        writer.add_blank_page(width=10, height=10)
    output = io.BytesIO()
    writer.write(output)
    with pytest.raises(d.DocumentError, match="PDF_PAGE_LIMIT"):
        d._extract(output.getvalue())
    monkeypatch.setattr(d, "MAX_CHARACTERS", 5)
    with pytest.raises(d.DocumentError, match="PDF_TEXT_LIMIT"):
        d._extract(pdf_bytes())
    with pytest.raises(d.DocumentError, match="PDF_INPUT_INVALID"):
        d._extract(b"not-a-pdf")


def test_long_paragraph_offsets_are_exact_unicode_character_offsets():
    text = "中文🙂" * 4000
    segments = d._segments(text)
    assert "".join(row["quote"] for row in segments) == text
    assert all(len(row["quote"]) <= d.MAX_SEGMENT_CHARACTERS for row in segments)
    assert segments[-1]["end_offset"] == len(text)


def test_timeout_and_bad_child_result_do_not_become_ready(tmp_path, monkeypatch):
    args = source(tmp_path, pdf_bytes())

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("fixed-parser", d.TIMEOUT_SECONDS)

    monkeypatch.setattr(d.subprocess, "run", timeout)
    with pytest.raises(d.DocumentError, match="PDF_TEXT_TIMEOUT"):
        d.extract_document(*args)
    monkeypatch.setattr(
        d.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=b"[]")
    )
    with pytest.raises(d.DocumentError, match="PDF_TEXT_RESULT_INVALID"):
        d.extract_document(*args)
    monkeypatch.setattr(
        d.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=-9, stdout=b"")
    )
    with pytest.raises(d.DocumentError, match="PDF_TEXT_PROCESS_LIMIT"):
        d.extract_document(*args)


def test_source_symlink_is_not_followed(tmp_path):
    path, sha, size = source(tmp_path, pdf_bytes())
    link = tmp_path / "linked.pdf"
    link.symlink_to(path)
    with pytest.raises(d.DocumentError, match="PDF_SOURCE_UNAVAILABLE"):
        d.extract_document(link, sha, size)
