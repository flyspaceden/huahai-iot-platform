"""同塘两冻结时段的确定性对照；不取数、不补缺测、不推断养殖效果。"""

import re
from collections import defaultdict
from copy import deepcopy
from decimal import Decimal, localcontext
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .quality_report_analysis import (
    PRODUCTION_WEIGHT_FIELDS,
    REPORT_WEIGHT_FIELDS,
    instant,
    number,
    production_weight_text,
    text,
)
from .repository import digest, serializable

POLICY_VERSION = "same-pond-period-comparison-v2"
IDENTITY_TEXT = (
    "scope_id",
    "point_id",
    "source_kind",
    "source_id",
    "channel_id",
    "unit",
    "metric_semantic_hash",
    "position_epoch",
)
VALUE_FIELDS = ("minimum", "maximum", "mean", "range")
SIDE_FIELDS = (
    "sample_count",
    "valid_count",
    "excluded_count",
    "minimum",
    "maximum",
    "mean",
    "range",
    "last_value",
    "last_at",
    "first_at",
    "max_gap_seconds",
    "coverage_seconds",
    "coverage_state",
    "excluded_reasons",
    "statistic_kind",
    "statistic_note",
)
PRODUCTION = (
    ("records", "已记作业笔数", "笔"),
    ("feeding_kg", "已记投喂量", "kg"),
    ("stock_count", "已记放养数量", None),
    ("mortality_count", "已记死亡数量", None),
    ("harvest_count", "已记捕捞数量", None),
    ("transfer_in_count", "已记转入数量", None),
    ("transfer_out_count", "已记转出数量", None),
)


def _note(code, message):
    return {"code": code, "message": message}


def _duration(first, last):
    value = last - first
    return Decimal(value.days * 86400 + value.seconds) + Decimal(value.microseconds) / 1000000


def _window(value):
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("unit_id"), (str, UUID))
        or not value["unit_id"]
    ):
        raise ValueError("比较对象缺少明确塘口")
    try:
        start, end = instant(value["time_from"]), instant(value["time_to"])
        ZoneInfo(value["time_zone"])
    except (KeyError, TypeError, ValueError, ZoneInfoNotFoundError):
        raise ValueError("比较时段或冻结时区不完整") from None
    if start >= end:
        raise ValueError("比较起始时刻必须早于结束时刻")
    return {
        "unit_id": str(value["unit_id"]),
        "time_from": start.isoformat(),
        "time_to": end.isoformat(),
        "time_zone": value["time_zone"],
        "duration_seconds": text(_duration(start, end)),
        **{key: str(value[key]) for key in ("date_from", "date_to") if value.get(key) is not None},
    }


def _count(value, field):
    result = value.get(field)
    if type(result) is not int or result < 0:
        raise ValueError("比较输入缺少完整的记录数量")
    return result


def _identity(row, scope):
    value = row.get("comparison_identity")
    if not isinstance(value, dict) or any(
        not isinstance(value.get(key), str)
        or not value[key].strip()
        or value[key].upper() in {"UNKNOWN", "UNPROVEN", "NONE"}
        for key in IDENTITY_TEXT
    ):
        return None
    if (
        value["scope_id"] != scope
        or value["source_kind"] not in {"PHYSICAL", "LEGACY_CONFIRMED"}
        or type(value.get("metric_code")) is not int
        or value["metric_code"] != row.get("metric_code")
        or value["unit"] != row.get("unit")
        or not re.fullmatch(r"[0-9a-f]{64}", value["metric_semantic_hash"])
    ):
        return None
    return {key: value[key] for key in (*IDENTITY_TEXT, "metric_code")}


def _side(row):
    if row is None:
        return None
    values = {key: deepcopy(row[key]) for key in SIDE_FIELDS if key in row}
    for field in ("sample_count", "valid_count", "excluded_count"):
        values[field] = _count(row, field)
    if values["valid_count"] + values["excluded_count"] != values["sample_count"]:
        raise ValueError("比较输入的有效与排除样本数量不一致")
    return values


def _difference(current, reference):
    a, b = number(current), number(reference)
    if a is None or b is None:
        return None
    with localcontext() as context:
        context.prec = 60
        return text(a - b)


