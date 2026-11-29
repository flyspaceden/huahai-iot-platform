"""报告内部事实快照与全量流式采样；HTTP只返回汇总投影。"""

import gzip
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import psycopg

from . import point_profiles
from . import quality_report_lab as lab_analysis
from .models import measure_labels
from .quality_report_analysis import SamplingAnalysis, instant, number, partition_alerts, production_summary
from .repository import digest, fail, serializable


def period_alerts(tx, unit_ids, time_from, time_to, intervals):
    """期间预警清单（新预警表）：指标、阈值、峰值、持续、处理措施与处理人。

    进行中的算到现在仍未结束；已恢复按恢复时间、已关闭按关闭时间判断是否与报告区间重叠。
    event_id 沿用旧字段名（= alert_id），报告对比按它去重。
    """
    from .alert_settings import _metric_lookup, _num

    rows = tx.all(
        """SELECT a.alert_id AS event_id,a.unit_id,a.kind,a.metric_code,a.severity,a.condition,a.handling,
 a.opened_at AS triggered_at,a.recovered_at,c.closed_at,a.closed_reason,a.peak_value,a.last_value,
 a.threshold_text,a.claimed_at,a.handled_at,hb.display_name AS handled_by_name,
 h.measures,h.note AS handle_note,u.name AS unit_name,st.name AS base_name
 FROM farm.alerts a
 LEFT JOIN farm.production_units u ON u.organization_id=a.organization_id AND u.unit_id=a.unit_id
 LEFT JOIN iot.stations st ON st.organization_id=a.organization_id
   AND st.station_id=coalesce(a.station_id,u.station_id)
 LEFT JOIN farm.business_users hb ON hb.user_id=a.handled_by
 LEFT JOIN LATERAL (SELECT max(l.at) AS closed_at FROM farm.alert_logs l
   WHERE l.organization_id=a.organization_id AND l.alert_id=a.alert_id
   AND l.kind IN ('CLOSED','RULE_CHANGED')) c ON a.condition='CLOSED'
 LEFT JOIN LATERAL (SELECT l2.measures,l2.note FROM farm.alert_logs l2
   WHERE l2.organization_id=a.organization_id AND l2.alert_id=a.alert_id AND l2.kind='HANDLED'
   ORDER BY l2.at DESC,l2.log_id DESC LIMIT 1) h ON true
 WHERE a.organization_id=%s AND a.unit_id=ANY(%s::uuid[]) AND a.opened_at<%s
 AND (a.condition='ACTIVE' OR coalesce(a.recovered_at,c.closed_at,a.opened_at)>=%s)
 ORDER BY a.opened_at,a.alert_id""",
        (tx.org, unit_ids, time_to, time_from),
    )
    metrics = _metric_lookup()
    result = []
    for row in rows:
        ended = row["recovered_at"] or row["closed_at"]
        if not any(
            instant(row["triggered_at"]) < right and (ended is None or instant(ended) >= left)
            for left, right in intervals.get(str(row["unit_id"]), [])
        ):
            continue
        device = row["kind"] == "DEVICE"
        meta = metrics.get(row["metric_code"], {})
        name = "设备离线" if device else (meta.get("name") or str(row["metric_code"]))
        result.append(
            {
                **row,
                "alert_type": row["kind"],
                "title": name if device else name + "预警",
                "metric_name": None if device else name,
                "metric_unit": None if device else meta.get("unit"),
                "status": "ACTIVE" if row["condition"] == "ACTIVE" else row["condition"],
                "recovered_at": ended,
                "end_kind": None if ended is None else ("RECOVERED" if row["recovered_at"] else "CLOSED"),
                "peak_value": _num(row["peak_value"]),
                "last_value": _num(row["last_value"]),
                "measures": list(row["measures"] or []),
                "measure_labels": measure_labels(row["measures"]),
                "source_type": "ALERT_ENGINE",
                "test_only": False,
            }
        )
    return result


