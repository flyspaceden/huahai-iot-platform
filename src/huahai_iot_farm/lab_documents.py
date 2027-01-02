"""多样本版本与本地提取任务；I/O、模型、HTTP 和进程由调用方负责。"""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import date, timedelta
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from psycopg.types.json import Jsonb

from .lab_models import EDITABLE_PATHS, SAMPLE_FIELDS, ExtractionMatch, LabSaveV2, SourceEvidence
from .quality_report_models import LabResult, LabSample
from .repository import FarmError, fail, serializable
from .soil_nutrients import FIELD_SAMPLE_DATE_MESSAGE, requires_field_sample_date

DEFAULT_PROFILE = "LAB_DOCUMENT_EVIDENCE_V2"
LOCAL_CANDIDATE_PROFILE = "LAB_LOCAL_REEXTRACT_V1"
MAX_RESULT_BYTES = 1_048_576
MAX_VERSION_BYTES = 20_000_000
LEASE_SECONDS = 300
MAX_ATTEMPTS = 5
PREFLIGHT_RETRY_SECONDS = 30
WAIT_WARNING_AFTER = timedelta(minutes=5)


def _reports():
    from . import quality_reports

    return quality_reports


def _json(value, *, maximum=MAX_RESULT_BYTES):
    try:
        raw = json.dumps(serializable(value), ensure_ascii=False, allow_nan=False)
    except (ValueError, TypeError, OverflowError, RecursionError):
        fail("VALIDATION_FAILED", "提取结果不是允许的有限结构化资料", 422)
    if len(raw.encode()) > maximum:
        fail("VALIDATION_FAILED", "提取结果超过允许大小，不能静默截断", 422)
    return json.loads(raw)


def _ids(values):
    return sorted(set(map(str, values)))


def _write_units(tx, values):
    _reports().unit_scope(tx, values)


def guard_field_sample_dates(tx, samples):
    """正式保存（直接引用）前：关联地块且有氮磷钾结果的样本，采样日期、采样时刻、报告日期至少填一个。

    单元类型一律从数据库读，不用前端传来的值；塘口、批次样本不受影响。
    """
    unit_ids = _ids(row["unit_id"] for row in samples if row.get("unit_id"))
    if not unit_ids:
        return
    types = {
        str(row["unit_id"]): row["unit_type"]
        for row in tx.all(
            "/*lab_v2:field_sample_date*/ SELECT unit_id,unit_type FROM farm.production_units "
            "WHERE organization_id=%s AND unit_id=ANY(%s)",
            (tx.org, [UUID(value) for value in unit_ids]),
        )
    }
    for row in samples:
        unit_type = types.get(str(row["unit_id"])) if row.get("unit_id") else None
        if requires_field_sample_date(unit_type, row.get("sample"), row.get("results")):
            fail("VALIDATION_FAILED", FIELD_SAMPLE_DATE_MESSAGE, 422)


def _write_scope(tx, scope_level, station_ids, unit_ids):
    """资料归属写权限：公司级仅公司负责人；基地级逐个基地校验；塘级沿用塘写权限。"""
    if scope_level == "COMPANY":
        if not tx.is_company_permission_owner():
            fail("SCOPE_FORBIDDEN", "只有公司负责人可以保存公司级资料", 403)
        return
    if scope_level == "STATION":
        if not station_ids:
            fail("DEPENDENCY_NOT_READY", "资料尚无明确的基地范围", 409)
        for identity in _ids(station_ids):
            tx.resource("station", identity)
        return
    _write_units(tx, unit_ids)


def _row_scope(document):
    return (
        document.get("scope_level") or "UNIT",
        _ids(document.get("station_ids") or []),
        _ids(document.get("unit_ids") or []),
    )


def _payload_scope(payload):
    return (
        payload.get("scope_level") or "UNIT",
        _ids(payload.get("station_ids") or []),
        _ids(payload.get("unit_ids") or []),
    )


def _scope_dict(scope):
    return {"scope_level": scope[0], "station_ids": scope[1], "unit_ids": scope[2]}


def _can_write(tx, values):
    try:
        _write_units(tx, values)
        return True
    except FarmError as error:
        if error.status in {403, 404} or error.code == "DEPENDENCY_NOT_READY":
            return False
        raise


def _read_units(tx, values):
    _reports().require_any(tx, {"lab.read", "lab.edit"})
    for identity in _ids(values):
        try:
            _reports().unit_scope(tx, [identity], read=True)
            return
        except FarmError as error:
            if error.status not in {403, 404}:
                raise
    fail()


def _read_document(tx, document):
    """资料读取按三层归属：塘级沿用任一关联塘共享读；公司 / 基地级按 lab_visibility_sql。"""
    if (document.get("scope_level") or "UNIT") == "UNIT":
        _read_units(tx, document["unit_ids"])
        return
    _reports().require_any(tx, {"lab.read", "lab.edit"})
    if not _reports().lab_document_visible(tx, document["document_id"]):
        fail()


def _can_write_scope(tx, scope):
    try:
        _write_scope(tx, *scope)
        return True
    except FarmError as error:
        if error.status in {403, 404} or error.code == "DEPENDENCY_NOT_READY":
            return False
        raise


def _document(tx, identity, *, lock=False):
    row = tx.one(
        "/*lab_v2:document*/ SELECT * FROM farm.lab_documents WHERE organization_id=%s "
        "AND document_id=%s" + (" FOR UPDATE" if lock else ""),
        (tx.org, identity),
    )
    if not row:
        fail()
    return row


def _version(tx, identity, version):
    row = tx.one(
        "/*lab_v2:version*/ SELECT * FROM farm.lab_document_versions "
        "WHERE organization_id=%s AND document_id=%s AND version=%s",
        (tx.org, identity, version),
    )
    if not row:
        fail()
    return row


def _registry(tx, identity, *, lock=False):
    return {
        str(row["sample_id"]): row
        for row in tx.all(
            "/*lab_v2:registry*/ SELECT * FROM farm.lab_document_samples "
            "WHERE organization_id=%s AND document_id=%s ORDER BY sample_id"
            + (" FOR UPDATE" if lock else ""),
            (tx.org, identity),
        )
    }


def _asset(tx, identity, *, current_asset=None, lock=False):
    asset = tx.one(
        "/*lab_v2:asset*/ SELECT * FROM farm.media_assets WHERE organization_id=%s AND asset_id=%s "
        "AND upload_state='VERIFIED' AND upload_purpose='LAB_REPORT'" + (" FOR UPDATE" if lock else ""),
        (tx.org, identity),
    )
    if not asset:
        fail("DEPENDENCY_NOT_READY", "检测原件尚未完成校验", 409)
    if str(identity) != str(current_asset or ""):
        _reports().authorize_asset(tx, asset)
    return asset


def _seal(asset, value):
    if value is None:
        fail("DEPENDENCY_NOT_READY", "原件安全证据尚未就绪，不能发布检测资料", 409)
    try:
        seal = value if isinstance(value, SourceEvidence) else SourceEvidence.model_validate(value)
    except ValueError:
        fail("VALIDATION_FAILED", "服务器安全证据格式不完整", 422)
    if (
        str(seal.asset_id) != str(asset["asset_id"])
        or seal.source_sha256 != asset["sha256"]
        or seal.byte_size != asset["byte_size"]
        or seal.content_type != asset["content_type"]
    ):
        fail("VERSION_CONFLICT", "原件与服务器安全证据不一致，请重新核对原件", 409)
    return seal.model_dump(mode="json")


def legacy_sample_id(document_id):
    return uuid5(NAMESPACE_URL, "huahai-lab-sample:" + str(document_id))


def _legacy_generation(document_id, asset_id):
    return uuid5(NAMESPACE_URL, f"huahai-lab-source:{document_id}:{asset_id}")


def _known(value):
    return value is not None and value != "" and value != [] and value != {}


