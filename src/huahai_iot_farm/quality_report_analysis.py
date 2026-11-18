"""确定性报告分析；不分摊混养、不补样本、不让模型判定标准。"""

import re
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation, localcontext
from urllib.parse import urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

from .quality_standard_source import clause_source
from .repository import digest, serializable

ENGINE_VERSION = "quality-report-analysis-v7"
PRODUCTION_WEIGHT_FIELDS = (
    ("stock_weight_kg", "stock_missing_weight_lines", "放养"),
    ("supplement_weight_kg", "supplement_missing_weight_lines", "补苗"),
    ("mortality_weight_kg", "mortality_missing_weight_lines", "死亡"),
    ("harvest_weight_kg", "harvest_missing_weight_lines", "捕捞"),
)
TRANSFER_WEIGHT_FIELDS = (
    ("transfer_in_weight_kg", "transfer_in_missing_weight_lines", "转入"),
    ("transfer_out_weight_kg", "transfer_out_missing_weight_lines", "转出"),
)
REPORT_WEIGHT_FIELDS = (*PRODUCTION_WEIGHT_FIELDS, *TRANSFER_WEIGHT_FIELDS)


def production_weight_text(production, field, missing_field):
    if field not in production:
        return "本版未统计"
    total = production[field]
    if total is not None:
        return str(total)
    known = production.get(field.replace("_weight_kg", "_known_weight_kg"))
    missing = production.get(missing_field, 0)
    if not missing:
        return "本期无此类作业记录"
    return ("总量未知" + ("；已记小计 " + str(known) if known is not None else "")
            + f"（{missing} 条未记录重量）")


def instant(value):
    result = (
        value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    )
    if result.tzinfo is None:
        raise ValueError("时间缺少时区")
    return result.astimezone(UTC)


