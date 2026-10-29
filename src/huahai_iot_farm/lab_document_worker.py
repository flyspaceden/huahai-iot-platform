"""机构资料提取：本地文字优先，模型尝试持久留痕，明确样本才自动关联。"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy

from . import lab_documents as documents
from . import lab_source
from .lab_document_pages import PageRenderError
from .lab_document_provider import LabVisionError
from .lab_field_extraction import extract_fields
from .lab_models import SourceEvidence
from .repository import FarmError, digest


def extractor_profile(service):
    provider = getattr(service, "lab_document_provider", None)
    return "LAB_FIELDS_V2:" + digest({
        "evidence": "LAB_DOCUMENT_EVIDENCE_V2", "fields": "LAB_FIELDS_V2",
        "vision": provider.cache_profile if provider is not None else None,
    })


def match_candidates(payload, candidates):
    """不能按页序猜塘；编号重复、矛盾或多个候选均留给用户关联。"""
    samples = payload["samples"]
    numbers = Counter(row["sample"].get("sample_number") for row in samples)
    candidates_by_number = Counter(row["fields"].get("sample.sample_number") for row in candidates)
    matches = []
    for candidate in candidates:
        number = candidate["fields"].get("sample.sample_number")
        selected = next((row for row in samples if number and row["sample"].get("sample_number") == number
                         and numbers[number] == candidates_by_number[number] == 1), None)
        if selected is not None:
            matches.append({"sample_id": selected["sample_id"], "fields": deepcopy(candidate["fields"]),
                            "evidence": deepcopy(candidate["evidence"])})
    return matches


def _result(service, actor, organization_id, job, evidence):
    if job.get("extraction_result") is not None:
        return job["extraction_result"]
    local = extract_fields(evidence)
    visual_pages = [page for page in evidence["pages"] if page["needs_visual_extraction"]]
    if not visual_pages:
        return local
    provider = getattr(service, "lab_document_provider", None)
    if provider is None:
        return {**local, "issues": list(dict.fromkeys([
            *local.get("issues", []), "部分图片内容尚未自动读取，可打开原件补充检测值",
        ]))[:64]}
    try:
        prepared = provider.prepare(service.private_storage_root / str(job["source_asset_id"]), evidence)
    except (PageRenderError, LabVisionError) as error:
        return {**local, "issues": list(dict.fromkeys([*local.get("issues", []), str(error)]))[:64]}
    if prepared is None:
        return local
    identity, token = job["job_id"], job["lease_token"]
    service.run(actor, organization_id, lambda tx: documents.renew_extraction(tx, identity, token))
    mark = service.run(actor, organization_id, lambda tx: documents.mark_model_attempt(
        tx, identity, token, prepared.input_sha256, provider.request_profile
    ))
    if mark["decision"] == "UNKNOWN_STOP":
        return {**local, "issues": list(dict.fromkeys([
            *local.get("issues", []), "原件图片提取结果尚未确认，未重复发送；可打开原件补充",
        ]))[:64]}
    if mark["decision"] == "CACHED":
        try:
            visual = provider.read_cached(prepared, mark["result"])
        except (PageRenderError, LabVisionError) as error:
            return {**local, "issues": list(dict.fromkeys([*local.get("issues", []), str(error)]))[:64]}
    else:
        try:
            visual = provider.extract(prepared)
        except Exception:
            return {**local, "issues": list(dict.fromkeys([
                *local.get("issues", []), "图片提取未完整返回，未重复发送；已保留文字结果，可打开原件补充",
            ]))[:64]}
        service.run(actor, organization_id, lambda tx: documents.store_model_result(
            tx, identity, token, prepared.input_sha256, visual
        ))
    # 视觉和文字不能按相似名称拼成同一个样本；候选身份、页证据分别保留。
    return {"candidates": [*local.get("candidates", []), *visual.get("candidates", [])],
            "issues": list(dict.fromkeys([*local.get("issues", []), *visual.get("issues", [])]))[:64]}


def run_once(service, actor_id, organization_id, job_id=None):
    actor = {"user_id": actor_id, "_independent_runtime_task": True}
    job = service.run(actor, organization_id, lambda tx: documents.claim_extraction(tx, job_id))
    if job is None:
        return {"processed": False}
    identity, token = job["job_id"], job["lease_token"]
    try:
        saved_candidates = job.get("extraction_result") is not None and job["phase"] == "APPLY_READY"
        if job["extractor_profile"] != extractor_profile(service) and not saved_candidates:
            from .repository import fail

            fail("LAB_EXTRACTION_PROFILE_CHANGED", "原件处理配置已变化，请保存新版本后继续提取", 409)
        seal = SourceEvidence.model_validate(job["source_evidence"])
        evidence = lab_source.read_evidence(service.private_storage_root, seal)
        service.run(actor, organization_id, lambda tx: documents.renew_extraction(tx, identity, token))
        result = _result(service, actor, organization_id, job, evidence)
        service.run(actor, organization_id, lambda tx: documents.store_extraction_result(
            tx, identity, token, result
        ))

        def finish(tx):
            claim = documents.read_claim(tx, identity, token)
            current = claim["document"]
            return documents.apply_extraction_result(
                tx, identity, token, expected_version=current["version"],
                matches=match_candidates(current, result.get("candidates", [])),
            )

        saved = service.run(actor, organization_id, finish)
        return {"processed": True, "status": "SUCCEEDED", "job_id": identity, **saved}
    except Exception as error:
        code = error.code if isinstance(error, FarmError) else "LAB_EXTRACTION_FAILED"
        message = (error.message if isinstance(error, FarmError)
                   else "原件提取未完成，资料和原件已保留，可按原件更正")
        try:
            service.run(actor, organization_id, lambda tx: documents.fail_extraction(
                tx, identity, token, code, message
            ))
        except FarmError as stopped:
            if stopped.code not in {"LAB_EXTRACTION_LEASE_CONFLICT", "LAB_EXTRACTION_STALE"}:
                raise
        return {"processed": True, "status": "FAILED", "job_id": identity, "reason_code": code}
