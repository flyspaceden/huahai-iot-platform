"""显式报告工作进程；租约、模型未知结果与发布代际均持久化。"""

import gzip
import hashlib
import json
import logging
import threading
from datetime import UTC, datetime
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from huahai_billing import meter
from huahai_billing.meter import billing_call

from . import quality_report_facts as facts
from . import quality_report_llm as llm
from . import quality_reports as reports
from .quality_report_analysis import (
    ENGINE_VERSION,
    PRODUCTION_WEIGHT_FIELDS,
    TRANSFER_WEIGHT_FIELDS,
    production_weight_text,
)
from .repository import FarmError, digest, fail, serializable

LEASE_SECONDS = 600
MAX_ATTEMPTS = 3
RETRY_SECONDS = 30
TEMPLATE_VERSION = "quality-report-template-v9"
COMPARISON_TEMPLATE_VERSION = "quality-report-template-v10"


def _template_version(report):
    return (COMPARISON_TEMPLATE_VERSION
            if report.get("comparison_spec") is not None or report.get("has_structured_lab_samples") is True
            else TEMPLATE_VERSION)


def _file_sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _run(service, actor, company, callback, *, admin_id=None, read_only=False):
    options = {"admin_id": admin_id}
    if read_only:
        options["read_only"] = True
    return service.repository.run(actor, company, callback, **options)


def worker_member(tx):
    user = tx.one("SELECT status,linked_admin_user_id FROM farm.business_users WHERE user_id=%s", (tx.actor,))
    if not user or user["status"] != "ACTIVE" or user["linked_admin_user_id"] is not None:
        fail("SCOPE_FORBIDDEN", "报告任务需有效的独立业务身份，不能脱离后台认证使用关联账号", 403)
    tx.membership()


def claim(tx, job_id=None):
    worker_member(tx)
    row = tx.one(
        """SELECT j.* FROM farm.quality_report_jobs j JOIN farm.quality_reports r
USING(organization_id,report_id)
        WHERE j.organization_id=%s AND j.target_generation=r.expected_generation
        AND (j.status='PENDING' OR j.status='RUNNING' AND
        j.lease_until<clock_timestamp() OR j.status='FAILED' AND j.attempts<%s
        AND j.lease_until<=clock_timestamp())
        AND NOT(r.report_type='BATCH' AND r.latest_version IS NULL AND EXISTS(
          SELECT 1 FROM iot.production_batches b WHERE b.batch_id=r.batch_id AND b.status='ACTIVE'))"""
        + (" AND j.job_id=%s" if job_id else "")
        + " ORDER BY j.created_at,j.job_id LIMIT 1 FOR UPDATE OF j SKIP LOCKED",
        (tx.org, MAX_ATTEMPTS, job_id) if job_id else (tx.org, MAX_ATTEMPTS),
    )
    if not row:
        return None
    return tx.one(
        """UPDATE farm.quality_report_jobs SET status='RUNNING',lease_token=%s,
        lease_until=clock_timestamp()+interval '600 seconds',attempts=attempts+1,error='',
        updated_at=clock_timestamp() WHERE organization_id=%s AND job_id=%s RETURNING *""",
        (uuid4(), tx.org, row["job_id"]),
    )


def current(tx, job, *, lock=True):
    row = tx.one(
        """SELECT * FROM farm.quality_report_jobs WHERE organization_id=%s AND job_id=%s
        AND lease_token=%s AND lease_until>clock_timestamp() AND status='RUNNING'"""
        + (" FOR UPDATE" if lock else ""),
        (tx.org, job["job_id"], job["lease_token"]),
    )
    if not row:
        fail("REPORT_LEASE_CONFLICT", "报告任务租约已变化，旧执行者已停止", 409)
    return row


