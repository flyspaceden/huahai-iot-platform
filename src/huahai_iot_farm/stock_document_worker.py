"""进出库单据识别进程：领一份单据，逐页识别，写回结果。入口 python -m huahai_iot_farm.stock_document_worker。

- 单独的数据库账号，只能执行 stock.recognition_* 三个函数，改不了库存。
- 每页最多调用一次模型，失败不重发（可能已经计费）；由人在页面上点“重新识别”。
- 开关关着时进程空转，不领取。
日志只有单据编号、页号、耗时、原因码，不写照片内容、模型原文、电话、密钥和路径。
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import signal
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from huahai_billing.meter import billing_call
from huahai_iot.runtime import postgres_connection_factory

from . import billing_meter
from .kb_recognition_provider import downscale
from .lab_document_evidence import EXTRACTOR_VERSION, EvidenceError, extract_evidence
from .lab_document_pages import render_visual_bytes
from .stock_document_provider import (
    LONG_EDGE,
    TIMEOUT_SECONDS,
    StockDocumentProvider,
    merge_pages,
    stock_settings_from_env,
)

log = logging.getLogger(__name__)

LOGIN = "huahai_stock_recognition_login"
PDF = "application/pdf"
MAX_PAGES = 10
POLL_SECONDS = 2
ERROR_WAIT_SECONDS = 10
LEASE_SECONDS = 15 * 60  # 和 stock.recognition_claim 的租约一致
# 开始一页之前至少要剩这么久：PDF 转图最长 30 秒；bounded_https 到了总时限不会打断正在等的
# 那次读取，它最多再等一个同样长的读超时，所以调用按两倍时限算；另留 15 秒写结果。
# 不够就不再调用，免得租约到期、结果白花钱。
MIN_LEASE_FOR_PAGE = 30 + 2 * TIMEOUT_SECONDS + 15
FINISH_RETRY_SECONDS = 3
MAX_IMAGE_PIXELS = 50_000_000  # 解码前先看尺寸，免得一张图撑爆内存


class DocumentGone(Exception):
    """单据已被开单用掉、丢弃，或租约过期：不再归本进程。"""


class StockDocumentRepository:
    """每次调用开一个连接、一个事务。"""

    def __init__(self, connect: Callable[[], psycopg.Connection]):
        self._connect = connect

    @classmethod
    def from_environment(cls) -> StockDocumentRepository:
        return cls(
            postgres_connection_factory(
                os.getenv("HUAI_STOCK_RECOGNITION_POSTGRES_DSN", ""),
                os.getenv("HUAI_STOCK_RECOGNITION_POSTGRES_PASSWORD_FILE"),
            )
        )

    def _run(self, query, args=()) -> tuple:
        with self._connect() as connection, connection.cursor(row_factory=tuple_row) as cursor:
            cursor.execute("SET LOCAL statement_timeout = '10s'")
            return cursor.execute(query, args).fetchone()

    def _call(self, function: str, *args: Any) -> Any:
        query = sql.SQL("SELECT {}({})").format(
            sql.Identifier("stock", function), sql.SQL(",").join([sql.Placeholder()] * len(args))
        )
        return self._run(query, args)[0]

    def verify_account(self) -> None:
        if self._run("SELECT session_user::text, current_user::text") != (LOGIN, LOGIN):
            raise RuntimeError(f"stock recognition must connect as {LOGIN}")

    def claim(self) -> dict | None:
        return self._call("recognition_claim")

    def file(self, job: dict, file_no: int) -> bytes:
        try:
            return self._call("recognition_file", UUID(job["document_id"]), UUID(job["lease_token"]), file_no)
        except psycopg.errors.RaiseException as error:
            if error.diag.message_primary == "HUAI_REASON:STOCK_DOCUMENT_STATE":
                raise DocumentGone from None
            raise

    def finish(self, job: dict, outcome: str, recognized: dict | None, error_code: str | None) -> bool:
        return self._call(
            "recognition_finish",
            UUID(job["document_id"]),
            UUID(job["lease_token"]),
            outcome,
            None if recognized is None else Jsonb(recognized),
            error_code,
        )


class _ImageTooLarge(Exception):
    code = "IMAGE_TOO_LARGE"


def _reason(error: Exception) -> str:
    """只取原因码或异常类名，不取异常文字（里面可能有路径或单据内容）。"""
    return str(getattr(error, "code", None) or type(error).__name__).removeprefix("KB_RECOGNITION_")


def _pdf_page_count(content: bytes) -> int:
    """在断网、限资源的子进程里数页。它只收文件路径，所以放进一个用完就删的私有临时文件。"""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory).resolve() / "document"
        path.write_bytes(content)
        return extract_evidence(
            path, hashlib.sha256(content).hexdigest(), len(content), PDF, index_only=True
        )["page_count"]


def _render_pdf_page(content: bytes, number: int, count: int) -> bytes:
    """一次只转一页：某一页转不出来，不影响别的页。"""
    evidence = {
        "extractor_version": EXTRACTOR_VERSION,
        "source": {
            "sha256": hashlib.sha256(content).hexdigest(), "byte_size": len(content), "content_type": PDF,
        },
        "state": "VISUAL_REQUIRED",
        "page_count": count,
        "pages": [{"page_no": n, "needs_visual_extraction": n == number} for n in range(1, count + 1)],
    }
    return render_visual_bytes(content, evidence, shrink=True)[0].jpeg


def _list_pages(repository, job) -> list[dict]:
    """把各文件摊成从 1 起连续编号的页。数不出页数的 PDF 占一页、直接算读不了：不能只读第一页当成全部。"""
    pages = []
    for file in job["files"]:
        count, unreadable = 1, False
        if file["content_type"] == PDF:
            try:
                count = _pdf_page_count(repository.file(job, file["file_no"]))
            except EvidenceError as error:
                unreadable = True
                log.warning("stock document %s page %s: %s",
                            job["document_id"], len(pages) + 1, _reason(error))
        for number in range(1, count + 1):
            pages.append({
                "file_no": file["file_no"], "page_no": len(pages) + 1, "content": None,
                "unreadable": unreadable,
                "source": (file["content_type"], number, count),
            })
    return pages


def _page_image(content: bytes, page) -> bytes:
    content_type, number, count = page["source"]
    if content_type == PDF:
        return _render_pdf_page(content, number, count)
    from PIL import Image

    with Image.open(io.BytesIO(content)) as image:  # 只读文件头，不解码
        if image.width * image.height > MAX_IMAGE_PIXELS:
            raise _ImageTooLarge
    return downscale(content, long_edge=LONG_EDGE)


def _read_page(repository, provider, job, page) -> dict:
    # 每页都现读文件：单据中途被人用掉或丢弃时，这里就会知道，后面的页不再花钱
    content = repository.file(job, page["file_no"])
    try:
        jpeg = _page_image(content, page)
    except Exception:
        page["unreadable"] = True
        raise
    # 计量：回答不合格会抛错，billing_call 自己记成 REJECTED
    with billing_call("STOCK_DOCUMENT", tenant_id=None, source_id=f"{job['document_id']}:{page['page_no']}",
                      attempt=job["attempt_no"]):
        return provider.read_page(jpeg, job["purpose"])


def _recognize(repository, provider, job, claimed_at) -> tuple[str, dict | None, str | None]:
    document = job["document_id"]
    pages = _list_pages(repository, job)
    if len(pages) > MAX_PAGES:
        return "FAILED", None, "STOCK_DOCUMENT_PAGES"
    for page in pages:
        if page["unreadable"]:  # 数页时已记过日志
            continue
        started = time.monotonic()
        if started - claimed_at > LEASE_SECONDS - MIN_LEASE_FOR_PAGE:
            log.warning("stock document %s page %s: LEASE_TOO_SHORT", document, page["page_no"])
            continue
        reason = "OK"
        try:
            page["content"] = _read_page(repository, provider, job, page)
        except DocumentGone:
            raise
        except Exception as error:  # noqa: BLE001 - 一页失败只标那一页
            reason = _reason(error)
        log.info("stock document %s page %s: %s %.1fs",
                 document, page["page_no"], reason, time.monotonic() - started)
    if all(page["content"] is None for page in pages):
        # 一次模型都没调、全都读不了：重新识别也没用，用单独的码
        unreadable = all(page["unreadable"] for page in pages)
        return "FAILED", None, "STOCK_DOCUMENT_UNREADABLE" if unreadable else "STOCK_RECOGNITION_FAILED"
    return "READY", merge_pages(pages), None


def _finish(repository, job, claimed_at, outcome, recognized, code) -> str:
    """写回结果，返回记日志用的原因码。数据库连不上时在租约内隔几秒再写，不重调模型。"""
    retried = False
    while True:
        try:
            saved = repository.finish(job, outcome, recognized, code)
        except (psycopg.OperationalError, psycopg.InterfaceError) as error:
            if time.monotonic() - claimed_at + FINISH_RETRY_SECONDS >= LEASE_SECONDS:
                raise
            log.warning("stock document %s: finish retry %s", job["document_id"], _reason(error))
            retried = True
            time.sleep(FINISH_RETRY_SECONDS)
            continue
        if saved:
            return code or "OK"
        # 重试后返回 false：多半是上一次其实已经写上，只是没收到回答
        return "ALREADY_FINISHED" if retried else "LEASE_LOST"


def run_once(repository, provider) -> bool:
    """处理一份单据；没有排队的返回 False。"""
    claimed_at = time.monotonic()
    job = repository.claim()
    if job is None:
        return False
    try:
        outcome, recognized, code = _recognize(repository, provider, job, claimed_at)
    except DocumentGone:
        log.info("stock document %s: no longer ours, stopped", job["document_id"])
        return True
    except Exception as error:  # noqa: BLE001 - 例如读文件时数据库断开
        log.error("stock document %s: %s", job["document_id"], _reason(error))
        outcome, recognized, code = "FAILED", None, "STOCK_RECOGNITION_FAILED"
    result = _finish(repository, job, claimed_at, outcome, recognized, code)
    log.info("stock document %s: %s %s %.1fs",
             job["document_id"], outcome, result, time.monotonic() - claimed_at)
    return True


def run_forever(repository, provider, stopping: threading.Event) -> None:
    if provider is None:
        log.info("stock recognition is off; idle")
        stopping.wait()
        return
    while not stopping.is_set():
        try:
            wait = 0 if run_once(repository, provider) else POLL_SECONDS
        except Exception as error:  # noqa: BLE001 - 数据库暂时不可用等，稍后再来
            log.error("stock recognition round failed: %s", _reason(error))
            wait = ERROR_WAIT_SECONDS
        stopping.wait(wait)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    settings = stock_settings_from_env()
    repository = StockDocumentRepository.from_environment()
    repository.verify_account()
    billing_meter.setup()
    provider = settings and StockDocumentProvider(settings, transport=billing_meter.farm_transport())
    stopping = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopping.set())
    run_forever(repository, provider, stopping)


if __name__ == "__main__":
    main()
