from __future__ import annotations

import hashlib
import io
import zipfile
from base64 import b64decode

import pytest

from huahai_iot_admin.local_manual_parser import (
    DOCX_MEDIA_TYPE,
    MAX_INPUT_BYTES,
    MAX_TABLE_TEXT_CHARS,
    MAX_TEXT_CHARS,
    LocalParseError,
    _materialise_result,
    parse_manual,
)

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _docx(document_body: str, *, extra_entries: dict[str, bytes] | None = None) -> bytes:
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{W}"><w:body>{document_body}<w:sectPr/></w:body></w:document>'
    ).encode()
    content_types = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        b'<Override PartName="/word/document.xml" '
        b'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        b"</Types>"
    )
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("word/document.xml", document)
        for name, value in (extra_entries or {}).items():
            archive.writestr(name, value)
    return result.getvalue()


def _pdf(*, image_only: bool = False, table: bool = False) -> bytes:
    pytest.importorskip("reportlab")
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

    output = io.BytesIO()
    document = SimpleDocTemplate(output, pagesize=letter)
    if image_only:
        # One-pixel PNG: the page contains an image object but no text stream.
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfgen import canvas

        image_data = b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        image = ImageReader(io.BytesIO(image_data))
        canvas_instance = canvas.Canvas(output, pagesize=letter)
        canvas_instance.drawImage(image, 72, 720, width=inch, height=inch)
        canvas_instance.showPage()
        canvas_instance.save()
    elif table:
        styles = getSampleStyleSheet()
        document.build(
            [
                Paragraph("Sensor manual", styles["Heading1"]),
                Table(
                    [["Register", "Value"], ["temperature", "25 C"]],
                    style=TableStyle(
                        [
                            ("GRID", (0, 0), (-1, -1), 0.5, colors.black),
                            ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
                        ]
                    ),
                ),
            ]
        )
    else:
        from reportlab.pdfgen import canvas

        canvas_instance = canvas.Canvas(output, pagesize=letter)
        canvas_instance.drawString(72, 720, "Sensor manual local text")
        canvas_instance.showPage()
        canvas_instance.save()
    return output.getvalue()


def _replace_docx_document(content: bytes, document: bytes) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(content), "r") as source, zipfile.ZipFile(
        output, "w", compression=zipfile.ZIP_DEFLATED
    ) as destination:
        for info in source.infolist():
            value = document if info.filename == "word/document.xml" else source.read(info)
            destination.writestr(info.filename, value)
    return output.getvalue()


def test_docx_reads_paragraphs_and_table_cells_in_order() -> None:
    content = _docx(
        "<w:p><w:r><w:t>Before table</w:t></w:r></w:p>"
        "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Register</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>Value</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
        "<w:p><w:r><w:t>After table</w:t></w:r></w:p>"
    )

    result = parse_manual(content, DOCX_MEDIA_TYPE)

    assert result.pages[0].number == 1
    assert result.text == "Before table\nRegister\tValue\nAfter table"
    assert result.pages[0].tables == ((("Register", "Value"),),)
    assert result.tables == result.pages[0].tables
    assert result.unreadable_pages == ()
    assert result.needs_review is False


def test_generated_pdf_text_and_table_are_extracted_locally() -> None:
    result = parse_manual(_pdf(table=True), "application/pdf")

    assert "Sensor manual" in result.text
    assert any("Register" in cell for table in result.tables for row in table for cell in row)
    assert result.unreadable_pages == ()


def test_image_only_pdf_is_marked_unreadable_without_ai_fallback() -> None:
    result = parse_manual(_pdf(image_only=True), "application/pdf")

    assert result.pages[0].number == 1
    assert result.pages[0].text == ""
    assert result.unreadable_pages == (1,)
    assert result.needs_review is True


def test_docx_output_is_bounded_and_marks_truncation() -> None:
    # Deliberately use changing characters so the ZIP ratio guard does not
    # turn this output-limit fixture into an archive-bomb fixture.
    long_text = "".join(chr(0x4E00 + (index % 2000)) for index in range(MAX_TEXT_CHARS + 5000))
    content = _docx(f"<w:p><w:r><w:t>{long_text}</w:t></w:r></w:p>")

    result = parse_manual(content, DOCX_MEDIA_TYPE)

    assert result.truncated is True
    assert result.needs_review is True
    assert len(result.text) <= MAX_TEXT_CHARS
    assert len(result.pages[0].text) <= MAX_TEXT_CHARS


def test_table_budget_is_shared_across_pages() -> None:
    raw_pages = [
        (number, "", [[(f"cell-{number}-" + "x" * 4_000,)]], False)
        for number in range(1, 20)
    ]

    result = _materialise_result(raw_pages)

    table_text_length = sum(
        len(cell)
        for page in result.pages
        for table in page.tables
        for row in table
        for cell in row
    )
    assert table_text_length <= MAX_TABLE_TEXT_CHARS
    assert result.truncated is True
    assert result.needs_review is True
    assert result.pages[-1].tables == ()