def authorize(tx, job, *, lock=True):
    row = current(tx, job, lock=lock)
    if not row["automatic"]:
        from .pond_map_service import write_member

        write_member(tx)
        tx.membership()
        tx.require(reports.GENERATE)
        report = reports.report_row(tx, row["report_id"])
        reports.unit_scope(tx, report["unit_ids"])
    else:
        worker_member(tx)
        # 自动任务来自同事务的受保护来源变更，不把生产人员临时缺报告权限当成拒绝生成。
        report = tx.one(
            "SELECT * FROM farm.quality_reports WHERE organization_id=%s AND report_id=%s",
            (tx.org, row["report_id"]),
        )
        if not report or not tx.one(
            "SELECT 1 FROM iot.organizations WHERE organization_id=%s AND status='ACTIVE'", (tx.org,)
        ):
            fail("SCOPE_FORBIDDEN", "报告所属公司已不可用", 403)
    if report["expected_generation"] != row["target_generation"]:
        fail("REPORT_INPUT_SUPERSEDED", "已有较新资料，当前任务不覆盖新报告", 409)
    return row, report


def renew(tx, job):
    authorize(tx, job)
    tx.execute(
        """UPDATE farm.quality_report_jobs SET lease_until=clock_timestamp()+interval '600 seconds' WHERE
organization_id=%s AND job_id=%s AND lease_token=%s""",
        (tx.org, job["job_id"], job["lease_token"]),
    )


