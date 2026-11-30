"""独立必要目录、报告汇总和机构资料API；不开放通用原始资料读取。"""

from copy import deepcopy
from datetime import date
from uuid import UUID, uuid4

from fastapi import Request
from pydantic import ValidationError

from . import lab_external_settings
from . import quality_report_models as q
from . import quality_reports as reports
from .lab_models import LabSaveV2
from .repository import FarmError, fail, serializable

ORG = "/organizations/{organization_id}"


def validation_fields(path, body, errors):
    """只翻译本报告域；不传播原始input/ctx，也不改变旧上传协议的报错。"""
    tail = path.split("/organizations/", 1)[-1].split("/", 1)[-1].split("/", 1)[0]
    report_path = tail.startswith("quality-report") or tail in {
        "lab-documents", "lab-external-settings", "report-standards"
    }
    report_upload = tail == "media" and isinstance(body, dict) and body.get("purpose") in (
        "LAB_REPORT", "REPORT_STANDARD_SOURCE"
    )
    if not report_path and not report_upload:
        return None
    messages = {
        "missing": "请填写必填信息",
        "literal_error": "请选择有效选项",
        "enum": "请选择有效选项",
        "uuid_parsing": "编号格式不正确",
        "uuid_type": "编号格式不正确",
        "date_parsing": "日期格式不正确",
        "date_from_datetime_parsing": "日期格式不正确",
        "datetime_parsing": "时间格式不正确",
        "datetime_from_date_parsing": "时间格式不正确",
        "string_too_short": "填写内容过短",
        "string_too_long": "填写内容过长",
        "string_pattern_mismatch": "填写格式不正确",
        "extra_forbidden": "包含不支持的字段",
        "greater_than": "数值须大于允许下限",
        "greater_than_equal": "数值不能小于允许下限",
        "less_than": "数值须小于允许上限",
        "less_than_equal": "数值不能大于允许上限",
        "too_long": "内容数量超过上限",
        "too_short": "内容数量不足",
        "int_type": "请填写整数",
        "int_parsing": "请填写整数",
        "bool_type": "请选择有效状态",
        "bool_parsing": "请选择有效状态",
        "json_invalid": "内容格式不正确",
    }
    result = []
    for error in errors:
        kind = error.get("type", "")
        message = messages.get(kind, "此项填写不正确")
        original = error.get("msg", "")
        if kind == "value_error" and original.startswith("Value error, "):
            custom = original.removeprefix("Value error, ")
            if any("\u4e00" <= character <= "\u9fff" for character in custom):
                message = custom
        result.append({"loc": list(error["loc"]), "type": kind, "message": message})
    return result


