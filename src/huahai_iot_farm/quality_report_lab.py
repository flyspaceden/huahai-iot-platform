"""样本日期、资料关联和逐样本对照；关联不等于整塘/整批保证。"""

from copy import deepcopy
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .quality_report_analysis import compare_lab, instant


def sample_reference(document):
    identity = str(document["document_id"])
    return identity + ":" + str(document["sample_id"]) if document.get("sample_id") else identity


def previous_sample_references(payload):
    from .lab_documents import legacy_sample_id

    return [str(row["document_id"]) + ":" + str(row.get("sample_id") or legacy_sample_id(row["document_id"]))
            for row in payload.get("summary", {}).get("lab", {}).get("documents", [])]


def retained_in_original_window(document, report):
    if not report.get("period_correction_only") or sample_overlaps_report(
        document["payload"].get("sample", {}), report
    ):
        return True
    if document.get("sample_id"):
        return sample_reference(document) in report.get("period_reference_sample_refs", [])
    return str(document["document_id"]) in report.get("period_reference_sources", {}).get("LAB", [])


def expand_documents(documents, report):
    """仅展开目标范围样本，其他塘的样本不进入报告事实快照。"""
    result = []
    targets = set(map(str, report["unit_ids"]))
    for document in documents:
        payload = document["payload"]
        if payload.get("schema_version") != 2:
            result.append(document)
            continue
        for row in payload["samples"]:
            declared = report.get("batch_id") and str(row.get("batch_id")) == str(report["batch_id"])
            if not declared and not targets.intersection(map(str, row["unit_ids"])):
                continue
            scoped = {key: deepcopy(payload.get(key)) for key in ("title", "filename", "status", "asset_id")}
            scoped.update({key: deepcopy(row[key])
                           for key in ("unit_id", "batch_id", "unit_ids", "sample", "results")})
            scoped["source"] = deepcopy(payload["source"])
            scoped["field_sources"] = deepcopy(row["field_sources"])
            result.append({**document, "payload": scoped, "sample_id": row["sample_id"],
                           "sample_version": row["sample_version"]})
    return result


def sample_day(sample, zone):
    if sample.get("sample_date"):
        return str(sample["sample_date"])
    if not sample.get("sampled_at") or not zone:
        return None
    try:
        return instant(sample["sampled_at"]).astimezone(ZoneInfo(zone)).date().isoformat()
    except (ValueError, TypeError, ZoneInfoNotFoundError):
        return None


def sample_overlaps_report(sample, report):
    """阶段更正版只接纳原范围可定位的新资料，不为未知日期猜时间。"""
    if sample.get("sampled_at"):
        return instant(report["time_from"]) <= instant(sample["sampled_at"]) < instant(report["time_to"])
    if sample.get("sample_date"):
        zone = ZoneInfo(report["time_zone"])
        first = instant(report["time_from"]).astimezone(zone).date().isoformat()
        last = (instant(report["time_to"]) - timedelta(microseconds=1)).astimezone(zone).date().isoformat()
        return first <= str(sample["sample_date"]) <= last
    return False


def date_only_fully_in_report(sample, report):
    day = date.fromisoformat(str(sample["sample_date"]))
    zone = ZoneInfo(report["time_zone"])
    first = datetime.combine(day, time.min, zone)
    last = datetime.combine(day + timedelta(days=1), time.min, zone)
    return instant(report["time_from"]) <= first and last <= instant(report["time_to"])


def declared_batch(document, report):
    return report["report_type"] == "BATCH" and str(document["payload"].get("batch_id")) == str(
        report["batch_id"]
    )