def project_legacy(document_id, payload, *, protected_paths=()):
    """只读惰性投影，不回填或改写旧版本。"""
    if payload.get("schema_version") == 2:
        return deepcopy(payload)
    units = payload.get("unit_ids") or ([payload["unit_id"]] if payload.get("unit_id") else [])
    if not units:
        fail("DEPENDENCY_NOT_READY", "旧资料缺少明确关联范围，不能猜测样本归属", 409)
    fields = LabSample.model_validate(payload.get("sample") or {}).model_dump(mode="json")
    results = [LabResult.model_validate(row).model_dump(mode="json") for row in payload.get("results", [])]
    protected = set(protected_paths) | {"sample." + key for key, value in fields.items() if _known(value)}
    if results:
        protected.add("results")
    generation = str(_legacy_generation(document_id, payload["asset_id"]))
    sample = {
        "sample_id": str(legacy_sample_id(document_id)),
        "sample_version": 1,
        "source_generation": generation,
        "unit_id": payload.get("unit_id"),
        "batch_id": payload.get("batch_id"),
        "unit_ids": _ids(units),
        "sample": fields,
        "results": results,
        "protected_paths": sorted(protected),
        "field_sources": {
            path: {"origin": "MANUAL", "source_generation": generation} for path in sorted(protected)
        },
    }
    metadata = {
        key: deepcopy(value)
        for key, value in payload.items()
        if key not in {"unit_id", "batch_id", "sample", "results"}
    }
    return {
        **metadata,
        "schema_version": 2,
        "document_id": str(document_id),
        "unit_ids": _ids(units),
        "samples": [sample],
        "source": {"generation": generation, "asset_id": str(payload["asset_id"])},
    }


def _legacy_protection(tx, document_id, asset_id):
    # 同一原件历次人工值曾非空后被清空，仍须保护。没有历史值的初始未知不锁死。
    expressions = [
        f"coalesce(bool_or(nullif(payload->'sample'->>'{key}','') IS NOT NULL),false) AS {key}"
        for key in SAMPLE_FIELDS
    ]
    expressions.append(
        "coalesce(bool_or(CASE WHEN jsonb_typeof(payload->'results')='array' "
        "THEN jsonb_array_length(payload->'results')>0 ELSE false END),false) AS results"
    )
    row = (
        tx.one(
            "/*lab_v2:legacy_protection*/ SELECT "
            + ",".join(expressions)
            + " FROM farm.lab_document_versions WHERE organization_id=%s AND document_id=%s "
            "AND asset_id=%s AND payload->>'schema_version' IS NULL",
            (tx.org, document_id, asset_id),
        )
        or {}
    )
    return {"sample." + key for key in SAMPLE_FIELDS if row.get(key)} | (
        {"results"} if row.get("results") else set()
    )


def _current_payload(tx, document):
    row = _version(tx, document["document_id"], document["current_version"])
    value = row["payload"]
    if value.get("schema_version") != 2:
        value = project_legacy(
            document["document_id"],
            value,
            protected_paths=_legacy_protection(
                tx,
                document["document_id"],
                row["asset_id"],
            ),
        )
        # 旧 V1 不写配置字段；仅保留原有默认队列桥接，不注册多处理版本。
        value["source"]["extractor_profile"] = DEFAULT_PROFILE
    result = deepcopy(value)
    result.update(document_id=str(document["document_id"]), version=row["version"])
    return result


def _get_path(sample, path):
    return sample["results"] if path == "results" else sample["sample"].get(path.split(".")[1])


def _set_path(sample, path, value):
    try:
        if path == "results":
            sample["results"] = [LabResult.model_validate(row).model_dump(mode="json") for row in value]
        else:
            fields = dict(sample["sample"])
            fields[path.split(".")[1]] = value
            sample["sample"] = LabSample.model_validate(fields).model_dump(mode="json")
    except (ValueError, TypeError):
        fail("VALIDATION_FAILED", "提取内容不符合样本字段格式", 422)


def _match(value):
    try:
        return value if isinstance(value, ExtractionMatch) else ExtractionMatch.model_validate(value)
    except ValueError:
        fail("VALIDATION_FAILED", "提取样本字段或原文依据不完整", 422)


def _input_sample(row):
    return {
        "unit_id": str(row.unit_id) if row.unit_id else None,
        "batch_id": str(row.batch_id) if row.batch_id else None,
        "sample": row.sample.model_dump(mode="json"),
        "results": [item.model_dump(mode="json") for item in row.results],
    }


def _target(tx, incoming, old=None):
    same = old and old.get("unit_id") == incoming["unit_id"] and old.get("batch_id") == incoming["batch_id"]
    if same:
        units = old["unit_ids"]
    elif incoming["unit_id"]:
        units = [incoming["unit_id"]]
    else:
        units = _reports().batch_units(tx, UUID(incoming["batch_id"]))[1]
    _write_units(tx, units)
    return _ids(units)


def _editable_equal(old, new):
    return all(old.get(key) == new.get(key) for key in ("unit_id", "batch_id", "sample", "results"))


def _apply_match(sample, match, source, profile, page_count):
    match = _match(match)
    if str(match.sample_id) != sample["sample_id"]:
        fail("VALIDATION_FAILED", "提取结果与样本标识不一致", 422)
    for path, value in match.fields.items():
        refs = match.evidence[path]
        if any(ref.page_no > page_count for ref in refs):
            fail("VALIDATION_FAILED", "提取证据超出原件真实页数", 422)
        if path in sample["protected_paths"] or not _known(value):
            continue
        _set_path(sample, path, value)
        if path == "results" and any(
            row.get("page") is not None
            and (row["page"] > page_count or row["page"] not in {ref.page_no for ref in refs})
            for row in sample["results"]
        ):
            fail("VALIDATION_FAILED", "自动检测项目页码不属于原件证据页，不能使用印刷页脚猜定位", 422)
        sample["field_sources"][path] = {
            "origin": "AUTO",
            "source_generation": source["generation"],
            "source_sha256": source["sha256"],
            "asset_id": source["asset_id"],
            "profile": profile,
            "evidence": [ref.model_dump(mode="json") for ref in refs],
        }
    return sample


def _candidate(tx, document_id, generation, candidate_id, source, local_proof):
    if (not isinstance(local_proof, dict) or local_proof.get("asset_id") != source["asset_id"]
            or local_proof.get("source_sha256") != source["sha256"]
            or not isinstance(local_proof.get("candidates"), list)):
        fail("DEPENDENCY_NOT_READY", "原文候选暂无法从原件核对，请按原件手工填写", 409)
    local = [row for row in local_proof["candidates"]
             if isinstance(row, dict) and row.get("candidate_id") == candidate_id]
    if len(local) != 1:
        fail("DEPENDENCY_NOT_READY", "原文候选暂无法从原件核对，请按原件手工填写", 409)
    document = _document(tx, document_id)
    current_profile = _current_payload(tx, document)["source"].get("extractor_profile")
    job = tx.one(
        "/*lab_v2:candidate_job*/ SELECT * FROM farm.lab_extraction_jobs WHERE organization_id=%s "
        "AND document_id=%s AND source_generation=%s AND extractor_profile=%s "
        "AND source_asset_id=%s AND source_sha256=%s AND status<>'STALE' LIMIT 1",
        (tx.org, document_id, generation, current_profile, source["asset_id"], source["sha256"]),
    )
    if not job:
        fail("VERSION_CONFLICT", "提取条目已不属于当前原件或提取配置，请重新读取", 409)
    _current_source(tx, document, job)
    return local[0]


