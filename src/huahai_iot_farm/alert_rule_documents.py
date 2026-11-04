"""有界PDF文字层提取；原文仅作为资料，不执行其中任何指令。"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

MAX_BYTES = 20_000_000
MAX_PAGES = 50
MAX_CHARACTERS = 500_000
MAX_SEGMENT_CHARACTERS = 5_000
MAX_SEGMENTS = 2_000
TIMEOUT_SECONDS = 30
EXTRACTOR_VERSION = "PDF_TEXT_LAYER_V1"


class DocumentError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def available():
    import importlib.util

    return importlib.util.find_spec("pypdf") is not None


def _segments(text):
    result = []
    for paragraph in re.finditer(r"\S[\s\S]*?(?=\n\s*\n|\Z)", text):
        start, end = paragraph.span()
        while start < end:
            stop = min(start + MAX_SEGMENT_CHARACTERS, end)
            if stop < end:
                newline = text.rfind("\n", start, stop)
                if newline > start:
                    stop = newline + 1
            result.append(
                {
                    "position": len(result),
                    "start_offset": start,
                    "end_offset": stop,
                    "quote": text[start:stop],
                }
            )
            start = stop
    return result


def _extract(raw):
    try:
        from pypdf import PdfReader, __version__
    except ImportError as exc:
        raise DocumentError("PDF_TEXT_EXTRACTOR_UNAVAILABLE") from exc
    if len(raw) > MAX_BYTES or not raw.startswith(b"%PDF-"):
        raise DocumentError("PDF_INPUT_INVALID")
    try:
        reader = PdfReader(io.BytesIO(raw), strict=True)
        if reader.is_encrypted:
            raise DocumentError("PDF_ENCRYPTED")
        if not 1 <= len(reader.pages) <= MAX_PAGES:
            raise DocumentError("PDF_PAGE_LIMIT")
        pages, total, segment_count = [], 0, 0
        for number, page in enumerate(reader.pages, 1):
            text = (page.extract_text() or "").replace("\r\n", "\n").replace("\r", "\n")
            if "\x00" in text:
                raise DocumentError("PDF_TEXT_INVALID")
            total += len(text)
            if total > MAX_CHARACTERS:
                raise DocumentError("PDF_TEXT_LIMIT")
            segments = _segments(text)
            segment_count += len(segments)
            if segment_count > MAX_SEGMENTS:
                raise DocumentError("PDF_SEGMENT_LIMIT")
            pages.append({"page_no": number, "text": text, "segments": segments})
        return {
            "state": "READY" if segment_count else "TEXT_REQUIRED",
            "extractor_version": EXTRACTOR_VERSION + ":pypdf:" + __version__,
            "page_count": len(pages),
            "char_count": total,
            "pages": pages,
            "warnings": [
                {"code": "PAGE_WITHOUT_TEXT", "page_no": page["page_no"]}
                for page in pages
                if not page["segments"]
            ],
        }
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError("PDF_TEXT_EXTRACTION_FAILED") from exc


def extract_document(path, expected_sha256, expected_bytes):
    """仅接受服务端已验证原件；解析在固定子进程中运行，不占数据库事务。"""
    if not isinstance(expected_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise DocumentError("PDF_SOURCE_INVALID")
    if type(expected_bytes) is not int or not 0 < expected_bytes <= MAX_BYTES:
        raise DocumentError("PDF_INPUT_LIMIT")
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != expected_bytes:
                raise DocumentError("PDF_SOURCE_CHANGED")
            raw = source.read(MAX_BYTES + 1)
    except DocumentError:
        raise
    except OSError as exc:
        raise DocumentError("PDF_SOURCE_UNAVAILABLE") from exc
    if len(raw) != expected_bytes or hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise DocumentError("PDF_SOURCE_CHANGED")
    try:
        completed = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--worker"],
            input=raw,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=TIMEOUT_SECONDS,
            check=False,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
    except subprocess.TimeoutExpired as exc:
        raise DocumentError("PDF_TEXT_TIMEOUT") from exc
    if completed.returncode != 0:
        raise DocumentError("PDF_TEXT_PROCESS_LIMIT")
    try:
        result = json.loads(completed.stdout)
    except (ValueError, UnicodeDecodeError) as exc:
        raise DocumentError("PDF_TEXT_RESULT_INVALID") from exc
    if not isinstance(result, dict):
        raise DocumentError("PDF_TEXT_RESULT_INVALID")
    if "error_code" in result:
        raise DocumentError(result["error_code"])
    return result


def _worker():
    # 子进程是固定的本模块，不能由资料或客户端选择脚本、命令或供应商。
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
        if sys.platform.startswith("linux"):
            resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
    except (ImportError, ValueError, OSError):
        pass
    try:
        result = _extract(sys.stdin.buffer.read(MAX_BYTES + 1))
    except DocumentError as exc:
        result = {"error_code": exc.code}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))


if __name__ == "__main__" and sys.argv[1:] == ["--worker"]:
    _worker()