def evidence_input(snapshot):
    summary = snapshot["summary"]
    labels = summary.get("business_labels")
    from .quality_report_labels import production_action
    environment_label = ("环境实测（非塘水质）" if not labels or labels["unit"] == "塘口"
                         else "基地共享环境实测")
    shared_environment_label = (
        "基地" + environment_label if not labels or labels["unit"] == "塘口" else environment_label
    )

    values = [
        {"id": "coverage", "label": "有效现场采样数", "value": str(summary["monitoring"]["valid_samples"])},
        {
            "id": "feed",
            "label": "区间已记投喂量",
            "value": summary["production"]["feeding_kg"],
            "unit": "公斤",
        },
        {
            "id": "review",
            "label": "未复核或待更正作业数",
            "value": str(summary["production"]["unreviewed_records"]),
            "status": "PENDING" if summary["production"]["unreviewed_records"] else "CURRENT",
        },
    ]
    if summary["monitoring"].get("automatically_checked_samples"):
        values.append({"id": "automatic_checks", "label": "自动检查通过的采样数（未据此认定人工校准合格）",
                       "value": str(summary["monitoring"]["automatically_checked_samples"])})
    lab_results = summary.get("lab", {}).get("results", [])
    values.append(
        {
            "id": "records",
            "label": "区间已记生产作业数",
            "value": str(summary["production"]["records"]),
            "status": "MISSING" if summary["production"]["records"] == 0 else "CURRENT",
        }
    )
    for field, label in [
        ("stock_count", "区间已记放养数量"),
        ("supplement_count", "区间已记补苗数量"),
        ("mortality_count", "区间已记死亡数量"),
        ("harvest_count", "区间已记捕捞或出栏数量"),
        ("transfer_in_count", "区间已记转入数量"),
        ("transfer_out_count", "区间已记转出数量"),
    ]:
        if field == "supplement_count" and field not in summary["production"]:
            continue
        value = summary["production"].get(field)
        if labels and field in {"stock_count", "supplement_count", "harvest_count"}:
            label = "区间已记" + labels[field.split("_", 1)[0]] + "数量"
        values.append(
            {
                "id": "production:" + field,
                "label": label,
                **({"unit": labels["count_unit"]} if labels and labels.get("count_unit") else {}),
                "value": str(value) if value is not None else "数量未完整记录",
                "status": "KNOWN" if value is not None else "UNKNOWN",
            }
        )
    for field, missing_field, direction in PRODUCTION_WEIGHT_FIELDS:
        if field in summary["production"]:
            production = summary["production"]
            values.append({
                "id": "production:" + field,
                "label": "区间已记" + production_action(field, direction, labels) + "重量",
                "value": production_weight_text(production, field, missing_field), "unit": "公斤",
                "status": "KNOWN" if production[field] is not None else "UNKNOWN",
            })
    for field, missing_field, direction in TRANSFER_WEIGHT_FIELDS:
        if field in summary["production"]:
            weight = summary["production"][field]
            missing = summary["production"].get(missing_field, 0)
            values.append({
                "id": "production:" + field,
                "label": "区间已记" + direction + "重量",
                "value": ("重量未记录" if weight is None else str(weight))
                + (f"（{missing} 条未记录重量）" if missing else ""),
                "unit": "公斤",
                "status": "UNKNOWN" if missing or weight is None else "KNOWN",
            })
    for outcome, label in [
        ("FAIL", "机构检测条款明确不符项"),
        ("INSUFFICIENT", "机构检测对照资料不足项"),
        ("PASS", "机构检测已匹配条款符合项"),
    ]:
        values.append(
            {
                "id": "lab:" + outcome.lower(),
                "label": label,
                "value": str(
                    sum(row.get("sample_outcome", row.get("outcome")) == outcome for row in lab_results)
                ),
                "status": outcome,
            }
        )
    values.append(
        {
            "id": "alerts:count",
            "label": "区间内预警记录数",
            "value": str(summary.get("alerts", {}).get("count", 0)),
        }
    )
    values.append(
        {
            "id": "alerts:forecast_count",
            "label": "其中已记预测风险事件数",
            "value": str(summary.get("alerts", {}).get("forecast_count", 0)),
            "status": "FORECAST",
        }
    )
    weather = summary.get("weather", {})
    observed = weather.get("observed", {})
    for station in observed.get("stations", []):
        for channel in station.get("channels", []):
            prefix = "weather-observed:" + str(station["station_id"]) + ":" + channel["key"][:24]
            fields = (
                [("minimum", "最低值"), ("maximum", "最高值"), ("mean", "样本均值"), ("range", "振幅")]
                if channel.get("statistic_kind") == "SAMPLE_VALUES"
                else [("last_value", "最后有效原值")]
            )
            for key, label in fields:
                value = channel.get(key)
                if value is not None:
                    values.append(
                        {
                            "id": prefix + ":" + key,
                            "label": (station.get("station_name") or "基地")
                            + environment_label
                            + channel["label"]
                            + label,
                            "value": str(value),
                            "unit": channel.get("unit") or "单位未提供",
                            "status": "RAW_LAST_ONLY"
                            if channel.get("statistic_kind") == "RAW_LAST_ONLY"
                            else "OBSERVED_ENVIRONMENT",
                        }
                    )
    if weather.get("forecast_points"):
        for key, label in [
            ("temperature_min_c", "已保存预报最低温度"),
            ("temperature_max_c", "已保存预报最高温度"),
        ]:
            if weather.get(key) is not None:
                values.append(
                    {
                        "id": "weather:" + key,
                        "label": label,
                        "value": str(weather[key]),
                        "unit": "℃",
                        "status": "FORECAST",
                    }
                )
    for channel in summary["monitoring"]["channels"]:
        prefix = "metric:" + channel["key"][:24]
        for key, label in [
            ("minimum", "已采样最低值"),
            ("maximum", "已采样最高值"),
            ("mean", "已采样均值"),
            ("range", "已采样振幅"),
        ]:
            value = channel.get(key)
            values.append(
                {
                    "id": prefix + ":" + key,
                    "label": channel["label"] + label,
                    "value": str(value) if value is not None else "有效资料不足",
                    "unit": channel.get("unit") or "未知单位",
                }
            )
    for index, issue in enumerate(summary["issues"]):
        values.append(
            {
                "id": "issue:" + str(index),
                "label": "资料限制",
                "value": issue["message"],
                "status": "INSUFFICIENT",
            }
        )
    reference = snapshot.get("comparison_reference", {}).get("summary")
    if reference is not None:
        # 两期都使用同一事实白名单；没有对齐的测点仍可各自解读，不能推导差值。
        for entry in evidence_input({"summary": reference}):
            identity = "reference:" + entry["id"]
            if len(identity) > 96:
                identity = "reference:" + digest(entry["id"])
            values.append({**entry, "id": identity, "label": "对比期" + entry["label"]})
    comparison = summary.get("comparison") or {}
    for family in ("water", "environment"):
        for row in comparison.get(family, []):
            if row.get("state") != "MATCHED":
                continue
            for key, label in (("minimum", "最低值"), ("maximum", "最高值"),
                               ("mean", "样本均值"), ("range", "样本极差")):
                value = row.get("differences", {}).get(key)
                if value is not None:
                    values.append({
                        "id": "comparison:" + family + ":" + row["key"] + ":" + key,
                        "label": (shared_environment_label if family == "environment" else "")
                        + row["label"] + "两期" + label + "差（本期减对比期）",
                        "value": str(value), "unit": row["unit"],
                    })
    for row in comparison.get("production", []):
        if row.get("difference") is not None:
            values.append({
                "id": "comparison:production:" + row["field"],
                "label": row["label"] + "两期差（本期减对比期，仅已记口径）",
                "value": str(row["difference"]), "unit": row["unit"],
            })
    return values