def _channels(current, reference, *, scope):
    groups = defaultdict(lambda: [[], []])
    for index, rows in enumerate((current, reference)):
        for ordinal, item in enumerate(rows):
            expected_scope = scope if scope is not None else item.get("_scope")
            identity = _identity(item, expected_scope)
            key = digest(identity) if identity else "unproven:" + str(index) + ":" + str(ordinal)
            groups[key][index].append(item)
    result = []
    for key, (left, right) in groups.items():
        if len(left) != 1 or len(right) != 1:
            for index, items in enumerate((left, right)):
                for item in items:
                    result.append(
                        {
                            "key": key,
                            "label": item.get("label", "指标"),
                            "unit": item.get("unit"),
                            "metric_code": item.get("metric_code"),
                            "state": "UNPAIRED",
                            "current_key": item.get("key") if index == 0 else None,
                            "reference_key": item.get("key") if index == 1 else None,
                            "current": _side(item) if index == 0 else None,
                            "reference": _side(item) if index == 1 else None,
                            "differences": {},
                            "percentages": {},
                            "sampling_different": None,
                            "notes": [_note("SOURCE_NOT_ALIGNED", "来源或位置未能唯一对齐，仅并列原统计")],
                        }
                    )
            continue
        a, b = left[0], right[0]
        row = {
            "key": key,
            "label": a.get("label", "指标"),
            "unit": a["unit"],
            "metric_code": a["metric_code"],
            "current_key": a.get("key"),
            "reference_key": b.get("key"),
            "current": _side(a),
            "reference": _side(b),
            "differences": {},
            "percentages": {},
            "notes": [],
        }
        sampling_fields = (
            "sample_count",
            "valid_count",
            "excluded_count",
            "max_gap_seconds",
            "coverage_seconds",
            "coverage_state",
        )
        row["sampling_different"] = any(a.get(field) != b.get(field) for field in sampling_fields)
        if row["sampling_different"]:
            row["notes"].append(
                _note(
                    "SAMPLING_DIFFERENT", "两期样本数量、间隔或记录跨度不同；差值仅描述所采样本，未插值补齐"
                )
            )
        if not a["valid_count"] or not b["valid_count"]:
            row["state"] = "NO_VALID_SAMPLES"
            row["notes"].append(_note("VALID_SAMPLES_MISSING", "至少一期没有有效采样，不能按零计算变化"))
        elif a.get("statistic_kind") == "RAW_LAST_ONLY" or b.get("statistic_kind") == "RAW_LAST_ONLY":
            row["state"] = "RAW_ONLY"
            row["notes"].append(_note("RAW_ONLY", "仅列原始末值，不推算方向差、总雨量或未知统计口径"))
        elif any(item.get("statistic_kind") not in {None, "SAMPLE_VALUES"} for item in (a, b)):
            row["state"] = "STATISTICS_UNKNOWN"
            row["notes"].append(_note("STATISTICS_UNKNOWN", "统计口径未能对齐，仅并列原值"))
        else:
            row["differences"] = {
                field: value
                for field in VALUE_FIELDS
                if (value := _difference(a.get(field), b.get(field))) is not None
            }
            row["state"] = "MATCHED" if row["differences"] else "VALUES_UNKNOWN"
            row["notes"].append(
                _note("SAMPLE_STATISTICS_ONLY", "均值与极值来自实际有效样本，不代表未采样时刻或养殖效果")
            )
        result.append(row)
    return result


def _environment(snapshot):
    rows = []
    for station in snapshot.get("weather", {}).get("observed", {}).get("stations", []):
        for channel in station.get("channels", []):
            rows.append(
                {
                    **channel,
                    "_scope": station["station_id"],
                    "label": station.get("station_name", "基地") + "·" + channel.get("label", "环境指标"),
                }
            )
    return rows


def _production(current, reference):
    result = []
    a_records, b_records = _count(current, "records"), _count(reference, "records")
    estimated = any(
        _count(side, field)
        for side in (current, reference)
        for field in ("estimated_records", "unreviewed_records")
    )
    weights = {
        field: (missing, direction)
        for field, missing, direction in REPORT_WEIGHT_FIELDS
        if field in current or field in reference
    }
    supplement = (("supplement_count", "已记补苗数量", None),) if (
        "supplement_count" in current or "supplement_count" in reference
    ) else ()
    for field, label, unit in (*PRODUCTION, *supplement, *((field, "已记" + direction + "重量", "公斤")
                                              for field, (_, direction) in weights.items())):
        a, b = number(current.get(field)), number(reference.get(field))
        current_unit, reference_unit = (
            unit or current.get("quantity_unit"),
            unit or reference.get("quantity_unit"),
        )
        row = {
            "field": field,
            "label": label,
            "unit": current_unit if current_unit == reference_unit else None,
            "current_unit": current_unit,
            "reference_unit": reference_unit,
            "current": text(a),
            "reference": text(b),
            "difference": None,
            "percentage": None,
            "percentage_state": "UNKNOWN",
            "state": "UNKNOWN",
            "notes": [],
        }
        if field in weights and (
            a is None or b is None or current.get(weights[field][0]) != 0
            or reference.get(weights[field][0]) != 0
        ):
            if field in {entry[0] for entry in PRODUCTION_WEIGHT_FIELDS}:
                missing = weights[field][0]
                row["notes"].append(_note(
                    "PRODUCTION_WEIGHT_INCOMPLETE",
                    label + "不计算差值或百分比。本期：" + production_weight_text(current, field, missing)
                    + "；对比期：" + production_weight_text(reference, field, missing),
                ))
            else:
                row["notes"].append(_note(
                    "TRANSFER_WEIGHT_INCOMPLETE",
                    label + "：至少一期缺少完整重量，只列各期已记小计，不计算差值或百分比。",
                ))
        elif not a_records or not b_records:
            row["state"] = "NO_RECORDS"
            row["notes"].append(
                _note("NO_RECORDS", "至少一期没有已记作业，不能据此推定实际未投喂或未发生作业")
            )
        elif a is None or b is None:
            pass
        elif not current_unit or current_unit != reference_unit:
            row["state"] = "UNKNOWN_UNIT"
            row["notes"].append(
                _note("QUANTITY_UNIT_UNKNOWN", "两期数量单位未齐或不同，只列原记数值，不猜尾数或计算百分比")
            )
        else:
            row["state"] = "RECORDED_ONLY"
            row["difference"] = _difference(a, b)
            if b == 0:
                row["percentage_state"] = "ZERO_REFERENCE"
            else:
                with localcontext() as context:
                    context.prec = 60
                    row["percentage"] = text((a - b) / abs(b) * 100)
                row["percentage_state"] = "RECORDED_ONLY"
        if estimated:
            row["notes"].append(
                _note(
                    "ESTIMATED_OR_UNREVIEWED",
                    "包含估算或未复核记录，差值仅为已记口径，不是精确存量或实际效果",
                )
            )
        result.append(row)
    return result