def document_view(document, report):
    payload, sample = document["payload"], document["payload"].get("sample", {})
    scope = (
        ("DECLARED_BATCH_SAMPLE" if declared_batch(document, report) else "POND_CONTEXT_SAMPLE")
        if report["report_type"] == "BATCH"
        else "BATCH_CONTEXT_SAMPLE"
        if payload.get("batch_id")
        else "POND_SAMPLE"
    )
    note = {
        "DECLARED_BATCH_SAMPLE": "资料关联本批次，结果仅限所列样本，不保证整批",
        "POND_CONTEXT_SAMPLE": "塘级样本，未证明覆盖本批次",
        "POND_SAMPLE": "本塘所列样本，不保证整塘全部产品",
        "BATCH_CONTEXT_SAMPLE": "批次关联资料，未证明采自本塘",
    }[scope]
    day = sample_day(sample, report["time_zone"])
    relation = "UNKNOWN"
    try:
        zone = ZoneInfo(report["time_zone"])
    except (ValueError, TypeError, ZoneInfoNotFoundError):
        zone = None
    if sample.get("sampled_at"):
        at = instant(sample["sampled_at"])
        relation = (
            "BEFORE_CULTURE_PERIOD"
            if at < instant(report["time_from"])
            else "AFTER_CULTURE_PERIOD"
            if at >= instant(report["time_to"])
            else "WITHIN_CULTURE_PERIOD"
        )
    elif day and zone:
        first = instant(report["time_from"]).astimezone(zone).date().isoformat()
        last = (instant(report["time_to"]) - timedelta(microseconds=1)).astimezone(zone).date().isoformat()
        relation = (
            "BEFORE_CULTURE_PERIOD" if day < first else "AFTER_CULTURE_PERIOD" if day > last else "DATE_ONLY"
        )
    if declared_batch(document, report) and relation == "AFTER_CULTURE_PERIOD":
        note = "结批后补充检测，仅代表所列样本及上传者关联，不保证整批"
    if report.get("period_correction_only"):
        relation = relation.replace("CULTURE_PERIOD", "REPORT_WINDOW")
        if relation in {"BEFORE_REPORT_WINDOW", "AFTER_REPORT_WINDOW"}:
            note = "原报告已引用的区间外补充资料；批次仍在养，仅代表所列样本，不作为原区间质量结论"
    result = {
        "document_id": document["document_id"],
        "document_version": document["version"],
        "title": payload.get("title"),
        **{
            key: sample.get(key)
            for key in (
                "institution",
                "report_number",
                "sample_number",
                "sample_matrix",
                "species_name",
                "sampled_at",
                "sample_date",
            )
        },
        "sampling_day_local": day,
        "sampling_timezone": report["time_zone"] if day and zone else None,
        "date_precision": "INSTANT"
        if sample.get("sampled_at")
        else "DATE_ONLY"
        if sample.get("sample_date")
        else "UNKNOWN",
        "unit_id": payload.get("unit_id"),
        "batch_id": payload.get("batch_id"),
        "subject_scope": scope,
        "scope_note": note,
        "sampling_period_relation": relation,
    }
    if document.get("sample_id"):
        result.update(sample_id=document["sample_id"], sample_version=document["sample_version"])
    return result


def summarize(
    documents, report, standards, uncertain_ids=(), future_ids=(), cutoff_uncertain_ids=(),
    *, source_available=None,
):
    views, results = [], []
    for document in documents:
        view = document_view(document, report)
        future = sample_reference(document) in future_ids
        cutoff_uncertain = sample_reference(document) in cutoff_uncertain_ids
        view["sample_time_state"] = (
            "FUTURE_REFERENCE" if future else "CUTOFF_UNCERTAIN" if cutoff_uncertain
            else "UNKNOWN" if not view["sampling_day_local"] else "DECLARED_DATE"
        )
        if future:
            view["scope_note"] += "；采样时间晚于资料截止，仅保留原件与声明，结果待核"
        elif cutoff_uncertain:
            view["scope_note"] += "；采样仅有截止当天日期，无法确认是否早于资料截止"
        views.append(view)
        sample = document["payload"].get("sample", {})
        for item in document["payload"].get("results", []):
            compared = compare_lab(
                item, sample, standards, None if future or cutoff_uncertain else view["sampling_day_local"],
                source_available=source_available,
            )
            if future:
                compared.update(reason="采样时间晚于资料截止，不能据此判定已发生的样本结果")
            elif cutoff_uncertain:
                compared.update(reason="采样仅有截止当天日期，不能确认截止前已发生")
            sample_outcome, sample_reason = compared["outcome"], compared["reason"]
            if (
                view["subject_scope"] in {"POND_CONTEXT_SAMPLE", "BATCH_CONTEXT_SAMPLE"}
                or report.get("period_correction_only")
                and view["sampling_period_relation"]
                in {
                    "BEFORE_REPORT_WINDOW",
                    "AFTER_REPORT_WINDOW",
                }
            ):
                compared.update(outcome="INSUFFICIENT", reason=view["scope_note"])
            elif sample_reference(document) in uncertain_ids:
                compared.update(outcome="INSUFFICIENT", reason="采样日期未知或仅日期不足以证明落在报告区间")
            results.append(
                {
                    "document_id": document["document_id"],
                    "document_version": document["version"],
                    **({"sample_id": document["sample_id"], "sample_version": document["sample_version"]}
                       if document.get("sample_id") else {}),
                    **compared,
                    "sample_outcome": sample_outcome,
                    "sample_reason": sample_reason,
                    "subject_scope": view["subject_scope"],
                    "scope_note": view["scope_note"],
                    "sample_time_state": view["sample_time_state"],
                }
            )
    available = sum(
        item.get("sample_time_state") not in {"FUTURE_REFERENCE", "CUTOFF_UNCERTAIN"}
        and item.get("qualifier") not in {None, "UNREADABLE", "MISSING"}
        and (
            item.get("value") is not None
            or bool(item.get("raw_result"))
            or item.get("qualifier") == "NOT_DETECTED"
        )
        for item in results
    )
    failed = [item for item in results if item["sample_outcome"] == "FAIL"]
    return {
        "documents_count": len({str(row["document_id"]) for row in views}),
        "documents": views,
        "results": results,
        "available_results": available,
        "failed_sample_results": len(failed),
        "failed_documents": len({str(item["document_id"]) for item in failed}),
    }