def _freeze(tx, job):
    row, report = authorize(tx, job)
    if row.get("data_cutoff_at") is not None:
        return
    if report["report_type"] == "BATCH":
        from .quality_report_models import ReportCreate

        updated = reports.resolve_scope(
            tx,
            ReportCreate(client_command_id=uuid4(), report_type="BATCH", batch_id=report["batch_id"]),
            trusted=row["automatic"],
        )
        tx.execute(
            """UPDATE farm.quality_reports SET
unit_ids=%s,time_from=%s,time_to=%s,date_from=%s,date_to=%s,time_zone=%s WHERE
organization_id=%s AND report_id=%s""",
            (
                updated["unit_ids"],
                updated["time_from"],
                updated["time_to"],
                updated["date_from"],
                updated["date_to"],
                updated["time_zone"],
                tx.org,
                report["report_id"],
            ),
        )
        report.update(updated)
    cutoff = tx.one("SELECT clock_timestamp() AS value")["value"]
    tx.execute(
        """UPDATE farm.quality_report_jobs SET data_cutoff_at=%s WHERE organization_id=%s AND job_id=%s AND
lease_token=%s""",
        (cutoff, tx.org, job["job_id"], job["lease_token"]),
    )


def _prepare(tx, job, storage, *, heartbeat=None):
    # RC只读各语句可见续租；前后代际不变证明本次乐观快照一致，任何来源变化使其整体作废。
    row, report = authorize(tx, job, lock=False)
    if row.get("data_cutoff_at") is None:
        fail("DEPENDENCY_NOT_READY", "报告资料截止尚未冻结", 409)
    batch = (
        tx.one(
            """SELECT b.batch_code,b.status,p.lifecycle_issue_state,s.name AS species_name,s.quantity_unit
        FROM iot.production_batches b
        JOIN farm.batch_profiles p USING(batch_id) LEFT JOIN farm.species s ON s.species_id=p.species_id
        WHERE p.organization_id=%s AND b.batch_id=%s""",
            (tx.org, report["batch_id"]),
        )
        if report["batch_id"]
        else None
    )
    report["period_correction_only"] = bool(batch and batch["status"] == "ACTIVE")
    if report["period_correction_only"]:
        previous = (
            tx.one(
                """SELECT payload FROM farm.quality_report_versions WHERE organization_id=%s
            AND report_id=%s AND version=%s""",
                (tx.org, report["report_id"], report["latest_version"]),
            )
            if report.get("latest_version")
            else None
        )
        report["period_reference_sources"] = {
            kind: [
                str(item["source_id"])
                for item in (previous or {}).get("payload", {}).get("evidence", [])
                if item.get("kind") == kind
            ]
            for kind in ("LAB", "PHOTO")
        }
        report["period_reference_evidence"] = [
            item
            for item in (previous or {}).get("payload", {}).get("evidence", [])
            if item.get("kind") in {"LAB", "PHOTO"}
        ]
        from .quality_report_lab import previous_sample_references

        report["period_reference_sample_refs"] = previous_sample_references(
            (previous or {}).get("payload", {})
        )
    if report["report_type"] == "BATCH":
        report["batch_quantity_unit"] = (batch or {}).get("quantity_unit")
    snapshot = facts.extract(tx, report, row, storage, heartbeat=heartbeat)
    from .quality_report_comparison_snapshot import attach_comparison

    snapshot = attach_comparison(tx, report, row, snapshot, storage, heartbeat=heartbeat)
    report["has_structured_lab_samples"] = any(
        item.get("sample_id") for item in snapshot["summary"].get("lab", {}).get("documents", [])
    )
    org = tx.one("SELECT name FROM iot.organizations WHERE organization_id=%s", (tx.org,))
    units = tx.all(
        """SELECT u.unit_id,u.name,u.unit_type,s.name AS base_name
FROM farm.production_units u JOIN iot.stations s
USING(station_id) WHERE u.organization_id=%s AND u.unit_id=ANY(%s::uuid[]) ORDER BY u.unit_id""",
        (tx.org, report["unit_ids"]),
    )
    snapshot["scope"] = {
        "organization_id": str(tx.org),
        "organization_name": org["name"],
        "base_name": "、".join(sorted({unit["base_name"] for unit in units})),
        "unit_names": [unit["name"] for unit in units],
        "unit_ids": list(map(str, report["unit_ids"])),
        "batch_code": batch["batch_code"] if batch else None,
        "batch_status": batch["status"] if batch else None,
        "species_name": batch.get("species_name") if batch else None,
        "batch_lifecycle_issue_state": batch["lifecycle_issue_state"] if batch else None,
        "period_correction_only": report["period_correction_only"],
    }
    if report["report_type"] == "BATCH":
        snapshot["scope"]["unit_types"] = sorted(
            {str(unit.get("unit_type")) for unit in units if unit.get("unit_type")}
        )
        snapshot["scope"]["quantity_unit"] = (batch or {}).get("quantity_unit")
    if report.get("comparison_spec") is not None:
        snapshot["scope"]["comparison"] = report["comparison_spec"]
    snapshot["content_sha256"] = digest(
        {
            "facts": snapshot["content_sha256"],
            "scope": snapshot["scope"],
            "engine": ENGINE_VERSION,
            "template": _template_version(report),
        }
    )
    existing = tx.one(
        """SELECT version FROM farm.quality_report_versions WHERE organization_id=%s AND report_id=%s AND
content_sha256=%s""",
        (tx.org, report["report_id"], snapshot["content_sha256"]),
    )
    authorize(tx, job, lock=False)
    return {
        "job": row,
        "report": report,
        "snapshot": snapshot,
        "existing_version": existing["version"] if existing else None,
    }