def _compose(tx, body_row, old, source, *, replaced, document_id, profile, page_count, local_proof=None):
    incoming = _input_sample(body_row)
    units = _target(tx, incoming, old)
    value = {
        "sample_id": str(body_row.sample_id),
        "sample_version": (old or {}).get("sample_version", 0) + 1,
        "source_generation": source["generation"],
        **incoming,
        "unit_ids": units,
        "protected_paths": [],
        "field_sources": {},
    }
    baseline = deepcopy(old) if old and not replaced else None
    candidate_paths = set()
    if body_row.candidate_id:
        candidate = _candidate(
            tx, document_id, UUID(source["generation"]), body_row.candidate_id, source, local_proof
        )
        auto = {**deepcopy(value), "sample": LabSample().model_dump(mode="json"), "results": []}
        _apply_match(
            auto,
            {
                "sample_id": body_row.sample_id,
                "fields": candidate["fields"],
                "evidence": candidate["evidence"],
            },
            source,
            (local_proof or {}).get("field_profile", LOCAL_CANDIDATE_PROFILE),
            page_count,
        )
        baseline = auto
        candidate_paths = set(candidate["fields"]) & set(auto["field_sources"])
        if old and not replaced:
            for path in EDITABLE_PATHS:
                if path in candidate_paths:
                    continue
                if path == "results":
                    auto["results"] = deepcopy(old["results"])
                else:
                    auto["sample"][path.split(".")[1]] = deepcopy(_get_path(old, path))
                if path in old["field_sources"]:
                    auto["field_sources"][path] = deepcopy(old["field_sources"][path])
    if replaced:
        value["sample"] = LabSample().model_dump(mode="json")
        value["results"] = []
        protected = set(body_row.dirty_paths)
        if baseline:
            value = {
                **baseline,
                "sample_version": value["sample_version"],
                **{key: value[key] for key in ("unit_id", "batch_id", "unit_ids")},
            }
    else:
        touched = set(body_row.dirty_paths)
        protected = set((old or {}).get("protected_paths", [])) | touched
        for path in EDITABLE_PATHS:
            requested = _get_path(incoming, path)
            if (path in candidate_paths and path not in touched
                    and requested == _get_path(baseline, path)):
                if path in (old or {}).get("protected_paths", []):
                    _set_path(incoming, path, _get_path(old, path))
                continue
            if (
                old
                and requested != _get_path(old, path)
                or not old
                and _known(requested)
                and (not baseline or requested != _get_path(baseline, path))
            ):
                protected.add(path)
                touched.add(path)
        if baseline:
            value["field_sources"] = deepcopy(baseline["field_sources"])
            for path in EDITABLE_PATHS:
                if path not in protected:
                    _set_path(value, path, _get_path(baseline, path))
        for path in (old or {}).get("protected_paths", []):
            if path not in touched:
                if path in old["field_sources"]:
                    value["field_sources"][path] = deepcopy(old["field_sources"][path])
                else:
                    value["field_sources"].pop(path, None)
    for path in protected:
        _set_path(value, path, _get_path(incoming, path))
        if replaced or path in touched or path not in value["field_sources"]:
            value["field_sources"][path] = {
                "origin": "MANUAL",
                "actor_id": str(tx.actor),
                "source_generation": source["generation"],
            }
    value["protected_paths"] = sorted(protected)
    return value


def _persist(tx, document, payload, changed, removed):
    identity, version = UUID(payload["document_id"]), payload["version"]
    units = [UUID(value) for value in payload["unit_ids"]]
    category = payload.get("category") or "LAB_REPORT"
    scope_level = payload.get("scope_level") or "UNIT"
    stations = [UUID(value) for value in payload.get("station_ids") or []]
    valid_until = date.fromisoformat(payload["valid_until"]) if payload.get("valid_until") else None
    if document:
        row = tx.one(
            "/*lab_v2:advance*/ UPDATE farm.lab_documents SET model_version=2,unit_id=NULL,batch_id=NULL,"
            "unit_ids=%s,title=%s,current_version=%s,status=%s,category=%s,scope_level=%s,"
            "station_ids=%s,valid_until=%s,updated_at=clock_timestamp() "
            "WHERE organization_id=%s AND document_id=%s AND current_version=%s RETURNING document_id",
            (
                units,
                payload["title"],
                version,
                payload["status"],
                category,
                scope_level,
                stations,
                valid_until,
                tx.org,
                identity,
                document["current_version"],
            ),
        )
        if not row:
            fail("VERSION_CONFLICT", "机构资料已有新版本，请保留原输入", 409)
    else:
        tx.insert(
            "lab_documents",
            {
                "organization_id": tx.org,
                "document_id": identity,
                "model_version": 2,
                "unit_id": None,
                "batch_id": None,
                "unit_ids": units,
                "title": payload["title"],
                "current_version": version,
                "status": payload["status"],
                "category": category,
                "scope_level": scope_level,
                "station_ids": stations,
                "valid_until": valid_until,
                "created_by": tx.actor,
            },
        )
    tx.insert(
        "lab_document_versions",
        {
            "organization_id": tx.org,
            "document_id": identity,
            "version": version,
            "asset_id": UUID(payload["asset_id"]),
            "payload": Jsonb(_json(payload, maximum=MAX_VERSION_BYTES)),
            "created_by": tx.actor,
        },
    )
    for sample in changed:
        old = tx.one(
            "/*lab_v2:sample*/ SELECT * FROM farm.lab_document_samples WHERE organization_id=%s "
            "AND document_id=%s AND sample_id=%s",
            (tx.org, identity, UUID(sample["sample_id"])),
        )
        values = {
            "organization_id": tx.org,
            "document_id": identity,
            "sample_id": UUID(sample["sample_id"]),
            "sample_version": sample["sample_version"],
            "unit_id": UUID(str(sample["unit_id"])) if sample["unit_id"] else None,
            "batch_id": UUID(str(sample["batch_id"])) if sample["batch_id"] else None,
            "unit_ids": [UUID(x) for x in sample["unit_ids"]],
            "active": True,
            "payload": Jsonb(_json(sample, maximum=MAX_VERSION_BYTES)),
            "last_change_version": version,
        }
        if old:
            tx.execute(
                "/*lab_v2:update_sample*/ UPDATE farm.lab_document_samples SET sample_version=%s,"
                "unit_id=%s,batch_id=%s,unit_ids=%s,active=true,payload=%s,last_change_version=%s "
                "WHERE organization_id=%s AND document_id=%s AND sample_id=%s",
                (
                    values["sample_version"],
                    values["unit_id"],
                    values["batch_id"],
                    values["unit_ids"],
                    values["payload"],
                    version,
                    tx.org,
                    identity,
                    values["sample_id"],
                ),
            )
        else:
            tx.insert("lab_document_samples", values)
    for sample_id in removed:
        tx.execute(
            "/*lab_v2:remove_sample*/ UPDATE farm.lab_document_samples SET active=false,"
            "sample_version=sample_version+1,last_change_version=%s WHERE organization_id=%s "
            "AND document_id=%s AND sample_id=%s",
            (version, tx.org, identity, UUID(sample_id)),
        )


