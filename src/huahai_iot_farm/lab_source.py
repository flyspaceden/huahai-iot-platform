"""原件预检在事务外执行；仅私有证据引用进入资料事务。"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import stat
import zlib
from pathlib import Path
from uuid import uuid4

from . import lab_documents as documents
from .lab_document_evidence import MAX_OUTPUT_BYTES, EvidenceError, extract_evidence
from .lab_models import SourceEvidence
from .repository import digest, fail


def prepare(tx, body, document_id=None):
    tx.require("lab.edit")
    route = "lab-documents" if document_id is None else "lab-document-version:" + str(document_id)
    receipt = tx.one(
        "SELECT payload_hash,response FROM farm.command_receipts WHERE actor_id=%s "
        "AND client_command_id=%s AND organization_id=%s",
        (tx.actor, body.client_command_id, tx.org),
    )
    if receipt:
        documents.authorize_receipt(tx, receipt["response"])
        if receipt["payload_hash"] != digest({"route": route, "payload": body.model_dump(mode="json")}):
            fail("COMMAND_PAYLOAD_CONFLICT", "相同命令编号包含不同内容", 409)
        return {"replayed": True}
    current = documents.authorize_document_read(tx, document_id) if document_id else None
    if (current["current_version"] if current else 0) != body.expected_version:
        fail("VERSION_CONFLICT", "机构资料已有新版本，请保留输入后核对", 409)
    payload = documents._current_payload(tx, current) if current else None
    # 部分样本更正保留整份处理版本；不能顺带重新处理其他塘的样本。
    profile = ({"extractor_profile": payload["source"]["extractor_profile"]}
               if current and not documents._can_write_scope(tx, documents._row_scope(current)) else {})
    asset = documents._asset(tx, body.asset_id, current_asset=(payload or {}).get("asset_id"))
    proof = documents._existing_evidence(tx, document_id, body.asset_id) if current else None
    if proof:
        return {"seal": documents._seal(asset, proof), **profile}
    return {"asset": asset, **profile}


def _error(error):
    messages = {
        "PDF_UNSAFE": "原件包含不支持的交互内容或附件，请上传静态检测报告",
        "PDF_ENCRYPTED": "原件已加密，请上传可读取的检测报告",
        "DOCUMENT_PARSE_TIMEOUT": "原件读取超时，请稍后继续本次保存",
        "DOCUMENT_PARSER_UNAVAILABLE": "原件读取服务暂不可用，请稍后继续本次保存",
    }
    fail("DOCUMENT_EVIDENCE_NOT_READY", messages.get(
        error.code, "原件暂不能完整读取，请核对文件格式、大小及内容后重试"
    ), 409)


def materialize(storage: Path, prepared):
    if prepared.get("replayed"):
        return None
    if prepared.get("seal"):
        seal = SourceEvidence.model_validate(prepared["seal"])
        read_evidence(storage, seal)
        return seal
    asset = prepared["asset"]
    try:
        evidence = extract_evidence(
            storage / str(asset["asset_id"]), asset["sha256"], asset["byte_size"], asset["content_type"]
        )
    except EvidenceError as error:
        _error(error)
    raw = json.dumps(evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) > MAX_OUTPUT_BYTES:
        fail("DOCUMENT_EVIDENCE_NOT_READY", "原件内容过多，请分为多份检测资料上传", 409)
    key = "lab-evidence-" + str(uuid4()) + ".json.gz"
    path = storage / key
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as output:
            with gzip.GzipFile(fileobj=output, mode="wb", mtime=0) as compressed:
                compressed.write(raw)
            output.flush()
            os.fsync(output.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return SourceEvidence(
        asset_id=asset["asset_id"], source_sha256=asset["sha256"], byte_size=asset["byte_size"],
        content_type=asset["content_type"], extractor_version=evidence["extractor_version"],
        state=evidence["state"], page_count=evidence["page_count"], reference=key,
        evidence_sha256=hashlib.sha256(raw).hexdigest(),
    )


def read_evidence(storage: Path, seal: SourceEvidence):
    if not re.fullmatch(r"lab-evidence-[0-9a-f-]{36}\.json\.gz", seal.reference):
        fail("DEPENDENCY_NOT_READY", "原件证据引用无效，请联系管理员核对", 409)
    try:
        fd = os.open(storage / seal.reference, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError("not regular")
            with gzip.GzipFile(fileobj=source, mode="rb") as compressed:
                raw = compressed.read(MAX_OUTPUT_BYTES + 1)
        if len(raw) > MAX_OUTPUT_BYTES or hashlib.sha256(raw).hexdigest() != seal.evidence_sha256:
            raise ValueError("evidence checksum")
        value = json.loads(raw)
        if (
            value.get("source") != {"sha256": seal.source_sha256, "byte_size": seal.byte_size,
                                    "content_type": seal.content_type}
            or value.get("extractor_version") != seal.extractor_version
            or value.get("state") != seal.state or value.get("page_count") != seal.page_count
            or not isinstance(value.get("pages"), list) or len(value["pages"]) != seal.page_count
        ):
            raise ValueError("source binding")
        return value
    except (OSError, ValueError, EOFError, AttributeError, zlib.error):
        fail("DEPENDENCY_NOT_READY", "原件证据暂不可用，请保留输入并联系管理员核对", 409)