def _interpret(service, actor, company, job, snapshot, admin_id):
    evidence = evidence_input(snapshot)
    try:
        clean, input_hash = llm.evidence_input(evidence)
    except (ValueError, TypeError):
        return {**llm.interpret(evidence, None), "evidence": []}

    def freeze(result):
        return {**result, "input_sha256": input_hash, "evidence": clean}

    summary = snapshot["summary"]
    summaries = [summary]
    if snapshot.get("comparison_reference"):
        summaries.append(snapshot["comparison_reference"]["summary"])
    if not any(
        item["production"]["records"]
        or item["monitoring"]["valid_samples"]
        or item.get("lab", {}).get("available_results", 0)
        or item.get("alerts", {}).get("count", 0)
        or item.get("weather", {}).get("observed", {}).get("valid_samples", 0)
        for item in summaries
    ):
        return freeze(
            {
                **llm.interpret(clean, None),
                "state": "NO_DATA",
                "reason": "暂无足够的生产、有效采样、检测结果或预警记录，未请求模型；程序报告已保留",
            }
        )
    provider = getattr(service, "quality_report_provider", None)
    if provider is None:
        return freeze(llm.interpret(clean, None))
    object_ids = [str(unit) for unit in (snapshot.get("scope") or {}).get("unit_ids") or []]
    # 先问 AI 会员，再记“已尝试”：被拒的结果不缓存，开通后同一份输入照常解读（收费服务连不上放行）
    decision = meter.check("QUALITY_REPORT_AI", tenant_id=str(company), object_ids=object_ids)
    if not decision.allowed:
        return freeze(llm.denied_result(decision.reason))

    def before(tx):
        row, _ = authorize(tx, job)
        if row.get("llm_result") is not None and row.get("llm_input_sha256") == input_hash:
            return {"cached": row["llm_result"]}
        if row.get("llm_attempted_at") is not None:
            return {"uncertain": True}
        previous = tx.one(
            """SELECT job_id,llm_attempted_at,llm_result FROM farm.quality_report_jobs
            WHERE organization_id=%s AND report_id=%s AND llm_input_sha256=%s AND job_id<>%s
            AND llm_attempted_at IS NOT NULL ORDER BY (llm_result IS NOT NULL) DESC,created_at DESC
            LIMIT 1""",
            (tx.org, row["report_id"], input_hash, row["job_id"]),
        )
        if previous and previous.get("llm_attempted_at") is not None:
            return (
                {"cached": previous["llm_result"]}
                if previous.get("llm_result") is not None
                else {"uncertain": True}
            )
        tx.execute(
            """UPDATE farm.quality_report_jobs
            SET llm_attempted_at=clock_timestamp(),llm_input_sha256=%s WHERE
organization_id=%s AND job_id=%s AND lease_token=%s""",
            (input_hash, tx.org, job["job_id"], job["lease_token"]),
        )
        return {"claimed": True}

    state = _run(service, actor, company, before, admin_id=admin_id)
    if "cached" in state:
        cached = dict(state["cached"])
        if cached.get("state") == "READY":
            try:
                if cached.get("input_sha256") != input_hash:
                    raise ValueError("旧输入与本次汇总不符")
                cached["items"] = llm.validate_items({"items": cached.get("items")}, clean)
            except (ValueError, TypeError, KeyError):
                cached.update(
                    state="REJECTED",
                    items=[],
                    reason="缓存解读未通过当前证据校验，未采用其正文；程序分析已保留",
                )
        return freeze(cached)
    if state.get("uncertain"):
        return freeze(
            {
                "state": "FAILED",
                "provider_code": None,
                "model": None,
                "prompt_version": llm.PROMPT_VERSION,
                "input_sha256": input_hash,
                "items": [],
                "reason": "原综合解读请求结果尚未确认，未重复调用；程序分析已保留",
            }
        )
    # 计量：模型回了但解读没被采用（state 不是 READY）记 REJECTED
    with billing_call(
        "QUALITY_REPORT_AI",
        tenant_id=str(company),
        source_id=str(job["job_id"]),
        attempt=job.get("attempts") or 1,
        object_ids=object_ids,
    ) as call:
        result = freeze(llm.interpret(clean, provider))
        if result.get("state") != "READY":
            call.reject()

    def cache(tx):
        current(tx, job)
        if llm.is_denied(result):
            # 预查放行、调模型时才被拒：模型没调用，撤掉“已尝试”标记、不缓存，免得以后显示“结果尚未确认”
            tx.execute(
                """UPDATE farm.quality_report_jobs SET llm_attempted_at=NULL,llm_input_sha256=NULL
WHERE organization_id=%s AND job_id=%s AND lease_token=%s AND llm_input_sha256=%s AND llm_result IS NULL""",
                (tx.org, job["job_id"], job["lease_token"], input_hash),
            )
            return
        tx.execute(
            """UPDATE farm.quality_report_jobs SET llm_result=%s WHERE organization_id=%s AND job_id=%s AND
lease_token=%s AND llm_input_sha256=%s""",
            (Jsonb(result), tx.org, job["job_id"], job["lease_token"], input_hash),
        )

    _run(service, actor, company, cache, admin_id=admin_id)
    return result