def save_v2(
    tx, body: LabSaveV2, document_id=None, *, source_evidence=None, extractor_profile=DEFAULT_PROFILE,
    local_candidate_proof=None,
):
    tx.require("lab.edit")

    def apply():
        document = _document(tx, document_id, lock=True) if document_id else None
        if (document["current_version"] if document else 0) != body.expected_version:
            fail("VERSION_CONFLICT", "机构资料已有新版本，请保留输入后核对", 409)
        identity = document_id or uuid4()
        old = _current_payload(tx, document) if document else None
        old_samples = {row["sample_id"]: row for row in (old or {}).get("samples", [])}
        registry = _registry(tx, identity, lock=True) if document else {}
        current_asset = (old or {}).get("asset_id")
        asset = _asset(tx, body.asset_id, current_asset=current_asset, lock=True)
        proof = _seal(asset, source_evidence or _existing_evidence(tx, identity, asset["asset_id"]))
        replaced = bool(old and str(body.asset_id) != str(current_asset))
        generation = str(uuid4()) if not old or replaced else old["source"]["generation"]
        source = {
            "generation": generation,
            "asset_id": str(body.asset_id),
            "sha256": asset["sha256"],
            "byte_size": asset["byte_size"],
            "content_type": asset["content_type"],
            "extractor_profile": extractor_profile,
            "evidence_sha256": proof["evidence_sha256"],
            "page_count": proof["page_count"],
            "evidence_state": proof["state"],
        }
        upgrade = bool(document and document.get("model_version", 1) == 1)
        old_category = (document.get("category") or "LAB_REPORT") if document else None
        old_scope = _row_scope(document) if document else None
        if body.category != "LAB_REPORT":
            # 资质证照/其他资料：只存原件与归属，不写样本、不建识别任务、不写外发受理。
            return _save_without_samples(
                tx, body, document, identity, old, registry, source, old_scope,
                replaced=replaced, upgrade=upgrade,
            )
        if old_category not in {None, "LAB_REPORT"}:
            # 由资质/其他改回检测报告：原归属范围同样须有写权限。
            _write_scope(tx, *old_scope)
        global_change = (
            not old
            or replaced
            or upgrade
            or old["source"].get("extractor_profile") != extractor_profile
            or any(getattr(body, field) != old.get(field) for field in ("title", "filename", "status"))
            or old_category != "LAB_REPORT"
        )
        supplied = {str(row.sample_id) for row in body.samples}
        removed = sorted(set(old_samples) - supplied)
        changed, final, old_units, new_units = [], [], [], []
        for row in body.samples:
            key, incoming = str(row.sample_id), _input_sample(row)
            previous = old_samples.get(key) or (registry.get(key) or {}).get("payload")
            if previous and not old_samples.get(key) and key in registry:
                previous = {**deepcopy(previous), "sample_version": registry[key]["sample_version"]}
            differs = (
                not old_samples.get(key)
                or replaced
                or upgrade
                or not _editable_equal(previous, incoming)
                or bool(row.dirty_paths)
                or bool(row.candidate_id)
            )
            if not differs:
                final.append(deepcopy(previous))
                continue
            if previous:
                _write_units(tx, previous["unit_ids"])
                old_units.extend(previous["unit_ids"])
            row_replaced = replaced or bool(previous and previous.get("source_generation") != generation)
            value = _compose(
                tx,
                row,
                previous,
                source,
                replaced=row_replaced,
                document_id=identity,
                profile=extractor_profile,
                page_count=proof["page_count"],
                local_proof=local_candidate_proof,
            )
            new_units.extend(value["unit_ids"])
            final.append(value)
            changed.append(value)
        for key in removed:
            _write_units(tx, old_samples[key]["unit_ids"])
            old_units.extend(old_samples[key]["unit_ids"])
        unit_ids = _ids(value for row in final for value in row["unit_ids"])
        if global_change:
            _write_units(tx, _ids([*((old or {}).get("unit_ids", [])), *unit_ids]))
        if not global_change and not changed and not removed:
            fail("VALIDATION_FAILED", "资料没有修改，无需再次保存", 422)
        if body.status == "ACTIVE":
            # 直接引用（报告会取用）才检查；停用的资料可以先存。
            # 本次新改的样本必查；新建或由停用改为直接引用时，整份资料的样本都查。
            # 未改动的旧样本不追溯。
            activated = not old or old.get("status") != "ACTIVE"
            guard_field_sample_dates(tx, final if activated else changed)
        if upgrade:
            for sample in old["samples"]:
                tx.insert(
                    "lab_document_samples",
                    {
                        "organization_id": tx.org,
                        "document_id": identity,
                        "sample_id": UUID(sample["sample_id"]),
                        "sample_version": sample["sample_version"],
                        "unit_id": UUID(str(sample["unit_id"])) if sample["unit_id"] else None,
                        "batch_id": UUID(str(sample["batch_id"])) if sample["batch_id"] else None,
                        "unit_ids": [UUID(x) for x in sample["unit_ids"]],
                        "active": True,
                        "payload": Jsonb(_json(sample, maximum=MAX_VERSION_BYTES)),
                        "last_change_version": document["current_version"],
                    },
                )
        version = body.expected_version + 1
        payload = {
            "schema_version": 2,
            "document_id": str(identity),
            "version": version,
            "previous_version": body.expected_version or None,
            "asset_id": str(body.asset_id),
            "title": body.title,
            "filename": body.filename,
            "status": body.status,
            "reason": body.reason,
            "category": "LAB_REPORT",
            "scope_level": "UNIT",
            "station_ids": [],
            "valid_until": None,
            "unit_ids": unit_ids,
            "source": source,
            "samples": final,
            "change_summary": {
                "global": global_change,
                "changed_sample_ids": [x["sample_id"] for x in changed],
                "removed_sample_ids": removed,
                "old_unit_ids": _ids(old_units),
                "new_unit_ids": _ids(new_units),
            },
        }
        if old_category not in {None, "LAB_REPORT"}:
            payload["change_summary"]["old_scope"] = _scope_dict(old_scope)
        _persist(tx, document, payload, changed, removed)
        task = queue_source_extraction(tx, identity, version, extractor_profile, source_evidence=proof)
        from .lab_dispatch_authorization import issue

        issue(tx, task, version)
        return {
            "schema_version": 2,
            "document_id": str(identity),
            "version": version,
            "current_version": version,
            "review_status": "NONE",
            "extraction_job_id": str(task["job_id"]) if task else None,
        }

    return tx.command(
        "lab-documents" if not document_id else "lab-document-version:" + str(document_id), body, apply
    )


def _save_without_samples(tx, body, document, identity, old, registry, source, old_scope, *, replaced, upgrade):
    scope = (body.scope_level, _ids(body.station_ids), _ids(body.unit_ids))
    _write_scope(tx, *scope)
    if old_scope:
        # 改分类或归属时，旧范围与新范围都要有写权限。
        _write_scope(tx, *old_scope)
    removed = sorted(key for key, row in registry.items() if row["active"])
    valid_until = body.valid_until.isoformat() if body.valid_until else None
    # 每次存为资质/其他都换新的来源代际：改回检测报告时不会撞上已作废（STALE）的旧任务，而是新建识别任务。
    source = {**source, "generation": str(uuid4()), "extractor_profile": None}
    fields = {
        "title": body.title,
        "filename": body.filename,
        "status": body.status,
        "category": body.category,
        "scope_level": scope[0],
        "station_ids": scope[1],
        "unit_ids": scope[2],
        "valid_until": valid_until,
    }
    if (
        old
        and not replaced
        and not upgrade
        and not removed
        and fields == {
            "title": old.get("title"),
            "filename": old.get("filename"),
            "status": old.get("status"),
            "category": old.get("category") or "LAB_REPORT",
            **_scope_dict(_payload_scope(old)),
            "valid_until": old.get("valid_until"),
        }
    ):
        fail("VALIDATION_FAILED", "资料没有修改，无需再次保存", 422)
    version = body.expected_version + 1
    payload = {
        "schema_version": 2,
        "document_id": str(identity),
        "version": version,
        "previous_version": body.expected_version or None,
        "asset_id": str(body.asset_id),
        "reason": body.reason,
        **fields,
        "source": source,
        "samples": [],
        "change_summary": {
            "global": True,
            "changed_sample_ids": [],
            "removed_sample_ids": removed,
            "old_unit_ids": _ids(value for key in removed for value in registry[key]["unit_ids"]),
            "new_unit_ids": [],
            "old_scope": _scope_dict(old_scope) if old_scope else None,
        },
    }
    _persist(tx, document, payload, [], removed)
    if document:
        # 原检测报告未结束的识别任务一并作废：否则公司 / 基地级行上 unit_ids 为空，认领时卡住整个队列。
        tx.execute(
            "/*lab_v2:stale_document_jobs*/ UPDATE farm.lab_extraction_jobs SET status='STALE',"
            "error_code='SOURCE_CHANGED',error='资料已改为资质证照/其他资料，识别已停止',"
            "lease_token=NULL,lease_owner=NULL,lease_until=NULL,updated_at=clock_timestamp() "
            "WHERE organization_id=%s AND status IN ('PENDING','RUNNING') AND document_id=%s",
            (tx.org, identity),
        )
    return {
        "schema_version": 2,
        "document_id": str(identity),
        "version": version,
        "current_version": version,
        "review_status": "NONE",
        "extraction_job_id": None,
    }


def read_version(tx, document_id, version=None):
    document = authorize_document_read(tx, document_id)
    if version is not None and (type(version) is not int or version < 1):
        fail("VALIDATION_FAILED", "资料历史版本须为正整数，不能改用当前版本", 422)
    selected = document["current_version"] if version is None else version
    row = _version(tx, document_id, selected)
    payload = project_legacy(document_id, row["payload"])
    historical = selected != document["current_version"]
    editable = "lab.edit" in tx.permissions()
    all_scope = editable and not historical and _can_write_scope(tx, _payload_scope(payload))
    for sample in payload["samples"]:
        sample["can_edit"] = editable and not historical and _can_write(tx, sample["unit_ids"])
    asset = tx.one(
        "/*lab_v2:read_asset*/ SELECT asset_id,sha256,byte_size,content_type FROM farm.media_assets "
        "WHERE organization_id=%s AND asset_id=%s",
        (tx.org, row["asset_id"]),
    )
    payload["asset"] = {**asset, "filename": payload.get("filename")} if asset else None
    payload.update(
        version=row["version"],
        created_at=row["created_at"],
        created_by=row["created_by"],
        institution_verified=False,
    )
    return {
        "document": document,
        "version": payload,
        "is_historical": historical,
        "can_open_original": bool(asset),
        "permissions": {
            "can_read_lab": True,
            "can_edit_lab": all_scope,
            "can_edit_document": all_scope,
            "can_edit_any_sample": any(sample["can_edit"] for sample in payload["samples"]),
        },
    }


