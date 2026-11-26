"""公司级预警资料候选；本地文字层、人工核对与现有规则草稿分离。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from pydantic import Field, model_validator

from . import alert_rule_center as center
from . import alert_rule_documents as documents
from . import koi_manual, media, pond_alerts, species_alerts
from . import models as m
from .repository import digest, fail, items, serializable

READ = "iot.alert_imports.read"
EDIT = "iot.alert_imports.edit"
MAX_CANDIDATES = 100
MAX_ATTEMPTS = 3
ERROR_MESSAGES = {
    "PDF_ENCRYPTED": "资料已加密，请提供可直接读取的PDF。",
    "PDF_PAGE_LIMIT": "资料超过50页，请分为较小的PDF。",
    "PDF_TEXT_LIMIT": "文字量超过50万字符，请分为较小的PDF。",
    "PDF_SEGMENT_LIMIT": "原文片段超过支持数量，请精简资料。",
    "PDF_TEXT_TIMEOUT": "文字层读取超时；原件已保留，可明确重试。",
    "PDF_SOURCE_CHANGED": "原件与上传时摘要不一致，未使用本次结果。",
    "PDF_SOURCE_UNAVAILABLE": "原件当前不可读，请核对上传状态。",
    "PDF_TEXT_EXTRACTOR_UNAVAILABLE": "文字层解析依赖尚未就绪。",
    "PDF_TEXT_PROCESS_LIMIT": "文字层解析达到资源限制，未使用不完整结果。",
    "IMPORT_ATTEMPT_LIMIT": "本资料已达到解析次数上限，请核对原件。",
}


class ImportCreate(m.Command):
    asset_id: UUID
    title: str = Field(min_length=1, max_length=200)


class ImportAction(m.Command):
    expected_version: int = Field(strict=True, ge=1)
    reason: str = Field(min_length=1, max_length=2000)


class CandidateCreate(m.Command):
    segment_ids: list[UUID] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def unique(self):
        if len(set(self.segment_ids)) != len(self.segment_ids):
            raise ValueError("原文片段不能重复")
        return self


class CandidateSave(ImportAction):
    definition: dict
    unresolved: list[str] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def bounded(self):
        from .rule_engine import validate_draft_shape

        validate_draft_shape(self.definition, allow_rule_id=False)
        if len(json.dumps(self.definition, ensure_ascii=False)) > 65_536:
            raise ValueError("候选配置过大")
        if set(self.definition) - {
            "title",
            "condition",
            "severity",
            "sustain_seconds",
            "recovery_seconds",
            "stale_after_seconds",
            "unit_ids",
            "species_ids",
            "standard_ids",
            "time_window",
        }:
            raise ValueError("候选只接受规则字段，来源依据由服务端保存")
        if any(not value.strip() or len(value) > 2000 for value in self.unresolved):
            raise ValueError("待核对项须为1至2000字")
        return self


def require_read(tx):
    tx.membership()
    if not tx.permissions() & {READ, EDIT}:
        tx.require(READ)


def require_edit(tx):
    tx.membership()
    tx.require(EDIT)


def permissions(tx):
    permitted = tx.permissions()
    return {
        "can_read": bool(permitted & {READ, EDIT}),
        "can_edit": EDIT in permitted,
        "can_create_draft": EDIT in permitted and center.permissions(tx)["can_edit"],
    }


def options(tx):
    require_read(tx)
    allowed = tx.permissions()
    baseline_permissions = {
        "can_read_baselines": "iot.alert_baselines.read" in allowed,
        "can_edit_baselines": "iot.alert_baselines.edit" in allowed,
        "can_confirm_baselines": "iot.alert_baselines.confirm" in allowed,
    }
    baselines = center.baselines(tx)["items"] if any(baseline_permissions.values()) else []
    standards = []
    if allowed & {
        center.RULE_READ,
        center.RULE_EDIT,
        center.RULE_ACTIVATE,
        "iot.alerts.read",
        "iot.alerts.standard_configure",
        "iot.alerts.species_configure",
    }:
        _, rows = species_alerts._catalog(tx)
        standards = [
            {
                key: row.get(key)
                for key in ("standard_id", "species_id", "species_name", "stage_name", "version")
            }
            for row in rows
        ]
    return {
        "permissions": permissions(tx),
        "metric_options": koi_manual.company_metric_options(tx, pond_alerts.metric_options()),
        "unit_options": [
            {key: row.get(key) for key in ("unit_id", "station_id", "code", "name", "base_name")}
            for row in center._units(tx)
        ],
        "species_options": [
            {key: row.get(key) for key in ("species_id", "code", "name")}
            for row in species_alerts.options(tx)
        ],
        "standard_options": standards,
        "baseline_permissions": baseline_permissions,
        "baselines": baselines,
    }


def _get(tx, import_id, *, lock=False):
    row = tx.one(
        "SELECT * FROM farm.alert_rule_imports WHERE organization_id=%s AND import_id=%s"
        + (" FOR UPDATE" if lock else ""),
        (tx.org, import_id),
    )
    if not row:
        fail()
    return row


def _candidate(tx, candidate_id, *, lock=False):
    row = tx.one(
        "SELECT * FROM farm.alert_rule_import_candidates WHERE organization_id=%s AND candidate_id=%s"
        + (" FOR UPDATE" if lock else ""),
        (tx.org, candidate_id),
    )
    if not row:
        fail()
    return row


def _public_import(row):
    value = {
        key: row.get(key)
        for key in (
            "import_id",
            "asset_id",
            "asset_sha256",
            "byte_size",
            "title",
            "state",
            "version",
            "extractor_version",
            "page_count",
            "char_count",
            "error_code",
            "created_by",
            "created_at",
            "updated_at",
        )
    }
    value["error_message"] = (
        ERROR_MESSAGES.get(row.get("error_code"), "文字层读取失败，原件已保留。")
        if row.get("error_code")
        else None
    )
    value["can_retry"] = (
        row["state"] not in {"READY", "TEXT_REQUIRED", "RUNNING"} and row.get("attempts", 0) < MAX_ATTEMPTS
    )
    if row["state"] == "RUNNING" and row.get("lease_until") and row["lease_until"] <= datetime.now(UTC):
        value["can_retry"] = row.get("attempts", 0) < MAX_ATTEMPTS
    value["can_cancel"] = row["state"] in {"QUEUED", "RUNNING", "FAILED"}
    return value


def _public_candidate(row, *, summary=False):
    if summary:
        return {
            "candidate_id": row["candidate_id"],
            "version": row["version"],
            "state": row["state"],
            "title": row["definition"].get("title", ""),
            "unresolved_count": len(row["unresolved"]),
            "source_pages": sorted({ref["page_no"] for ref in row["source_refs"]}),
            "rule_id": row.get("rule_id"),
            "rule_version": row.get("rule_version"),
        }
    return {
        key: row.get(key)
        for key in (
            "import_id",
            "candidate_id",
            "version",
            "state",
            "definition",
            "unresolved",
            "source_refs",
            "rule_id",
            "rule_version",
            "updated_by",
            "created_at",
            "updated_at",
        )
    }


def _source(tx, asset_id):
    asset = media.asset_access(tx, asset_id)
    if (
        asset.get("upload_purpose") != "ALERT_RULE_IMPORT"
        or asset["content_type"] != "application/pdf"
        or not asset.get("sha256")
        or not 0 < asset["byte_size"] <= documents.MAX_BYTES
    ):
        fail("VALIDATION_FAILED", "请选择已校验的预警资料PDF原件", 422)
    return asset


def list_imports(tx):
    require_read(tx)
    rows = tx.page(
        "SELECT * FROM farm.alert_rule_imports WHERE organization_id=%s ORDER BY created_at"
        " DESC,import_id DESC",
        (tx.org,),
        id_key="import_id",
    )
    result = items(rows)
    result["items"] = [_public_import(row) for row in rows]
    return {**result, "permissions": permissions(tx), "text_extraction_available": documents.available()}


def create_import(tx, body):
    require_edit(tx)
    asset = _source(tx, body.asset_id)

    def apply():
        now = datetime.now(UTC)
        row = tx.insert(
            "alert_rule_imports",
            {
                "organization_id": tx.org,
                "import_id": uuid4(),
                "asset_id": asset["asset_id"],
                "asset_sha256": asset["sha256"],
                "byte_size": asset["byte_size"],
                "title": body.title,
                "state": "QUEUED",
                "version": 1,
                "created_by": tx.actor,
                "updated_by": tx.actor,
                "created_at": now,
                "updated_at": now,
            },
        )
        return _public_import(row)

    return tx.command("alert-rule-import-create", body, apply)


def get_import(tx, import_id):
    require_read(tx)
    row = _get(tx, import_id)
    candidates = tx.all(
        "SELECT * FROM farm.alert_rule_import_candidates WHERE organization_id=%s AND impor"
        "t_id=%s ORDER BY created_at,candidate_id",
        (tx.org, import_id),
    )
    numbered = tx.all(
        "SELECT DISTINCT page_no FROM farm.alert_rule_import_segments WHERE organization_id"
        "=%s AND import_id=%s ORDER BY page_no",
        (tx.org, import_id),
    )
    return {
        **_public_import(row),
        "permissions": permissions(tx),
        "candidates": [_public_candidate(candidate, summary=True) for candidate in candidates],
        "missing_text_pages": [
            number
            for number in range(1, (row.get("page_count") or 0) + 1)
            if number not in {item["page_no"] for item in numbered}
        ],
    }


def get_page(tx, import_id, page_no):
    require_read(tx)
    row = _get(tx, import_id)
    if type(page_no) is not int or not 1 <= page_no <= (row.get("page_count") or 0):
        fail("VALIDATION_FAILED", "页码不在已提取资料范围", 422)
    return {
        "import_id": import_id,
        "page_no": page_no,
        "page_count": row["page_count"],
        "segments": tx.all(
            "SELECT segment_id,page_no,position,start_offset,end_offset,quote FROM farm.ale"
            "rt_rule_import_segments "
            "WHERE organization_id=%s AND import_id=%s AND page_no=%s ORDER BY position",
            (tx.org, import_id, page_no),
        ),
    }


def get_candidate(tx, candidate_id):
    require_read(tx)
    row = _candidate(tx, candidate_id)
    history = candidate_history(tx, candidate_id)
    return {
        **_public_candidate(row),
        "permissions": permissions(tx),
        "versions": history["items"],
        "versions_has_more": history["has_more"],
        "versions_next_cursor": history["next_cursor"],
    }


def candidate_history(tx, candidate_id):
    require_read(tx)
    _candidate(tx, candidate_id)
    return items(
        tx.page(
            "SELECT candidate_id,version,state,changed_by,changed_at,reason,review_requirem"
            "ent,rule_id,rule_version "
            "FROM farm.alert_rule_import_candidate_versions WHERE organization_id=%s AND ca"
            "ndidate_id=%s ORDER BY version DESC",
            (tx.org, candidate_id),
            id_key="candidate_id",
        )
    )


def candidate_version(tx, candidate_id, version):
    require_read(tx)
    row = _candidate(tx, candidate_id)
    if type(version) is not int or version < 1:
        fail("VALIDATION_FAILED", "候选版本无效", 422)
    value = tx.one(
        "SELECT * FROM farm.alert_rule_import_candidate_versions WHERE organization_id=%s A"
        "ND candidate_id=%s AND version=%s",
        (tx.org, candidate_id, version),
    )
    if not value:
        fail()
    return {**value, "import_id": row["import_id"]}


def _history(tx, row, reason):
    tx.insert(
        "alert_rule_import_candidate_versions",
        {
            "organization_id": tx.org,
            "candidate_id": row["candidate_id"],
            "version": row["version"],
            "state": row["state"],
            "definition": Jsonb(row["definition"]),
            "unresolved": Jsonb(row["unresolved"]),
            "source_refs": Jsonb(row["source_refs"]),
            "rule_id": row.get("rule_id"),
            "rule_version": row.get("rule_version"),
            "changed_by": tx.actor,
            "changed_at": datetime.now(UTC),
            "reason": reason,
            "review_requirement": "NONE",
        },
    )


def create_candidate(tx, import_id, body):
    require_edit(tx)
    _get(tx, import_id)

    def apply():
        row = _get(tx, import_id, lock=True)
        if row["state"] != "READY":
            fail("DEPENDENCY_NOT_READY", "资料文字层尚未就绪", 409)
        count = tx.one(
            "SELECT count(*) AS count FROM farm.alert_rule_import_candidates WHERE organiza"
            "tion_id=%s AND import_id=%s",
            (tx.org, import_id),
        )["count"]
        if count >= MAX_CANDIDATES:
            fail("VALIDATION_FAILED", "每份资料最多100条候选", 422)
        segments = tx.all(
            "SELECT * FROM farm.alert_rule_import_segments WHERE organization_id=%s AND imp"
            "ort_id=%s AND segment_id=ANY(%s::uuid[]) ORDER BY page_no,position",
            (tx.org, import_id, body.segment_ids),
        )
        if {str(item["segment_id"]) for item in segments} != set(map(str, body.segment_ids)):
            fail()
        refs = [
            {key: segment[key] for key in ("segment_id", "page_no", "start_offset", "end_offset", "quote")}
            | {
                "asset_id": str(row["asset_id"]),
                "asset_sha256": row["asset_sha256"],
                "extractor_version": row["extractor_version"],
            }
            for segment in segments
        ]
        now = datetime.now(UTC)
        candidate = tx.insert(
            "alert_rule_import_candidates",
            {
                "organization_id": tx.org,
                "import_id": import_id,
                "candidate_id": uuid4(),
                "version": 1,
                "state": "NEEDS_REVIEW",
                "definition": Jsonb({}),
                "unresolved": Jsonb([]),
                "source_refs": Jsonb(serializable(refs)),
                "updated_by": tx.actor,
                "created_at": now,
                "updated_at": now,
            },
        )
        _history(tx, candidate, "人工选择原文片段")
        return _public_candidate(candidate)

    return tx.command("alert-rule-import-candidate:" + str(import_id), body, apply)


def _mutable(tx, candidate_id, expected_version):
    row = _candidate(tx, candidate_id, lock=True)
    if row["version"] != expected_version:
        fail("VERSION_CONFLICT", "候选已有新版本，请保留输入并重新读取", 409)
    if row["state"] == "DRAFT_CREATED":
        fail("VERSION_CONFLICT", "已生成规则草稿，请在规则库维护或另建候选", 409)
    return row


def update_candidate(tx, candidate_id, body):
    require_edit(tx)
    _candidate(tx, candidate_id)

    def apply():
        _mutable(tx, candidate_id, body.expected_version)
        row = tx.one(
            "UPDATE farm.alert_rule_import_candidates SET definition=%s,unresolved=%s,state"
            "='NEEDS_REVIEW',version=version+1,updated_by=%s,updated_at=now() WHERE organiz"
            "ation_id=%s AND candidate_id=%s RETURNING *",
            (Jsonb(body.definition), Jsonb(body.unresolved), tx.actor, tx.org, candidate_id),
        )
        _history(tx, row, body.reason)
        return _public_candidate(row)

    return tx.command("alert-rule-import-candidate-save:" + str(candidate_id), body, apply)


def skip_candidate(tx, candidate_id, body):
    require_edit(tx)
    _candidate(tx, candidate_id)

    def apply():
        _mutable(tx, candidate_id, body.expected_version)
        row = tx.one(
            "UPDATE farm.alert_rule_import_candidates SET state='SKIPPED',version=version+1"
            ",updated_by=%s,updated_at=now() WHERE organization_id=%s AND candidate_id=%s R"
            "ETURNING *",
            (tx.actor, tx.org, candidate_id),
        )
        _history(tx, row, body.reason)
        return _public_candidate(row)

    return tx.command("alert-rule-import-candidate-skip:" + str(candidate_id), body, apply)


def create_draft(tx, candidate_id, body):
    require_edit(tx)
    center.require(tx, center.RULE_EDIT)
    _candidate(tx, candidate_id)

    def apply():
        row = _mutable(tx, candidate_id, body.expected_version)
        if row["state"] != "NEEDS_REVIEW" or row["unresolved"]:
            fail("DEPENDENCY_NOT_READY", "请先逐项核对候选，解决待核对项后再生成草稿", 409)
        saved = center.save_import_draft(
            tx, row["definition"], body.reason, client_command_id=body.client_command_id
        )
        updated = tx.one(
            "UPDATE farm.alert_rule_import_candidates SET state='DRAFT_CREATED',version=ver"
            "sion+1,rule_id=%s,rule_version=%s,updated_by=%s,updated_at=now() WHERE organiz"
            "ation_id=%s AND candidate_id=%s RETURNING *",
            (saved["rule_id"], saved["version"], tx.actor, tx.org, candidate_id),
        )
        _history(tx, updated, body.reason)
        tx.insert(
            "alert_rule_source_references",
            {
                "organization_id": tx.org,
                "rule_id": saved["rule_id"],
                "rule_version": saved["version"],
                "candidate_id": candidate_id,
                "candidate_version": updated["version"],
                "source_refs": Jsonb(row["source_refs"]),
                "rule_definition_hash": digest(saved["draft_definition"]),
                "derived_from_rule_version": saved["version"],
            },
        )
        return {
            **saved,
            "import_id": row["import_id"],
            "candidate_id": candidate_id,
            "candidate_version": updated["version"],
        }

    return tx.command("alert-rule-import-create-draft:" + str(candidate_id), body, apply)


def queue_extract(tx, import_id, body):
    require_edit(tx)
    _get(tx, import_id)

    def apply():
        row = _get(tx, import_id, lock=True)
        if row["version"] != body.expected_version:
            fail("VERSION_CONFLICT", "资料任务已有新版本，请重新读取", 409)
        if row["state"] in {"READY", "TEXT_REQUIRED"}:
            fail("VERSION_CONFLICT", "已完成的文字层保持冻结，请另建资料任务", 409)
        if row["state"] == "RUNNING" and row.get("lease_until") and row["lease_until"] > datetime.now(UTC):
            fail("VERSION_CONFLICT", "任务正在读取，请等待当前结果", 409)
        if row.get("attempts", 0) >= MAX_ATTEMPTS:
            fail("DEPENDENCY_NOT_READY", ERROR_MESSAGES["IMPORT_ATTEMPT_LIMIT"], 409)
        row = tx.one(
            "UPDATE farm.alert_rule_imports SET state='QUEUED',finished_at=NULL,version=ver"
            "sion+1,error_code=NULL,lease_token=NULL,lease_until=NULL,updated_by=%s,updated"
            "_at=now() WHERE organization_id=%s AND import_id=%s RETURNING *",
            (tx.actor, tx.org, import_id),
        )
        return _public_import(row)

    return tx.command("alert-rule-import-extract:" + str(import_id), body, apply)


def cancel(tx, import_id, body):
    require_edit(tx)
    _get(tx, import_id)

    def apply():
        row = _get(tx, import_id, lock=True)
        if row["version"] != body.expected_version:
            fail("VERSION_CONFLICT", "资料任务已有新版本，请重新读取", 409)
        if row["state"] in {"READY", "TEXT_REQUIRED"}:
            fail("VERSION_CONFLICT", "文字层读取结果已冻结，取消不能删除原件或候选", 409)
        row = tx.one(
            "UPDATE farm.alert_rule_imports SET state='CANCELLED',finished_at=now(),version"
            "=version+1,lease_token=NULL,lease_until=NULL,updated_by=%s,updated_at=now() WH"
            "ERE organization_id=%s AND import_id=%s RETURNING *",
            (tx.actor, tx.org, import_id),
        )
        return _public_import(row)

    return tx.command("alert-rule-import-cancel:" + str(import_id), body, apply)


def _claim(tx, import_id):
    require_edit(tx)
    row = _get(tx, import_id, lock=True)
    if row["state"] not in {"QUEUED", "RUNNING"}:
        return None
    if row["state"] == "RUNNING" and row.get("lease_until") and row["lease_until"] > datetime.now(UTC):
        return None
    if row.get("attempts", 0) >= MAX_ATTEMPTS:
        tx.execute(
            "UPDATE farm.alert_rule_imports SET state='FAILED',finished_at=now(),error_code"
            "='IMPORT_ATTEMPT_LIMIT',version=version+1,lease_token=NULL,lease_until=NULL,up"
            "dated_by=%s,updated_at=now() WHERE organization_id=%s AND import_id=%s",
            (tx.actor, tx.org, import_id),
        )
        return None
    asset = _source(tx, row["asset_id"])
    if asset["sha256"] != row["asset_sha256"] or asset["byte_size"] != row["byte_size"]:
        fail("DEPENDENCY_NOT_READY", ERROR_MESSAGES["PDF_SOURCE_CHANGED"], 409)
    return tx.one(
        "UPDATE farm.alert_rule_imports SET state='RUNNING',finished_at=NULL,version=versio"
        "n+1,attempts=attempts+1,lease_token=%s,lease_until=%s,error_code=NULL,updated_by=%"
        "s,updated_at=now() WHERE organization_id=%s AND import_id=%s RETURNING *",
        (uuid4(), datetime.now(UTC) + timedelta(seconds=60), tx.actor, tx.org, import_id),
    )


def _validated_pages(result):
    if (
        not isinstance(result, dict)
        or not isinstance(result.get("extractor_version"), str)
        or not isinstance(result.get("pages"), list)
    ):
        raise documents.DocumentError("PDF_TEXT_RESULT_INVALID")
    pages = result["pages"]
    if not 1 <= len(pages) <= documents.MAX_PAGES:
        raise documents.DocumentError("PDF_PAGE_LIMIT")
    total, count = 0, 0
    for number, page in enumerate(pages, 1):
        if (
            not isinstance(page, dict)
            or type(page.get("page_no")) is not int
            or page["page_no"] != number
            or not isinstance(page.get("text"), str)
            or not isinstance(page.get("segments"), list)
        ):
            raise documents.DocumentError("PDF_TEXT_RESULT_INVALID")
        total += len(page["text"])
        last_end = 0
        for position, segment in enumerate(page["segments"]):
            if not isinstance(segment, dict):
                raise documents.DocumentError("PDF_TEXT_RESULT_INVALID")
            start, end = segment.get("start_offset"), segment.get("end_offset")
            if (
                type(start) is not int
                or type(end) is not int
                or not last_end <= start < end <= len(page["text"])
                or end - start > documents.MAX_SEGMENT_CHARACTERS
                or segment.get("quote") != page["text"][start:end]
                or segment.get("position") != position
            ):
                raise documents.DocumentError("PDF_TEXT_RESULT_INVALID")
            last_end = end
            count += 1
    if total > documents.MAX_CHARACTERS or count > documents.MAX_SEGMENTS:
        raise documents.DocumentError("PDF_TEXT_LIMIT")
    return pages, total, count


def _finish(tx, job, result=None, error_code=None):
    require_edit(tx)
    row = _get(tx, job["import_id"], lock=True)
    if (
        row["state"] != "RUNNING"
        or str(row.get("lease_token")) != str(job["lease_token"])
        or not row.get("lease_until")
        or row["lease_until"] <= datetime.now(UTC)
    ):
        return None
    asset = _source(tx, row["asset_id"])
    if (asset["sha256"], asset["byte_size"]) != (row["asset_sha256"], row["byte_size"]):
        error_code = "PDF_SOURCE_CHANGED"
    if error_code:
        return tx.one(
            "UPDATE farm.alert_rule_imports SET state='FAILED',finished_at=now(),error_code"
            "=%s,version=version+1,lease_token=NULL,lease_until=NULL,updated_by=%s,updated_"
            "at=now() WHERE organization_id=%s AND import_id=%s RETURNING *",
            (error_code, tx.actor, tx.org, row["import_id"]),
        )
    pages, total, count = _validated_pages(result)
    for page in pages:
        for segment in page["segments"]:
            tx.insert(
                "alert_rule_import_segments",
                {
                    "organization_id": tx.org,
                    "import_id": row["import_id"],
                    "segment_id": uuid4(),
                    "page_no": page["page_no"],
                    **{key: segment[key] for key in ("position", "start_offset", "end_offset", "quote")},
                },
            )
    return tx.one(
        "UPDATE farm.alert_rule_imports SET state=%s,finished_at=now(),extractor_version=%s"
        ",page_count=%s,char_count=%s,error_code=NULL,version=version+1,lease_token=NULL,le"
        "ase_until=NULL,updated_by=%s,updated_at=now() WHERE organization_id=%s AND import_"
        "id=%s RETURNING *",
        (
            "READY" if count else "TEXT_REQUIRED",
            result["extractor_version"],
            len(pages),
            total,
            tx.actor,
            tx.org,
            row["import_id"],
        ),
    )


def execute_import(service, actor, organization_id, import_id):
    """仅显式请求触发；租约持久化，进程中断后可由有权人员继续本地解析。"""
    job = service.run(actor, organization_id, lambda tx: _claim(tx, import_id))
    if not job:
        return None
    try:
        result = documents.extract_document(
            service.private_storage_root / str(UUID(str(job["asset_id"]))),
            job["asset_sha256"],
            job["byte_size"],
        )
        _validated_pages(result)
        return service.run(actor, organization_id, lambda tx: _finish(tx, job, result))
    except documents.DocumentError as caught:
        error_code = caught.code
        return service.run(actor, organization_id, lambda tx: _finish(tx, job, error_code=error_code))
