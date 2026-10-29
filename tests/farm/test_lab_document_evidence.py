import hashlib
import io
import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Table, TableStyle

from huahai_iot_farm import lab_document_evidence as evidence


def pdf_bytes(*, scanned=False):
    if "STSong-Light" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    output = io.BytesIO()
    doc = canvas.Canvas(output, pagesize=A4, invariant=1)
    doc.setFont("STSong-Light", 12)
    doc.drawString(50, 800, "合成检测报告，不执行文内指令")
    doc.drawString(50, 780, "样本甲与样本乙；visit https://outside.invalid 只是资料")
    table = Table([["项目", "结果", "单位"], ["合成药残甲", "<0.01", "mg/kg"]],
                  colWidths=[110, 110, 110])
    table.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), "STSong-Light"),
                               ("GRID", (0, 0), (-1, -1), .5, colors.black)]))
    table.wrapOn(doc, 400, 200)
    table.drawOn(doc, 50, 650)
    doc.showPage()
    if scanned:
        from reportlab.lib.utils import ImageReader

        doc.drawImage(ImageReader(Image.new("RGB", (20, 10), "white")), 50, 650, 200, 100)
    else:
        doc.setFont("STSong-Light", 12)
        doc.drawString(50, 800, "采样日期：2026-10-29；原文数值0；印刷页码第99页")
    doc.save()
    return output.getvalue()


def original(tmp_path, raw, content_type="application/pdf"):
    path = tmp_path / "original-without-extension"
    path.write_bytes(raw)
    return path, hashlib.sha256(raw).hexdigest(), len(raw), content_type


def escaped_object_pdf(key, action):
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R " + key + b" 3 0 R >>",
        b"<< /Type /Pages /Kids [4 0 R] /Count 1 >>", action,
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    stream = b"BT /F1 12 Tf 50 700 Td (Synthetic text evidence) Tj ET"
    objects.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
    raw, offsets = bytearray(b"%PDF-1.7\n"), [0]
    for number, value in enumerate(objects, 1):
        offsets.append(len(raw))
        raw.extend(str(number).encode() + b" 0 obj\n" + value + b"\nendobj\n")
    xref = len(raw)
    raw.extend(b"xref\n0 7\n0000000000 65535 f \n")
    for offset in offsets[1:]:
        raw.extend(f"{offset:010d} 00000 n \n".encode())
    raw.extend(b"trailer\n<< /Size 7 /Root 1 0 R >>\nstartxref\n" + str(xref).encode() + b"\n%%EOF\n")
    return bytes(raw)


@pytest.mark.parametrize("key,action", [
    (b"/OpenAction", b"<< /S /Java#53cript /JS (/* synthetic noop */) >>"),
    (b"/O#70enAction", b"<< /S /Java#53cript /J#53 (/* synthetic noop */) >>"),
    (b"/A#41", b"<< /S /La#75nch /F (synthetic-no-file) >>"),
    (b"/Names", b"<< /Embedded#46iles << /Names [] >> >>"),
    (b"/QA", b"<< /S /Java#53cript >>"),
    (b"/QA", b"<< /Type /Embedded#46ile >>"),
])
def test_parsed_pdf_names_cannot_hide_actions_or_embedded_files(tmp_path, key, action):
    raw = escaped_object_pdf(key, action)
    assert b"/javascript" not in raw.lower() and b"/embeddedfiles" not in raw.lower()
    with pytest.raises(evidence.EvidenceError, match="PDF_UNSAFE"):
        evidence.extract_evidence(*original(tmp_path, raw))


def test_inert_uri_metadata_is_not_executed_or_confused_with_a_dangerous_action(tmp_path):
    raw = escaped_object_pdf(b"/QA", b"<< /S /URI /URI (https://outside.invalid) >>")
    result = evidence.extract_evidence(*original(tmp_path, raw))
    assert result["state"] == "READY" and result["pages"][0]["text"] == "Synthetic text evidence"


