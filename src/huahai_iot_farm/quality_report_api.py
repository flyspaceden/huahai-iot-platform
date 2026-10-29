"""独立必要目录、报告汇总和机构资料API；不开放通用原始资料读取。"""

from datetime import date
from uuid import UUID, uuid4

from fastapi import Request
from pydantic import ValidationError

from . import quality_report_models as q
from . import quality_reports as reports
from .lab_models import LabSaveV2
from .repository import fail

ORG = "/organizations/{organization_id}"


def validation_fields(path, body, errors):
    """只翻译本报告域；不传播原始input/ctx，也不改变旧上传协议的报错。"""
    tail = path.split("/organizations/", 1)[-1].split("/", 1)[-1].split("/", 1)[0]
    report_path = tail.startswith("quality-report") or tail in {"lab-documents", "report-standards"}
    lab_upload = tail == "media" and isinstance(body, dict) and body.get("purpose") == "LAB_REPORT"
    if not report_path and not lab_upload:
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
                WHERE d.organization_id=%s AND d.status='ACTIVE' AND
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

    @router.get(ORG + "/lab-documents/{document_id}")
    def lab_get(request: Request, organization_id: UUID, document_id: UUID):
        return run(request, organization_id, lambda tx: reports.lab_detail(tx, document_id))

    @router.get(ORG + "/lab-documents/{document_id}/versions/{version}")
    def lab_history(request: Request, organization_id: UUID, document_id: UUID, version: int):
        if version < 1:
            fail("VALIDATION_FAILED", "资料版本无效", 422)
        return run(request, organization_id, lambda tx: reports.lab_detail(tx, document_id, version))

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
        from . import lab_document_worker, lab_documents, lab_source

        actor = service.context(request, organization_id, write=True)
        prepared = service.run(actor, organization_id, lambda tx: lab_source.prepare(tx, body, document_id))
        seal = lab_source.materialize(service.private_storage_root, prepared)
        return run(
            request, organization_id,
            lambda tx: lab_documents.save_v2(
                tx, body, document_id, source_evidence=seal,
                extractor_profile=(prepared.get("extractor_profile")
                                   or lab_document_worker.extractor_profile(service)),
            ), True, status,
        )

    @router.get(ORG + "/lab-extraction-jobs/{job_id}")
    def lab_extraction(request: Request, organization_id: UUID, job_id: UUID):
        from .lab_documents import read_extraction_job

        return run(request, organization_id, lambda tx: read_extraction_job(tx, job_id))

    @router.get(ORG + "/report-standards")
    def standards(request: Request, organization_id: UUID):
        return run(request, organization_id, lambda tx: reports.list_standards(tx, request.query_params))

    @router.get(ORG + "/report-standards/{standard_id}")
    def standard(request: Request, organization_id: UUID, standard_id: UUID):
        return run(request, organization_id, lambda tx: reports.standard_detail(tx, standard_id))

    @router.post(ORG + "/report-standards")
    def standard_create(request: Request, organization_id: UUID, body: q.StandardSave):
        return run(request, organization_id, lambda tx: reports.save_standard(tx, body), True, 201)

    @router.put(ORG + "/report-standards/{standard_id}")
    def standard_update(request: Request, organization_id: UUID, standard_id: UUID, body: q.StandardSave):
        return run(request, organization_id, lambda tx: reports.save_standard(tx, body, standard_id), True)
