"""机构资料提取：本地文字优先，模型尝试持久留痕，明确样本才自动关联。"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy

from . import lab_documents as documents
from . import lab_source
from .lab_candidate_access import source_unchanged
from .lab_document_evidence import EvidenceError, extract_evidence
from .lab_document_pages import PageRenderError
from .lab_document_provider import LabDocumentVisionProvider, LabVisionError
from .lab_field_extraction import extract_fields
from .lab_models import SourceEvidence
from .repository import FarmError, digest


class _PreflightDeferred(Exception):
    pass


class _PriorAttemptUnknown(Exception):
    pass


class _HistoricalReceiptRequired(Exception):
    pass


class _LocalEvidenceUnverified(Exception):
    pass


class _VerificationDeferred(Exception):
    pass


class _EgressDeferred(Exception):
    pass


def _trusted_egress_ready():
    # 旧直连路径始终禁用；新接入只读取独立出口回执，不让普通任务发模型请求。
    return False


def extractor_profile(service):
    provider = getattr(service, "lab_document_provider", None)
    return "LAB_FIELDS_V2:" + digest({
        "evidence": "LAB_DOCUMENT_EVIDENCE_V2", "fields": "LAB_FIELDS_V2",
        "vision": ("INDEPENDENT_RECEIPTS_V1" if getattr(service, "lab_dispatch_receipts", False)
                   else provider.cache_profile if provider is not None else None),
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
    if getattr(service, "lab_dispatch_receipts", False):
        from . import lab_candidate_access, lab_dispatch_results

        receipt = service.run(actor, organization_id, lambda tx: lab_dispatch_results.read(tx, job["job_id"]))
        seal = SourceEvidence.model_validate(job["source_evidence"])
        proof = lab_candidate_access.verified_candidates(service.private_storage_root, seal, receipt)
        if proof is None:
            raise _LocalEvidenceUnverified
        if proof["has_visual"]:
            if receipt and receipt["outcome"] == "IN_FLIGHT":
                raise _EgressDeferred
            if (receipt and receipt["outcome"] == "UNKNOWN" or not receipt
                    and job.get("model_attempted_at") is not None and job.get("model_result") is None):
                raise _PriorAttemptUnknown
            if job.get("model_result") is not None or job.get("extraction_result") is not None:
                raise _HistoricalReceiptRequired
            if receipt:
                raise _VerificationDeferred
            if service.run(actor, organization_id, lambda tx: documents.source_guard_state(
                tx, job["source_sha256"],
            )):
                raise _VerificationDeferred
            raise _EgressDeferred
        verified = {key: proof[key] for key in ("candidates", "issues")}
        if job.get("extraction_result") is not None and job["extraction_result"] != verified:
            raise _LocalEvidenceUnverified
        return verified
    ready_for_egress = _trusted_egress_ready()
    if job.get("extraction_result") is not None:
        if not ready_for_egress or job["extractor_profile"] != extractor_profile(service):
            if (job.get("model_attempted_at") is not None or job.get("model_reference_job_id") is not None
                    or job.get("model_result") is not None):
                if job.get("model_result") is None:
                    raise _PriorAttemptUnknown
                raise _HistoricalReceiptRequired
            try:
                fresh = extract_evidence(
                    service.private_storage_root / str(job["source_asset_id"]), job["source_sha256"],
                    job["byte_size"], job["content_type"],
                )
                local = extract_fields(fresh)
            except (EvidenceError, ValueError, OSError):
                raise _LocalEvidenceUnverified from None
            if (fresh.get("source") != evidence.get("source")
                    or fresh.get("page_count") != evidence.get("page_count")
                    or fresh.get("state") != evidence.get("state") or local != job["extraction_result"]):
                raise _LocalEvidenceUnverified
        return job["extraction_result"]
    if not ready_for_egress:
        if job.get("model_attempted_at") is not None or job.get("model_reference_job_id") is not None:
            if job.get("model_result") is None:
                raise _PriorAttemptUnknown
            raise _HistoricalReceiptRequired
        if job.get("model_result") is not None:
            raise _HistoricalReceiptRequired
        try:
            fresh = extract_evidence(
                service.private_storage_root / str(job["source_asset_id"]), job["source_sha256"],
                job["byte_size"], job["content_type"],
            )
            local = extract_fields(fresh)
        except (EvidenceError, ValueError, OSError):
            raise _LocalEvidenceUnverified from None
        if (fresh.get("source") != evidence.get("source")
                or fresh.get("page_count") != evidence.get("page_count")
                or fresh.get("state") != evidence.get("state")):
            raise _LocalEvidenceUnverified
        if any(page["needs_visual_extraction"] for page in fresh["pages"]):
            guard = service.run(actor, organization_id, lambda tx: documents.source_guard_state(
                tx, job["source_sha256"]
            ))
            if guard:
                raise _VerificationDeferred
            raise _EgressDeferred
        return local
    local = extract_fields(evidence)
    visual_pages = [page for page in evidence["pages"] if page["needs_visual_extraction"]]
    if job.get("model_result") is not None and job["extractor_profile"] != extractor_profile(service):
        # shortcut: 本地自洽不证明供应商来源；可信出口回执接入前不能应用旧模型结果。
        raise _HistoricalReceiptRequired
    if not visual_pages:
        return local
    provider = getattr(service, "lab_document_provider", None)
    if provider is None:
        return {**local, "issues": list(dict.fromkeys([
            *local.get("issues", []), "部分图片内容尚未自动读取，可打开原件补充检测值",
        ]))[:64]}
    if ((job.get("model_attempted_at") is not None or job.get("model_reference_job_id") is not None)
            and job.get("model_result") is None):
        raise _PriorAttemptUnknown
    actual_provider = isinstance(provider, LabDocumentVisionProvider)
    try:
        prepared = provider.prepare(service.private_storage_root / str(job["source_asset_id"]), evidence)
    except PageRenderError as error:
        if actual_provider and error.retryable:
            raise _PreflightDeferred from None
        return {**local, "issues": list(dict.fromkeys([*local.get("issues", []), str(error)]))[:64]}
    except LabVisionError as error:
        return {**local, "issues": list(dict.fromkeys([*local.get("issues", []), str(error)]))[:64]}
    if prepared is None:
        return local
    identity, token = job["job_id"], job["lease_token"]
    service.run(actor, organization_id, lambda tx: documents.renew_extraction(tx, identity, token))
    ready = None
    if actual_provider:
        mark = service.run(actor, organization_id, lambda tx: documents.mark_model_attempt(
            tx, identity, token, prepared.input_sha256, provider.request_profile, allow_start=False
        ))
        if mark["decision"] == "READY":
            try:
                ready = provider._prepare_transmission(prepared, expected_source_sha256=job["source_sha256"])
            except LabVisionError as error:
                if error.attempt_started:
                    raise
                if error.retryable:
                    raise _PreflightDeferred from None
                return {**local, "issues": list(dict.fromkeys([*local.get("issues", []), str(error)]))[:64]}
            mark = service.run(actor, organization_id, lambda tx: documents.mark_model_attempt(
                tx, identity, token, prepared.input_sha256, provider.request_profile
            ))
    else:
        mark = service.run(actor, organization_id, lambda tx: documents.mark_model_attempt(
            tx, identity, token, prepared.input_sha256, provider.request_profile
        ))
    if mark["decision"] == "VERIFICATION_WAIT":
        raise _VerificationDeferred
    if mark["decision"] == "UNKNOWN_STOP":
        return {**local, "issues": list(dict.fromkeys([
            *local.get("issues", []), "原件图片提取结果尚未确认，未重复发送；请先核对原件",
        ]))[:64]}
    if mark["decision"] == "CACHED":
        try:
            visual = provider.read_cached(prepared, mark["result"])
        except (PageRenderError, LabVisionError) as error:
            return {**local, "issues": list(dict.fromkeys([*local.get("issues", []), str(error)]))[:64]}
    else:
        try:
            visual = (
                provider.extract(prepared, ready=ready) if actual_provider else provider.extract(prepared)
            )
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
    profile = extractor_profile(service)
    job = service.run(actor, organization_id, lambda tx: documents.claim_extraction(
        tx, job_id, extractor_profile=profile
    ))
    if job is None:
        if job_id is None and service.run(actor, organization_id, lambda tx: documents.has_waiting_preflight(
            tx, profile
        )):
            return {"processed": False, "state": "PREFLIGHT_WAIT"}
        return {"processed": False}
    identity, token = job["job_id"], job["lease_token"]
    try:
        saved_candidates = job.get("extraction_result") is not None and job["phase"] == "APPLY_READY"
        saved_model = job.get("model_result") is not None and (
            job.get("model_attempted_at") is not None or job.get("model_reference_job_id") is not None
        )
        receipt_mode = getattr(service, "lab_dispatch_receipts", False)
        if not receipt_mode and job["extractor_profile"] != extractor_profile(service) and not (
            saved_candidates or saved_model
        ):
            from .repository import fail

            fail("LAB_EXTRACTION_PROFILE_CHANGED", "原件处理配置已变化，请保存新版本后继续提取", 409)
        if (not receipt_mode and job["extractor_profile"] != extractor_profile(service)
                and saved_model and not saved_candidates):
            raise _HistoricalReceiptRequired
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
            if not source_unchanged(service.private_storage_root, seal):
                from .repository import fail

                fail("VERSION_CONFLICT", "原件已变化，未应用，请重新核对", 409)
            return documents.apply_extraction_result(
                tx, identity, token, expected_version=current["version"],
                matches=match_candidates(current, result.get("candidates", [])),
                field_profile=("LAB_VERIFIED_FIELDS_V1" if receipt_mode else
                               None if _trusted_egress_ready() else documents.LOCAL_CANDIDATE_PROFILE),
            )

        saved = service.run(actor, organization_id, finish)
        return {"processed": True, "status": "SUCCEEDED", "job_id": identity, **saved}
    except _PreflightDeferred:
        try:
            service.run(actor, organization_id, lambda tx: (
                documents.defer_cached_extraction(tx, identity, token) if job.get("model_result") is not None
                else documents.defer_preflight(tx, identity, token)
            ))
        except FarmError as stopped:
            if stopped.code not in {"LAB_EXTRACTION_LEASE_CONFLICT", "LAB_EXTRACTION_STALE"}:
                raise
        return {"processed": False, "state": "PREFLIGHT_WAIT"}
    except _VerificationDeferred:
        try:
            service.run(actor, organization_id, lambda tx: documents.defer_preflight(
                tx, identity, token, verification=True
            ))
        except FarmError as stopped:
            if stopped.code not in {"LAB_EXTRACTION_LEASE_CONFLICT", "LAB_EXTRACTION_STALE"}:
                raise
        return {"processed": False, "state": "PREFLIGHT_WAIT"}
    except _EgressDeferred:
        try:
            service.run(actor, organization_id, lambda tx: documents.defer_preflight(
                tx, identity, token, egress=True
            ))
        except FarmError as stopped:
            if stopped.code not in {"LAB_EXTRACTION_LEASE_CONFLICT", "LAB_EXTRACTION_STALE"}:
                raise
            return {"processed": False}
        return {"processed": False, "state": "PREFLIGHT_WAIT"}
    except _PriorAttemptUnknown:
        try:
            service.run(actor, organization_id, lambda tx: documents.fail_extraction(
                tx, identity, token, "LAB_MODEL_RESULT_UNKNOWN",
                "原件图片识别结果尚未确认，未重复发送；请先核对原件",
            ))
        except FarmError as stopped:
            if stopped.code not in {"LAB_EXTRACTION_LEASE_CONFLICT", "LAB_EXTRACTION_STALE"}:
                raise
        return {"processed": True, "status": "FAILED", "job_id": identity,
                "reason_code": "LAB_MODEL_RESULT_UNKNOWN"}
    except _HistoricalReceiptRequired:
        try:
            service.run(actor, organization_id, lambda tx: documents.defer_cached_extraction(
                tx, identity, token, verification=True
            ))
        except FarmError as stopped:
            if stopped.code not in {"LAB_EXTRACTION_LEASE_CONFLICT", "LAB_EXTRACTION_STALE"}:
                raise
            return {"processed": False}
        return {"processed": False, "state": "PREFLIGHT_WAIT"}
    except _LocalEvidenceUnverified:
        try:
            service.run(actor, organization_id, lambda tx: (
                documents.defer_cached_extraction(tx, identity, token, local_evidence=True)
                if job.get("model_result") is not None or job.get("extraction_result") is not None
                else documents.defer_preflight(tx, identity, token, local_evidence=True)
            ))
        except FarmError as stopped:
            if stopped.code not in {"LAB_EXTRACTION_LEASE_CONFLICT", "LAB_EXTRACTION_STALE"}:
                raise
            return {"processed": False}
        return {"processed": False, "state": "PREFLIGHT_WAIT"}
    except FarmError as error:
        if error.code == "RETRYABLE_UNAVAILABLE":
            try:
                state = service.run(
                    actor, organization_id,
                    lambda tx: documents.recover_interrupted_extraction(tx, identity, token),
                )
            except FarmError as stopped:
                if stopped.code not in {
                    "RETRYABLE_UNAVAILABLE", "LAB_EXTRACTION_LEASE_CONFLICT", "LAB_EXTRACTION_STALE"
                }:
                    raise
                return {"processed": False, "status": "PENDING"}
            if state == "WAITING":
                return {"processed": False, "state": "PREFLIGHT_WAIT"}
            return {"processed": True, "status": "FAILED", "job_id": identity,
                    "reason_code": "LAB_MODEL_RESULT_UNKNOWN"}
        failure_code, failure_message = error.code, error.message
        try:
            service.run(actor, organization_id, lambda tx: documents.fail_extraction(
                tx, identity, token, failure_code, failure_message
            ))
        except FarmError as stopped:
            if stopped.code not in {"LAB_EXTRACTION_LEASE_CONFLICT", "LAB_EXTRACTION_STALE"}:
                raise
        return {"processed": True, "status": "FAILED", "job_id": identity, "reason_code": failure_code}
    except Exception:
        code = "LAB_EXTRACTION_FAILED"
        message = "原件提取未完成，资料和原件已保留，可按原件更正"
        try:
            service.run(actor, organization_id, lambda tx: documents.fail_extraction(
                tx, identity, token, code, message
            ))
        except FarmError as stopped:
            if stopped.code not in {"LAB_EXTRACTION_LEASE_CONFLICT", "LAB_EXTRACTION_STALE"}:
                raise
        return {"processed": True, "status": "FAILED", "job_id": identity, "reason_code": code}