def authorize_document_read(tx, document_id):
    """供原件授权复用；当前正确关联的任一基地可读，不回授生产权限。"""
    document = _document(tx, document_id)
    _read_document(tx, document)
    return document


def authorize_receipt(tx, response):
    """Root 的旧回执分派只需在 schema_version=2 时委托这里。"""
    tx.require("lab.edit")
    document = _document(tx, response["document_id"])
    saved = _version(tx, response["document_id"], response["version"])["payload"]
    footprint = saved.get("change_summary")
    if saved.get("schema_version") != 2 or not isinstance(footprint, dict):
        fail("DEPENDENCY_NOT_READY", "原操作的样本写入范围未完整保存", 409)
    changed_units = _ids([*footprint["old_unit_ids"], *footprint["new_unit_ids"]])
    if changed_units:
        _write_units(tx, changed_units)
    if footprint["global"] and (
        footprint.get("old_scope")
        or (saved.get("category") or "LAB_REPORT") != "LAB_REPORT"
        or (document.get("category") or "LAB_REPORT") != "LAB_REPORT"
    ):
        # 涉及公司/基地级资料的回执：保存时的新、旧范围及当前范围都须仍有写权限。
        _write_scope(tx, *_payload_scope(saved))
        _write_scope(tx, *_row_scope(document))
        if footprint.get("old_scope"):
            _write_scope(tx, *_payload_scope(footprint["old_scope"]))
    elif footprint["global"]:
        _write_units(tx, _ids([*saved["unit_ids"], *document["unit_ids"]]))
    else:
        registry = _registry(tx, document["document_id"])
        for sample_id in [*footprint["changed_sample_ids"], *footprint["removed_sample_ids"]]:
            if sample_id not in registry:
                fail()
            _write_units(tx, registry[sample_id]["unit_ids"])


def _existing_evidence(tx, document_id, asset_id):
    row = tx.one(
        "/*lab_v2:existing_evidence*/ SELECT source_evidence FROM farm.lab_extraction_jobs "
        "WHERE organization_id=%s AND document_id=%s AND source_asset_id=%s "
        "AND source_evidence IS NOT NULL ORDER BY created_at DESC LIMIT 1",
        (tx.org, document_id, asset_id),
    )
    return row["source_evidence"] if row else None


def queue_source_extraction(
    tx, document_id, source_version, extractor_profile=DEFAULT_PROFILE, *, source_evidence=None
):
    """放在已授权保存的同一 Tx；旧 V1 新请求可直接接此函数，不改其输入或摘要。"""
    tx.require("lab.edit")
    if not isinstance(extractor_profile, str) or not 1 <= len(extractor_profile) <= 128:
        fail("VALIDATION_FAILED", "提取配置标识无效", 422)
    document = _document(tx, document_id, lock=True)
    _read_document(tx, document)
    if document["status"] != "ACTIVE":
        return None
    current = _current_payload(tx, document)
    if current["source"].get("extractor_profile") != extractor_profile:
        fail("VERSION_CONFLICT", "提取任务配置与当前资料不一致，请先按当前V2配置保存", 409)
    version = _version(tx, document_id, source_version)
    if str(version["asset_id"]) != str(current["asset_id"]):
        fail("VERSION_CONFLICT", "旧原件任务不能关联到新原件", 409)
    asset = _asset(tx, version["asset_id"], current_asset=current["asset_id"])
    generation = UUID(current["source"]["generation"])
    evidence = _seal(asset, source_evidence) if source_evidence is not None else None
    old = tx.one(
        "/*lab_v2:source_job*/ SELECT * FROM farm.lab_extraction_jobs WHERE organization_id=%s "
        "AND document_id=%s AND source_generation=%s AND extractor_profile=%s FOR UPDATE",
        (tx.org, document_id, generation, extractor_profile),
    )
    if old:
        if (
            old["source_sha256"] != asset["sha256"]
            or str(old["source_asset_id"]) != str(asset["asset_id"])
            or old["byte_size"] != asset["byte_size"]
            or old["content_type"] != asset["content_type"]
        ):
            fail("COMMAND_PAYLOAD_CONFLICT", "同一来源代际的原件指纹不一致", 409)
        if (
            evidence
            and old.get("source_evidence")
            and {k: v for k, v in old["source_evidence"].items() if k != "reference"}
            != {k: v for k, v in evidence.items() if k != "reference"}
        ):
            fail("VERSION_CONFLICT", "同一提取配置的安全证据发生变化，请核对提取版本", 409)
        pending = (
            old["status"] == "SUCCEEDED"
            and (old.get("applied_document_version") or 0) < document["current_version"]
        )
        return tx.one(
            "/*lab_v2:retarget_job*/ UPDATE farm.lab_extraction_jobs SET target_version=%s,"
            "source_evidence=coalesce(source_evidence,%s),status=CASE WHEN %s THEN 'PENDING' ELSE status END,"
            "phase=CASE WHEN %s THEN 'APPLY_READY' WHEN source_evidence IS NULL AND %s::jsonb IS NOT NULL "
            "THEN 'EVIDENCE_READY' ELSE phase END,updated_at=clock_timestamp() "
            "WHERE organization_id=%s AND job_id=%s RETURNING *",
            (
                document["current_version"],
                Jsonb(evidence) if evidence else None,
                pending,
                pending,
                Jsonb(evidence) if evidence else None,
                tx.org,
                old["job_id"],
            ),
        )
    return tx.insert(
        "lab_extraction_jobs",
        {
            "organization_id": tx.org,
            "job_id": uuid4(),
            "document_id": document_id,
            "source_version": source_version,
            "target_version": document["current_version"],
            "source_generation": generation,
            "source_asset_id": asset["asset_id"],
            "source_sha256": asset["sha256"],
            "byte_size": asset["byte_size"],
            "content_type": asset["content_type"],
            "extractor_profile": extractor_profile,
            "status": "PENDING",
            "phase": "EVIDENCE_READY" if evidence else "LOCAL_PARSE",
            "source_evidence": Jsonb(evidence) if evidence else None,
            "created_by": tx.actor,
        },
    )


def _job(tx, job_id, *, lock=False):
    row = tx.one(
        "/*lab_v2:job*/ SELECT * FROM farm.lab_extraction_jobs WHERE organization_id=%s AND job_id=%s"
        + (" FOR UPDATE" if lock else ""),
        (tx.org, job_id),
    )
    if not row:
        fail()
    return row


def _now(tx):
    return tx.one("SELECT clock_timestamp() AS value")["value"]


def _worker_member(tx):
    # 公司已受理的资料由当前任务身份处理；原上传者仅保留作来源，不以其离职撤销任务。
    row = tx.one(
        "/*lab_v2:worker_member*/ SELECT status,linked_admin_user_id FROM farm.business_users "
        "WHERE user_id=%s",
        (tx.actor,),
    )
    if not row or row["status"] != "ACTIVE" or row.get("linked_admin_user_id") is not None:
        fail("SCOPE_FORBIDDEN", "提取任务须使用当前有效的独立业务身份，不能脱离后台认证执行", 403)
    tx.require("lab.edit")


def _current_source(tx, document, job):
    current = _current_payload(tx, document)
    if (
        document["status"] != "ACTIVE"
        or str(current["asset_id"]) != str(job["source_asset_id"])
        or current["source"]["generation"] != str(job["source_generation"])
        or current["source"].get("extractor_profile") != job["extractor_profile"]
    ):
        fail("LAB_EXTRACTION_STALE", "资料原件、状态或提取配置已变化，旧提取结果已停止应用", 409)
    asset = _asset(tx, job["source_asset_id"], current_asset=job["source_asset_id"])
    if (
        asset["sha256"] != job["source_sha256"]
        or asset["byte_size"] != job["byte_size"]
        or asset["content_type"] != job["content_type"]
    ):
        fail("LAB_EXTRACTION_STALE", "原件指纹已有变化，不能沿用旧任务", 409)
    return current


