"""Versioned, non-diagnostic environmental clues from station-scoped water observations."""

import json
from datetime import datetime
from importlib.resources import files
from math import isfinite

CATALOG = json.loads(files("huahai_iot_admin").joinpath("data/pathogen_knowledge.json").read_text())
VERSION = CATALOG["version"]
METRICS = {"water_temp": (41201, "℃"), "do": (41206, "mg/L"), "ph": (41202, "—")}


def _time(value):
    try:
        at = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return at if at.tzinfo else None
    except (ValueError, TypeError, AttributeError):
        return None


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def _window(metric, now):
    """Use a contiguous suffix of independent samples; refreshes never manufacture duration."""
    at = _time(metric.get("observed_at"))
    if not at or not 0 <= (now - at).total_seconds() <= 120:
        return [], "读数过期或采样时间无效"
    if metric.get("status") in ("quality", "stale", "disabled", "waiting"):
        return [], "通道不可用或监测已暂停"
    if metric.get("quality") not in ("GOOD", "SUSPECT") or not _number(metric.get("value")):
        return [], "读数质量或数值无效"
    rows = []
    previous = None
    for row in metric.get("history", []):
        timestamp = _time(row.get("at"))
        if not timestamp or timestamp > at or (at - timestamp).total_seconds() > 300:
            continue
        if not _number(row.get("value")) or row.get("quality") not in ("GOOD", "SUSPECT"):
            rows = []
            previous = None
            continue
        if previous and timestamp <= previous:
            # Duplicates and out-of-order samples cannot extend a window.
            continue
        if row.get("gap_before") or previous and (timestamp - previous).total_seconds() > 90:
            rows = []
        rows.append({**row, "timestamp": timestamp})
        previous = timestamp
    if not rows or rows[-1]["timestamp"] != at or rows[-1]["value"] != metric["value"]:
        return [], "当前读数与连续样本未对齐"
    return rows, ""


def _sustained(rows, predicate):
    suffix = []
    for row in reversed(rows):
        if not predicate(row["value"]):
            break
        suffix.append(row)
    return len(suffix) >= 2 and (suffix[0]["timestamp"] - suffix[-1]["timestamp"]).total_seconds() >= 60


def assess_environment(metrics, *, now, enabled=True):
    """Never diagnoses, calculates infection probability, or combines separate points.

    Candidate ranges from the supplied documents remain REVIEW_REQUIRED. Even calibrated
    observations do not promote these ranges to approved disease or regulatory thresholds.
    """
    result = {
        "knowledge_version": VERSION,
        "status": "insufficient",
        "summary": "证据不足，不能评价病害风险",
        "mode": "ENVIRONMENT_REFERENCE",
        "evaluation_mode": "ON_REFRESH",
        "checked_at": now.isoformat(),
        "findings": [],
        "gaps": ["尚未绑定经核验的养殖品种、批次和生长阶段", "缺少症状记录及病原检测"],
        "actions": [
            "先核对测点、采样时间及标定状态，再人工复测水样。",
            "出现异常死亡或持续症状时及时联系专业人员采样检查。",
        ],
    }
    if not enabled:
        result["gaps"].insert(0, "水体监测未启用或尚未配置")
        return result
    points = {}
    observed = set()
    for metric in metrics:
        key = metric.get("key")
        if key not in METRICS:
            continue
        observed.add(key)
        binding = metric.get("rule", {}).get("binding", {})
        code, unit = METRICS[key]
        point = binding.get("point_id")
        if (
            not point
            or binding.get("metric_code") != code
            or binding.get("unit") != unit
            or metric.get("unit") != unit
        ):
            result["gaps"].append(f"{metric.get('label', key)}缺少可核验测点或单位不匹配")
            continue
        rows, reason = _window(metric, now)
        if reason:
            result["gaps"].append(f"{metric.get('label', key)}：{reason}")
            continue
        if key in points.setdefault(point, {}):
            # Ambiguous same-metric channels must not silently override one another.
            points[point][key] = None
            result["gaps"].append(f"{metric.get('label', key)}存在多个通道，须选择唯一测点绑定")
            continue
        points[point][key] = (metric, rows)
        if metric.get("calibration_state") != "VERIFIED" or metric.get("quality") != "GOOD":
            result["gaps"].append(f"{metric.get('label', key)}标定或读数质量待核验")
        if not _sustained(rows, lambda _: True):
            result["gaps"].append(f"{metric.get('label', key)}连续样本不足60秒")
    for key, label in (("water_temp", "水温"), ("do", "溶解氧"), ("ph", "水体pH")):
        if key not in observed:
            result["gaps"].append(f"缺少{label}有效通道")
    if len(points) > 1:
        result["gaps"].append("存在不同测点；仅在同一测点内联合分析，不跨池塘拼接")
    for point_id, channels in points.items():
        stresses = []
        for key, predicate, label in (
            ("do", lambda value: value < 5, "溶解氧持续低于材料参考值5 mg/L"),
            ("ph", lambda value: value < 6.5, "pH持续低于材料参考值6.5"),
            ("ph", lambda value: value > 8.5, "pH持续高于材料参考值8.5"),
        ):
            if channels.get(key) and _sustained(channels[key][1], predicate):
                metric, rows = channels[key]
                stresses.append((key, metric, rows))
                result["findings"].append(
                    {
                        "id": f"{point_id}-{key}",
                        "kind": "water",
                        "title": label,
                        "point_id": point_id,
                        "point_name": metric.get("point_name") or point_id,
                        "pathogen_ids": [],
                        "evidence": [_evidence(metric)],
                        "review_status": "REVIEW_REQUIRED",
                        "sources": ["user-water"],
                        "detail": "环境参考条件命中；复核实际水质与养殖对象，不等于病原检出。",
                    }
                )
        if not channels.get("water_temp") or not stresses:
            continue
        temperature, rows = channels["water_temp"]
        aligned = [
            m
            for _, m, _ in stresses
            if abs((_time(m["observed_at"]) - _time(temperature["observed_at"])).total_seconds()) <= 60
        ]
        if not aligned:
            result["gaps"].append("水温与异常指标采样相差超过60秒，未联合匹配病原")
            continue
        matches = [
            entry
            for entry in CATALOG["entries"]
            if entry["temperature"]
            and _sustained(rows, lambda value, bounds=entry["temperature"]: bounds[0] <= value <= bounds[1])
        ]
        if matches:
            result["findings"].append(
                {
                    "id": f"{point_id}-pathogen-context",
                    "kind": "pathogen",
                    "title": "水温与水质胁迫同时命中候选条件",
                    "point_id": point_id,
                    "point_name": temperature.get("point_name") or point_id,
                    "pathogen_ids": [entry["id"] for entry in matches],
                    "evidence": [_evidence(temperature), *[_evidence(m) for m in aligned]],
                    "review_status": "REVIEW_REQUIRED",
                    "sources": ["user-water", "user-disease"],
                    "detail": (
                        "相关病原仅作为排查目录；品种适用性和原文温区未完成审核，"
                        "不能排序为最可能感染。病毒须依宿主及检测单独调查。"
                    ),
                }
            )
    if result["findings"]:
        result.update(status="review", summary="发现待复核的环境风险线索")
    result["gaps"] = list(dict.fromkeys(result["gaps"]))
    return result


def _evidence(metric):
    binding = metric["rule"]["binding"]
    return {
        key: metric.get(key)
        for key in ("key", "label", "value", "unit", "observed_at", "quality", "calibration_state")
    } | {"channel_id": binding["channel_id"], "point_id": binding["point_id"]}