def _finish(tx, prepared, payload, file_path=None, snapshot_path=None):
    job, report, snapshot = prepared["job"], prepared["report"], prepared["snapshot"]
    row, current_report = authorize(tx, job)
    # 行锁+输入代际+租约共同防止旧快照覆盖新资料。旧失败文件不变成可下载正式资产。
    existing = tx.one(
        """SELECT version FROM farm.quality_report_versions WHERE organization_id=%s AND report_id=%s AND
content_sha256=%s""",
        (tx.org, report["report_id"], snapshot["content_sha256"]),
    )
    if existing:
        version = existing["version"]
    else:
        if file_path is None or snapshot_path is None:
            fail("DEPENDENCY_NOT_READY", "报告文件尚未生成完成", 409)
        version = tx.one(
            """SELECT coalesce(max(version),0)+1 AS value FROM farm.quality_report_versions WHERE
organization_id=%s AND report_id=%s""",
            (tx.org, report["report_id"]),
        )["value"]
        if payload["version"] != version:
            fail("REPORT_INPUT_SUPERSEDED", "报告版本已变化，原文件不覆盖新版", 409)
        tx.insert(
            "media_assets",
            {
                "asset_id": payload["asset_id"],
                "organization_id": tx.org,
                "uploaded_by": job["created_by"],
                "client_asset_id": uuid4(),
                "object_key": str(payload["asset_id"]),
                "sha256": payload["pdf_sha256"],
                "content_type": "application/pdf",
                "byte_size": file_path.stat().st_size,
                "upload_state": "VERIFIED",
                "upload_purpose": "QUALITY_REPORT",
            },
        )
        tx.insert(
            "quality_report_versions",
            {
                "organization_id": tx.org,
                "report_id": report["report_id"],
                "version": version,
                "input_generation": row["target_generation"],
                "content_sha256": snapshot["content_sha256"],
                "sources_sha256": payload["sources_sha256"],
                "pdf_sha256": payload["pdf_sha256"],
                "asset_id": payload["asset_id"],
                "snapshot_key": snapshot_path.name,
                "snapshot_sha256": _file_sha256(snapshot_path),
                "unit_ids": report["unit_ids"],
                "data_cutoff_at": snapshot["data_cutoff_at"],
                "payload": Jsonb(serializable(payload)),
            },
        )
        source_rows = [
            {
                "position": index,
                "kind": item["kind"],
                "source_id": item["source_id"],
                "revision_id": item.get("revision_id"),
                "label": item["label"],
            }
            for index, item in enumerate(payload["evidence"])
        ]
        if isinstance(getattr(tx, "connection", None), psycopg.Connection):
            tx.execute(
                """INSERT INTO farm.quality_report_sources
                (organization_id,report_id,version,position,kind,source_id,revision_id,label)
                SELECT %s,%s,%s,e.position,e.kind,e.source_id,e.revision_id,e.label
                FROM jsonb_to_recordset(%s::jsonb) e(position integer,kind text,source_id text,
                revision_id uuid,label text)""",
                (tx.org, report["report_id"], version, Jsonb(serializable(source_rows))),
            )
        else:
            for item in source_rows:
                tx.insert(
                    "quality_report_sources",
                    {"organization_id": tx.org, "report_id": report["report_id"], "version": version, **item},
                )
    updated = tx.one(
        """UPDATE farm.quality_reports SET
latest_version=%s,pending_update=false,updated_at=clock_timestamp() WHERE organization_id=%s AND
report_id=%s AND expected_generation=%s RETURNING report_id""",
        (version, tx.org, report["report_id"], row["target_generation"]),
    )
    if not updated:
        fail("REPORT_INPUT_SUPERSEDED", "有较新资料，旧任务不得覆盖当前报告", 409)
    tx.execute(
        """UPDATE farm.quality_report_jobs SET
status='SUCCEEDED',result_version=%s,lease_until=NULL,error='',updated_at=clock_timestamp()
WHERE organization_id=%s AND job_id=%s AND lease_token=%s""",
        (version, tx.org, job["job_id"], job["lease_token"]),
    )
    return version