def _alerts(summary, window):
    total, forecast = _count(summary, "count"), _count(summary, "forecast_count")
    start, end = instant(window["time_from"]), instant(window["time_to"])
    ids = set()
    newly = continuing = 0
    for item in summary.get("items", []):
        identity = str(item["event_id"])
        if identity in ids:
            continue
        ids.add(identity)
        at = instant(item["triggered_at"])
        newly += int(start <= at < end)
        continuing += int(at < start)
    return {
        "involved": total,
        "forecast": forecast,
        "newly_triggered": newly,
        "continuing": continuing,
        "event_ids": sorted(ids),
    }


def compare_periods(current_snapshot, reference_snapshot, *, current_window, reference_window):
    current, reference = _window(current_window), _window(reference_window)
    if current["unit_id"] != reference["unit_id"] or current["time_zone"] != reference["time_zone"]:
        raise ValueError("目前只比较同一塘口及同一冻结时区的两个时段")
    try:
        cutoff = instant(current_snapshot["data_cutoff_at"])
        if cutoff != instant(reference_snapshot["data_cutoff_at"]):
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise ValueError("两期必须使用同一已知资料截止") from None
    if any(instant(w["time_to"]) > cutoff for w in (current, reference)):
        raise ValueError("比较时段不能晚于已知资料截止")
    a, b = current_snapshot["summary"], reference_snapshot["summary"]
    water = _channels(a["monitoring"]["channels"], b["monitoring"]["channels"], scope=current["unit_id"])
    environment = _channels(_environment(a), _environment(b), scope=None)
    production = _production(a["production"], b["production"])
    aa, ba = _alerts(a["alerts"], current), _alerts(b["alerts"], reference)
    alerts = {
        "current": aa,
        "reference": ba,
        "shared_event_count": len(set(aa["event_ids"]) & set(ba["event_ids"])),
        "involved_difference": aa["involved"] - ba["involved"],
        "newly_triggered_difference": aa["newly_triggered"] - ba["newly_triggered"],
        "notes": [
            _note(
                "RECORDED_ALERTS_ONLY",
                "实发记录按各期涉及、新触发、延续分列；同一跨期事件不能当作两次新触发，数量变化不等于风险变化",
            )
        ],
    }
    limits = [
        _note("AS_OF_SHARED_CUTOFF", "两期均使用同一截止已生效的有效修订，后补或更正可能改变前期统计"),
        _note(
            "NO_EFFECT_OR_CAUSAL_CLAIM",
            "只描述已采样或已记录数值，不生成改善、因果、死亡率、料肉比或存活率结论",
        ),
    ]
    if current["duration_seconds"] != reference["duration_seconds"]:
        limits.append(_note("WINDOW_LENGTH_DIFFERENT", "两期实际时长不同，未自动按日龄、天数或尾数归一化"))
    if max(instant(current["time_from"]), instant(reference["time_from"])) < min(
        instant(current["time_to"]), instant(reference["time_to"])
    ):
        limits.append(_note("WINDOWS_OVERLAP", "所选时段有重叠，不能把两期当独立资料或直接相加"))
    paired = [row for row in [*water, *environment] if row["state"] == "MATCHED"]
    recorded = any(row["difference"] is not None for row in production)
    state = "READY" if paired or recorded or aa["involved"] or ba["involved"] else "INSUFFICIENT"
    if state == "READY" and any(row["state"] != "MATCHED" for row in [*water, *environment]):
        state = "PARTIAL"
    return serializable(
        {
            "state": state,
            "policy_version": POLICY_VERSION,
            "data_cutoff_at": cutoff,
            "windows": {"current": current, "reference": reference},
            "water": water,
            "environment": environment,
            "production": production,
            "alerts": alerts,
            "limitations": limits,
        }
    )
