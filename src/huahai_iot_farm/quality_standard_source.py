"""核验私有标准原件的字节与物理页，不自动判定标准的发布机关或适用性。"""

import re
from functools import lru_cache
from pathlib import Path
from uuid import UUID

from .lab_document_evidence import (
    MAX_BYTES,
    MAX_STANDARD_PAGES,
    PDF_INDEX_VERSION,
    EvidenceError,
    extract_evidence,
    read_original,
)
from .repository import digest, fail

PURPOSE = "REPORT_STANDARD_SOURCE"
PDF = "application/pdf"


def asset_for_binding(tx, asset_id):
    asset = tx.one(
        """SELECT a.asset_id,a.sha256,a.byte_size,a.content_type FROM farm.media_assets a
WHERE a.organization_id=%s AND a.asset_id=%s AND a.upload_purpose=%s
AND a.upload_state='VERIFIED' AND a.content_type=%s
AND (a.uploaded_by=%s OR EXISTS(
    SELECT 1 FROM farm.report_standard_versions v WHERE v.organization_id=a.organization_id
    AND v.source_asset_id=a.asset_id AND v.payload->'source_attachment'->>'sha256'=a.sha256
    AND v.payload->'source_attachment'->>'byte_size'=a.byte_size::text
))""",
        (tx.org, asset_id, PURPOSE, PDF, tx.actor),
    )
    if not asset:
        fail("RESOURCE_NOT_FOUND", "标准原件未完成上传或当前不可访问", 404)
    return asset


def prepare(tx, body, standard_id, permission):
    tx.require(permission)
    receipt = tx.one(
        """SELECT payload_hash FROM farm.command_receipts WHERE organization_id=%s
AND actor_id=%s AND client_command_id=%s""",
        (tx.org, tx.actor, body.client_command_id),
    )
    if receipt:
        route = "report-standard:" + str(standard_id or "create")
        if receipt["payload_hash"] != digest({"route": route, "payload": body.model_dump(mode="json")}):
            fail("COMMAND_PAYLOAD_CONFLICT", "相同命令编号包含不同内容", 409)
        return None
    return asset_for_binding(tx, body.asset_id)


def materialize(storage, asset):
    if asset is None:
        return None
    try:
        indexed = extract_evidence(
            storage / str(asset["asset_id"]), asset["sha256"], asset["byte_size"], PDF, index_only=True
        )
    except EvidenceError as error:
        messages = {
            "PDF_UNSAFE": "原件包含不支持的交互内容或内嵌附件，请上传静态 PDF",
            "PDF_ENCRYPTED": "原件已加密，请上传可读取的 PDF",
            "PDF_PAGE_LIMIT": "PDF 页数或页面结构超出限制，请核对原件",
            "DOCUMENT_PARSE_TIMEOUT": "原件页码读取超时，请稍后继续本次保存",
            "DOCUMENT_PARSER_BUSY": "原件核验暂忙，请稍后继续本次保存",
        }
        fail(
            "STANDARD_SOURCE_NOT_READY",
            messages.get(error.code, "无法核对 PDF 原件及实际页码，请核对文件后重试"),
            409,
        )
    return {
        "asset_id": str(asset["asset_id"]),
        **indexed["source"],
        "page_count": indexed["page_count"],
        "index_version": indexed["extractor_version"],
    }


def attachment_matches(attachment, asset):
    return bool(
        isinstance(attachment, dict)
        and attachment.get("asset_id") == str(asset["asset_id"])
        and attachment.get("sha256") == asset["sha256"]
        and attachment.get("byte_size") == asset["byte_size"]
        and attachment.get("content_type") == PDF == asset["content_type"]
    )


def clause_source(standard, clause):
    """只采用服务端原件封存信息，绝不把输入的资产编号当作证据。"""
    source = standard.get("source_attachment")
    page = clause.get("page")
    if not (
        isinstance(source, dict)
        and isinstance(source.get("asset_id"), str)
        and source["asset_id"] == str(standard.get("asset_id"))
        and isinstance(source.get("sha256"), str)
        and re.fullmatch(r"[0-9a-f]{64}", source["sha256"])
        and type(source.get("byte_size")) is int
        and 1 <= source["byte_size"] <= MAX_BYTES
        and source.get("content_type") == PDF
        and source.get("index_version") == PDF_INDEX_VERSION
        and type(source.get("page_count")) is int
        and 1 <= source["page_count"] <= MAX_STANDARD_PAGES
        and type(page) is int
        and 1 <= page <= source["page_count"]
    ):
        return None
    return source


def original_bytes(path, asset):
    try:
        return read_original(path, asset["sha256"], asset["byte_size"], PDF)
    except EvidenceError:
        fail("STANDARD_SOURCE_NOT_READY", "标准原件暂不可用或与已登记指纹不一致", 409)


def report_source_availability(storage):
    # 每份报告只核对实际匹配的原件；相同版本／页重复引用不重复读文件。
    @lru_cache(maxsize=128)
    def valid(asset_id, sha256, size):
        try:
            read_original(Path(storage) / str(UUID(asset_id)), sha256, size, PDF)
        except (EvidenceError, ValueError, TypeError):
            return False
        return True

    return lambda source: valid(source["asset_id"], source["sha256"], source["byte_size"])
