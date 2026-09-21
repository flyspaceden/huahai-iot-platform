"""Bounded, local-only parsing for sensor manuals.

This module deliberately does *not* interpret a manual.  It only extracts the
text and table cells which are already present in a PDF or an OOXML document.
Images are outside this boundary: a PDF page with no extractable text is
returned as unreadable and is flagged for human review.  No model, network
client, subprocess, or file path is used here.

The parser is kept independent from the admin API so the service can execute
it in its own resource-limited worker.  All limits below are applied before a
document is handed to an optional third-party parser and again while results
are materialised.
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass
from typing import TypeAlias
from xml.etree import ElementTree as StdElementTree

# Upload and parser limits.  Keep these values local to the parser: changing
# an HTTP upload limit must not accidentally widen the archive or output limit.
MAX_INPUT_BYTES = 8 * 1024 * 1024
MAX_PAGES = 64
MAX_ZIP_ENTRIES = 256
MAX_ZIP_DECOMPRESSED_BYTES = 32 * 1024 * 1024
MAX_ZIP_COMPRESSION_RATIO = 100
MAX_TEXT_CHARS = 32_000
MAX_TABLE_CELLS = 32_000
MAX_TABLE_TEXT_CHARS = 32_000
MAX_TABLE_CELL_CHARS = 8_192

TRUNCATION_MARKER = "[LOCAL_PARSE_TRUNCATED]"

PDF_MEDIA_TYPE = "application/pdf"
DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

Table: TypeAlias = tuple[tuple[str, ...], ...]
Tables: TypeAlias = tuple[Table, ...]


class LocalParseError(ValueError):
    """A stable, non-secret parser failure.

    ``code`` is intentionally suitable for an API error envelope.  The error
    message contains no filename, document bytes, or parser internals.
    ``reason_code`` is retained as a small compatibility alias for callers
    which use the naming convention of the surrounding admin modules.
    """

    def __init__(self, code: str, message: str | None = None) -> None:
        if not isinstance(code, str) or not code:
            code = "LOCAL_PARSE_ERROR"
        self.code = code
        self.reason_code = code
        super().__init__(message or code)


@dataclass(frozen=True, slots=True)
class ParsedPage:
    """Text and tables extracted from one logical PDF/DOCX page.

    For DOCX, page 1 means the logical document stream.  OOXML does not carry
    reliable pagination, so this parser does not invent physical page numbers.
    """

    number: int
    text: str
    tables: Tables = ()


@dataclass(frozen=True, slots=True)
class ParsedManual:
    """The local extraction result.

    ``pages``, ``unreadable_pages`` and ``truncated`` are the stable core
    fields used by the worker boundary.  ``text``, ``tables`` and
    ``needs_review`` are denormalised convenience fields for API/UI callers.
    """

    pages: tuple[ParsedPage, ...]
    unreadable_pages: tuple[int, ...]
    truncated: bool
    text: str = ""
    tables: Tables = ()
    needs_review: bool = False

    @property
    def page_count(self) -> int:
        return len(self.pages)


# A few callers use the more explicit result name.  Keep it as an alias so
# there is one result type and no conversion layer which could lose flags.
LocalManualParseResult = ParsedManual
ManualParseResult = ParsedManual


_XML_DTD_RE = re.compile(rb"<!\s*(?:doctype|entity)\b", re.IGNORECASE)
_XML_EXTERNAL_DECL_RE = re.compile(rb"\b(?:system|public)\b", re.IGNORECASE)


def parse_manual(content: bytes, media_type: str) -> ParsedManual:
    """Extract a PDF or DOCX manual using only local parser libraries.

    ``content`` must be the already bounded upload bytes.  The function never
    opens a path, contacts a provider, or sends a page to an image model.
    """

    if not isinstance(content, bytes):
        raise LocalParseError("INVALID_INPUT")
    if len(content) == 0:
        raise LocalParseError("EMPTY_INPUT")
    if len(content) > MAX_INPUT_BYTES:
        raise LocalParseError("INPUT_TOO_LARGE")
    normalized_media_type = _normalise_media_type(media_type)

    if normalized_media_type == PDF_MEDIA_TYPE:
        if not content.startswith(b"%PDF-"):
            raise LocalParseError("MALFORMED_MEDIA")
        return _parse_pdf(content)
    if normalized_media_type == DOCX_MEDIA_TYPE:
        return _parse_docx(content)
    raise LocalParseError("UNSUPPORTED_MEDIA_TYPE")


def _normalise_media_type(media_type: str) -> str:
    if not isinstance(media_type, str):
        raise LocalParseError("INVALID_MEDIA_TYPE")
    value = media_type.split(";", 1)[0].strip().casefold()
    # The API normally supplies MIME types.  These two aliases make direct
    # worker use unsurprising without accepting arbitrary extensions.
    return {
        "pdf": PDF_MEDIA_TYPE,
        ".pdf": PDF_MEDIA_TYPE,
        "docx": DOCX_MEDIA_TYPE,
        ".docx": DOCX_MEDIA_TYPE,
    }.get(value, value)


def _parse_pdf(content: bytes) -> ParsedManual:
    _reject_unsafe_pdf_content(content)

    # pdfplumber gives us table extraction as well as text.  Both imports are
    # intentionally lazy: installations which only handle DOCX should not
    # need a PDF dependency, and import failure is a structured local error.
    try:
        import pdfplumber  # type: ignore[import-not-found]
    except ImportError:
        pdfplumber = None  # type: ignore[assignment]

    if pdfplumber is not None:
        return _parse_pdf_with_pdfplumber(content, pdfplumber)

    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]
    except ImportError as exc:
        raise LocalParseError("PDF_PARSER_UNAVAILABLE") from exc
    return _parse_pdf_with_pypdf(content, PdfReader)


def _reject_unsafe_pdf_content(content: bytes) -> None:
    lowered = content.lower()
    if b"/encrypt" in lowered:
        raise LocalParseError("ENCRYPTED_DOCUMENT")
    # These markers indicate an attachment/action which is outside plain
    # document extraction.  URI links are permitted; they are not needed by
    # the parser and are not executable content on their own.
    if any(marker in lowered for marker in (b"/embeddedfiles", b"/embeddedfile", b"/filespec")):
        raise LocalParseError("UNSUPPORTED_EMBEDDED_CONTENT")
    if any(marker in lowered for marker in (b"/javascript", b"/launch", b"/execute")):
        raise LocalParseError("UNSUPPORTED_EXTERNAL_CONTENT")


def _parse_pdf_with_pdfplumber(content: bytes, pdfplumber: object) -> ParsedManual:
    raw_pages: list[tuple[int, str, list[object], bool]] = []
    try:
        with pdfplumber.open(io.BytesIO(content)) as document:  # type: ignore[attr-defined]
            pdf_doc = getattr(document, "doc", None)
            if bool(getattr(pdf_doc, "is_encrypted", False)):
                raise LocalParseError("ENCRYPTED_DOCUMENT")
            pages = getattr(document, "pages", None)
            if pages is None:
                raise LocalParseError("MALFORMED_MEDIA")
            page_count = len(pages)
            _check_page_count(page_count)
            if page_count == 0:
                raise LocalParseError("LOCAL_DOCUMENT_NO_PAGES")

            for number, page in enumerate(pages, start=1):
                text = ""
                tables: list[object] = []
                extraction_failed = False
                try:
                    value = page.extract_text()  # type: ignore[attr-defined]
                    text = value if isinstance(value, str) else ""
                except Exception:
                    extraction_failed = True
                try:
                    value = page.extract_tables()  # type: ignore[attr-defined]
                    if value is not None:
                        tables = list(value)
                except Exception:
                    # Text remains useful, but table extraction needs human
                    # review.  Keep the page; do not silently claim complete
                    # table fidelity.
                    extraction_failed = True
                unreadable = extraction_failed or (not text.strip() and not _has_table_values(tables))
                raw_pages.append((number, text, tables, unreadable))
    except LocalParseError:
        raise
    except Exception as exc:
        if _looks_encrypted_pdf_error(exc):
            raise LocalParseError("ENCRYPTED_DOCUMENT") from exc
        raise LocalParseError("MALFORMED_MEDIA") from exc

    return _materialise_result(raw_pages)


def _parse_pdf_with_pypdf(content: bytes, pdf_reader_type: object) -> ParsedManual:
    try:
        reader = pdf_reader_type(io.BytesIO(content), strict=True)  # type: ignore[operator]
        if bool(getattr(reader, "is_encrypted", False)):
            raise LocalParseError("ENCRYPTED_DOCUMENT")
        pages = getattr(reader, "pages", None)
        if pages is None:
            raise LocalParseError("MALFORMED_MEDIA")
        page_count = len(pages)
        _check_page_count(page_count)
        if page_count == 0:
            raise LocalParseError("LOCAL_DOCUMENT_NO_PAGES")
    except LocalParseError:
        raise
    except Exception as exc:
        if _looks_encrypted_pdf_error(exc):
            raise LocalParseError("ENCRYPTED_DOCUMENT") from exc
        raise LocalParseError("MALFORMED_MEDIA") from exc

    raw_pages: list[tuple[int, str, list[object], bool]] = []
    for number, page in enumerate(pages, start=1):
        try:
            value = page.extract_text()
            text = value if isinstance(value, str) else ""
            raw_pages.append((number, text, [], not text.strip()))
        except Exception:
            raw_pages.append((number, "", [], True))
    # pypdf is a useful text-only fallback, but unlike pdfplumber it does not
    # provide table extraction.  Keep the result usable while explicitly
    # requiring human review for any table semantics.
    return _materialise_result(raw_pages, review_hint=True)


def _looks_encrypted_pdf_error(error: Exception) -> bool:
    value = str(error).casefold()
    return "encrypt" in value or "password" in value or "decrypt" in value


def _check_page_count(page_count: int) -> None:
    if page_count > MAX_PAGES:
        raise LocalParseError("PAGE_LIMIT_EXCEEDED")


def _has_table_values(tables: list[object]) -> bool:
    for table in tables:
        if not isinstance(table, (list, tuple)):
            continue
        for row in table:
            if not isinstance(row, (list, tuple)):
                continue
            if any(cell not in (None, "") for cell in row):
                return True
    return False


def _parse_docx(content: bytes) -> ParsedManual:
    archive = _read_docx_archive(content)
    document_xml = archive.get("word/document.xml")
    if document_xml is None:
        raise LocalParseError("MALFORMED_MEDIA")

    root = _parse_xml(document_xml)
    if any(_local_name(element.tag) == "altChunk" for element in root.iter()):
        raise LocalParseError("UNSUPPORTED_EXTERNAL_CONTENT")

    body = next((element for element in root.iter() if _local_name(element.tag) == "body"), None)
    if body is None:
        raise LocalParseError("MALFORMED_MEDIA")

    ordered_text: list[str] = []
    raw_tables: list[object] = []
    for child in list(body):
        name = _local_name(child.tag)
        if name == "p":
            paragraph = _paragraph_text(child)
            if paragraph:
                ordered_text.append(paragraph)
        elif name == "tbl":
            table = _docx_table(child)
            if table:
                raw_tables.append(table)
                for row in table:
                    ordered_text.append("\t".join(row))

    # A DOCX package does not carry trustworthy physical pagination.  Keep
    # exactly one logical page and preserve explicit page breaks as formfeeds
    # in that page's text instead of inventing page numbers.
    text = "\n".join(ordered_text)
    raw_pages = [(1, text, raw_tables, not text.strip() and not _has_table_values(raw_tables))]
    return _materialise_result(raw_pages)


def _read_docx_archive(content: bytes) -> dict[str, bytes]:
    if not zipfile.is_zipfile(io.BytesIO(content)):
        raise LocalParseError("MALFORMED_MEDIA")

    try:
        archive = zipfile.ZipFile(io.BytesIO(content), mode="r")
    except (OSError, RuntimeError, zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
        raise LocalParseError("MALFORMED_MEDIA") from exc

    with archive:
        try:
            infos = archive.infolist()
        except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
            raise LocalParseError("MALFORMED_MEDIA") from exc
        if len(infos) > MAX_ZIP_ENTRIES:
            raise LocalParseError("ZIP_ENTRY_LIMIT")

        payloads: dict[str, bytes] = {}
        seen: set[str] = set()
        total = 0
        for info in infos:
            name = _validate_zip_name(info.filename)
            key = name.casefold()
            if key in seen:
                raise LocalParseError("MALFORMED_MEDIA")
            seen.add(key)
            if info.flag_bits & 0x1:
                raise LocalParseError("ENCRYPTED_DOCUMENT")
            if info.file_size < 0 or info.compress_size < 0:
                raise LocalParseError("MALFORMED_MEDIA")
            if info.file_size > MAX_ZIP_DECOMPRESSED_BYTES:
                raise LocalParseError("ZIP_DECOMPRESSED_LIMIT")
            if info.file_size and (
                info.compress_size == 0
                or info.file_size > info.compress_size * MAX_ZIP_COMPRESSION_RATIO
            ):
                raise LocalParseError("ZIP_COMPRESSION_RATIO_LIMIT")
            if _is_embedded_zip_entry(name):
                raise LocalParseError("UNSUPPORTED_EMBEDDED_CONTENT")

            total += info.file_size
            if total > MAX_ZIP_DECOMPRESSED_BYTES:
                raise LocalParseError("ZIP_DECOMPRESSED_LIMIT")

            if name.endswith("/"):
                continue
            try:
                data = archive.read(info)
            except (OSError, RuntimeError, ValueError, zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
                if info.flag_bits & 0x1:
                    raise LocalParseError("ENCRYPTED_DOCUMENT") from exc
                raise LocalParseError("MALFORMED_MEDIA") from exc
            if len(data) != info.file_size:
                raise LocalParseError("MALFORMED_MEDIA")
            payloads[name] = data

        if "[content_types].xml" not in {name.casefold() for name in payloads}:
            raise LocalParseError("MALFORMED_MEDIA")
        if "word/document.xml" not in payloads:
            raise LocalParseError("MALFORMED_MEDIA")

        for name, data in payloads.items():
            if name.casefold().endswith((".xml", ".rels")):
                _reject_unsafe_xml_bytes(data)
            if name.casefold().endswith(".rels"):
                _reject_external_relationships(data)
    return payloads


def _validate_zip_name(raw_name: str) -> str:
    if not isinstance(raw_name, str) or not raw_name or "\x00" in raw_name:
        raise LocalParseError("MALFORMED_MEDIA")
    name = raw_name.replace("\\", "/")
    path = name.rstrip("/")
    if name.startswith("/") or path in {"", ".", ".."}:
        raise LocalParseError("MALFORMED_MEDIA")
    components = path.split("/")
    if any(component in {"", ".", ".."} for component in components):
        raise LocalParseError("MALFORMED_MEDIA")
    return name


def _is_embedded_zip_entry(name: str) -> bool:
    lowered = name.casefold().rstrip("/")
    return (
        lowered.startswith("word/embeddings/")
        or lowered.startswith("word/oleobjects/")
        or lowered.startswith("word/afchunk/")
        or "/embeddings/" in lowered
        or "vbaproject.bin" in lowered
        or "macropack" in lowered
    )


def _reject_unsafe_xml_bytes(data: bytes) -> None:
    # XML 1.0 does not permit NUL characters.  Rejecting them also prevents a
    # UTF-16/UTF-32 DTD from bypassing the byte-oriented checks below.
    if b"\x00" in data:
        raise LocalParseError("UNSAFE_XML")
    if _XML_DTD_RE.search(data) or (_XML_EXTERNAL_DECL_RE.search(data) and b"<!" in data):
        raise LocalParseError("UNSAFE_XML")


def _reject_external_relationships(data: bytes) -> None:
    """Reject relationship attributes after XML entity decoding.

    A raw byte search alone misses values such as ``&#69;xternal``.  Parsing
    with the same safe XML helper makes the semantic TargetMode value visible
    while still rejecting DTDs/entities before parsing.
    """

    root = _parse_xml(data)
    for element in root.iter():
        attributes = {
            _local_name(key).casefold(): value.strip()
            for key, value in element.attrib.items()
            if isinstance(value, str)
        }
        target_mode = attributes.get("targetmode", "").casefold()
        target = attributes.get("target", "").casefold()
        external_target = target.startswith(
            ("http:", "https:", "ftp:", "file:", "mailto:", "data:", "javascript:", "//")
        )
        if target_mode == "external" or external_target:
            raise LocalParseError("UNSUPPORTED_EXTERNAL_RELATIONSHIP")


def _parse_xml(data: bytes):
    _reject_unsafe_xml_bytes(data)
    try:
        # defusedxml is preferred where the deployment includes it.  The
        # explicit DTD/entity check above keeps the stdlib fallback safe too.
        try:
            from defusedxml import ElementTree as DefusedElementTree  # type: ignore[import-not-found]
        except ImportError:
            return StdElementTree.fromstring(data)
        return DefusedElementTree.fromstring(data)
    except LocalParseError:
        raise
    except (MemoryError, RecursionError, ValueError, StdElementTree.ParseError) as exc:
        raise LocalParseError("MALFORMED_MEDIA") from exc
    except Exception as exc:
        # defusedxml raises its own exception classes; do not expose their
        # details to the caller.
        raise LocalParseError("UNSAFE_XML") from exc


def _local_name(tag: object) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _paragraph_text(element: object) -> str:
    parts: list[str] = []
    if not hasattr(element, "iter"):
        return ""
    for node in element.iter():  # type: ignore[union-attr]
        name = _local_name(getattr(node, "tag", None))
        if name == "t":
            parts.append(getattr(node, "text", None) or "")
        elif name == "tab":
            parts.append("\t")
        elif name == "cr":
            parts.append("\n")
        elif name == "br":
            attributes = getattr(node, "attrib", {})
            break_type = next(
                (value for key, value in attributes.items() if _local_name(key) == "type"),
                None,
            )
            parts.append("\f" if break_type == "page" else "\n")
    return "".join(parts).strip()


def _docx_table(element: object) -> Table:
    rows: list[tuple[str, ...]] = []
    try:
        children = iter(element)  # type: ignore[arg-type]
    except TypeError:
        return ()
    for row in children:
        if _local_name(getattr(row, "tag", None)) != "tr":
            continue
        cells: list[str] = []
        for cell in row:
            if _local_name(getattr(cell, "tag", None)) != "tc":
                continue
            paragraphs: list[str] = []
            for node in cell.iter():
                if _local_name(getattr(node, "tag", None)) == "p":
                    value = _paragraph_text(node)
                    if value:
                        paragraphs.append(value)
            cells.append("\n".join(paragraphs).strip())
        if cells:
            rows.append(tuple(cells))
    return tuple(rows)


class _TextBudget:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0
        self.truncated = False

    def clip(self, value: str) -> str:
        if not value:
            return ""
        remaining = self.limit - self.used
        if remaining <= 0:
            self.truncated = True
            return ""
        if len(value) <= remaining:
            self.used += len(value)
            return value
        self.truncated = True
        marker = TRUNCATION_MARKER
        result = (
            marker[:remaining]
            if remaining <= len(marker)
            else value[: remaining - len(marker)] + marker
        )
        self.used = self.limit
        return result


class _TableBudget:
    """Shared table budget for the complete document, not one page."""

    __slots__ = ("cells_used", "text_used", "truncated")

    def __init__(self) -> None:
        self.cells_used = 0
        self.text_used = 0
        self.truncated = False


def _bounded_tables(
    raw_tables: list[object],
    budget: _TableBudget | None = None,
) -> tuple[Tables, bool]:
    budget = _TableBudget() if budget is None else budget
    tables: list[Table] = []
    for raw_table in raw_tables:
        if not isinstance(raw_table, (list, tuple)):
            budget.truncated = True
            continue
        rows: list[tuple[str, ...]] = []
        stop = False
        for raw_row in raw_table:
            if not isinstance(raw_row, (list, tuple)):
                budget.truncated = True
                continue
            cells: list[str] = []
            for raw_cell in raw_row:
                if budget.cells_used >= MAX_TABLE_CELLS:
                    budget.truncated = True
                    stop = True
                    break
                value = "" if raw_cell is None else str(raw_cell)
                remaining_chars = MAX_TABLE_TEXT_CHARS - budget.text_used
                if remaining_chars <= 0:
                    budget.truncated = True
                    stop = True
                    break
                allowed_chars = min(MAX_TABLE_CELL_CHARS, max(0, remaining_chars))
                if len(value) > allowed_chars:
                    if allowed_chars <= len(TRUNCATION_MARKER):
                        value = TRUNCATION_MARKER[:allowed_chars]
                    else:
                        value = value[: allowed_chars - len(TRUNCATION_MARKER)] + TRUNCATION_MARKER
                    budget.truncated = True
                    stop = True
                budget.text_used += len(value)
                budget.cells_used += 1
                cells.append(value)
                if stop:
                    break
            if cells:
                rows.append(tuple(cells))
            if stop:
                break
        if rows:
            tables.append(tuple(rows))
        if stop:
            break
    return tuple(tables), budget.truncated


def _materialise_result(
    raw_pages: list[tuple[int, str, list[object], bool]],
    *,
    review_hint: bool = False,
) -> ParsedManual:
    text_budget = _TextBudget(MAX_TEXT_CHARS)
    pages: list[ParsedPage] = []
    unreadable: list[int] = []
    all_tables: list[Table] = []
    table_budget = _TableBudget()

    for number, raw_text, raw_tables, page_unreadable in raw_pages:
        page_text = text_budget.clip(raw_text)
        page_tables, _ = _bounded_tables(raw_tables, table_budget)
        pages.append(ParsedPage(number=number, text=page_text, tables=page_tables))
        all_tables.extend(page_tables)
        if page_unreadable:
            unreadable.append(number)

    # Account for separators in the denormalised full text.  A page's text is
    # already bounded, but joining many pages could otherwise exceed the
    # advertised 32,000-character result limit.
    joined_text = "\n\n".join(page.text for page in pages if page.text)
    joined_text_budget = _TextBudget(MAX_TEXT_CHARS)
    result_text = joined_text_budget.clip(joined_text)
    truncated = text_budget.truncated or joined_text_budget.truncated or table_budget.truncated
    unreadable_pages = tuple(unreadable)
    return ParsedManual(
        pages=tuple(pages),
        unreadable_pages=unreadable_pages,
        truncated=truncated,
        text=result_text,
        tables=tuple(all_tables),
        needs_review=bool(review_hint or unreadable_pages or truncated),
    )


__all__ = [
    "DOCX_MEDIA_TYPE",
    "MAX_INPUT_BYTES",
    "MAX_PAGES",
    "MAX_TABLE_CELLS",
    "MAX_TABLE_TEXT_CHARS",
    "MAX_TEXT_CHARS",
    "MAX_ZIP_COMPRESSION_RATIO",
    "MAX_ZIP_DECOMPRESSED_BYTES",
    "MAX_ZIP_ENTRIES",
    "ManualParseResult",
    "LocalManualParseResult",
    "LocalParseError",
    "PDF_MEDIA_TYPE",
    "ParsedManual",
    "ParsedPage",
    "Table",
    "Tables",
    "parse_manual",
]