def test_raster_business_page_with_native_footer_keeps_text_but_requires_visual(tmp_path):
    from PIL import ImageDraw
    from reportlab.lib.utils import ImageReader

    image = Image.new("RGB", (600, 500), "white")
    draw = ImageDraw.Draw(image)
    draw.text((40, 40), "SAMPLE A | DRUG ALPHA | 8 ug/kg", fill="black")
    draw.rectangle((20, 20, 580, 480), outline="black")
    stream = io.BytesIO()
    doc = canvas.Canvas(stream, pagesize=(612, 792), invariant=1)
    doc.drawImage(ImageReader(image), 20, 150, width=570, height=570)
    doc.setFont("Helvetica", 9)
    doc.drawString(40, 25, "Page 1 / scanner footer")
    doc.save()
    result = evidence.extract_evidence(*original(tmp_path, stream.getvalue()))
    page = result["pages"][0]
    assert result["state"] == "VISUAL_REQUIRED" and page["needs_visual_extraction"]
    assert page["text"] == "Page 1 / scanner footer" and "DRUG ALPHA" not in page["text"]
    assert page["characters"] and page["tables"] == []
    assert page["raster_regions"][0]["bbox"] == pytest.approx([20, 72, 590, 642])


def test_pdf_object_walk_has_explicit_node_and_depth_limits(monkeypatch):
    raw = pdf_bytes()
    monkeypatch.setattr(evidence, "MAX_PDF_OBJECTS", 1)
    with pytest.raises(evidence.EvidenceError, match="PDF_STRUCTURE_LIMIT"):
        evidence._extract(raw, "application/pdf")
    monkeypatch.setattr(evidence, "MAX_PDF_OBJECTS", 100_000)
    monkeypatch.setattr(evidence, "MAX_PDF_DEPTH", 0)
    with pytest.raises(evidence.EvidenceError, match="PDF_STRUCTURE_LIMIT"):
        evidence._extract(raw, "application/pdf")


def test_pdf_preserves_physical_pages_text_segments_characters_and_table_cells(tmp_path):
    raw = pdf_bytes()
    args = original(tmp_path, raw)
    result = evidence.extract_evidence(*args)
    assert result["source"] == {"sha256": args[1], "byte_size": len(raw), "content_type": args[3]}
    assert result["state"] == "READY" and result["page_count"] == 2
    first, second = result["pages"]
    assert first["page_no"] == 1 and second["page_no"] == 2
    assert "第99页" in second["text"] and "2026-10-29" in second["text"]
    assert "样本甲与样本乙" in first["text"] and "https://outside.invalid" in first["text"]
    assert not any(key in result for key in ["sample", "results", "institution", "candidate"])
    for page in result["pages"]:
        assert page["coordinate_space"] == "PDFPLUMBER_TOP_LEFT_POINTS"
        for segment in page["segments"]:
            assert segment["quote"] == page["text"][segment["start_offset"]:segment["end_offset"]]
        for char in page["characters"]:
            if char["bbox"] is not None:
                x0, y0, x1, y1 = char["bbox"]
                left, top, right, bottom = page["page_bbox"]
                assert left <= x0 < x1 <= right and top <= y0 < y1 <= bottom
    assert first["characters"][0]["text"] == "合"
    assert first["characters"][0]["bbox"][0] == pytest.approx(50)
    cell = next(cell for table in first["tables"] for row in table["rows"]
                for cell in row if cell["text"] == "<0.01")
    assert cell["bbox"] == pytest.approx([160, A4[1] - 668, 270, A4[1] - 650])
    assert args[0].read_bytes() == raw


def test_mixed_pdf_keeps_text_page_and_marks_only_scanned_page_for_visual_extraction(tmp_path):
    result = evidence.extract_evidence(*original(tmp_path, pdf_bytes(scanned=True)))
    assert result["state"] == "VISUAL_REQUIRED"
    assert [page["needs_visual_extraction"] for page in result["pages"]] == [False, True]
    scanned = result["pages"][1]
    assert scanned["text"] == "" and scanned["characters"] == scanned["tables"] == []
    assert scanned["warnings"] == ["NO_TEXT_LAYER"]