def number(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def text(value):
    if value is None:
        return None
    with localcontext() as context:
        context.prec = 50
        result = format(value, "f")
    return result.rstrip("0").rstrip(".") if "." in result else result


def comparison_identity(row, scope_id, position, *, scope_key="unit_id"):
    """只接受采集冻结语义及已证实的位置；缺少证明不是可配对的共同身份。"""
    frame = row.get("frozen") or {}
    proof = row.get("provenance") or row.get("collection_provenance") or {}
    semantic = frame.get("metric_semantic_hash")
    if (
        proof.get("resolution_state") != "RESOLVED"
        or str(proof.get(scope_key)) != str(scope_id)
        or not isinstance(semantic, str)
        or not re.fullmatch(r"[0-9a-f]{64}", semantic)
        or type(frame.get("metric_version")) is not int
        or frame["metric_version"] < 1
        or type(frame.get("metric_code")) is not int
        or not isinstance(frame.get("unit"), str)
        or not frame["unit"].strip()
        or frame.get("metric_unit") != frame["unit"]
        or position.get("state") not in {"RESOLVED", "NOT_CONFIGURED"}
        or not isinstance(position.get("position_epoch"), str)
        or not position["position_epoch"].strip()
        or position.get("has_moved")
        and position.get("state") != "RESOLVED"
    ):
        return None
    try:
        UUID(str(frame["metric_version_id"]))
        if proof.get("managed") is True:
            source = str(UUID(str(proof["physical_asset_id"])))
            instant(proof["effective_from"])
            kind = "PHYSICAL"
        elif proof.get("managed") is False and proof.get("basis") == "LEGACY_CONFIRMED":
            source = str(UUID(str(proof["binding_id"])))
            instant(proof["valid_from"])
            kind = "LEGACY_CONFIRMED"
        else:
            return None
    except (KeyError, ValueError, TypeError, AttributeError):
        return None
    if any(
        not isinstance(frame.get(key), str) or not frame[key].strip() for key in ("point_id", "channel_id")
    ):
        return None
    return {
        "scope_id": str(scope_id),
        "point_id": frame["point_id"],
        "source_kind": kind,
        "source_id": source,
        "channel_id": frame["channel_id"],
        "metric_code": frame["metric_code"],
        "unit": frame["unit"],
        "metric_semantic_hash": semantic,
        "position_epoch": position["position_epoch"],
    }


class SamplingAnalysis:
    """按完整流逐条归纳；仅保留聚合和连续性证据，不持有所有观测。"""

    def __init__(self, zone, starts, ends, *, comparison=False):
        self.zone, self.starts, self.ends = ZoneInfo(zone), instant(starts), instant(ends)
        self.channels, self.count, self.valid, self.excluded = {}, 0, 0, 0
        self.comparison = comparison
        self.automatically_checked = 0

    @staticmethod
    def _bucket():
        return {"count": 0, "sum": Decimal(0), "minimum": None, "maximum": None}

    @staticmethod
    def _add(bucket, value):
        bucket["count"] += 1
        with localcontext() as context:
            context.prec = 60
            bucket["sum"] += value
        bucket["minimum"] = value if bucket["minimum"] is None else min(bucket["minimum"], value)
        bucket["maximum"] = value if bucket["maximum"] is None else max(bucket["maximum"], value)

    @staticmethod
    def _values(bucket):
        with localcontext() as context:
            context.prec = 50
            mean = bucket["sum"] / bucket["count"] if bucket["count"] else None
            amplitude = bucket["maximum"] - bucket["minimum"] if bucket["count"] else None
        return {
            "sample_count": bucket["count"],
            "minimum": text(bucket["minimum"]),
            "maximum": text(bucket["maximum"]),
            "mean": text(mean),
            "range": text(amplitude),
        }

    def add(self, row):
        frozen = row.get("frozen") or row
        at = instant(row.get("observed_at") or datetime.fromtimestamp(row["observed_at_ms"] / 1000, UTC))
        if not self.starts <= at < self.ends:
            raise ValueError("采样超出冻结区间")
        provenance = row.get("provenance") or row.get("collection_provenance") or {}
        position = row.get("position") or {}
        identity = {
            "unit_id": str(row["unit_id"]),
            "gateway_id": str(frozen.get("gateway_id", "")),
            "point_id": str(frozen.get("point_id", "")),
            "asset_id": str(frozen.get("asset_id", "")),
            "physical_asset_id": provenance.get("physical_asset_id"),
            "channel_id": str(frozen.get("channel_id", "")),
            "metric_code": frozen.get("metric_code"),
            "unit": frozen.get("unit"),
            "position_version": position.get("version"),
            "position_epoch": position.get("position_epoch"),
            "deployment_period": provenance.get("deployment_period_id"),
            "installation_period": provenance.get("installation_period_id"),
        }
        compared = comparison_identity(row, row["unit_id"], position) if self.comparison else None
        if self.comparison:
            identity.update(
                {
                    key: frozen.get(key)
                    for key in (
                        "metric_semantic_hash",
                        "metric_version_id",
                        "metric_version",
                        "config_revision",
                        "binding_revision",
                    )
                }
            )
            identity.update(
                {
                    key: provenance.get(key)
                    for key in (
                        "deployment_version",
                        "installation_version",
                    )
                }
            )
        public_key = (
            digest({"segment": identity, "comparison_identity": compared})
            if self.comparison
            else digest(identity)
        )
        semantic = frozen.get("metric_semantic_hash")
        key = public_key if self.comparison else digest({"segment": public_key, "semantic": semantic})
        if key not in self.channels:
            self.channels[key] = {
                **identity,
                **({"comparison_identity": compared} if self.comparison else {}),
                "key": public_key,
                **({} if self.comparison else {"_semantic": semantic}),
                "label": row.get("metric_label") or "指标 " + str(identity["metric_code"]),
                "sample_count": 0,
                "valid_count": 0,
                "excluded_count": 0,
                "excluded_reasons": Counter(),
                "bucket": self._bucket(),
                "daily": {},
                "first_at": None,
                "last_at": None,
                "last_seen": None,
                "previous": None,
                "max_gap_seconds": None,
                "coverage_seconds": Decimal(0),
                "coverage_known": True,
            }
        channel = self.channels[key]
        if channel["last_seen"] is not None:
            if at < channel["last_seen"]:
                raise ValueError("采样流必须按实际采样时间稳定排序")
            gap = Decimal(str((at - channel["last_seen"]).total_seconds()))
            channel["max_gap_seconds"] = max(channel["max_gap_seconds"] or Decimal(0), gap)
        channel["last_seen"] = at
        channel["sample_count"] += 1
        self.count += 1
        value = number(frozen.get("value", frozen.get("value_text")))
        reason = (
            "合成测试资料"
            if row.get("test_only") is True
            or frozen.get("test_only") is True
            or frozen.get("data_truth") == "TEST_ONLY"
            or row.get("station_source_type") == "TEST_GENERATOR"
            or row.get("station_data_truth") == "TEST_ONLY"
            else "非现场实测"
            if frozen.get("source_type") != "DEVICE"
            else "归属待核"
            if provenance.get("resolution_state") != "RESOLVED"
            else "采集质量待核"
            if frozen.get("quality") != "GOOD"
            else "标定未确认"
            if frozen.get("calibration_state") not in {"VALID", "CALIBRATED", "VERIFIED", "AUTO_CHECKED"}
            else "非有效数值"
            if value is None
            else None
        )
        if reason:
            channel["excluded_count"] += 1
            channel["excluded_reasons"][reason] += 1
            channel["previous"] = None
            self.excluded += 1
            return
        self.valid += 1
        if frozen.get("calibration_state") == "AUTO_CHECKED":
            self.automatically_checked += 1
        channel["first_at"] = channel["first_at"] or at
        channel["last_at"] = at
        channel["valid_count"] += 1
        self._add(channel["bucket"], value)
        local = at.astimezone(self.zone)
        date = local.date().isoformat()
        day = channel["daily"].setdefault(date, {"bucket": self._bucket(), "periods": {}})
        self._add(day["bucket"], value)
        # 重复小时按UTC偏移分列，不把夏令时的两个01点混成同一小时。
        hour = (
            local.strftime("%H")
            + "–"
            + str((local.hour + 1) % 24).zfill(2)
            + "时（"
            + local.strftime("%z")
            + "）"
        )
        self._add(day["periods"].setdefault(hour, self._bucket()), value)
        interval = number(frozen.get("interval_seconds"))
        previous = channel["previous"]
        if interval is None or interval <= 0:
            channel["coverage_known"] = False
        if previous:
            gap = Decimal(str((at - previous[0]).total_seconds()))
            channel["max_gap_seconds"] = max(channel["max_gap_seconds"] or Decimal(0), gap)
            # 只承认两个有效样本之间不超过双方已报采样间隔的连续记录跨度。
            # 这不是水质值在两个时刻之间恒定，也不延伸到边界或跨缺样。
            if interval and previous[1] and gap <= min(interval, previous[1]):
                channel["coverage_seconds"] += gap
        channel["previous"] = at, interval

    def finish(self):
        rows = []
        counts = Counter(channel["key"] for channel in self.channels.values())
        for channel in self.channels.values():
            values = self._values(channel["bucket"])
            rows.append(
                {
                    key: value
                    for key, value in channel.items()
                    if key
                    not in {
                        "bucket",
                        "daily",
                        "previous",
                        "last_seen",
                        "coverage_known",
                        "coverage_seconds",
                        "max_gap_seconds",
                        "_semantic",
                    }
                }
                | {
                    **(
                        {
                            "key": digest({"segment": channel["key"], "semantic": channel["_semantic"]}),
                            "metric_semantic_hash": channel["_semantic"],
                        }
                        if counts[channel["key"]] > 1 and not self.comparison
                        else {}
                    ),
                    **values,
                    "sample_count": channel["sample_count"],
                    "first_at": channel["first_at"].isoformat() if channel["first_at"] else None,
                    "last_at": channel["last_at"].isoformat() if channel["last_at"] else None,
                    "max_gap_seconds": float(channel["max_gap_seconds"])
                    if channel["max_gap_seconds"] is not None
                    else None,
                    "coverage_state": "KNOWN" if channel["coverage_known"] else "UNKNOWN",
                    "coverage_seconds": float(channel["coverage_seconds"])
                    if channel["coverage_known"]
                    else None,
                    "coverage_basis": "相邻有效样本在双方已报间隔内的记录跨度，不代表未采样时刻水质恒定",
                    "daily": [
                        {
                            "date": date,
                            **self._values(day["bucket"]),
                            "periods": [
                                {"name": name, **self._values(bucket)}
                                for name, bucket in sorted(day["periods"].items())
                            ],
                        }
                        for date, day in sorted(channel["daily"].items())
                    ],
                }
            )
        return serializable(
            {
                "sample_count": self.count,
                "valid_samples": self.valid,
                "automatically_checked_samples": self.automatically_checked,
                "automatic_check_basis": "设备身份、报文、换算及物理范围检查；未据此认定人工校准合格",
                "excluded_samples": self.excluded,
                "channels": rows,
                "sampling": "FULL_STORED_OBSERVATIONS",
                **({} if self.comparison else {"comparison_state": "NOT_IMPLEMENTED"}),
            }
        )


def _declared_source(standard, clause, source_available=None):
    if (
        standard.get("status") != "VERIFIED"
        or clause.get("verified") is not True
        or not str(standard.get("version_label") or "").strip()
        or type(clause.get("page")) is not int
        or clause["page"] < 1
    ):
        return False
    if "source_attachment" in standard:
        source = clause_source(standard, clause)
        return source is not None and (source_available is None or source_available(source))
    try:
        raw = standard.get("official_url")
        if not isinstance(raw, str) or any(ord(char) < 33 for char in raw):
            return False
        url = urlsplit(raw)
        host = url.hostname or ""
        return (
            url.scheme == "https"
            and bool(re.fullmatch(
                r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host
            ))
            and host.rsplit(".", 1)[-1] not in {"example", "invalid", "test", "localhost"}
            and url.username is None
            and url.password is None
            and url.port in {None, 443}
            and bool(url.path.strip("/"))
            and not url.fragment
        )
    except ValueError:
        return False


def compare_lab(result, sample, standards, sample_day, *, source_available=None):
    output = {
        **result,
        "outcome": "INSUFFICIENT",
        "reason": "没有可核验且适用的完整标准条款",
        "comparisons": [],
    }
    required = [
        sample_day,
        sample.get("sample_matrix"),
        sample.get("species_name"),
        result.get("analyte_form"),
        result.get("unit"),
        result.get("method"),
    ]
    if not all(required):
        return {**output, "reason": "样本日期、基质、品种、化学形态、单位或方法未提供"}
    eligible, references = {}, {}
    for standard in standards:
        first, last = standard.get("effective_from"), standard.get("effective_until")
        if (
            standard.get("status") not in {"VERIFIED", "DRAFT"}
            or standard.get("category") != "PRODUCT"
            or (first and sample_day < str(first))
            or (last and sample_day > str(last))
        ):
            continue
        key = str(standard["standard_id"])
        candidates = eligible if standard["status"] == "VERIFIED" and first else references
        if key not in candidates or standard["version"] > candidates[key]["version"]:
            candidates[key] = standard
    for key, standard in references.items():
        eligible.setdefault(key, standard)
    comparisons = []
    for standard in eligible.values():
        for clause in standard.get("clauses", []):
            fields = [
                ("name", result.get("name")),
                ("matrix", sample.get("sample_matrix")),
                ("species_name", sample.get("species_name")),
                ("analyte_form", result.get("analyte_form")),
            ]
            if any(clause.get(key) != expected for key, expected in fields):
                continue
            entry = {
                "standard_id": standard["standard_id"],
                "standard_version": standard["version"],
                "standard_number": standard["number"],
                "standard_title": standard.get("title", "标准依据"),
                "value": result.get("value"),
                "unit": result.get("unit"),
                "standard_unit": clause.get("unit"),
                "clause_page": clause.get("page"),
                "lower": clause.get("lower"),
                "upper": clause.get("upper"),
                "outcome": "INSUFFICIENT",
                "reason": "检验方法、单位或定量能力与条款未完整对应",
            }
            value, lower, upper = (
                number(result.get("value")),
                number(clause.get("lower")),
                number(clause.get("upper")),
            )
            lod, loq = number(result.get("lod")), number(result.get("loq"))
            source_ready = bool(standard.get("effective_from")) and _declared_source(
                standard, clause, source_available
            )
            entry["source_evidence_state"] = "MANUALLY_VERIFIED" if source_ready else "INCOMPLETE"
            if attachment := clause_source(standard, clause):
                entry["source_attachment"] = attachment
            usable = (
                clause.get("unit") == result["unit"]
                and clause.get("method") == result["method"]
                and result.get("qualifier") == "VALUE"
                and value is not None
                and lod is not None
                and loq is not None
                and 0 <= lod <= loq <= value
                and (lower is not None or upper is not None)
                and not (lower is not None and upper is not None and lower > upper)
            )
            if usable:
                passed = (lower is None or value >= lower) and (upper is None or value <= upper)
                if source_ready:
                    entry.update(outcome="PASS" if passed else "FAIL", reason="按人工核实的适用条款逐项对照")
                else:
                    entry.update(
                        reference_outcome="WITHIN_REFERENCE" if passed else "OUTSIDE_REFERENCE",
                        reason=("标准依据不完整；参考值未超出录入界限，不能判定符合标准" if passed
                                else "标准依据不完整；参考值超出录入界限，不能据此作标准合规判定"),
                    )
            elif not source_ready:
                entry.update(reason="标准依据不完整；单位、方法或定量能力未完整对应，不能作数值比较")
            comparisons.append(entry)
    if not comparisons:
        return output
    outcome = (
        "FAIL"
        if any(row["outcome"] == "FAIL" for row in comparisons)
        else ("INSUFFICIENT" if any(row["outcome"] == "INSUFFICIENT" for row in comparisons) else "PASS")
    )
    return {
        **output,
        "outcome": outcome,
        "comparisons": comparisons,
        "reason": "存在不符合的适用条款"
        if outcome == "FAIL"
        else "标准依据不完整；仅供参考，不判定符合标准"
        if any("标准依据不完整" in row["reason"] for row in comparisons)
        else "部分条款依据不足"
        if outcome == "INSUFFICIENT"
        else "所匹配条款逐项符合",
    }


def compare_water(channels, standards, *, source_available=None):
    """数值包络与条款逐项引用；缺少检测方法/形态对应时不冒称符合。"""
    output = []
    for channel in channels:
        for day in channel.get("daily", []):
            eligible = {}
            for standard in standards:
                first, last = standard.get("effective_from"), standard.get("effective_until")
                if (
                    standard.get("category") != "WATER"
                    or standard.get("status") != "VERIFIED"
                    or not first
                    or str(first) > day["date"]
                    or last
                    and day["date"] > str(last)
                ):
                    continue
                key = str(standard["standard_id"])
                if key not in eligible or standard["version"] > eligible[key]["version"]:
                    eligible[key] = standard
            for standard in eligible.values():
                for clause in standard.get("clauses", []):
                    if not clause.get("verified") or clause.get("metric_code") != channel["metric_code"]:
                        continue
                    attachment = clause_source(standard, clause)
                    # 规范指标ID和单位不等于证明采样基质、形态与方法。现有观测未保存这些现场检测证据。
                    output.append(
                        {
                            "channel_key": channel["key"],
                            "metric_code": channel["metric_code"],
                            "label": channel["label"],
                            "unit": channel.get("unit"),
                            "standard_unit": clause.get("unit"),
                            "date": day["date"],
                            "minimum": day["minimum"],
                            "maximum": day["maximum"],
                            "standard_id": standard["standard_id"],
                            "standard_version": standard["version"],
                            "standard_number": standard["number"],
                            "standard_title": standard.get("title", "标准依据"),
                            "clause_page": clause.get("page"),
                            "lower": clause.get("lower"),
                            "upper": clause.get("upper"),
                            "outcome": "INSUFFICIENT",
                            "reason": "已对应指标；现场采样的基质、化学形态和检测方法尚不能与条款完整核对",
                            **({"source_attachment": attachment, "source_evidence_state": (
                                "MANUALLY_VERIFIED" if _declared_source(standard, clause, source_available) else "INCOMPLETE"
                            )} if attachment else {}),
                        }
                    )
    return output


def production_summary(records):
    totals = {
        "records": len(records),
        "feeding_kg": Decimal(0),
        "estimated_records": 0,
        "unreviewed_records": 0,
    }
    names = {"STOCK": "stock_count", "SUPPLEMENT": "supplement_count",
             "MORTALITY": "mortality_count", "HARVEST": "harvest_count"}
    weights = dict(zip(names, PRODUCTION_WEIGHT_FIELDS, strict=True))
    for field, missing, _ in PRODUCTION_WEIGHT_FIELDS:
        totals[field] = None
        totals[field.replace("_weight_kg", "_known_weight_kg")] = None
        totals[missing] = 0
    for name in [*names.values(), "transfer_in_count", "transfer_out_count"]:
        totals[name] = Decimal(0)
    for row in records:
        totals["estimated_records"] += int(
            any(line.get("measurement_basis") == "ESTIMATED" for line in row["lines"])
        )
        totals["unreviewed_records"] += int(row.get("review_state") in {"PENDING", "NEEDS_CORRECTION"})
        if row["event_type"] == "FEED":
            with localcontext() as context:
                context.prec = 60
                totals["feeding_kg"] += sum(
                    (number(line["quantity_kg"]) for line in row.get("feeds", [])), Decimal(0)
                )
        for line in row["lines"]:
            key = names.get(row["event_type"])
            if row["event_type"] in weights:
                weight_key, missing_key, _ = weights[row["event_type"]]
                known_key = weight_key.replace("_weight_kg", "_known_weight_kg")
                weight = number(line.get("weight_kg"))
                if weight is None:
                    totals[missing_key] += 1
                else:
                    with localcontext() as context:
                        context.prec = 60
                        totals[known_key] = (totals[known_key] or Decimal(0)) + weight
            if row["event_type"] == "TRANSFER":
                incoming = line["direction"] == "IN"
                key = "transfer_in_count" if incoming else "transfer_out_count"
                weight_key, missing_key, _ = TRANSFER_WEIGHT_FIELDS[0 if incoming else 1]
                weight = number(line.get("weight_kg"))
                totals.setdefault(weight_key, None)
                totals.setdefault(missing_key, 0)
                if weight is None:
                    totals[missing_key] += 1
                else:
                    totals[weight_key] = (totals[weight_key] or Decimal(0)) + weight
            if key:
                count = number(line.get("count_value"))
                if count is None:
                    totals[key] = None
                elif totals[key] is not None:
                    totals[key] += count
    for field, missing, _ in PRODUCTION_WEIGHT_FIELDS:
        if totals[missing] == 0:
            totals[field] = totals[field.replace("_weight_kg", "_known_weight_kg")]
    return {key: text(value) if isinstance(value, Decimal) else value for key, value in totals.items()}


def partition_alerts(rows):
    excluded = [
        row
        for row in rows
        if row.get("test_only") is True or row.get("source_type") in {"TEST_GENERATOR", "TEST_ONLY"}
    ]
    identities = {str(row["event_id"]) for row in excluded}
    return [row for row in rows if str(row["event_id"]) not in identities], excluded