def _lease(tx, job_id, token, *, lock=False):
    first = _job(tx, job_id)
    document = _document(tx, first["document_id"], lock=lock)
    job = _job(tx, job_id, lock=lock)
    _worker_member(tx)
    if (document.get("category") or "LAB_REPORT") != "LAB_REPORT" or job["status"] == "STALE":
        # 资料已改为资质/其他（行上可能无塘）或任务已作废：旧执行者按租约变化停止，不报依赖未就绪。
        fail("LAB_EXTRACTION_LEASE_CONFLICT", "提取任务租约已变化，旧执行者已停止", 409)
    _write_units(tx, document["unit_ids"])
    if (
        job["status"] != "RUNNING"
        or str(job.get("lease_token")) != str(token)
        or str(job.get("lease_owner")) != str(tx.actor)
        or not job.get("lease_until")
        or job["lease_until"] <= _now(tx)
    ):
        fail("LAB_EXTRACTION_LEASE_CONFLICT", "提取任务租约已变化，旧执行者已停止", 409)
    return document, job, _current_source(tx, document, job)


def claim_extraction(tx, job_id=None, *, extractor_profile=DEFAULT_PROFILE):
    _worker_member(tx)
    if not isinstance(extractor_profile, str) or not 1 <= len(extractor_profile) <= 128:
        fail("VALIDATION_FAILED", "提取配置标识无效", 422)
    job = tx.one(
        "/*lab_v2:claim_candidate*/ SELECT * FROM farm.lab_extraction_jobs WHERE organization_id=%s "
        "AND (status='PENDING' OR (status='RUNNING' AND lease_until<clock_timestamp())) "
        "AND (preflight_retry_at IS NULL OR preflight_retry_at<=clock_timestamp()) "
        "AND (extractor_profile=%s "
        + ("OR true " if getattr(tx, "lab_dispatch_receipts", False) else "")
        + "OR (phase='APPLY_READY' AND extraction_result IS NOT NULL) "
        "OR (model_result IS NOT NULL AND (model_attempted_at IS NOT NULL "
        "OR model_reference_job_id IS NOT NULL))) "
        + ("AND job_id=%s " if job_id else "")
        + "ORDER BY created_at,job_id LIMIT 1 FOR UPDATE SKIP LOCKED",
        (tx.org, extractor_profile, job_id) if job_id else (tx.org, extractor_profile),
    )
    if not job:
        return None
    document = _document(tx, job["document_id"])
    if (document.get("category") or "LAB_REPORT") != "LAB_REPORT":
        # 兜底：资质证照 / 其他资料不识别；不按公司 / 基地写权限校验（识别执行身份通常不是公司负责人）。
        tx.execute(
            "/*lab_v2:stale_job*/ UPDATE farm.lab_extraction_jobs SET status='STALE',"
            "error_code='SOURCE_CHANGED',error=%s,lease_token=NULL,lease_owner=NULL,lease_until=NULL,"
            "updated_at=clock_timestamp() WHERE organization_id=%s AND job_id=%s",
            ("资料已改为资质证照/其他资料，识别已停止", tx.org, job["job_id"]),
        )
        return None
    _write_units(tx, document["unit_ids"])
    cached_application = (job["phase"] == "APPLY_READY" and job.get("extraction_result") is not None
                          or job.get("model_result") is not None)
    expired_before_send = (
        job["status"] == "RUNNING" and job.get("lease_until") is not None
        and job["lease_until"] < _now(tx) and job.get("model_attempted_at") is None
        and job.get("model_reference_job_id") is None and job.get("extraction_result") is None
    )
    if (job["attempts"] - job.get("preflight_failures", 0) - int(expired_before_send) >= MAX_ATTEMPTS
            and not cached_application):
        tx.execute(
            "/*lab_v2:attempt_limit*/ UPDATE farm.lab_extraction_jobs SET status='FAILED',"
            "error_code='ATTEMPT_LIMIT',error='本地提取已达到重试上限，原件资料仍保留' "
            "WHERE organization_id=%s AND job_id=%s",
            (tx.org, job["job_id"]),
        )
        return None
    try:
        _current_source(tx, document, job)
    except FarmError as error:
        if error.code != "LAB_EXTRACTION_STALE":
            raise
        tx.execute(
            "/*lab_v2:stale_job*/ UPDATE farm.lab_extraction_jobs SET status='STALE',"
            "error_code='SOURCE_CHANGED',error=%s WHERE organization_id=%s AND job_id=%s",
            (error.message, tx.org, job["job_id"]),
        )
        return None
    return tx.one(
        "/*lab_v2:claim_job*/ UPDATE farm.lab_extraction_jobs SET status='RUNNING',lease_token=%s,"
        f"lease_owner=%s,lease_until=clock_timestamp()+interval '{LEASE_SECONDS} seconds',"
        "attempts=attempts+1,preflight_failures=preflight_failures+%s,"
        "error=CASE WHEN error_code IN "
        "('PREFLIGHT_WAIT','CACHED_WAIT','VERIFICATION_WAIT','LOCAL_EVIDENCE_WAIT','EGRESS_WAIT') "
        "THEN '' ELSE error END,"
        "error_code=CASE WHEN error_code IN "
        "('PREFLIGHT_WAIT','CACHED_WAIT','VERIFICATION_WAIT','LOCAL_EVIDENCE_WAIT','EGRESS_WAIT') "
        "THEN NULL ELSE error_code END,"
        "preflight_retry_at=NULL,"
        "updated_at=clock_timestamp() WHERE organization_id=%s AND job_id=%s RETURNING *",
        (uuid4(), tx.actor, int(expired_before_send), tx.org, job["job_id"]),
    )


def read_claim(tx, job_id, token):
    _, job, current = _lease(tx, job_id, token)
    source = _version(tx, job["document_id"], job["source_version"])
    if str(source["asset_id"]) != str(job["source_asset_id"]):
        fail("LAB_EXTRACTION_STALE", "提取任务与原件版本不一致", 409)
    return {"job": job, "document": current, "source_version": source}


def renew_extraction(tx, job_id, token):
    _lease(tx, job_id, token, lock=True)
    return tx.one(
        "/*lab_v2:renew_job*/ UPDATE farm.lab_extraction_jobs SET "
        f"lease_until=clock_timestamp()+interval '{LEASE_SECONDS} seconds',updated_at=clock_timestamp() "
        "WHERE organization_id=%s AND job_id=%s RETURNING *",
        (tx.org, job_id),
    )


def defer_preflight(tx, job_id, token, *, verification=False, local_evidence=False, egress=False):
    """仅用于已确认尚未登记模型尝试的本地准备失败。"""
    _, job, _ = _lease(tx, job_id, token, lock=True)
    if job.get("model_attempted_at") is not None or job.get("model_reference_job_id") is not None:
        fail("COMMAND_PAYLOAD_CONFLICT", "已有发送记录，不能按未发送重试", 409)
    code = ("LOCAL_EVIDENCE_WAIT" if local_evidence else "EGRESS_WAIT" if egress else
            "VERIFICATION_WAIT" if verification else "PREFLIGHT_WAIT")
    message = ("原件文字暂无法核对，未应用；请联系管理员核对" if local_evidence else
               "图片识别服务尚未准备好，原件已保留；可按原件手工填写" if egress else
               "原件已有待核验识别结果，暂不重复发送；请联系管理员核对" if verification else
               "图片识别准备暂不可用，本次未发送，系统将稍后重试")
    tx.execute(
        "/*lab_v2:defer_preflight*/ UPDATE farm.lab_extraction_jobs SET status='PENDING',"
        "lease_token=NULL,lease_owner=NULL,lease_until=NULL,preflight_failures=preflight_failures+1,"
        f"preflight_retry_at=clock_timestamp()+interval '{PREFLIGHT_RETRY_SECONDS} seconds',"
        "error_code=%s,error=%s,"
        "updated_at=clock_timestamp() WHERE organization_id=%s AND job_id=%s",
        (code, message, tx.org, job_id),
    )