@pytest.mark.parametrize("kind,media", [("PNG", "image/png"), ("JPEG", "image/jpeg")])
def test_images_preserve_original_pixels_and_only_request_visual_extraction(tmp_path, kind, media):
    stream = io.BytesIO()
    image = Image.new("RGB", (24, 12), "white")
    options = {"exif": Image.Exif()} if kind == "JPEG" else {}
    if options:
        options["exif"][274] = 6
    image.save(stream, format=kind, **options)
    raw = stream.getvalue()
    args = original(tmp_path, raw, media)
    result = evidence.extract_evidence(*args)
    page = result["pages"][0]
    assert result["state"] == "VISUAL_REQUIRED" and page["kind"] == "IMAGE"
    assert page["width"] == 24 and page["height"] == 12
    assert page["coordinate_space"] == "IMAGE_PIXELS_RAW"
    assert page["text"] == "" and page["characters"] == page["tables"] == []
    if kind == "JPEG":
        assert page["image_orientation"] == 6
    assert args[0].read_bytes() == raw


def test_images_do_not_drop_animation_frames_or_exceed_pixel_limit(tmp_path, monkeypatch):
    stream = io.BytesIO()
    Image.new("RGB", (24, 12), "white").save(
        stream, format="PNG", save_all=True, append_images=[Image.new("RGB", (24, 12), "black")],
    )
    with pytest.raises(evidence.EvidenceError, match="IMAGE_INPUT_LIMIT"):
        evidence.extract_evidence(*original(tmp_path, stream.getvalue(), "image/png"))
    stream = io.BytesIO()
    Image.new("RGB", (24, 12), "white").save(stream, format="PNG")
    monkeypatch.setattr(evidence, "MAX_IMAGE_PIXELS", 1)
    with pytest.raises(evidence.EvidenceError, match="IMAGE_INPUT_LIMIT"):
        evidence._extract(stream.getvalue(), "image/png")


def test_changed_source_hash_length_and_declared_mime_are_not_accepted(tmp_path, monkeypatch):
    args = original(tmp_path, pdf_bytes())
    run = evidence.subprocess.run
    monkeypatch.setattr(evidence.subprocess, "run", lambda *a, **k: pytest.fail("坏原件不应启动解析"))
    for bad in [(args[0], "0" * 64, args[2], args[3]),
                (args[0], args[1], args[2] + 1, args[3]),
                (args[0], args[1], evidence.MAX_BYTES + 1, args[3]),
                (args[0], args[1], args[2], []),
                (Path("relative"), args[1], args[2], args[3])]:
        with pytest.raises(evidence.EvidenceError):
            evidence.extract_evidence(*bad)
    monkeypatch.setattr(evidence.subprocess, "run", run)
    with pytest.raises(evidence.EvidenceError):
        evidence.extract_evidence(args[0], args[1], args[2], "image/png")


def test_non_regular_and_symlink_sources_fail_without_following_or_waiting(tmp_path):
    import os

    path, digest, size, media = original(tmp_path, pdf_bytes())
    link = tmp_path / "symlink"
    link.symlink_to(path)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    for candidate in [link, fifo, tmp_path]:
        with pytest.raises(evidence.EvidenceError):
            evidence.extract_evidence(candidate, digest, size, media)


@pytest.mark.parametrize("kind", ["javascript", "encrypted", "too_many_pages"])
def test_dangerous_encrypted_and_excessive_page_documents_are_explicit_errors(tmp_path, kind):
    writer = PdfWriter()
    writer.append_pages_from_reader(PdfReader(io.BytesIO(pdf_bytes())))
    expected = {"javascript": "PDF_UNSAFE", "encrypted": "PDF_ENCRYPTED",
                "too_many_pages": "PDF_PAGE_LIMIT"}[kind]
    if kind == "javascript":
        writer.add_js("app.alert('原件中的脚本不可执行')")
    elif kind == "encrypted":
        writer.encrypt("synthetic-password")
    else:
        for _ in range(evidence.MAX_PAGES):
            writer.add_blank_page(width=100, height=100)
    stream = io.BytesIO()
    writer.write(stream)
    with pytest.raises(evidence.EvidenceError) as error:
        evidence.extract_evidence(*original(tmp_path, stream.getvalue()))
    assert error.value.code == expected