class PeriodPeaks:
    """报告里的预警“峰值”按本报告区间算（T6 M4）。

    预警表里的 peak_value 是整个预警生命周期的最差值：预警跨出报告区间（区间开始前已发生、或区间结束后仍未结束）时，
    它可能来自区间之外，而且之后还会变。这类预警改用本报告冻结的采样流，在“预警与本区间重叠的那一段”里
    取同一塘同一指标的最差值（口径与评价器一致：设备读数、归属已核实、质量合格）；该段没有可用读数时不写峰值。
    完全落在区间内的预警，生命周期峰值就是本期峰值，保持原值。
    """

    def __init__(self, alerts, time_from, time_to):
        self.left, self.right = instant(time_from), instant(time_to)
        self.tracked = {}
        for row in alerts:
            if row.get("kind") != "WATER" or row.get("metric_code") is None:
                continue
            opened = instant(row["triggered_at"])
            ended = instant(row["recovered_at"]) if row.get("recovered_at") else None
            if opened >= self.left and ended is not None and ended <= self.right:
                continue  # 完全在区间内
            window = (max(opened, self.left), min(ended or self.right, self.right))
            key = (str(row["unit_id"]), int(row["metric_code"]))
            self.tracked.setdefault(key, []).append({"row": row, "window": window, "low": None, "high": None})

    def add(self, unit_id, reading, at):
        frozen = reading.get("frozen") or {}
        code = frozen.get("metric_code")
        if code is None or not self.tracked:
            return
        entries = self.tracked.get((str(unit_id), int(code)))
        if not entries:
            return
        provenance = reading.get("provenance") or reading.get("collection_provenance") or {}
        if (
            frozen.get("source_type") != "DEVICE"
            or frozen.get("quality") != "GOOD"
            or provenance.get("resolution_state") != "RESOLVED"
        ):
            return
        value = number(frozen.get("value", frozen.get("value_text")))
        if value is None:
            return
        for entry in entries:
            start, end = entry["window"]
            if start <= at <= end:
                entry["low"] = value if entry["low"] is None else min(entry["low"], value)
                entry["high"] = value if entry["high"] is None else max(entry["high"], value)

    @staticmethod
    def _side(row):
        text = row.get("threshold_text") or ""
        low, high = "低于" in text, "高于" in text
        if low != high:
            return "LOW" if low else "HIGH"
        return None

    def apply(self):
        from .alert_settings import _num

        for entries in self.tracked.values():
            for entry in entries:
                row, low, high = entry["row"], entry["low"], entry["high"]
                if low is None:
                    row["peak_value"] = None
                    continue
                side = self._side(row)
                if side is None:
                    # 说明里看不出方向：取离生命周期最差值更近的一端（最差值本身就在某一端之外）
                    lifetime = number(row.get("peak_value"))
                    near_low = lifetime is not None and abs(lifetime - low) <= abs(lifetime - high)
                    side = "LOW" if near_low else "HIGH"
                row["peak_value"] = _num(low if side == "LOW" else high)


def current_sources(tx):
    return tx.all(
        """SELECT r.record_id,r.revision_id,r.occurred_at,e.event_type,
        coalesce((SELECT
        jsonb_agg(jsonb_build_object('batch_id',i.batch_id,'intake_id',i.intake_id,
          'cycle_id',l.cycle_id,'unit_id',c.unit_id,'arrival_at',i.arrival_at,'species_id',i.species_id))
          FROM farm.batch_intakes i JOIN farm.production_event_lines l ON
          l.line_id=i.source_line_id
          JOIN farm.unit_cycles c ON c.cycle_id=l.cycle_id WHERE
          l.revision_id=r.revision_id),'[]') AS intakes,
        coalesce((SELECT jsonb_agg(jsonb_build_object('from_cycle_id',x.from_cycle_id,
          'to_cycle_id',x.to_cycle_id,'unit_id',c.unit_id)) FROM farm.lineage_edges x
          JOIN farm.unit_cycles c ON c.cycle_id=x.to_cycle_id WHERE
          x.revision_id=r.revision_id),'[]') AS edges
        FROM farm.production_events e JOIN farm.record_revisions r USING(revision_id)
        JOIN farm.business_records b ON b.current_revision_id=r.revision_id AND
        b.organization_id=r.organization_id
        WHERE r.organization_id=%s AND r.operation<>'VOID' AND e.event_type
        IN('STOCK','SUPPLEMENT','TRANSFER')
        ORDER BY r.occurred_at,CASE WHEN e.event_type='TRANSFER' THEN 1 ELSE 0
        END,r.received_at,r.revision_id""",
        (tx.org,),
    )


def batch_arrivals(facts, batch_id):
    """来源集合的首次实际到塘时刻；不是cycle开塘日或解释版本失效日。"""
    cycles, arrivals, evidence = set(), {}, []
    for row in facts:
        if row["event_type"] in {"STOCK", "SUPPLEMENT"}:
            selected = [item for item in row["intakes"] if str(item["batch_id"]) == str(batch_id)]
        else:
            selected = [item for item in row["edges"] if str(item["from_cycle_id"]) in cycles]
        for item in selected:
            cycle = str(item.get("cycle_id") or item.get("to_cycle_id"))
            cycles.add(cycle)
            unit = str(item["unit_id"])
            at = instant(row["occurred_at"])
            arrivals[unit] = min(arrivals.get(unit, at), at)
            evidence.append(
                {
                    "record_id": row["record_id"],
                    "revision_id": row["revision_id"],
                    "cycle_id": cycle,
                    "unit_id": unit,
                    "occurred_at": at,
                }
            )
    return arrivals, evidence