def defer_cached_extraction(tx, job_id, token, *, verification=False, local_evidence=False):
    """已保存结果可重新读取，但不把历史发送改称未发送。"""
    _, job, _ = _lease(tx, job_id, token, lock=True)
    if job.get("model_result") is None and job.get("extraction_result") is None:
        fail("COMMAND_PAYLOAD_CONFLICT", "没有已保存的识别结果，不能按缓存等待", 409)
    code = "LOCAL_EVIDENCE_WAIT" if local_evidence else "VERIFICATION_WAIT" if verification else "CACHED_WAIT"
    message = ("原件文字暂无法核对，未应用；请联系管理员核对" if local_evidence else
               "可信模型回执尚未接入，暂不采用或重复发送；请联系管理员核对" if verification else
               "已保存原文结果暂不可处理，系统将稍后重试，不会重复发送")
    tx.execute(
        "/*lab_v2:defer_cached*/ UPDATE farm.lab_extraction_jobs SET status='PENDING',"
        "lease_token=NULL,lease_owner=NULL,lease_until=NULL,"
        f"preflight_retry_at=clock_timestamp()+interval '{PREFLIGHT_RETRY_SECONDS} seconds',"
        "error_code=%s,error=%s,"
        "updated_at=clock_timestamp() WHERE organization_id=%s AND job_id=%s",
        (code, message, tx.org, job_id),
    )


def recover_interrupted_extraction(tx, job_id, token):
    """数据库恢复后按已提交状态核对，不从通信错误推断是否发送。"""
    _, job, _ = _lease(tx, job_id, token, lock=True)
    if job.get("model_result") is not None or job.get("extraction_result") is not None:
        defer_cached_extraction(tx, job_id, token)
        return "WAITING"
    if job.get("model_attempted_at") is None and job.get("model_reference_job_id") is None:
        defer_preflight(tx, job_id, token)
        return "WAITING"
    fail_extraction(
        tx, job_id, token, "LAB_MODEL_RESULT_UNKNOWN", "原件图片识别结果尚未确认，未重复发送；请先核对原件"
    )
    return "UNKNOWN"


def has_waiting_preflight(tx, extractor_profile):
    """仅向任务运行器返回本公司是否存在等待，不返回其他资料身份。"""
    _worker_member(tx)
    row = tx.one(
        "/*lab_v2:waiting_preflight*/ SELECT 1 AS found FROM farm.lab_extraction_jobs "
        "WHERE organization_id=%s AND status='PENDING' "
        "AND error_code IN ('PREFLIGHT_WAIT','CACHED_WAIT','VERIFICATION_WAIT',"
        "'LOCAL_EVIDENCE_WAIT','EGRESS_WAIT') "
        "AND preflight_retry_at>clock_timestamp() "
        "AND (extractor_profile=%s OR (phase='APPLY_READY' AND extraction_result IS NOT NULL) "
        "OR (model_result IS NOT NULL AND (model_attempted_at IS NOT NULL "
        "OR model_reference_job_id IS NOT NULL))) "
        "LIMIT 1",
        (tx.org, extractor_profile),
    )
    return bool(row)


def store_source_evidence(tx, job_id, token, source_evidence):
    """本地解析在事务外，写回私有证据引用仍须持有当前租约。"""
    _, job, _ = _lease(tx, job_id, token, lock=True)
    asset = _asset(tx, job["source_asset_id"], current_asset=job["source_asset_id"])
    proof = _seal(asset, source_evidence)
    if job.get("source_evidence"):
        if {k: v for k, v in job["source_evidence"].items() if k != "reference"} != {
            k: v for k, v in proof.items() if k != "reference"
        }:
            fail("VERSION_CONFLICT", "同一配置的已保存证据不能覆盖", 409)
        return
    tx.execute(
        "/*lab_v2:store_source_evidence*/ UPDATE farm.lab_extraction_jobs SET source_evidence=%s,"
        "phase='EVIDENCE_READY',updated_at=clock_timestamp() WHERE organization_id=%s AND job_id=%s",
        (Jsonb(proof), tx.org, job_id),
    )


def source_guard_state(tx, source_sha256):
    """仅返回公司内同原件的风险状态，不返回其他资料身份。"""
    row = tx.one(
        "/*lab_v2:unknown_source_attempt*/ SELECT CASE WHEN j.model_result IS NULL THEN 'UNKNOWN_STOP' "
        "ELSE 'VERIFICATION_WAIT' END AS decision FROM farm.lab_extraction_jobs j "
        "WHERE j.organization_id=%s AND j.source_sha256=%s AND j.model_attempted_at IS NOT NULL "
        # shortcut: 未接入不可伪造的出口回执；本地自洽证明不能解除同原件防重。
        "ORDER BY (j.model_result IS NOT NULL),j.created_at LIMIT 1",
        (tx.org, source_sha256),
    )
    return row["decision"] if row else None


def mark_model_attempt(tx, job_id, token, input_sha256, provider_profile, *, allow_start=True):
    import re

    if (
        not isinstance(input_sha256, str)
        or not re.fullmatch(r"[a-f0-9]{64}", input_sha256)
        or not isinstance(provider_profile, str)
        or not 1 <= len(provider_profile) <= 128
    ):
        fail("VALIDATION_FAILED", "模型语义输入指纹不完整", 422)
    _worker_member(tx)
    initial = _job(tx, job_id)
    tx.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
        (f"lab-model:{tx.org}:{initial['source_sha256']}",),
    )
    _, job, _ = _lease(tx, job_id, token, lock=True)
    if job.get("model_input_sha256") and (
        job["model_input_sha256"] != input_sha256 or job["provider_profile"] != provider_profile
    ):
        fail("COMMAND_PAYLOAD_CONFLICT", "已尝试任务不能改写模型输入或供应商配置", 409)
    if job.get("model_result") is not None:
        return {"decision": "CACHED", "result": deepcopy(job["model_result"])}
    if job.get("model_attempted_at") is not None:
        return {"decision": "UNKNOWN_STOP", "result": None}
    previous = tx.one(
        "/*lab_v2:previous_model*/ SELECT * FROM farm.lab_extraction_jobs WHERE organization_id=%s "
        "AND document_id=%s AND source_sha256=%s AND provider_profile=%s AND model_input_sha256=%s "
        "AND model_attempted_at IS NOT NULL AND job_id<>%s ORDER BY created_at DESC LIMIT 1",
        (tx.org, job["document_id"], job["source_sha256"], provider_profile, input_sha256, job_id),
    )
    if previous:
        if (previous.get("model_result") is not None
                and previous["extractor_profile"] != job["extractor_profile"]):
            # shortcut: 旧配置转录缺可信出口回执，不能由新配置隐式采用。
            return {"decision": "VERIFICATION_WAIT", "result": None}
        tx.execute(
            "/*lab_v2:reference_model*/ UPDATE farm.lab_extraction_jobs SET provider_profile=%s,"
            "model_input_sha256=%s,model_reference_job_id=%s,model_result=%s "
            "WHERE organization_id=%s AND job_id=%s",
            (
                provider_profile,
                input_sha256,
                previous["job_id"],
                Jsonb(previous["model_result"]) if previous.get("model_result") is not None else None,
                tx.org,
                job_id,
            ),
        )
        return {
            "decision": "CACHED" if previous.get("model_result") is not None else "UNKNOWN_STOP",
            "result": deepcopy(previous.get("model_result")),
        }
    unknown = source_guard_state(tx, job["source_sha256"])
    if unknown:
        return {"decision": unknown, "result": None}
    if not allow_start:
        return {"decision": "READY", "result": None}
    tx.execute(
        "/*lab_v2:mark_model*/ UPDATE farm.lab_extraction_jobs SET provider_profile=%s,"
        "model_input_sha256=%s,model_attempted_at=clock_timestamp() "
        "WHERE organization_id=%s AND job_id=%s",
        (provider_profile, input_sha256, tx.org, job_id),
    )
    return {"decision": "CALL", "result": None}


def store_model_result(tx, job_id, token, input_sha256, result):
    _, job, _ = _lease(tx, job_id, token, lock=True)
    result = _json(result)
    if not isinstance(result, dict):
        fail("VALIDATION_FAILED", "模型结果须为结构化对象", 422)
    if (
        job.get("model_attempted_at") is None
        or job.get("model_input_sha256") != input_sha256
        or job.get("model_reference_job_id")
    ):
        fail("COMMAND_PAYLOAD_CONFLICT", "模型结果不属于本次已登记请求", 409)
    if job.get("model_result") is not None and job["model_result"] != result:
        fail("COMMAND_PAYLOAD_CONFLICT", "不能覆盖已保存的模型结果", 409)
    tx.execute(
        "/*lab_v2:store_model*/ UPDATE farm.lab_extraction_jobs SET model_result=%s "
        "WHERE organization_id=%s AND job_id=%s",
        (Jsonb(result), tx.org, job_id),
    )