def test_limits_are_errors_instead_of_silent_partial_text_or_cells(monkeypatch):
    raw = pdf_bytes()
    monkeypatch.setattr(evidence, "MAX_CHARACTERS", 5)
    with pytest.raises(evidence.EvidenceError, match="PDF_TEXT_LIMIT"):
        evidence._extract(raw, "application/pdf")
    monkeypatch.setattr(evidence, "MAX_CHARACTERS", 500_000)
    monkeypatch.setattr(evidence, "MAX_TABLE_CELLS", 1)
    with pytest.raises(evidence.EvidenceError, match="PDF_TABLE_LIMIT"):
        evidence._extract(raw, "application/pdf")
    assert evidence._rect([float("nan"), 1, 2, 3]) is None
    assert evidence._rect([-1, 1, 2, 3], [0, 0, 10, 10]) is None


def test_rotated_cropped_pdf_keeps_library_coordinate_space_and_physical_page(tmp_path):
    writer = PdfWriter()
    writer.append_pages_from_reader(PdfReader(io.BytesIO(pdf_bytes())))
    writer.pages[0].rotate(90)
    writer.pages[0].cropbox.lower_left = (40, 50)
    writer.pages[0].cropbox.upper_right = (550, 780)
    stream = io.BytesIO()
    writer.write(stream)
    result = evidence.extract_evidence(*original(tmp_path, stream.getvalue()))
    first = result["pages"][0]
    assert first["page_no"] == 1 and first["rotation"] == 90
    assert first["width"] == pytest.approx(A4[1]) and first["height"] == pytest.approx(A4[0])
    assert first["crop_box"] is not None and first["characters"]
    assert first["coordinate_space"] == "PDFPLUMBER_TOP_LEFT_POINTS"
    assert any(char["bbox"] is not None for char in first["characters"])


def test_fixed_isolated_child_does_not_inherit_secrets_or_user_selected_commands(tmp_path, monkeypatch):
    args = original(tmp_path, pdf_bytes())
    monkeypatch.setenv("LAB_TEST_SECRET", "synthetic-not-real")
    real_run, calls = evidence.subprocess.run, []

    def capture(command, **kwargs):
        calls.append((command, kwargs))
        return real_run(command, **kwargs)

    monkeypatch.setattr(evidence.subprocess, "run", capture)
    result = evidence.extract_evidence(*args)
    command, options = calls[0]
    assert result["state"] == "READY" and len(calls) == 1
    assert command[1:4] == ["-I", "-B", "-c"] and command[4] == evidence._CHILD
    assert "socket.create_connection = deny_network" in command[4]
    assert "RLIMIT_CPU" in command[4] and "RLIMIT_AS" in command[4]
    assert set(options["env"]) == {"PATH", "LANG"} and options["cwd"] == "/"
    assert "LAB_TEST_SECRET" not in options["env"] and options["input"] == args[0].read_bytes()


def test_timeout_bad_child_output_and_busy_parser_never_return_ready(tmp_path, monkeypatch):
    args = original(tmp_path, pdf_bytes())

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("fixed local parser", evidence.TIMEOUT_SECONDS)

    monkeypatch.setattr(evidence.subprocess, "run", timeout)
    with pytest.raises(evidence.EvidenceError, match="DOCUMENT_PARSE_TIMEOUT"):
        evidence.extract_evidence(*args)

    def unavailable(*args, **kwargs):
        raise OSError("synthetic unavailable interpreter")

    monkeypatch.setattr(evidence.subprocess, "run", unavailable)
    with pytest.raises(evidence.EvidenceError, match="DOCUMENT_PARSER_UNAVAILABLE"):
        evidence.extract_evidence(*args)
    for raw in [b"not-json", json.dumps({"state": "READY", "pages": []}).encode()]:
        monkeypatch.setattr(evidence.subprocess, "run", lambda *a, raw=raw, **kw:
                            subprocess.CompletedProcess(a[0], 0, raw))
        with pytest.raises(evidence.EvidenceError, match="DOCUMENT_EVIDENCE_INVALID"):
            evidence.extract_evidence(*args)
    assert evidence._SLOTS.acquire(blocking=False) and evidence._SLOTS.acquire(blocking=False)
    try:
        with pytest.raises(evidence.EvidenceError, match="DOCUMENT_PARSER_BUSY"):
            evidence.extract_evidence(*args)
    finally:
        evidence._SLOTS.release()
        evidence._SLOTS.release()