def epoch_ms_ceil(at):
    delta = instant(at) - datetime(1970, 1, 1, tzinfo=UTC)
    micros = (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds
    return (micros + 999) // 1000


def _stream(tx, sql, params):
    # 实际Postgres使用服务器游标，内存SQL适配仍执行同一SELECT。
    if isinstance(getattr(tx, "connection", None), psycopg.Connection):
        with tx.connection.cursor(name="report_" + uuid4().hex) as cursor:
            cursor.itersize = 2000
            cursor.execute(sql, params)
            yield from cursor
    else:
        yield from tx.all(sql, params)


def lab_documents(tx, unit_ids, batch_id):
    """报告引用的机构检测原件：只取检测报告（资质证照 / 其他资料不进报告）。"""
    return tx.all(
        """SELECT d.document_id,v.version,v.payload,v.asset_id,a.sha256,a.byte_size,a.content_type
        FROM farm.lab_documents d JOIN farm.lab_document_versions v
        ON v.organization_id=d.organization_id AND v.document_id=d.document_id AND
        v.version=d.current_version
        JOIN farm.media_assets a ON a.organization_id=v.organization_id AND
        a.asset_id=v.asset_id
        WHERE d.organization_id=%s AND d.status='ACTIVE' AND d.category='LAB_REPORT' AND
        (d.unit_ids && %s::uuid[] OR d.batch_id=%s OR EXISTS(
        SELECT 1 FROM farm.lab_document_samples s WHERE s.organization_id=d.organization_id
        AND s.document_id=d.document_id AND s.active AND s.batch_id=%s)) ORDER BY d.document_id""",
        (tx.org, unit_ids, batch_id, batch_id),
    )


def extract(tx, report, job, storage_root, *, heartbeat=None, selected_window="CURRENT"):
    if selected_window not in {"CURRENT", "REFERENCE"} or (
        selected_window == "REFERENCE" and report.get("comparison_spec") is None
    ):
        fail("VALIDATION_FAILED", "报告比较窗口无效", 422)
    if selected_window == "REFERENCE" and (
        not isinstance(report["comparison_spec"], dict)
        or any(
            report.get(key) != report["comparison_spec"].get(key)
            for key in (
                "time_from",
                "time_to",
                "time_zone",
                "date_from",
                "date_to",
            )
        )
    ):
        fail("VALIDATION_FAILED", "对照资料窗口与冻结方案不一致", 422)
    unit_ids = list(report["unit_ids"])
    units = tx.all(
        """SELECT u.*,s.name AS base_name,to_jsonb(s)->>'source_type' AS station_source_type,
        coalesce(to_jsonb(s)->>'data_truth',to_jsonb(s)->'metadata'->>'data_truth') AS
        station_data_truth
        FROM farm.production_units u JOIN iot.stations s USING(station_id)
        WHERE u.organization_id=%s AND u.unit_id=ANY(%s::uuid[]) ORDER BY u.unit_id""",
        (tx.org, unit_ids),
    )
    if len(units) != len(unit_ids):
        fail("DEPENDENCY_NOT_READY", "报告对象资料未完整读取", 409)
    from .quality_report_labels import business_labels

    labels = business_labels(report, units)
    arrivals, lineage = (
        ({}, [])
        if report["report_type"] == "POND_PERIOD"
        else batch_arrivals(
            [
                row
                for row in current_sources(tx)
                if not report.get("period_correction_only")
                or instant(row["occurred_at"]) < instant(report["time_to"])
            ],
            report["batch_id"],
        )
    )
    cycles = (
        {
            str(row["cycle_id"]): row
            for row in tx.all(
                """SELECT cycle_id,unit_id,opened_at,closed_at,state FROM farm.unit_cycles
                WHERE organization_id=%s
AND unit_id=ANY(%s::uuid[])""",
                (tx.org, unit_ids),
            )
        }
        if report["report_type"] == "BATCH"
        else {}
    )
    intervals = {}
    for unit in units:
        key = str(unit["unit_id"])
        start = instant(report["time_from"])
        if report["report_type"] == "BATCH":
            if key not in arrivals:
                continue
            start = max(start, arrivals[key])
        if report["report_type"] == "POND_PERIOD":
            intervals[key] = [(start, instant(report["time_to"]))]
        else:
            pieces = []
            for item in lineage:
                if item["unit_id"] != key:
                    continue
                cycle = cycles.get(str(item["cycle_id"]))
                if not cycle or cycle["state"] == "VOIDED":
                    continue
                left = max(start, instant(item["occurred_at"]))
                right = min(
                    instant(report["time_to"]),
                    instant(cycle["closed_at"]) + timedelta(microseconds=1)
                    if cycle["closed_at"]
                    else instant(report["time_to"]),
                )
                if left < right:
                    pieces.append((left, right))
            # 同一来源的多个引入证据可能重叠；合并区间避免重复读取同一样本。
            merged = []
            for left, right in sorted(set(pieces)):
                if merged and left <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], right))
                else:
                    merged.append((left, right))
            intervals[key] = merged

    def within(unit_id, at):
        return any(left <= instant(at) < right for left, right in intervals.get(str(unit_id), []))

    records = tx.all(
        """SELECT
r.record_id,r.revision_id,r.occurred_at,r.received_at,r.business_date,r.review_requirement,r.payload_hash,
        e.event_type,coalesce((SELECT decision FROM farm.record_reviews v WHERE
        v.revision_id=r.revision_id
        ORDER BY v.reviewed_at DESC LIMIT 1),CASE WHEN r.review_requirement='REQUIRED'
        THEN 'PENDING'
        ELSE r.review_requirement END) AS review_state,
        coalesce((SELECT jsonb_agg(to_jsonb(l)||jsonb_build_object('weight_kg',l.weight_kg::text))
        FROM farm.production_record_locations l
        WHERE l.revision_id=r.revision_id AND l.unit_id=ANY(%s::uuid[])),'[]') AS lines,
        coalesce((SELECT jsonb_agg(to_jsonb(m)) FROM farm.material_uses m
        WHERE m.feeding_event_revision_id=r.revision_id),'[]')
        || coalesce((SELECT jsonb_agg(to_jsonb(f)||jsonb_build_object('unreconciled',true))
        FROM farm.feed_record_lines f WHERE f.revision_id=r.revision_id),'[]') AS feeds
        FROM farm.production_events e JOIN farm.record_revisions r USING(revision_id)
        JOIN farm.business_records b ON b.current_revision_id=r.revision_id
        WHERE r.organization_id=%s AND r.operation<>'VOID' AND r.occurred_at>=%s AND
        r.occurred_at<%s
        AND EXISTS(SELECT 1 FROM farm.production_record_locations l
        WHERE l.revision_id=r.revision_id AND l.unit_id=ANY(%s::uuid[])) ORDER BY
        r.occurred_at,r.revision_id""",
        (unit_ids, tx.org, report["time_from"], report["time_to"], unit_ids),
    )
    filtered = []
    for row in records:
        row["lines"] = [
            line
            for line in row["lines"]
            if str(line["unit_id"]) in intervals and within(line["unit_id"], row["occurred_at"])
        ]
        if row["lines"]:
            filtered.append(row)
    discrepancies = tx.all(
        """SELECT record_id,revision_id,resource_kind,resource_id,reason_code,
        expected_value,recorded_value,difference,status FROM farm.record_discrepancies
        WHERE organization_id=%s AND revision_id=ANY(%s::uuid[]) AND status='OPEN'
        ORDER BY revision_id,resource_kind,resource_id,reason_code""",
        (tx.org, [row["revision_id"] for row in filtered]),
    )
    photos = tx.all(
        """SELECT
p.photo_id,p.asset_id,p.record_id,a.assignment_id,a.assignment_version,a.unit_id,a.cycle_id,
        c.revision_id,c.effective_capture_at,c.time_basis,c.category_code,
        media.sha256 AS original_sha256,media.byte_size,media.content_type,
        d.capture_date_id,d.date_version,d.capture_local_date,d.time_zone,d.basis
        FROM farm.photo_records p JOIN farm.media_assets media ON media.asset_id=p.asset_id
        AND media.organization_id=p.organization_id JOIN farm.business_records b USING(record_id)
        JOIN farm.record_revisions r ON r.revision_id=b.current_revision_id
        JOIN farm.photo_content_revisions c ON c.revision_id=r.revision_id
        JOIN farm.photo_assignment_revisions a ON
        a.assignment_id=p.current_assignment_id
        LEFT JOIN farm.photo_capture_date_revisions d ON
        d.capture_date_id=p.current_capture_date_id
        WHERE p.organization_id=%s AND a.unit_id=ANY(%s::uuid[]) AND r.operation<>'VOID'
        AND (c.effective_capture_at IS NULL OR c.effective_capture_at>=%s AND
        c.effective_capture_at<%s)
        ORDER BY p.photo_id""",
        (tx.org, unit_ids, report["time_from"], report["time_to"]),
    )
    photos = [
        row
        for row in photos
        if row["effective_capture_at"] is None or within(row["unit_id"], row["effective_capture_at"])
    ]
    if report.get("period_correction_only"):
        previous_photos = set(report.get("period_reference_sources", {}).get("PHOTO", []))
        photos = [
            row
            for row in photos
            if row["effective_capture_at"] is not None or str(row["photo_id"]) in previous_photos
        ]
    lab = lab_documents(tx, unit_ids, report.get("batch_id"))
    lab = lab_analysis.expand_documents(lab, report)
    applicable_lab = []
    uncertain_lab = set()
    for document in lab:
        sample = document["payload"].get("sample", {})
        ids = document["payload"].get("unit_ids", [])
        if not lab_analysis.retained_in_original_window(document, report):
            continue
        if lab_analysis.declared_batch(document, report):
            if (
                report.get("period_correction_only")
                and sample.get("sample_date")
                and not lab_analysis.date_only_fully_in_report(sample, report)
            ):
                uncertain_lab.add(lab_analysis.sample_reference(document))
            if not lab_analysis.sample_day(sample, report["time_zone"]):
                uncertain_lab.add(lab_analysis.sample_reference(document))
            applicable_lab.append(document)
            continue
        if sample.get("sampled_at"):
            applicable = any(within(identity, sample["sampled_at"]) for identity in ids)
            if not applicable:
                continue
        elif sample.get("sample_date"):
            from datetime import date, time

            day = date.fromisoformat(str(sample["sample_date"]))
            zone = ZoneInfo(report["time_zone"])
            first = datetime.combine(day, time.min, zone).astimezone(UTC)
            last = datetime.combine(day + timedelta(days=1), time.min, zone).astimezone(UTC)
            applicable = any(
                first < right and last > left
                for identity in ids
                for left, right in intervals.get(str(identity), [])
            )
            if not applicable:
                continue
            if not any(
                left <= first and last <= right
                for identity in ids
                for left, right in intervals.get(str(identity), [])
            ):
                uncertain_lab.add(lab_analysis.sample_reference(document))
        else:
            uncertain_lab.add(lab_analysis.sample_reference(document))
        applicable_lab.append(document)
    lab = applicable_lab
    future_lab, cutoff_uncertain_lab = set(), set()
    cutoff = instant(job["data_cutoff_at"])
    cutoff_day = cutoff.astimezone(ZoneInfo(report["time_zone"])).date().isoformat()
    for document in lab:
        sample = document["payload"].get("sample", {})
        reference = lab_analysis.sample_reference(document)
        day = lab_analysis.sample_day(sample, report["time_zone"])
        if (sample.get("sampled_at") and instant(sample["sampled_at"]) > cutoff) or (
            day and day > cutoff_day
        ):
            future_lab.add(reference)
        elif not sample.get("sampled_at") and day == cutoff_day:
            cutoff_uncertain_lab.add(reference)
    standards = [
        row["payload"]
        for row in tx.all(
            """SELECT payload FROM farm.report_standard_versions WHERE organization_id=%s ORDER BY
standard_id,version""",
            (tx.org,),
        )
    ]
    alerts = period_alerts(tx, unit_ids, report["time_from"], report["time_to"], intervals)
    alerts, excluded_test_alerts = partition_alerts(alerts)
    peaks = PeriodPeaks(alerts, report["time_from"], report["time_to"])
    # 全量块保同一截止；块间续租、前后代际校验防止发布混合来源，跨31天不借曲线分桶。
    stats = SamplingAnalysis(
        report["time_zone"],
        report["time_from"],
        report["time_to"],
        comparison=report.get("comparison_spec") is not None,
    )
    chunk_path = Path(storage_root) / (
        "report-evidence-" + str(job["job_id"]) + "-" + uuid4().hex + ".jsonl.gz"
    )
    raw_context = (
        tx.one(
            "SELECT farm.quality_report_point_context(%s,%s) AS value",
            (job["job_id"], job["lease_token"]),
        )
        if selected_window == "CURRENT"
        else tx.one(
            "SELECT farm.quality_report_window_context(%s,%s,%s) AS value",
            (job["job_id"], job["lease_token"], "REFERENCE"),
        )
    )["value"]
    context = {"changes": raw_context["point_changes"]}
    positions = {}
    count, observation_content = 0, hashlib.sha256()
    with gzip.open(chunk_path, "wt", encoding="utf-8") as output:
        for unit in units:
            key = str(unit["unit_id"])
            if key not in intervals:
                continue
            for start, last in intervals[key]:
                while start < last:
                    until = min(start + timedelta(days=31), last)
                    if heartbeat:
                        heartbeat()
                    sql = """SELECT * FROM farm.quality_report_channel_rows(%s,%s,%s,%s,%s)
                    ORDER BY observed_at_ms,event_id"""
                    for reading in _stream(
                        tx,
                        sql,
                        (
                            job["job_id"],
                            job["lease_token"],
                            key,
                            epoch_ms_ceil(start),
                            epoch_ms_ceil(until),
                        ),
                    ):
                        reading["unit_id"] = key
                        reading["station_source_type"] = unit.get("station_source_type")
                        reading["station_data_truth"] = unit.get("station_data_truth")
                        at = datetime.fromtimestamp(reading["observed_at_ms"] / 1000, UTC)
                        profile = point_profiles.resolve_profile(
                            key, reading["frozen"]["point_id"], at, context, reading.get("provenance")
                        )
                        reading["position"] = {**profile, "version": profile.get("profile_version")}
                        positions[(key, str(reading["frozen"]["point_id"]))] = {
                            "attribution": reading.get("provenance"),
                            "observed_at": at,
                            "profile": profile,
                        }
                        from huahai_iot.metric_catalog import current_snapshot

                        binding = current_snapshot().get(reading["frozen"].get("metric_code"))
                        if binding:
                            reading["metric_label"] = binding.definition.name
                        stats.add(reading)
                        peaks.add(key, reading, at)
                        line = (
                            json.dumps(serializable(reading), ensure_ascii=False, separators=(",", ":"))
                            + "\n"
                        )
                        output.write(line)
                        # 内容去重只含测量原值和区间内的历史位置。
                        # gzip时钟、文件名和当前设备指针不参与语义指纹。
                        stable = {
                            "event_id": reading["event_id"],
                            "unit_id": key,
                            "frozen": reading["frozen"],
                            "position_epoch": profile.get("position_epoch"),
                            "profile_version": profile.get("profile_version"),
                            "profile_state": profile.get("state"),
                        }
                        observation_content.update(
                            json.dumps(serializable(stable), sort_keys=True, ensure_ascii=False).encode()
                        )
                        count += 1
                        if heartbeat and count % 2000 == 0:
                            heartbeat()
                    start = until
    peaks.apply()  # 跨出区间的预警：峰值改为本区间内的最差值
    chunk_path.chmod(0o600)
    chunk_sha = hashlib.sha256(chunk_path.read_bytes()).hexdigest()
    issues = []
    limitations = [
        {
            "code": "COMPARISON_NOT_IMPLEMENTED",
            "message": "本版未作上一时段对比，不推断同比或环比",
            "evidence_ids": [],
        }
    ]
    if not filtered:
        issues.append(
            {
                "code": "NO_PRODUCTION_RECORDS",
                "message": "本区间暂无已记生产作业，现场实际总量仍需补充记录",
                "evidence_ids": [],
            }
        )
    if discrepancies:
        issues.append(
            {
                "code": "OPEN_SOURCE_DISCREPANCIES",
                "message": "所引用作业有" + str(len(discrepancies)) + "项账实或日期差异待核对",
                "evidence_ids": [],
            }
        )
    test_only = any(
        unit.get("station_source_type") == "TEST_GENERATOR" or unit.get("station_data_truth") == "TEST_ONLY"
        for unit in units
    )
    if test_only:
        limitations.append(
            {"code": "SYNTHETIC_DATA", "message": "合成测试资料，不代表现场质量检测", "evidence_ids": []}
        )
    if report["report_type"] == "BATCH":
        limitations.append(
            {
                "code": "MIXED_BATCH_NOT_APPORTIONED",
                "message": (
                    "转入混养后，死亡、捕捞和投喂按涉及塘口的现场记录列示；不分摊为该原批次的精确数量"
                     if not labels or labels["unit"] == "塘口" else
                     "混合养殖后，死亡、" + labels["harvest"] + "和投喂按涉及" + labels["unit"]
                     + "的现场记录列示；不分摊为该原批次的精确数量"
                ),
                "evidence_ids": [],
            }
        )
    from .quality_standard_source import report_source_availability

    source_available = report_source_availability(storage_root)
    lab_summary = lab_analysis.summarize(
        lab, report, standards, uncertain_lab, future_lab, cutoff_uncertain_lab,
        source_available=source_available,
    )
    if labels and labels["unit"] != "塘口":
        notes = {
            "塘级样本": labels["unit"] + "样本",
            "本塘所列样本，不保证整塘全部产品": ("本" + labels["unit"] + "所列样本，不保证"
                                           + labels["whole_unit"] + "全部产品"),
            "批次关联资料，未证明采自本塘": "批次关联资料，未证明采自本" + labels["unit"],
        }
        for item in [*lab_summary.get("documents", []), *lab_summary.get("results", [])]:
            note = item.get("scope_note")
            if isinstance(note, str):
                for old, new in notes.items():
                    if note.startswith(old):
                        updated = new + note[len(old):]
                        if item.get("reason") == note and item.get("subject_scope") in {
                            "POND_CONTEXT_SAMPLE", "BATCH_CONTEXT_SAMPLE",
                        }:
                            item["reason"] = updated
                        item["scope_note"] = updated
                        break
    comparisons = lab_summary["results"]
    if any(
        clause.get("source_evidence_state") == "INCOMPLETE"
        for result in comparisons for clause in result.get("comparisons", [])
    ):
        issues.append(
            {
                "code": "STANDARD_EVIDENCE_INCOMPLETE",
                "message": "部分标准依据不完整；数值比较仅供参考，不能据此判定符合标准",
                "evidence_ids": [],
            }
        )
    if future_lab:
        issues.append(
            {
                "code": "FUTURE_SAMPLE_DATE",
                "message": "部分资料的采样时间晚于截止，已保留原件与声明，未作为已发生合格结果",
                "evidence_ids": [],
            }
        )
    if cutoff_uncertain_lab:
        issues.append(
            {
                "code": "SAMPLE_DATE_CUTOFF_UNCERTAIN",
                "message": "部分样本只知截止当天日期，不能确认截止前已采样；原件和声明已保留",
                "evidence_ids": [],
            }
        )
    if lab_summary["failed_sample_results"]:
        issues.append(
            {
                "code": "SAMPLE_RESULTS_FAILED",
                "message": "所引样本有"
                + str(lab_summary["failed_sample_results"])
                + "个项目不符合所匹配条款；不扩展为"
                + ("整塘" if not labels or labels["unit"] == "塘口" else labels["whole_unit"]) + "或整批结论",
                "evidence_ids": [],
            }
        )
    if not standards:
        issues.append(
            {
                "code": "STANDARD_NOT_CONFIGURED",
                "message": "尚无可核验适用的标准条款，不能给出整体合格结论",
                "evidence_ids": [],
            }
        )
    evidence = [
        {
            "id": "record:" + str(row["revision_id"]),
            "kind": "PRODUCTION",
            "label": "现场作业修订",
            "source_id": str(row["record_id"]),
            "revision_id": str(row["revision_id"]),
        }
        for row in filtered
    ]
    evidence += [
        {
            "id": "lab:" + str(row["document_id"]) + ":" + str(row["version"]),
            "kind": "LAB",
            "label": "机构检测原件引用",
            "source_id": str(row["document_id"]),
            "source_version": row["version"],
            "revision_id": None,
        }
        for row in {str(item["document_id"]): item for item in lab}.values()
    ]
    evidence += [
        {
            "id": "photo:" + str(row["photo_id"]),
            "kind": "PHOTO",
            "label": "农事照片版本",
            "source_id": str(row["photo_id"]),
            "revision_id": str(row["revision_id"]),
        }
        for row in photos
    ]
    reference_changes = []
    if report.get("period_correction_only"):
        present = {(item["kind"], str(item["source_id"])) for item in evidence}
        for prior in report.get("period_reference_evidence", []):
            key = (prior["kind"], str(prior["source_id"]))
            if key not in present:
                item = {
                    name: prior[name]
                    for name in ("kind", "source_id", "revision_id", "source_version")
                    if name in prior
                }
                item.update(
                    id="period-reference:" + key[0] + ":" + key[1],
                    reference_only=True,
                    label=(
                        "先前引用照片，现不计原区间统计"
                        if key[0] == "PHOTO"
                        else "先前引用检测资料，现不计原区间统计"
                    ),
                )
                reference_changes.append(item)
                present.add(key)
        evidence.extend(reference_changes)
    from .quality_report_context import summarize as summarize_context

    reference = summarize_context(raw_context, positions, report)
    if reference["summary"]["stages"]["unknown_standard_changes"]:
        issues.append(
            {
                "code": "SOURCE_STAGE_STANDARD_UNKNOWN",
                "message": ("部分来源的" + (labels or {}).get("species", "鱼种")
                            + "阶段标准未明确；未据此推断适用保护线"),
                "evidence_ids": [],
            }
        )
    if reference["summary"]["stages"]["date_only_changes"]:
        issues.append(
            {
                "code": "SOURCE_STAGE_DATE_ONLY",
                "message": "部分阶段变化只知日期；当日内时点仍不确定",
                "evidence_ids": [],
            }
        )
    if (
        reference["summary"]["baselines"]["reconfirm_required"]
        or reference["summary"]["baselines"]["unknown"]
    ):
        issues.append(
            {
                "code": "BASELINE_POSITION_UNCONFIRMED",
                "message": "部分基线的位置确认已暂停或依据不足；未套用旧位置基线重判风险",
                "evidence_ids": [],
            }
        )
    monitoring = stats.finish()
    if monitoring["valid_samples"] == 0:
        issues.append(
            {"code": "NO_VALID_SAMPLES",
             "message": "暂无有效现场采样，不能评价" + (labels or {}).get("monitoring_subject", "水质"),
             "evidence_ids": []}
        )
    from .quality_report_analysis import compare_water

    monitoring["standard_comparisons"] = compare_water(
        monitoring["channels"], standards, source_available=source_available
    )
    from .quality_report_context import recorded_sources

    summary = {
        "test_only": test_only,
        "context": reference["summary"],
        "sources": recorded_sources(raw_context),
        "production": production_summary(filtered)
        | {
            "statistics_scope": "POND_CONTEXT_NOT_BATCH_ALLOCATION"
            if report["report_type"] == "BATCH"
            else "POND_PERIOD"
        },
        "monitoring": monitoring,
        "alerts": {
            "count": len(alerts),
            "excluded_test_alerts": len(excluded_test_alerts),
            "forecast_count": sum(row.get("source_type") == "WEATHER_FORECAST" for row in alerts),
            "items": [
                {
                    key: serializable(row.get(key))
                    for key in (
                        "event_id",
                        "unit_id",
                        "base_name",
                        "unit_name",
                        "title",
                        "alert_type",
                        "severity",
                        "status",
                        "triggered_at",
                        "recovered_at",
                        "source_type",
                        "metric_name",
                        "metric_unit",
                        "threshold_text",
                        "peak_value",
                        "last_value",
                        "handling",
                        "handled_by_name",
                        "handled_at",
                        "measures",
                        "measure_labels",
                        "handle_note",
                        "end_kind",
                    )
                }
                | {
                    "input_kind": "FORECAST"
                    if row.get("source_type") == "WEATHER_FORECAST"
                    else "RECORDED_EVENT",
                    "duration_state": "RECORDED_INTERVAL"
                    if row.get("recovered_at")
                    and instant(row["recovered_at"]) >= instant(row["triggered_at"])
                    else "OPEN",
                    "duration_seconds": (
                        instant(row["recovered_at"]) - instant(row["triggered_at"])
                    ).total_seconds()
                    if row.get("recovered_at")
                    and instant(row["recovered_at"]) >= instant(row["triggered_at"])
                    else None,
                }
                for row in alerts
            ],
        },
        "photos": {
            "count": sum(row["effective_capture_at"] is not None for row in photos),
            "unknown_date_count": sum(row["effective_capture_at"] is None for row in photos),
        },
        "lab": lab_summary,
        "limitations": limitations,
        "issues": issues,
    }
    used = {
        (str(item["standard_id"]), item["standard_version"]) for item in monitoring["standard_comparisons"]
    }
    used.update(
        (str(item["standard_id"]), item["standard_version"])
        for result in comparisons
        for item in result["comparisons"]
    )
    standards = [item for item in standards if (str(item["standard_id"]), item["version"]) in used]
    from .quality_report_inventory import extract as extract_inventory

    inventory = extract_inventory(tx, unit_ids, report["time_from"], report["time_to"], within=within)
    if labels and labels["unit"] != "塘口":
        inventory["summary"]["basis"] = ("分别列示区间内直接发到" + labels["unit"] + "、组分到"
            + labels["unit"] + "及退料；投喂量另列。期间差额不作为库存余额")
    summary["inventory"] = inventory["summary"]
    evidence.extend(inventory["evidence"])
    from .quality_report_weather import extract as extract_weather

    weather = extract_weather(
        tx,
        unit_ids,
        report["time_from"],
        report["time_to"],
        job["data_cutoff_at"],
        archive_path=Path(storage_root)
        / ("report-weather-" + str(job["job_id"]) + "-" + uuid4().hex + ".gz"),
        report=report,
        job=job,
        observed_archive_path=Path(storage_root)
        / ("report-weather-observed-" + str(job["job_id"]) + "-" + uuid4().hex + ".gz"),
        heartbeat=heartbeat,
    )
    if labels is not None:
        summary["business_labels"] = labels
    if labels and labels["unit"] != "塘口" and weather["summary"].get("observed"):
        weather["summary"]["observed"]["basis"] = (
            "各基地配置生效窗内可证归属的共享环境实测，不等同本" + labels["unit"]
            + "全部位置的环境或预报"
        )
    summary["weather"] = weather["summary"]
    for item in weather["summary"].get("issues", []):
        (limitations if item["code"] == "WEATHER_OBSERVED_NOT_AGGREGATED" else issues).append(
            {**item, "evidence_ids": []}
        )
    evidence.extend(weather["evidence"])
    evidence.extend(reference["evidence"])
    basis = serializable(
        {
            "context": reference["basis"],
            "weather": weather["basis"],
            "inventory": inventory["basis"],
            "source_truth": [
                {key: unit.get(key) for key in ("unit_id", "station_source_type", "station_data_truth")}
                for unit in units
            ],
            "records": filtered,
            "discrepancies": discrepancies,
            "photos": photos,
            "lab": lab,
            "standards": standards,
            "alerts": alerts,
            "excluded_test_alerts": excluded_test_alerts,
            "lineage": lineage,
            "period_reference_changes": reference_changes,
            "observations_sha256": observation_content.hexdigest(),
            "observation_count": count,
            "range": {
                key: report.get(key)
                for key in (
                    "report_type",
                    "unit_id",
                    "batch_id",
                    "date_from",
                    "date_to",
                    "time_from",
                    "time_to",
                    "time_zone",
                )
            },
        }
    )
    if labels is not None:
        basis["business_labels"] = labels
    return {
        "summary": summary,
        "evidence": evidence,
        "basis": basis,
        "content_sha256": digest(basis),
        "weather_archive": weather["archive"],
        "weather_observed_archive": weather["observed_archive"],
        "observation_file": chunk_path.name,
        "observation_sha256": chunk_sha,
        "data_cutoff_at": job["data_cutoff_at"],
    }