def install(router, run, service):
    @router.get(ORG + "/lab-external-settings")
    def lab_external_read(request: Request, organization_id: UUID):
        return run(request, organization_id, lab_external_settings.read)

    @router.post(ORG + "/lab-external-settings")
    def lab_external_save(request: Request, organization_id: UUID, body: lab_external_settings.SettingsSave):
        return run(request, organization_id, lambda tx: lab_external_settings.save(tx, body), write=True)

    @router.get(ORG + "/lab-external-settings/receipts/{command_id}")
    def lab_external_receipt(request: Request, organization_id: UUID, command_id: UUID):
        return run(request, organization_id, lambda tx: lab_external_settings.read_receipt(tx, command_id))

    @router.get(ORG + "/quality-report-options")
    def options(request: Request, organization_id: UUID):
        return run(request, organization_id, reports.options)

    @router.get(ORG + "/quality-report-preview")
    def preview(
        request: Request,
        organization_id: UUID,
        report_type: str = "POND_PERIOD",
        unit_id: UUID | None = None,
        batch_id: UUID | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        expected_timezone_version: int | None = None,
        comparison_mode: str | None = None,
        reference_date_from: date | None = None,
        reference_date_to: date | None = None,
    ):
        if comparison_mode is None and (reference_date_from is not None or reference_date_to is not None):
            fail("VALIDATION_FAILED", "请核对对比设置：手动日期须选择自选时段", 422)
        try:
            comparison = (
                q.ReportComparison(
                    mode=comparison_mode, date_from=reference_date_from, date_to=reference_date_to
                ) if comparison_mode is not None else None
            )
            body = q.ReportCreate(
                client_command_id=uuid4(),
                report_type=report_type,
                unit_id=unit_id,
                batch_id=batch_id,
                date_from=date_from,
                date_to=date_to,
                expected_timezone_version=expected_timezone_version,
                comparison=comparison,
            )
        except ValidationError:
            fail("VALIDATION_FAILED", "请核对报告类型、塘口、批次及两期起止日期", 422)

        def read(tx):
            reports.require_any(tx, {reports.READ, reports.GENERATE})
            scope = reports.resolve_scope(tx, body, read=True)
            count = tx.one(
                """SELECT count(DISTINCT r.revision_id) AS n FROM farm.record_revisions r
                JOIN farm.business_records b ON
                b.current_revision_id=r.revision_id
                JOIN farm.production_record_locations l ON
                l.revision_id=r.revision_id
                WHERE r.organization_id=%s AND l.unit_id=ANY(%s::uuid[]) AND
                r.operation<>'VOID'
                AND r.occurred_at>=%s AND r.occurred_at<%s""",
                (tx.org, scope["unit_ids"], scope["time_from"], scope["time_to"]),
            )["n"]
            photos = tx.one(
                """SELECT count(DISTINCT p.photo_id) AS n FROM farm.photo_records p
                JOIN farm.photo_assignment_revisions a ON
                a.assignment_id=p.current_assignment_id
                WHERE p.organization_id=%s AND a.unit_id=ANY(%s::uuid[])""",
                (tx.org, scope["unit_ids"]),
            )["n"]
            lab = tx.one(
                """SELECT count(*) AS n FROM farm.lab_documents d
                WHERE d.organization_id=%s AND d.status='ACTIVE' AND d.category='LAB_REPORT' AND
                ((d.model_version=1 AND (d.unit_id=ANY(%s::uuid[]) OR d.batch_id=%s)) OR
                EXISTS(SELECT 1 FROM farm.lab_document_samples s WHERE s.organization_id=d.organization_id
                AND s.document_id=d.document_id AND s.active AND
                (s.unit_id=ANY(%s::uuid[]) OR s.batch_id=%s)))""",
                (tx.org, scope["unit_ids"], scope["batch_id"], scope["unit_ids"], scope["batch_id"]),
            )["n"]
            from datetime import UTC, datetime

            result = {
                "available": True,
                "counts": {
                    "production_records": count,
                    "photos": photos,
                    "lab_documents": lab,
                    "valid_samples": None,
                },
                "issues": [{"code": "SAMPLES_NOT_YET_ANALYSED", "message": "有效采样将在生成任务中全量核对"}],
                "data_cutoff_at": datetime.now(UTC),
            }
            if scope.get("comparison_spec") is not None:
                result["comparison"] = scope["comparison_spec"]
                result["current_period"] = {
                    key: scope[key]
                    for key in ("date_from", "date_to", "time_from", "time_to", "time_zone")
                }
            return result

        return run(request, organization_id, read)

    @router.post(ORG + "/quality-reports")
    def create(request: Request, organization_id: UUID, body: q.ReportCreate):
        actor = service.context(request, organization_id, write=True)
        return run(request, organization_id, lambda tx: reports.create(tx, body, actor), True, 202)

    @router.get(ORG + "/quality-reports")
    def listing(request: Request, organization_id: UUID):
        return run(request, organization_id, lambda tx: reports.list_reports(tx, request.query_params))

    @router.get(ORG + "/quality-reports/{report_id}")
    def detail(request: Request, organization_id: UUID, report_id: UUID):
        return run(request, organization_id, lambda tx: reports.detail(tx, report_id))

    @router.get(ORG + "/quality-reports/{report_id}/versions")
    def versions(request: Request, organization_id: UUID, report_id: UUID):
        return run(request, organization_id, lambda tx: reports.versions(tx, report_id))

    @router.get(ORG + "/quality-reports/{report_id}/versions/{version}")
    def version(request: Request, organization_id: UUID, report_id: UUID, version: int):
        if version < 1:
            fail("VALIDATION_FAILED", "报告版本无效", 422)
        return run(request, organization_id, lambda tx: reports.detail(tx, report_id, version))

    @router.get(ORG + "/quality-report-jobs/{job_id}")
    def job(request: Request, organization_id: UUID, job_id: UUID):
        return run(request, organization_id, lambda tx: reports.job(tx, job_id))

    @router.get(ORG + "/lab-documents")
    def lab_list(request: Request, organization_id: UUID):
        return run(request, organization_id, lambda tx: reports.list_lab(tx, request.query_params))

    def candidate_read(request, organization_id, read_value, job_from):
        """原件在事务外重读；返回前重新鉴权并比对当前来源。"""
        from . import lab_candidate_access, lab_dispatch_results, lab_documents
        from .lab_models import SourceEvidence

        def snapshot(tx, value):
            exposed = job_from(value)
            if not exposed or not exposed.get("is_current_source"):
                return None
            try:
                job = lab_documents._job(tx, exposed["job_id"])
                document = lab_documents._document(tx, job["document_id"])
                lab_documents._current_source(tx, document, job)
                asset = lab_documents._asset(tx, job["source_asset_id"], current_asset=job["source_asset_id"])
                seal = SourceEvidence.model_validate(lab_documents._seal(asset, job.get("source_evidence")))
            except (FarmError, ValueError, KeyError, TypeError):
                return None
            return serializable({
                "job_id": str(job["job_id"]), "document_id": str(job["document_id"]),
                "document_version": document["current_version"], "seal": seal.model_dump(mode="json"),
                "source_generation": str(job["source_generation"]),
                "extractor_profile": job["extractor_profile"],
                "status": job.get("status"), "phase": job.get("phase"),
                "target_version": job.get("target_version"), "updated_at": job.get("updated_at"),
                "extraction_result": deepcopy(job.get("extraction_result")),
                "receipt": lab_dispatch_results.read(tx, job["job_id"]),
            })

        actor = service.context(request, organization_id)
        initial = service.run(actor, organization_id, lambda tx: snapshot(tx, read_value(tx)))
        proof = None
        if initial:
            seal = SourceEvidence.model_validate(initial["seal"])
            if service.lab_dispatch_receipts:
                proof = lab_candidate_access.verified_candidates(
                    service.private_storage_root, seal, initial["receipt"],
                )
            else:
                proof = lab_candidate_access.local_candidates(service.private_storage_root, seal)

        def finish(tx):
            value = read_value(tx)
            exposed = job_from(value)
            if not exposed:
                return value
            old_candidates = exposed.get("candidates") or []
            old_issues = exposed.get("issues") or []
            current = snapshot(tx, value)
            result = current.get("extraction_result") if current else None
            original = (result or {}).get("candidates", []) if current else old_candidates
            changed = initial is not None and current is not None and current != initial
            valid = (initial is not None and current == initial and proof is not None
                     and lab_candidate_access.source_unchanged(
                         service.private_storage_root, SourceEvidence.model_validate(current["seal"])))
            local = proof["candidates"] if valid else []
            # 未执行模型时仍提供原件重提取的本地文字；不信任数据库候选的来源声明。
            exposed["candidates"] = deepcopy(local)
            delay_warning = "原文读取等待较久，请管理员检查资料处理服务和识别配置，也可按原件填写"
            exposed["issues"] = list(proof["issues"]) if valid else []
            if delay_warning in old_issues and delay_warning not in exposed["issues"]:
                exposed["issues"].append(delay_warning)
            # 只公开当前公司同原件的固定状态，不返回其他资料或依赖候选自述。
            guarded_job = lab_documents._job(tx, exposed["job_id"])
            guard = lab_documents.source_guard_state(tx, guarded_job["source_sha256"])
            guard_messages = {
                "UNKNOWN_STOP": "原件图片提取结果尚未确认，未重复发送；请先核对原件",
                "VERIFICATION_WAIT": "原件图片识别结果暂无法核验，未重复发送；请先核对原件",
            }
            if guard in guard_messages:
                exposed["issues"].append(guard_messages[guard])
            receipt = current.get("receipt") if current else None
            refresh = changed and receipt is not None and receipt["outcome"] in {"SUCCEEDED", "IN_FLIGHT"}
            if receipt:
                if valid and receipt["outcome"] in {"SUCCEEDED", "IN_FLIGHT"}:
                    from .lab_field_extraction import (
                        LEGACY_VISUAL_PENDING_ISSUE, NO_LOCAL_FIELDS_ISSUE, VISUAL_PENDING_ISSUE,
                    )

                    obsolete = {VISUAL_PENDING_ISSUE, LEGACY_VISUAL_PENDING_ISSUE}
                    if local or receipt["outcome"] == "IN_FLIGHT":
                        obsolete.add(NO_LOCAL_FIELDS_ISSUE)
                    exposed["issues"] = [item for item in exposed["issues"]
                                         if not isinstance(item, str) or item not in obsolete]
                checked = valid and not proof.get("has_visual") and receipt["outcome"] == "SUCCEEDED"
                exposed["model_state"] = (
                    "REFRESH_REQUIRED" if refresh else "READY" if checked else "PROCESSING"
                    if receipt["outcome"] == "IN_FLIGHT" else "UNKNOWN"
                )
                if exposed.get("error_code") in {
                    "EGRESS_WAIT", "PREFLIGHT_WAIT", "CACHED_WAIT",
                    "VERIFICATION_WAIT", "LOCAL_EVIDENCE_WAIT", "DISPATCH_PREPARE_WAIT",
                }:
                    exposed.update(error_code=None, error="")
                if checked and exposed.get("status") in {"PENDING", "RUNNING"}:
                    exposed["phase"] = "APPLY_READY"
                if receipt["outcome"] == "IN_FLIGHT":
                    exposed["phase"] = "EVIDENCE_READY"
                elif receipt["outcome"] == "UNKNOWN":
                    exposed["issues"].append("原件图片识别结果尚未确认，未重复发送；请先核对原件")
                elif not checked and not refresh:
                    exposed["issues"].append("原件图片识别结果暂无法核验，未重复发送；请先核对原件")
            if valid and proof.get("has_visual") is True and not (
                receipt and receipt["outcome"] == "IN_FLIGHT"
            ):
                exposed["issues"].append("图片内容暂不能核对，可尝试拆分原件或手工填写")
            if not refresh and (not valid or any(row not in local for row in original)):
                exposed["issues"].append("部分原文候选暂无法从原件核对，可尝试拆分原件或手工填写")
            if current and not receipt and exposed.get("status") == "PENDING":
                waiting = lab_dispatch_results.preparation(tx, exposed["job_id"])
                if waiting:
                    exposed.update(error_code="DISPATCH_PREPARE_WAIT", error=waiting["safe_message"])
            return value

        return run(request, organization_id, finish)

    @router.get(ORG + "/lab-documents/{document_id}")
    def lab_get(request: Request, organization_id: UUID, document_id: UUID):
        return candidate_read(request, organization_id, lambda tx: reports.lab_detail(tx, document_id),
                              lambda value: value.get("extraction_job"))

    @router.get(ORG + "/lab-documents/{document_id}/versions/{version}")
    def lab_history(request: Request, organization_id: UUID, document_id: UUID, version: int):
        if version < 1:
            fail("VALIDATION_FAILED", "资料版本无效", 422)
        return candidate_read(
            request, organization_id, lambda tx: reports.lab_detail(tx, document_id, version),
            lambda value: value.get("extraction_job"),
        )

    @router.post(ORG + "/lab-documents")
    def lab_create(request: Request, organization_id: UUID, body: LabSaveV2 | q.LabSave):
        return save_lab(request, organization_id, body, status=201)

    @router.post(ORG + "/lab-documents/{document_id}/versions")
    def lab_update(
        request: Request, organization_id: UUID, document_id: UUID, body: LabSaveV2 | q.LabSave
    ):
        return save_lab(request, organization_id, body, document_id)

    def save_lab(request, organization_id, body, document_id=None, status=200):
        if isinstance(body, q.LabSave):
            return run(
                request, organization_id, lambda tx: reports.save_lab(tx, body, document_id), True, status
            )
        from . import (
            lab_candidate_access,
            lab_dispatch_results,
            lab_document_worker,
            lab_documents,
            lab_source,
        )

        actor = service.context(request, organization_id, write=True)
        # 资质证照/其他资料仍封存原件，但不读候选、不选识别配置、不建识别任务。
        is_report = body.category == "LAB_REPORT"

        def prepare(tx):
            result = lab_source.prepare(tx, body, document_id)
            if is_report and not result.get("replayed") and any(row.candidate_id for row in body.samples):
                result["receipt"] = lab_dispatch_results.for_document(tx, document_id, body.asset_id)
            return result

        prepared = service.run(actor, organization_id, prepare)
        seal = lab_source.materialize(service.private_storage_root, prepared)
        local_proof = None
        if is_report and any(row.candidate_id for row in body.samples) and not prepared.get("replayed"):
            if service.lab_dispatch_receipts:
                local_proof = lab_candidate_access.verified_candidates(
                    service.private_storage_root, seal, prepared.get("receipt"),
                )
            else:
                local_proof = lab_candidate_access.local_candidates(service.private_storage_root, seal)

        def save(tx):
            if (local_proof is not None
                    and not lab_candidate_access.source_unchanged(service.private_storage_root, seal)):
                fail("VERSION_CONFLICT", "原件已变化，请重新读取并核对", 409)
            if not is_report:
                return lab_documents.save_v2(tx, body, document_id, source_evidence=seal)
            return lab_documents.save_v2(
                tx, body, document_id, source_evidence=seal,
                extractor_profile=(prepared.get("extractor_profile")
                                   or lab_document_worker.extractor_profile(service)),
                local_candidate_proof=local_proof,
            )

        return run(
            request, organization_id, save, True, status,
        )

    @router.get(ORG + "/lab-extraction-jobs/{job_id}")
    def lab_extraction(request: Request, organization_id: UUID, job_id: UUID):
        from .lab_documents import read_extraction_job

        return candidate_read(
            request, organization_id, lambda tx: read_extraction_job(tx, job_id), lambda value: value
        )

    @router.get(ORG + "/report-standards")
    def standards(request: Request, organization_id: UUID):
        return run(request, organization_id, lambda tx: reports.list_standards(tx, request.query_params))

    @router.get(ORG + "/report-standards/{standard_id}")
    def standard(request: Request, organization_id: UUID, standard_id: UUID):
        return run(request, organization_id, lambda tx: reports.standard_detail(tx, standard_id))

    @router.post(ORG + "/report-standards")
    def standard_create(request: Request, organization_id: UUID, body: q.StandardSave):
        return save_standard(request, organization_id, body, status=201)

    @router.put(ORG + "/report-standards/{standard_id}")
    def standard_update(request: Request, organization_id: UUID, standard_id: UUID, body: q.StandardSave):
        return save_standard(request, organization_id, body, standard_id)

    def save_standard(request, organization_id, body, standard_id=None, status=200):
        source = None
        if body.asset_id is not None:
            from . import quality_standard_source as attachment

            actor = service.context(request, organization_id, write=True)
            prepared = service.run(actor, organization_id, lambda tx: attachment.prepare(
                tx, body, standard_id, reports.STANDARD_EDIT
            ))
            source = attachment.materialize(service.private_storage_root, prepared)
        return run(request, organization_id, lambda tx: reports.save_standard(
            tx, body, standard_id, source_attachment=source
        ), True, status)