def run_once(service, actor_id, organization_id, job_id=None, *, raise_errors=False):
    claimed = _run(service, actor_id, organization_id, lambda tx: claim(tx, job_id))
    if not claimed:
        return {"processed": False}
    actor = actor_id if claimed["automatic"] else claimed["created_by"]
    admin_id = None if claimed["automatic"] else claimed.get("admin_user_id")
    try:
        _run(service, actor, organization_id, lambda tx: _freeze(tx, claimed), admin_id=admin_id)
        prepared = _run(
            service,
            actor,
            organization_id,
            lambda tx: _prepare(
                tx,
                claimed,
                service.private_storage_root,
                heartbeat=lambda: _run(
                    service,
                    actor,
                    organization_id,
                    lambda current_tx: renew(current_tx, claimed),
                    admin_id=admin_id,
                ),
            ),
            admin_id=admin_id,
            read_only=True,
        )
        if prepared["existing_version"]:
            version = _run(
                service, actor, organization_id, lambda tx: _finish(tx, prepared, {}), admin_id=admin_id
            )
            return {"processed": True, "job_id": claimed["job_id"], "status": "SUCCEEDED", "version": version}
        snapshot, report = prepared["snapshot"], prepared["report"]
        _run(service, actor, organization_id, lambda tx: renew(tx, claimed), admin_id=admin_id)
        narrative = _interpret(service, actor, organization_id, claimed, snapshot, admin_id)
        _run(service, actor, organization_id, lambda tx: renew(tx, claimed), admin_id=admin_id)
        version = _run(
            service,
            actor,
            organization_id,
            lambda tx: tx.one(
                """SELECT coalesce(max(version),0)+1 AS value FROM farm.quality_report_versions WHERE
organization_id=%s AND report_id=%s""",
                (organization_id, report["report_id"]),
            )["value"],
            admin_id=admin_id,
        )
        asset_id = uuid4()
        payload = {
            "report_id": report["report_id"],
            "version": version,
            "status": "FORMAL",
            "title": report["title"],
            **{key: report[key] for key in ("date_from", "date_to", "time_from", "time_to", "time_zone")},
            "data_cutoff_at": snapshot["data_cutoff_at"],
            "created_at": datetime.now(UTC),
            "asset_id": asset_id,
            "content_sha256": snapshot["content_sha256"],
            "sources_sha256": digest(snapshot["basis"]),
            "engine_version": ENGINE_VERSION,
            "template_version": _template_version(report),
            "summary": snapshot["summary"],
            "test_only": snapshot["summary"]["test_only"],
            "scope": snapshot["scope"],
            "narrative": narrative,
            "evidence": snapshot["evidence"],
        }
        for item in evidence_input(snapshot):
            payload["evidence"].append(
                {
                    "id": item["id"],
                    "kind": "AGGREGATE",
                    "label": item["label"],
                    "source_id": item["id"],
                    "revision_id": None,
                }
            )
        from .quality_report_pdf import render_report

        file_path = service.private_storage_root / str(asset_id)
        render_report(serializable(payload), file_path)
        file_path.chmod(0o600)
        payload["pdf_sha256"] = _file_sha256(file_path)
        snapshot_path = service.private_storage_root / ("report-snapshot-" + str(asset_id) + ".json.gz")
        with gzip.open(snapshot_path, "wt", encoding="utf-8") as output:
            json.dump(serializable(snapshot), output, ensure_ascii=False, sort_keys=True)
        snapshot_path.chmod(0o600)
        version = _run(
            service,
            actor,
            organization_id,
            lambda tx: _finish(tx, prepared, payload, file_path, snapshot_path),
            admin_id=admin_id,
        )
        return {"processed": True, "job_id": claimed["job_id"], "status": "SUCCEEDED", "version": version}
    except Exception as error:
        retryable = isinstance(error, (OSError, psycopg.OperationalError, psycopg.InterfaceError)) or (
            isinstance(error, FarmError) and error.status >= 500
        )
        retry_delay = (
            RETRY_SECONDS * claimed["attempts"] if retryable and claimed["attempts"] < MAX_ATTEMPTS else 0
        )
        message = (
            error.message
            if isinstance(error, FarmError)
            else "报告生成未完成，请检查服务端诊断；原资料与旧版仍保留"
        )
        if retry_delay:
            message = "报告生成暂未完成，将自动重试；原资料与旧版仍保留"

        def failure(tx):
            # FAILED 保留退避时间，避免与来源变更新建的唯一 PENDING 行冲突。
            tx.execute(
                """UPDATE farm.quality_report_jobs SET
status='FAILED',error=%s,lease_until=CASE WHEN %s>0 THEN clock_timestamp()+%s*interval '1 second'
ELSE NULL END,updated_at=clock_timestamp() WHERE organization_id=%s
AND job_id=%s AND lease_token=%s AND status='RUNNING'""",
                (message, retry_delay, retry_delay, tx.org, claimed["job_id"], claimed["lease_token"]),
            )

        _run(service, actor, organization_id, failure, admin_id=admin_id)
        if raise_errors:
            raise
        return {"processed": True, "job_id": claimed["job_id"],
                "status": "PENDING" if retry_delay else "FAILED", "error": message}


def run_forever(service, actor_id, organization_id, *, interval_seconds=2, stop_event=None):
    if type(interval_seconds) is not int or interval_seconds < 1:
        raise ValueError("报告轮询间隔须为正整数秒")
    stopping = stop_event or threading.Event()
    while not stopping.is_set():
        try:
            value = run_once(service, actor_id, organization_id)
        except Exception:
            logging.getLogger(__name__).error("报告任务暂未完成，请核对持久状态")
            value = {}
        stopping.wait(0 if value.get("processed") else interval_seconds)
