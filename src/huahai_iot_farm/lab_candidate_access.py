"""从原件重新验证可公开或采纳的纯本地候选；不使用模型缓存。"""

import hashlib
import os
import stat
from pathlib import Path

from .lab_document_evidence import EvidenceError, extract_evidence
from .lab_field_extraction import extract_fields
from .lab_models import SourceEvidence


def source_unchanged(storage: Path, seal: SourceEvidence | None):
    """仅缩小文件竞争窗口；同用户仍可在核验后修改，部署须隔离存储。"""
    if seal is None or not isinstance(storage, Path) or not storage.is_absolute():
        return False
    path = storage / str(seal.asset_id)
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as source:
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size != seal.byte_size:
                return False
            digest, size = hashlib.sha256(), 0
            while chunk := source.read(1024 * 1024):
                size += len(chunk)
                if size > seal.byte_size:
                    return False
                digest.update(chunk)
            after = os.fstat(source.fileno())
        current = os.stat(path, follow_symlinks=False)
        def state(value):
            return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns

        return (stat.S_ISREG(current.st_mode) and state(before) == state(after) == state(current)
                and size == seal.byte_size and digest.hexdigest() == seal.source_sha256)
    except OSError:
        return False


def local_candidates(storage: Path, seal: SourceEvidence | None):
    """事务外读取原件并核 SHA；失败保持候选不可用。"""
    if seal is None or not isinstance(storage, Path) or not storage.is_absolute():
        return None
    try:
        evidence = extract_evidence(
            storage / str(seal.asset_id), seal.source_sha256, seal.byte_size, seal.content_type
        )
        if (evidence.get("extractor_version") != seal.extractor_version
                or evidence.get("state") != seal.state or evidence.get("page_count") != seal.page_count):
            return None
        result = extract_fields(evidence)
        return {"asset_id": str(seal.asset_id), "source_sha256": seal.source_sha256,
                "candidates": result["candidates"], "issues": result["issues"],
                "has_visual": any(page["needs_visual_extraction"] for page in evidence["pages"])}
    except (EvidenceError, OSError, ValueError, TypeError, KeyError):
        return None


def verified_candidates(storage: Path, seal: SourceEvidence | None, receipt):
    """receipt仅由服务内固定SQL函数读取；从原文重新生成候选，不采纳缓存的正常化字段。"""
    proof = local_candidates(storage, seal)
    if not proof or not proof["has_visual"] or not receipt or receipt.get("outcome") != "SUCCEEDED":
        return proof
    if receipt.get("evidence_sha256") != seal.evidence_sha256 or not receipt.get("response_sha256"):
        return proof
    from .lab_dispatch_results import PROFILE
    from .lab_document_pages import PageRenderError
    from .lab_document_provider import LabVisionError, read_historical_transcription
    from .lab_source import read_evidence
    from .repository import FarmError

    try:
        evidence = read_evidence(storage, seal)
        visual = read_historical_transcription(
            storage / str(seal.asset_id), evidence, receipt.get("model_result"),
            source_sha256=seal.source_sha256, request_profile=receipt.get("request_profile"),
            input_sha256=receipt.get("input_sha256"),
        )
        if not source_unchanged(storage, seal):
            return None
        return {**proof, "candidates": [*proof["candidates"], *visual["candidates"]],
                "issues": list(dict.fromkeys([*proof["issues"], *visual["issues"]]))[:64],
                "has_visual": False, "field_profile": PROFILE}
    except (PageRenderError, LabVisionError, FarmError, ValueError, OSError, TypeError):
        return proof
