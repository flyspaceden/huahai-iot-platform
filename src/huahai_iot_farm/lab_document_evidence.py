"""机构原件的本地证据层；不识别业务字段、不调用模型、不写资料版本。"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import stat
import subprocess
import sys
import threading
from pathlib import Path

from .alert_rule_documents import MAX_BYTES, MAX_CHARACTERS, MAX_PAGES, MAX_SEGMENTS, _segments

EXTRACTOR_VERSION = "LAB_DOCUMENT_EVIDENCE_V2"
PDF_INDEX_VERSION = "STANDARD_PDF_PAGE_INDEX_V1"
MAX_STANDARD_PAGES = 1_000
MAX_PDF_OBJECTS = 100_000
MAX_PDF_DEPTH = 64
MAX_TABLE_CELLS = 32_000
MAX_TABLE_CHARACTERS = 32_000
MAX_IMAGE_PIXELS = 16 * 1024 * 1024
MAX_IMAGE_DIMENSION = 16_384
MAX_OUTPUT_BYTES = 64 * 1024 * 1024
TIMEOUT_SECONDS = 30
_MEDIA_TYPES = {"application/pdf", "image/png", "image/jpeg"}
_SLOTS = threading.BoundedSemaphore(2)
_CHILD = r"""
import json, resource, socket, ssl, sys
resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
if sys.platform.startswith('linux'):
    resource.setrlimit(resource.RLIMIT_AS, (768 * 1024 * 1024, 768 * 1024 * 1024))
def deny_network(*args, **kwargs):
    raise RuntimeError('LOCAL_NETWORK_DISABLED')
