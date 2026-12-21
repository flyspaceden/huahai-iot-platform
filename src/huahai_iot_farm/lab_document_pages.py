"""已验机构原件的有界视觉页；只生成副本，不改原件或执行模型请求。"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .lab_document_evidence import EXTRACTOR_VERSION, MAX_BYTES, MAX_PAGES

RENDER_VERSION = "LAB_VISUAL_PAGES_V1"
MAX_VISUAL_PAGES = MAX_PAGES
MAX_PAGE_PIXELS = 6_000_000
MAX_TOTAL_PIXELS = 24_000_000
MAX_JPEG_BYTES = 6 * 1024 * 1024
MAX_OUTPUT_BYTES = 9 * 1024 * 1024
DPI = 150
_SLOTS = threading.BoundedSemaphore(2)
_CHILD = r"""
import resource, socket, ssl, sys
resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
resource.setrlimit(resource.RLIMIT_FSIZE, (9 * 1024 * 1024, 9 * 1024 * 1024))
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
if sys.platform.startswith('linux'):
    resource.setrlimit(resource.RLIMIT_AS, (768 * 1024 * 1024, 768 * 1024 * 1024))
def deny_network(*args, **kwargs):
    raise RuntimeError('LOCAL_NETWORK_DISABLED')
socket.socket = deny_network
socket.create_connection = deny_network
socket.getaddrinfo = deny_network
sys.path.insert(0, sys.argv[1])
from huahai_iot_farm.lab_document_pages import _worker
_worker(sys.argv[2], sys.argv[3], sys.argv[4] == 'shrink')
"""


class PageRenderError(ValueError):
    def __init__(self, message, *, retryable=False):
        super().__init__(message)
        self.attempt_started = False
        self.retryable = retryable


@dataclass(frozen=True)
class VisualPage:
    page_no: int
    view_ref: str
    width: int
    height: int
    sha256: str
    jpeg: bytes = field(repr=False)


def _plan(evidence):
    if not isinstance(evidence, dict) or evidence.get("extractor_version") != EXTRACTOR_VERSION:
        raise PageRenderError("原件证据版本不完整，不能准备图片识别")
    source, pages = evidence.get("source"), evidence.get("pages")
    if (
        not isinstance(source, dict)
        or not isinstance(source.get("sha256"), str)
        or re.fullmatch(r"[a-f0-9]{64}", source["sha256"]) is None
        or type(source.get("byte_size")) is not int or not 0 < source["byte_size"] <= MAX_BYTES
        or source.get("content_type") not in {"application/pdf", "image/png", "image/jpeg"}
        or type(pages) is not list or not 1 <= len(pages) <= MAX_PAGES
        or type(evidence.get("page_count")) is not int or evidence["page_count"] != len(pages)
        or evidence.get("state") not in {"READY", "VISUAL_REQUIRED"}
    ):
        raise PageRenderError("原件指纹或物理页信息不完整，不能准备图片识别")
    selected = []
    for number, page in enumerate(pages, 1):
        if (type(page) is not dict or type(page.get("page_no")) is not int
                or page["page_no"] != number or type(page.get("needs_visual_extraction")) is not bool):
            raise PageRenderError("物理页序不完整，不能猜测识别页码")
        if page["needs_visual_extraction"]:
            selected.append(number)
    if source["content_type"] != "application/pdf" and len(pages) != 1:
        raise PageRenderError("图片原件只能对应一个物理页")
    if len(selected) > MAX_VISUAL_PAGES:
        raise PageRenderError("需要识别的图片页超过原件页数限额，本次未发送")
    return source, selected


def _read_source(path, source):
    if not isinstance(path, Path) or not path.is_absolute():
        raise PageRenderError("原件路径不是服务器本地文件")
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != source["byte_size"]:
                raise PageRenderError("原件大小已变化，请重新核对原件")
            raw = handle.read(MAX_BYTES + 1)
    except OSError as error:
        raise PageRenderError("原件暂不可读取，请保留资料后重试", retryable=True) from error
    if len(raw) != source["byte_size"] or hashlib.sha256(raw).hexdigest() != source["sha256"]:
        raise PageRenderError("原件指纹已变化，本次未发送图片")
    return raw


def render_visual_pages(path: Path, evidence: dict) -> tuple[VisualPage, ...]:
    """证据由服务器私有证据层提供；子进程只收到已核对字节和物理页序。"""
    source, _ = _plan(evidence)
    raw = _read_source(path, source)
    return render_visual_bytes(raw, evidence)


def render_visual_bytes(raw: bytes, evidence: dict, *, shrink: bool = False) -> tuple[VisualPage, ...]:
    """独立出口使用已交接的固定字节，准备与发送之间不再读取原件路径。

    shrink：PDF 页面太大（照片直接转成的）时降低分辨率，不当成超限。"""
    source, selected = _plan(evidence)
    if (type(raw) is not bytes or len(raw) != source["byte_size"]
            or hashlib.sha256(raw).hexdigest() != source["sha256"]):
        raise PageRenderError("原件副本与受理记录不一致，本次未发送图片")
    if not selected:
        return ()
    if not _SLOTS.acquire(blocking=False):
        raise PageRenderError("图片准备正忙，请稍后继续", retryable=True)
    try:
        from huahai_iot_admin.local_manual_isolation import _privilege_options

        try:
            with tempfile.TemporaryFile() as output:
                child = subprocess.run(
                    [sys.executable, "-I", "-B", "-c", _CHILD,
                     str(Path(__file__).resolve().parents[1]), source["content_type"], json.dumps(selected),
                     "shrink" if shrink else ""],
                    input=raw, stdout=output, stderr=subprocess.DEVNULL,
                    cwd="/", env={"PATH": os.defpath, "LANG": "C.UTF-8"},
                    timeout=30, check=False, **_privilege_options(),
                )
                output.seek(0)
                data = output.read(MAX_OUTPUT_BYTES + 1)
        except subprocess.TimeoutExpired as error:
            raise PageRenderError("图片准备超时，本次未发送；可按原件填写", retryable=True) from error
        except OSError as error:
            raise PageRenderError("图片准备程序暂不可用，本次未发送", retryable=True) from error
        if child.returncode or len(data) > MAX_OUTPUT_BYTES:
            raise PageRenderError("图片准备超出资源限制，本次未发送；可按原件填写")
        try:
            result = json.loads(data)
            if type(result) is dict and result.get("error") == "LIMIT":
                raise PageRenderError("图片尺寸或总体积超出识别限额，本次未发送；请拆分原件或按原件填写")
            if type(result) is not dict or set(result) != {"pages"} or type(result["pages"]) is not list:
                raise ValueError()
            if [item.get("page_no") for item in result["pages"]] != selected:
                raise ValueError()
            pages, total, pixels = [], 0, 0
            for item in result["pages"]:
                if (set(item) != {"page_no", "width", "height", "data"}
                        or type(item["page_no"]) is not int
                        or any(type(item[k]) is not int or item[k] <= 0 for k in ("width", "height"))
                        or item["width"] * item["height"] > MAX_PAGE_PIXELS):
                    raise ValueError()
                jpeg = base64.b64decode(item["data"], validate=True)
                total += len(jpeg)
                pixels += item["width"] * item["height"]
                if (not jpeg.startswith(b"\xff\xd8\xff") or total > MAX_JPEG_BYTES
                        or pixels > MAX_TOTAL_PIXELS):
                    raise ValueError()
                sha = hashlib.sha256(jpeg).hexdigest()
                ref = "view:" + hashlib.sha256(
                    f"{source['sha256']}:{item['page_no']}:{sha}".encode()
                ).hexdigest()[:40]
                pages.append(VisualPage(item["page_no"], ref, item["width"], item["height"], sha, jpeg))
            return tuple(pages)
        except PageRenderError:
            raise
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            raise PageRenderError("图片准备结果不完整，本次未发送") from error
    finally:
        _SLOTS.release()


def _jpeg(image):
    from PIL import Image

    if image.width * image.height > MAX_PAGE_PIXELS:
        raise OverflowError()
    if image.mode in {"RGBA", "LA"} or "transparency" in image.info:
        rgba = image.convert("RGBA")
        rgb = Image.new("RGB", image.size, "white")
        rgb.paste(rgba, mask=rgba.getchannel("A"))
    else:
        rgb = image.convert("RGB")
    with io.BytesIO() as buffer:
        rgb.save(buffer, format="JPEG", quality=90, optimize=False)
        data = buffer.getvalue()
    rgb.close()
    return {"width": image.width, "height": image.height, "data": base64.b64encode(data).decode("ascii")}


def _worker(content_type, page_numbers, shrink=False):
    """固定子进程入口；无路径、凭据或供应商配置。"""
    try:
        raw = sys.stdin.buffer.read(MAX_BYTES + 1)
        selected = json.loads(page_numbers)
        if not raw or len(raw) > MAX_BYTES:
            raise ValueError()
        rendered, total_pixels = [], 0
        if content_type == "application/pdf":
            from pypdf import PdfReader

            from .lab_document_evidence import _safe_pdf_objects

            reader = PdfReader(io.BytesIO(raw), strict=True)
            if not raw.startswith(b"%PDF-") or reader.is_encrypted or not 1 <= len(reader.pages) <= MAX_PAGES:
                raise ValueError()
            _safe_pdf_objects(reader)
            import pypdfium2 as pdfium

            document = pdfium.PdfDocument(raw)
            try:
                if len(document) != len(reader.pages):
                    raise ValueError()
                for number in selected:
                    page = document[number - 1]
                    try:
                        width, height = page.get_size()
                        if not all(math.isfinite(n) and n > 0 for n in (width, height)):
                            raise OverflowError()
                        scale = DPI / 72
                        if shrink:
                            scale = min(scale, math.sqrt(MAX_PAGE_PIXELS / (width * height)) * 0.999)
                        pixels = math.ceil(width * scale) * math.ceil(height * scale)
                        total_pixels += pixels
                        if (pixels > MAX_PAGE_PIXELS
                                or total_pixels > MAX_TOTAL_PIXELS):
                            raise OverflowError()
                        bitmap = page.render(scale=scale)
                        try:
                            image = bitmap.to_pil()
                            rendered.append({"page_no": number, **_jpeg(image)})
                            image.close()
                        finally:
                            bitmap.close()
                    finally:
                        page.close()
            finally:
                document.close()
        else:
            from PIL import Image, ImageFile, ImageOps

            if selected != [1] or ImageFile.LOAD_TRUNCATED_IMAGES:
                raise ValueError()
            formats = [{"image/png": "PNG", "image/jpeg": "JPEG"}[content_type]]
            with Image.open(io.BytesIO(raw), formats=formats) as image:
                if image.width * image.height > MAX_PAGE_PIXELS or getattr(image, "n_frames", 1) != 1:
                    raise OverflowError()
                image.load()
                oriented = ImageOps.exif_transpose(image)
                rendered.append({"page_no": 1, **_jpeg(oriented)})
                oriented.close()
        if sum(len(base64.b64decode(row["data"])) for row in rendered) > MAX_JPEG_BYTES:
            raise OverflowError()
        print(json.dumps({"pages": rendered}, separators=(",", ":")))
    except OverflowError:
        print(json.dumps({"error": "LIMIT"}))
    except Exception:
        print(json.dumps({"error": "INVALID"}))