def store_extraction_result(tx, job_id, token, result):
    import re

    _, job, _ = _lease(tx, job_id, token, lock=True)
    value = _json(result, maximum=MAX_VERSION_BYTES)
    if not isinstance(value, dict) or not isinstance(value.get("candidates", []), list):
        fail("VALIDATION_FAILED", "提取候选结果不完整", 422)
    if set(value) - {"candidates", "issues"}:
        fail("VALIDATION_FAILED", "任务只保存字段候选，完整页证据须使用私有引用", 422)
    candidates = value.get("candidates", [])
    if len(candidates) > 1000 or any(not isinstance(row, dict) for row in candidates):
        fail("VALIDATION_FAILED", "提取样本候选超过允许范围", 422)
    identities = [row.get("candidate_id") for row in candidates]
    if any(
        not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", key) for key in identities
    ):
        fail("VALIDATION_FAILED", "提取候选标识不完整", 422)
    if len(set(identities)) != len(identities):
        fail("VALIDATION_FAILED", "提取候选标识重复，不能猜测采用哪一份", 422)
    issues = value.get("issues", [])
    if (
        not isinstance(issues, list)
        or len(issues) > 64
        or any(not isinstance(issue, str) or not 1 <= len(issue) <= 2000 for issue in issues)
    ):
        fail("VALIDATION_FAILED", "提取资料问题说明不完整或超过允许长度", 422)
    for candidate in candidates:
        item = _match(
            {
                "sample_id": UUID(int=0),
                "fields": candidate.get("fields"),
                "evidence": candidate.get("evidence"),
            }
        )
        page_count = (job.get("source_evidence") or {}).get("page_count")
        if not page_count or any(ref.page_no > page_count for refs in item.evidence.values() for ref in refs):
            fail("VALIDATION_FAILED", "提取候选缺少有效的原件页证据", 422)
        scratch = {
            "sample_id": str(UUID(int=0)),
            "sample": LabSample().model_dump(mode="json"),
            "results": [],
            "protected_paths": [],
            "field_sources": {},
        }
        _apply_match(
            scratch,
            item,
            {
                "generation": str(job["source_generation"]),
                "asset_id": str(job["source_asset_id"]),
                "sha256": job["source_sha256"],
            },
            job["extractor_profile"],
            page_count,
        )
    if job.get("extraction_result") is not None and job["extraction_result"] != value:
        fail("COMMAND_PAYLOAD_CONFLICT", "不能覆盖已保存的原件提取结果", 409)
    tx.execute(
        "/*lab_v2:store_extraction*/ UPDATE farm.lab_extraction_jobs SET extraction_result=%s,"
        "phase='APPLY_READY' WHERE organization_id=%s AND job_id=%s",
        (Jsonb(value), tx.org, job_id),
    )


def apply_extraction_result(tx, job_id, token, *, expected_version, matches, field_profile=None):
    first = _job(tx, job_id)
    document = _document(tx, first["document_id"], lock=True)
    job = _job(tx, job_id, lock=True)
    _worker_member(tx)
    _write_units(tx, document["unit_ids"])
    current = _current_source(tx, document, job)
    if job["status"] == "SUCCEEDED" and job.get("applied_document_version") is not None:
        return {
            "document_id": str(document["document_id"]),
            "version": job["applied_document_version"],
            "replayed": True,
        }
    _lease(tx, job_id, token)
    if document["current_version"] != expected_version:
        fail("VERSION_CONFLICT", "资料已有人工更正，请读取当前版本重新匹配；不会重发模型", 409)
    proof = _seal(
        _asset(tx, job["source_asset_id"], current_asset=job["source_asset_id"]), job.get("source_evidence")
    )
    source = {
        **current["source"],
        "sha256": job["source_sha256"],
        "asset_id": str(job["source_asset_id"]),
        "evidence_sha256": proof["evidence_sha256"],
        "page_count": proof["page_count"],
        "evidence_state": proof["state"],
        "extractor_profile": job["extractor_profile"],
    }
    rows = {row["sample_id"]: deepcopy(row) for row in current["samples"]}
    seen, changed, units = set(), [], []
    for item in matches:
        match = _match(item)
        key = str(match.sample_id)
        if key not in rows or key in seen:
            fail("VALIDATION_FAILED", "样本未明确关联或重复，不能按提取顺序猜测塘口或地块", 422)
        seen.add(key)
        before = deepcopy(rows[key])
        _apply_match(rows[key], match, source, field_profile or job["extractor_profile"], proof["page_count"])
        if before != rows[key]:
            _write_units(tx, before["unit_ids"])
            rows[key]["sample_version"] += 1
            changed.append(rows[key])
            units.extend(rows[key]["unit_ids"])
    version = expected_version
    if changed:
        version += 1
        payload = {
            **current,
            "schema_version": 2,
            "document_id": str(document["document_id"]),
            "version": version,
            "previous_version": expected_version,
            "source": source,
            "samples": [rows[row["sample_id"]] for row in current["samples"]],
            "reason": "按原件证据补充自动提取字段",
            "change_summary": {
                "global": False,
                "changed_sample_ids": [row["sample_id"] for row in changed],
                "removed_sample_ids": [],
                "old_unit_ids": _ids(units),
                "new_unit_ids": _ids(units),
            },
        }
        _persist(tx, document, payload, changed, [])
    tx.execute(
        "/*lab_v2:finish_job*/ UPDATE farm.lab_extraction_jobs SET status='SUCCEEDED',phase='DONE',"
        "applied_document_version=%s,lease_token=NULL,lease_until=NULL,lease_owner=NULL,error='',"
        "error_code=NULL,updated_at=clock_timestamp() WHERE organization_id=%s AND job_id=%s",
        (version, tx.org, job_id),
    )
    return {"document_id": str(document["document_id"]), "version": version, "replayed": False}


def fail_extraction(tx, job_id, token, code, message):
    import re

    _lease(tx, job_id, token, lock=True)
    if not isinstance(code, str) or not re.fullmatch(r"[A-Z0-9_]{1,100}", code):
        fail("VALIDATION_FAILED", "提取错误代码无效", 422)
    if not isinstance(message, str) or not 1 <= len(message) <= 1000 or "\x00" in message:
        fail("VALIDATION_FAILED", "提取错误提示无效", 422)
    tx.execute(
        "/*lab_v2:fail_job*/ UPDATE farm.lab_extraction_jobs SET status='FAILED',error_code=%s,error=%s,"
        "lease_token=NULL,lease_until=NULL,lease_owner=NULL,updated_at=clock_timestamp() "
        "WHERE organization_id=%s AND job_id=%s",
        (code, message, tx.org, job_id),
    )


def read_extraction_job(tx, job_id):
    job = _job(tx, job_id)
    document = _document(tx, job["document_id"])
    _read_document(tx, document)
    allowed = {
        key: job.get(key)
        for key in [
            "job_id",
            "document_id",
            "source_version",
            "target_version",
            "status",
            "phase",
            "extractor_profile",
            "applied_document_version",
            "error_code",
            "error",
            "created_at",
            "updated_at",
        ]
    }
    allowed["candidates"] = [
        {key: row[key] for key in ("candidate_id", "fields", "evidence") if key in row}
        for row in (job.get("extraction_result") or {}).get("candidates", [])
    ]
    allowed["issues"] = deepcopy((job.get("extraction_result") or {}).get("issues", []))
    if (job["status"] in {"PENDING", "RUNNING"} and job.get("updated_at")
            and _now(tx) - job["updated_at"] >= WAIT_WARNING_AFTER):
        allowed["issues"].insert(0, "原文读取等待较久，请管理员检查资料处理服务和识别配置，也可按原件填写")
    allowed["model_state"] = (
        "READY"
        if job.get("model_result") is not None
        else "UNKNOWN"
        if job.get("model_attempted_at") or job.get("model_reference_job_id")
        else "NOT_ATTEMPTED"
    )
    current = _current_payload(tx, document)
    allowed.update(
        source_generation=job["source_generation"],
        source_asset_id=job["source_asset_id"],
        source_sha256=job["source_sha256"],
        is_current_source=(
            str(current["asset_id"]) == str(job["source_asset_id"])
            and current["source"]["generation"] == str(job["source_generation"])
            and current["source"].get("extractor_profile") == job["extractor_profile"]
        ),
    )
    return allowed