socket.socket = deny_network
socket.create_connection = deny_network
socket.getaddrinfo = deny_network
sys.path.insert(0, sys.argv[1])
from huahai_iot_farm.lab_document_evidence import _worker
_worker(sys.argv[2], index_only=len(sys.argv) == 4)
"""


class EvidenceError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _rect(value, bounds=None):
    if not isinstance(value, (tuple, list)) or len(value) != 4:
        return None
    try:
        box = [float(n) for n in value]
    except (ValueError, TypeError, OverflowError):
        return None
    if (any(isinstance(n, bool) for n in value) or not all(math.isfinite(n) for n in box)
            or box[0] >= box[2] or box[1] >= box[3]):
        return None
    if bounds and (box[0] < bounds[0] or box[1] < bounds[1]
                   or box[2] > bounds[2] or box[3] > bounds[3]):
        return None
    return box


def _safe_pdf_objects(reader):
    from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, NameObject

    forbidden = {"/javascript", "/js", "/openaction", "/aa", "/launch", "/execute",
                 "/embeddedfiles", "/embeddedfile", "/filespec", "/ef", "/xfa", "/richmedia",
                 "/richmediacontent", "/richmediasettings", "/rendition", "/movie", "/sound",
                 "/submitform", "/importdata", "/gotor", "/gotoe"}
    stack, seen_references, seen_containers, visited = [(reader.trailer, 0)], set(), set(), 0
    while stack:
        value, depth = stack.pop()
        visited += 1
        if visited > MAX_PDF_OBJECTS or depth > MAX_PDF_DEPTH:
            raise EvidenceError("PDF_STRUCTURE_LIMIT")
        if isinstance(value, IndirectObject):
            identity = (id(value.pdf), value.idnum, value.generation)
            if identity not in seen_references:
                seen_references.add(identity)
                stack.append((value.get_object(), depth))
            continue
        if isinstance(value, NameObject) and str(value).lower() in forbidden:
            # PDF 名称已由解析器解码，不能用原始字节拼写判断动作或附件是否安全。
            raise EvidenceError("PDF_UNSAFE")
        if not isinstance(value, (DictionaryObject, ArrayObject)) or id(value) in seen_containers:
            continue
        seen_containers.add(id(value))
        # StreamObject 仅遍历字典，不解压或执行流内容。
        children = [*value.keys(), *value.values()] if isinstance(value, DictionaryObject) else list(value)
        if visited + len(stack) + len(children) > MAX_PDF_OBJECTS:
            raise EvidenceError("PDF_STRUCTURE_LIMIT")
        stack.extend((item, depth + 1) for item in children)


def _pdf_reader(raw, max_pages):
    from pypdf import PdfReader

    from huahai_iot_admin.local_manual_parser import LocalParseError, _reject_unsafe_pdf_content

    if not raw.startswith(b"%PDF-"):
        raise EvidenceError("PDF_INPUT_INVALID")
    try:
        _reject_unsafe_pdf_content(raw)
    except LocalParseError as error:
        code = "PDF_ENCRYPTED" if error.code == "ENCRYPTED_DOCUMENT" else "PDF_UNSAFE"
        raise EvidenceError(code) from error
    reader = PdfReader(io.BytesIO(raw), strict=True)
    if reader.is_encrypted:
        raise EvidenceError("PDF_ENCRYPTED")
    _safe_pdf_objects(reader)
    if not 1 <= len(reader.pages) <= max_pages:
        raise EvidenceError("PDF_PAGE_LIMIT")
    return reader


def _pdf(raw):
    reader = _pdf_reader(raw, MAX_PAGES)

    import pdfplumber

    pages, text_count, char_count, cell_count, cell_text_count, segment_count = [], 0, 0, 0, 0, 0
    with pdfplumber.open(io.BytesIO(raw)) as document:
        if len(document.pages) != len(reader.pages):
            raise EvidenceError("PDF_PAGE_COUNT_INVALID")
        for number, page in enumerate(document.pages, 1):
            bounds = _rect(page.bbox)
            if (not bounds or not 0 < page.width <= MAX_IMAGE_DIMENSION
                    or not 0 < page.height <= MAX_IMAGE_DIMENSION):
                raise EvidenceError("PDF_PAGE_LIMIT")
            text = (page.extract_text() or "").replace("\r\n", "\n").replace("\r", "\n")
            if "\x00" in text:
                raise EvidenceError("PDF_TEXT_INVALID")
            text_count += len(text)
            segments = _segments(text)
            segment_count += len(segments)
            if text_count > MAX_CHARACTERS or segment_count > MAX_SEGMENTS:
                raise EvidenceError("PDF_TEXT_LIMIT")
            characters = []
            for char in page.chars:
                quote = char.get("text")
                if not isinstance(quote, str) or "\x00" in quote:
                    raise EvidenceError("PDF_TEXT_INVALID")
                char_count += len(quote)
                if char_count > MAX_CHARACTERS:
                    raise EvidenceError("PDF_TEXT_LIMIT")
                characters.append({"text": quote, "bbox": _rect(
                    [char.get(key) for key in ("x0", "top", "x1", "bottom")], bounds,
                )})
            tables = []
            for table in page.find_tables():
                rows = []
                for row, extracted in zip(table.rows, table.extract(), strict=True):
                    cells = []
                    for box, quote in zip(row.cells, extracted, strict=True):
                        if quote is not None and (not isinstance(quote, str) or "\x00" in quote):
                            raise EvidenceError("PDF_TEXT_INVALID")
                        cell_count += 1
                        cell_text_count += len(quote or "")
                        if cell_count > MAX_TABLE_CELLS or cell_text_count > MAX_TABLE_CHARACTERS:
                            raise EvidenceError("PDF_TABLE_LIMIT")
                        cells.append({"text": quote, "bbox": _rect(box, bounds)})
                    rows.append(cells)
                tables.append({"bbox": _rect(table.bbox, bounds), "rows": rows})
            raster_regions = [{"bbox": _rect(
                [image.get(key) for key in ("x0", "top", "x1", "bottom")], bounds,
            )} for image in page.images]
            visual = not text.strip() or bool(raster_regions)
            warnings = ["NO_TEXT_LAYER"] if not text.strip() else []
            if raster_regions and text.strip():
                warnings.append("RASTER_CONTENT_REQUIRES_VISUAL_EXTRACTION")
            if any(char["bbox"] is None for char in characters):
                warnings.append("CHARACTER_GEOMETRY_UNAVAILABLE")
            pages.append({
                "page_no": number, "kind": "PDF_PAGE", "width": page.width, "height": page.height,
                "coordinate_space": "PDFPLUMBER_TOP_LEFT_POINTS", "page_bbox": bounds,
                "media_box": _rect(page.mediabox), "crop_box": _rect(page.cropbox),
                "rotation": page.rotation, "text": text, "segments": segments,
                "characters": characters, "tables": tables, "raster_regions": raster_regions,
                "needs_visual_extraction": visual, "warnings": warnings,
            })
            page.close()
    return pages, {"pdfplumber": pdfplumber.__version__}


def _image(raw, content_type):
    from PIL import Image, __version__

    expected = "PNG" if content_type == "image/png" else "JPEG"
    with Image.open(io.BytesIO(raw)) as image:
        width, height = image.size
        if (image.format != expected or not 0 < width <= MAX_IMAGE_DIMENSION
                or not 0 < height <= MAX_IMAGE_DIMENSION
                or width * height > MAX_IMAGE_PIXELS):
            raise EvidenceError("IMAGE_INPUT_LIMIT")
        image.verify()
    with Image.open(io.BytesIO(raw)) as image:
        if getattr(image, "n_frames", 1) != 1:
            raise EvidenceError("IMAGE_INPUT_LIMIT")
        orientation = image.getexif().get(274)
        if type(orientation) is not int or orientation not in range(1, 9):
            orientation = None
        image.load()
    return [{
        "page_no": 1, "kind": "IMAGE", "width": width, "height": height,
        "coordinate_space": "IMAGE_PIXELS_RAW", "page_bbox": [0, 0, width, height],
        "media_box": None, "crop_box": None, "rotation": None, "image_orientation": orientation,
        "text": "", "segments": [], "characters": [], "tables": [],
        "needs_visual_extraction": True, "warnings": ["IMAGE_REQUIRES_VISUAL_EXTRACTION"],
    }], {"Pillow": __version__}


def _extract(raw, content_type):
    if not 0 < len(raw) <= MAX_BYTES or not isinstance(content_type, str) or content_type not in _MEDIA_TYPES:
        raise EvidenceError("DOCUMENT_INPUT_LIMIT")
    pages, libraries = _pdf(raw) if content_type == "application/pdf" else _image(raw, content_type)
    return {
        "extractor_version": EXTRACTOR_VERSION, "libraries": libraries,
        "source": {"sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw),
                   "content_type": content_type},
        "state": "VISUAL_REQUIRED" if any(p["needs_visual_extraction"] for p in pages) else "READY",
        "page_count": len(pages), "pages": pages,
    }


def _worker(content_type, index_only=False):
    try:
        raw = sys.stdin.buffer.read(MAX_BYTES + 1)
        if index_only:
            if not 0 < len(raw) <= MAX_BYTES or content_type != "application/pdf":
                raise EvidenceError("DOCUMENT_INPUT_LIMIT")
            pages = _pdf_reader(raw, MAX_STANDARD_PAGES).pages
            if any(not _rect(page.mediabox) for page in pages):
                raise EvidenceError("PDF_PAGE_LIMIT")
            result = {
                "extractor_version": PDF_INDEX_VERSION,
                "source": {"sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw),
                           "content_type": content_type},
                "page_count": len(pages),
            }
        else:
            result = _extract(raw, content_type)
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
        if len(encoded) > MAX_OUTPUT_BYTES:
            raise EvidenceError("DOCUMENT_EVIDENCE_LIMIT")
    except EvidenceError as error:
        encoded = json.dumps({"error_code": error.code}).encode()
    except Exception:
        encoded = b'{"error_code":"DOCUMENT_PARSE_FAILED"}'
    sys.stdout.buffer.write(encoded)


def read_original(path, expected_sha256, expected_bytes, content_type):
    if (not isinstance(path, Path) or not path.is_absolute() or not isinstance(content_type, str)
            or content_type not in _MEDIA_TYPES
            or not isinstance(expected_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_sha256)
            or type(expected_bytes) is not int or not 0 < expected_bytes <= MAX_BYTES):
        raise EvidenceError("DOCUMENT_SOURCE_INVALID")
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != expected_bytes:
                raise EvidenceError("DOCUMENT_SOURCE_CHANGED")
            raw = source.read(MAX_BYTES + 1)
    except OSError as error:
        raise EvidenceError("DOCUMENT_SOURCE_UNAVAILABLE") from error
    if len(raw) != expected_bytes or hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise EvidenceError("DOCUMENT_SOURCE_CHANGED")
    return raw


def extract_evidence(path, expected_sha256, expected_bytes, content_type, *, index_only=False):
    """只接收调用方已授权的服务端原件路径；不把调用方路径作为解析命令。"""
    if not _SLOTS.acquire(blocking=False):
        raise EvidenceError("DOCUMENT_PARSER_BUSY")
    try:
        raw = read_original(path, expected_sha256, expected_bytes, content_type)
        from huahai_iot_admin.local_manual_isolation import _privilege_options

        try:
            child = subprocess.run(
                [sys.executable, "-I", "-B", "-c", _CHILD, str(Path(__file__).resolve().parents[1]),
                 content_type, *(["index-only"] if index_only else [])],
                input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                cwd="/", env={"PATH": os.defpath, "LANG": "C.UTF-8"}, timeout=TIMEOUT_SECONDS,
                check=False, **_privilege_options(),
            )
        except subprocess.TimeoutExpired as error:
            raise EvidenceError("DOCUMENT_PARSE_TIMEOUT") from error
        except OSError as error:
            raise EvidenceError("DOCUMENT_PARSER_UNAVAILABLE") from error
        if child.returncode or len(child.stdout) > MAX_OUTPUT_BYTES:
            raise EvidenceError("DOCUMENT_PARSE_PROCESS_LIMIT")
        try:
            result = json.loads(child.stdout)
        except (ValueError, UnicodeDecodeError) as error:
            raise EvidenceError("DOCUMENT_EVIDENCE_INVALID") from error
        if isinstance(result, dict) and isinstance(result.get("error_code"), str):
            raise EvidenceError(result["error_code"])
        expected = {"sha256": expected_sha256, "byte_size": expected_bytes, "content_type": content_type}
        if index_only:
            if (not isinstance(result, dict) or result.get("source") != expected
                    or result.get("extractor_version") != PDF_INDEX_VERSION
                    or type(result.get("page_count")) is not int
                    or not 1 <= result["page_count"] <= MAX_STANDARD_PAGES):
                raise EvidenceError("DOCUMENT_EVIDENCE_INVALID")
            return result
        if (not isinstance(result, dict) or result.get("source") != expected
                or result.get("extractor_version") != EXTRACTOR_VERSION
                or result.get("state") not in {"READY", "VISUAL_REQUIRED"}
                or not isinstance(result.get("pages"), list) or not result["pages"]
                or result.get("page_count") != len(result["pages"])
                or len(result["pages"]) > (MAX_PAGES if content_type == "application/pdf" else 1)
                or any(not isinstance(page, dict) or page.get("page_no") != number
                       or not isinstance(page.get("text"), str)
                       or type(page.get("needs_visual_extraction")) is not bool
                       for number, page in enumerate(result["pages"], 1))):
            raise EvidenceError("DOCUMENT_EVIDENCE_INVALID")
        return result
    finally:
        _SLOTS.release()