def test_input_size_and_malformed_media_are_rejected() -> None:
    with pytest.raises(LocalParseError) as too_large:
        parse_manual(b"x" * (MAX_INPUT_BYTES + 1), DOCX_MEDIA_TYPE)
    assert too_large.value.code == "INPUT_TOO_LARGE"

    with pytest.raises(LocalParseError) as malformed:
        parse_manual(b"not a document", DOCX_MEDIA_TYPE)
    assert malformed.value.code == "MALFORMED_MEDIA"


def test_zip_entry_count_and_decompressed_limits_are_rejected() -> None:
    too_many_entries = io.BytesIO()
    with zipfile.ZipFile(too_many_entries, "w") as archive:
        for index in range(257):
            archive.writestr(f"entry-{index}.txt", b"")
    with pytest.raises(LocalParseError) as entry_error:
        parse_manual(too_many_entries.getvalue(), DOCX_MEDIA_TYPE)
    assert entry_error.value.code == "ZIP_ENTRY_LIMIT"

    # Repeated, incompressible-ish 1MiB blocks keep the compressed upload below
    # 8MiB while the declared decompressed total crosses the 32MiB ZIP limit.
    pattern = b"".join(hashlib.sha256(index.to_bytes(4, "big")).digest() for index in range(32_768))
    oversized_payload = pattern * 34
    oversized = io.BytesIO()
    with zipfile.ZipFile(oversized, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", b"x")
        archive.writestr("word/document.xml", oversized_payload)
    with pytest.raises(LocalParseError) as size_error:
        parse_manual(oversized.getvalue(), DOCX_MEDIA_TYPE)
    assert size_error.value.code in {"ZIP_DECOMPRESSED_LIMIT", "INPUT_TOO_LARGE"}


def test_dtd_external_relationship_and_embedded_content_are_rejected() -> None:
    dtd_doc = _docx(
        '<!DOCTYPE w:document [<!ENTITY x SYSTEM "file:///tmp/x">]>'
        '<w:p><w:r><w:t>&amp;x;</w:t></w:r></w:p>'
    )
    with pytest.raises(LocalParseError) as dtd_error:
        parse_manual(dtd_doc, DOCX_MEDIA_TYPE)
    assert dtd_error.value.code in {"UNSAFE_XML", "MALFORMED_MEDIA"}

    rels = (
        b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        b'<Relationship Id="rId1" TargetMode="External" Target="https://example.invalid"/>'
        b"</Relationships>"
    )
    with pytest.raises(LocalParseError) as relation_error:
        parse_manual(
            _docx(
                "<w:p><w:r><w:t>x</w:t></w:r></w:p>",
                extra_entries={"word/_rels/document.xml.rels": rels},
            ),
            DOCX_MEDIA_TYPE,
        )
    assert relation_error.value.code == "UNSUPPORTED_EXTERNAL_RELATIONSHIP"

    with pytest.raises(LocalParseError) as embedded_error:
        parse_manual(
            _docx(
                "<w:p><w:r><w:t>x</w:t></w:r></w:p>",
                extra_entries={"word/embeddings/oleObject1.bin": b"x"},
            ),
            DOCX_MEDIA_TYPE,
        )
    assert embedded_error.value.code == "UNSUPPORTED_EMBEDDED_CONTENT"


def test_utf16_xml_is_rejected_before_dtd_processing() -> None:
    document = (
        '<?xml version="1.0" encoding="UTF-16"?>'
        '<!DOCTYPE w:document [<!ENTITY x SYSTEM "file:///tmp/x">]>'
        f'<w:document xmlns:w="{W}"><w:body><w:p><w:r><w:t>x</w:t></w:r></w:p></w:body></w:document>'
    ).encode("utf-16")

    with pytest.raises(LocalParseError) as error:
        parse_manual(_replace_docx_document(_docx(""), document), DOCX_MEDIA_TYPE)
    assert error.value.code == "UNSAFE_XML"


def test_numeric_external_relationship_and_macro_payloads_are_rejected() -> None:
    rels = (
        b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        b'<Relationship Id="rId1" TargetMode="&#69;xternal" Target="https://example.invalid"/>'
        b"</Relationships>"
    )
    with pytest.raises(LocalParseError) as relation_error:
        parse_manual(
            _docx(
                "<w:p><w:r><w:t>x</w:t></w:r></w:p>",
                extra_entries={"word/_rels/document.xml.rels": rels},
            ),
            DOCX_MEDIA_TYPE,
        )
    assert relation_error.value.code == "UNSUPPORTED_EXTERNAL_RELATIONSHIP"

    for entry_name in ("word/vbaProject.bin", "word/macropack/project.bin"):
        with pytest.raises(LocalParseError) as embedded_error:
            parse_manual(
                _docx(
                    "<w:p><w:r><w:t>x</w:t></w:r></w:p>",
                    extra_entries={entry_name: b"macro"},
                ),
                DOCX_MEDIA_TYPE,
            )
        assert embedded_error.value.code == "UNSUPPORTED_EMBEDDED_CONTENT"
