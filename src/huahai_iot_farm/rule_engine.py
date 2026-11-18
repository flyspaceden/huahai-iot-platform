"""有界规则计算；只解释已明确参数，不读数据库或产生通知。"""

from __future__ import annotations

import hashlib
import json
from bisect import bisect_right
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from uuid import UUID

from . import nutrient_risk
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SOURCES = frozenset({"WATER", "WEATHER_OBSERVED", "WEATHER_FORECAST"})
STATISTICS = frozenset(
    {
        "LATEST",
        "MAX",
        "MIN",
        "RANGE",
        "CHANGE",
        "PERCENT_CHANGE",
        "RATE_PER_HOUR",
        "DEVIATION_PERCENT",
        "SPATIAL_DIFFERENCE",
        "DAY_RANGE",
    }
)
COMPARISONS = frozenset({"LT", "LTE", "GT", "GTE"})
MAX_NODES, MAX_DEPTH, MAX_OBSERVATIONS = 64, 6, 10000
MAX_CLOCK_PROOFS = 64


def number(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError("数值格式不正确")
    text = str(value)
    if len(text) > 64:
        raise ValueError("数值过长")
    try:
        result = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError("数值格式不正确") from exc
    if not result.is_finite() or abs(result.adjusted()) > 18:
        raise ValueError("数值必须有限且在支持精度内")
    return result


def _integer(value, low, high, name):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name}须为{low}至{high}的整数")
    return value


def instant(value):
    try:
        result = (
            value
            if isinstance(value, datetime)
            else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        )
    except (ValueError, TypeError) as exc:
        raise ValueError("时间须包含有效时区") from exc
    if result.tzinfo is None:
        raise ValueError("时间须包含有效时区")
    return result.astimezone(UTC)


def _ids(values, name, *, required=False):
    if not isinstance(values, list) or len(values) > 500 or required and not values:
        raise ValueError(f"{name}须为不重复的明确对象清单")
    try:
        result = [str(UUID(value)) for value in values if isinstance(value, str)]
    except ValueError as exc:
        raise ValueError(f"{name}包含无效对象") from exc
    if len(result) != len(values) or len(set(result)) != len(result):
        raise ValueError(f"{name}包含无效或重复对象")
    return result


def validate_draft_shape(value, *, allow_rule_id=True):
    """草稿可未填完，但必须是有界且可安全渲染的规则结构。"""
    fields = {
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
        "risk_profile",
        "risk_basis",
    }
    if allow_rule_id:
        fields.add("rule_id")
    if not isinstance(value, dict) or set(value) - fields:
        raise ValueError("草稿包含不支持的字段")

    def text(item, limit):
        if not isinstance(item, str) or len(item) > limit:
            raise ValueError("草稿文字字段格式不正确")

    def numeric(item):
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError("草稿数值字段格式不正确")
        number(item)

    for key in ("unit_ids", "species_ids", "standard_ids"):
        if key in value:
            _ids(value[key], "草稿对象")
    for key, limit in (("title", 200), ("severity", 64), ("rule_id", 128)):
        if key in value:
            text(value[key], limit)
    for key in ("sustain_seconds", "recovery_seconds", "stale_after_seconds"):
        if key in value and value[key] is not None:
            numeric(value[key])
    if value.get("time_window") is not None:
        schedule = value["time_window"]
        if not isinstance(schedule, dict) or set(schedule) - {"start", "end", "timezone"}:
            raise ValueError("草稿时段字段格式不正确")
        for item in schedule.values():
            text(item, 128)
    if "risk_profile" in value:
        nutrient_risk.profile(value["risk_profile"])
    if "risk_basis" in value:
        text(value["risk_basis"], 2000)
    nodes = 0

    def visit(node, depth):
        nonlocal nodes
        nodes += 1
        if not isinstance(node, dict) or nodes > MAX_NODES or depth > MAX_DEPTH:
            raise ValueError("草稿条件数量或层级超出支持范围")
        op = node.get("op")
        if not isinstance(op, str):
            raise ValueError("草稿条件类型格式不正确")
        if op in {"all", "any"}:
            children = node.get("conditions", [])
            if (
                set(node) - {"op", "conditions", "alignment_seconds"}
                or not isinstance(children, list)
                or len(children) > 16
            ):
                raise ValueError("草稿条件组格式不正确")
            if node.get("alignment_seconds") is not None:
                numeric(node["alignment_seconds"])
            for child in children:
                visit(child, depth + 1)
            return
        strings = {
            "source",
            "statistic",
            "comparison",
            "value",
            "point_id",
            "channel_id",
            "measurement_role",
            "reference_point_id",
            "reference_channel_id",
            "reference_role",
            "baseline_id",
            "timezone",
        }
        numbers = {
            "metric_code",
            "window_seconds",
            "minimum_samples",
            "max_gap_seconds",
            "alignment_seconds",
            "baseline_version",
            "forecast_hours",
        }
        if node.get("op") != "compare" or set(node) - (
            {"op", "minimum_coverage_percent"} | strings | numbers
        ):
            raise ValueError("草稿比较条件格式不正确")
        for key in strings & node.keys():
            if node[key] is not None:
                text(node[key], 128)
        for key in numbers & node.keys():
            if node[key] is not None:
                numeric(node[key])
        if node.get("minimum_coverage_percent") is not None:
            number(node["minimum_coverage_percent"])

    if "condition" in value:
        visit(value["condition"], 0)
    if len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode()) > 65536:
        raise ValueError("草稿内容过大")
    return value


def validate_condition(condition, *, metric_codes=None):
    count = 0

    def visit(node, depth):
        nonlocal count
        count += 1
        if count > MAX_NODES or depth > MAX_DEPTH or not isinstance(node, dict):
            raise ValueError("条件数量或嵌套超出范围")
        op = node.get("op")
        if not isinstance(op, str):
            raise ValueError("条件类型格式不正确")
        if op in {"all", "any"}:
            if set(node) - {"op", "conditions", "alignment_seconds"}:
                raise ValueError("条件组包含不支持的字段")
            children = node.get("conditions")
            if not isinstance(children, list) or not 1 <= len(children) <= 16:
                raise ValueError("条件组须包含1至16项")
            alignment = _integer(
                node.get("alignment_seconds", 0 if op == "any" or len(children) == 1 else None),
                0,
                86400,
                "采样时间容差",
            )
            return {
                "op": op,
                "alignment_seconds": alignment,
                "conditions": [visit(child, depth + 1) for child in children],
            }
        allowed = {
            "op",
            "source",
            "metric_code",
            "statistic",
            "comparison",
            "value",
            "point_id",
            "measurement_role",
            "window_seconds",
            "minimum_samples",
            "max_gap_seconds",
            "minimum_coverage_percent",
            "baseline_id",
            "reference_point_id",
            "reference_role",
            "alignment_seconds",
            "baseline_version",
            "timezone",
            "forecast_hours",
            "channel_id",
            "reference_channel_id",
        }
        if op != "compare" or set(node) - allowed:
            raise ValueError("条件包含不支持的判断或字段")
        code = _integer(node.get("metric_code"), 1, 2147483647, "指标编码")
        if metric_codes is not None and code not in metric_codes:
            raise ValueError("指标尚未登记或不在可用范围")
        if node.get("source") not in SOURCES or node.get("statistic") not in STATISTICS:
            raise ValueError("须明确数据来源和计算方式")
        if node.get("comparison") not in COMPARISONS or not isinstance(node.get("value"), str):
            raise ValueError("须明确比较方式和数值文本")
        result = {key: node[key] for key in ("op", "source", "metric_code", "statistic", "comparison")}
        result["value"] = str(number(node["value"]))
        for key in (
            "point_id",
            "measurement_role",
            "reference_point_id",
            "reference_role",
            "baseline_id",
            "channel_id",
            "reference_channel_id",
        ):
            if key in node:
                if not isinstance(node[key], str) or not node[key].strip() or len(node[key]) > 128:
                    raise ValueError("测点、角色或基线标识不正确")
                result[key] = node[key]
        stat = node["statistic"]
        if stat not in {"LATEST", "DEVIATION_PERCENT", "SPATIAL_DIFFERENCE"}:
            if stat == "DAY_RANGE":
                try:
                    ZoneInfo(node.get("timezone"))
                except (ValueError, TypeError, ZoneInfoNotFoundError) as exc:
                    raise ValueError("当日振幅须明确基地时区") from exc
                if "window_seconds" in node:
                    raise ValueError("当日振幅不能同时设置滚动窗口")
                result["timezone"] = node["timezone"]
            else:
                result["window_seconds"] = _integer(node.get("window_seconds"), 1, 604800, "统计窗口")
            result["minimum_samples"] = _integer(node.get("minimum_samples"), 2, MAX_OBSERVATIONS, "最少样本")
            result["max_gap_seconds"] = _integer(node.get("max_gap_seconds"), 1, 604800, "最大采样间隔")
            coverage = number(node.get("minimum_coverage_percent"))
            if not 0 < coverage <= 100:
                raise ValueError("窗口最低覆盖须大于0且不超过100")
            result["minimum_coverage_percent"] = str(coverage)
        elif set(node) & {"window_seconds", "minimum_samples", "max_gap_seconds", "minimum_coverage_percent"}:
            raise ValueError("当前计算方式不接受时间窗口参数")
        if stat == "DEVIATION_PERCENT" and not node.get("baseline_id"):
            raise ValueError("须选择已确认的本塘基线")
        if stat == "DEVIATION_PERCENT":
            result["baseline_version"] = _integer(node.get("baseline_version"), 1, 2147483647, "基线版本")
        elif "baseline_id" in node or "baseline_version" in node:
            raise ValueError("当前计算方式不需要基线")
        if node.get("source") == "WEATHER_FORECAST":
            if stat not in {"MIN", "MAX", "RANGE"} or node.get("forecast_hours") not in {24, 48}:
                raise ValueError("预报须选择明确的未来窗口及最大、最小或极差")
            if result.get("window_seconds") != node["forecast_hours"] * 3600:
                raise ValueError("预报窗口与小时数不一致")
            result["forecast_hours"] = node["forecast_hours"]
        elif "forecast_hours" in node:
            raise ValueError("实测条件不接受预报时段")
        if stat == "SPATIAL_DIFFERENCE":
            if not node.get("point_id") or not node.get("reference_point_id"):
                raise ValueError("空间差值须明确配对的两个测点")
            if node["point_id"] == node["reference_point_id"]:
                raise ValueError("主测点和对照测点不能相同")
            result["alignment_seconds"] = _integer(node.get("alignment_seconds"), 0, 86400, "采样时间容差")
        elif "alignment_seconds" in node:
            raise ValueError("单项判断不需要采样配对容差")
        return result

    return visit(condition, 0)


def validate_definition(value, metric_codes=None):
    allowed = {
        "rule_id",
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
        "risk_profile",
        "risk_basis",
    }
    if not isinstance(value, dict) or set(value) - allowed:
        raise ValueError("规则包含不支持的字段")
    title = value.get("title")
    if not isinstance(title, str) or not title.strip() or len(title) > 120:
        raise ValueError("请填写120字以内的规则名称")
    if value.get("severity") not in {"WARNING", "CRITICAL"}:
        raise ValueError("请选择明确的预警等级")
    result = {
        "title": title.strip(),
        "severity": value["severity"],
        "condition": validate_condition(value.get("condition"), metric_codes=metric_codes),
        "unit_ids": _ids(value.get("unit_ids"), "适用塘", required=True),
        "species_ids": _ids(value.get("species_ids", []), "适用品种"),
        "standard_ids": _ids(value.get("standard_ids", []), "适用阶段"),
    }
    for key, low, high in (
        ("sustain_seconds", 0, 86400),
        ("recovery_seconds", 0, 86400),
        ("stale_after_seconds", 1, 604800),
    ):
        result[key] = _integer(value.get(key), low, high, key)
    if "rule_id" in value:
        result["rule_id"] = _ids([value["rule_id"]], "规则标识")[0]
    if value.get("time_window") is not None:
        schedule = value["time_window"]
        if not isinstance(schedule, dict) or set(schedule) != {"start", "end", "timezone"}:
            raise ValueError("时段须明确开始、结束和基地时区")
        try:
            for field in ("start", "end"):
                if not isinstance(schedule[field], str) or len(schedule[field]) != 5:
                    raise ValueError("时段格式须为HH:MM")
                time.fromisoformat(schedule[field])
            ZoneInfo(schedule["timezone"])
        except (ValueError, TypeError, ZoneInfoNotFoundError) as exc:
            raise ValueError("时段或时区不正确") from exc
        if schedule["start"] == schedule["end"]:
            raise ValueError("全天请不设置时段，开始与结束不能相同")
        result["time_window"] = dict(schedule)
    if "risk_profile" in value:
        result.update(risk_profile=value["risk_profile"], risk_basis=value.get("risk_basis"))
        nutrient_risk.validate(result)
    elif "risk_basis" in value:
        raise ValueError("阈值依据须关联明确风险方案")
    return result


def in_time_window(schedule, now):
    if not schedule:
        return True
    current = instant(now).astimezone(ZoneInfo(schedule["timezone"])).strftime("%H:%M")
    start, end = schedule["start"], schedule["end"]
    return start <= current < end if start < end else current >= start or current < end


def _fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()
    ).hexdigest()


def _unknown(message, node, **extra):
    return {
        "truth": "UNKNOWN",
        "condition": node,
        "missing": [message],
        "evidence": [],
        "observed_at": None,
        "input_fingerprint": None,
        **extra,
    }


def _compare(left, op, right):
    return {"LT": left < right, "LTE": left <= right, "GT": left > right, "GTE": left >= right}[op]


def _baseline_position_issue(baseline, row):
    profile, snapshot = row.get("point_profile"), baseline.get("position_snapshot")
    if profile is None and snapshot is None:
        return None
    if not isinstance(profile, dict) or profile.get("state") not in {"RESOLVED", "NOT_CONFIGURED"}:
        return "测点位置尚未核实，不能套用基线"
    if type(profile.get("has_moved")) is not bool:
        return "测点位置依据不完整，不能套用基线"
    if snapshot is None:
        return "测点已移动，请人工重新确认该位置的基线" if profile["has_moved"] else None
    if not isinstance(snapshot, dict) or type(snapshot.get("schema_version")) is not int or snapshot["schema_version"] != 1:
        return "基线位置确认依据不完整"
    points = snapshot.get("points")
    confirmed = points.get(str(row.get("point_id"))) if isinstance(points, dict) else None
    if (
        not isinstance(confirmed, dict)
        or confirmed.get("state") not in {"RESOLVED", "NOT_CONFIGURED"}
        or not isinstance(profile.get("position_epoch"), str)
        or not profile["position_epoch"]
        or confirmed.get("position_epoch") != profile["position_epoch"]
    ):
        return "该测点位置未获此版本基线确认，请重新确认"
    return None


def _matching_rows(item, observations, *, now, unit_id, test_only=False, reference=False):
    point = item.get("reference_point_id" if reference else "point_id")
    role = item.get("reference_role" if reference else "measurement_role")
    channel = item.get("reference_channel_id" if reference else "channel_id")
    rows = []
    for row in observations:
        if not isinstance(row, dict) or row.get("metric_code") != item["metric_code"]:
            continue
        if unit_id is not None and str(row.get("unit_id")) != str(unit_id):
            continue
        source = row.get("input_source", row.get("source", "WATER"))
        if source != item["source"] or point and str(row.get("point_id")) != point:
            continue
        if row.get("current_source") is False:
            continue
        profile = row.get("point_profile")
        if source == "WATER" and isinstance(profile, dict):
            try:
                deadlines = [profile.get("position_valid_until")]
                if role:
                    deadlines.append(profile.get("valid_until"))
                if any(instant(deadline) <= now for deadline in deadlines if deadline is not None):
                    continue
            except ValueError:
                continue
            if profile.get("has_moved") is True and profile.get("state") == "RESOLVED":
                try:
                    if instant(profile.get("actual_at")) > min(now, instant(row.get("observed_at"))):
                        continue
                except ValueError:
                    continue
            if ((role or item["statistic"] == "SPATIAL_DIFFERENCE")
                    and profile.get("state") in {"UNPROVEN", "CONFLICT"}):
                continue
        if role and row.get("measurement_role") != role:
            continue
        if channel and row.get("channel_id") != channel:
            continue
        truth_source = row.get("source_type")
        if test_only:
            if truth_source not in {"TEST_ONLY", "TEST_GENERATOR"} or row.get("test_only") is not True:
                continue
        elif row.get("test_only") or truth_source not in {
            "DEVICE",
            "WEATHER_OBSERVED",
            "WEATHER_FORECAST",
        }:
            continue
        try:
            at = instant(row.get("valid_at") if source == "WEATHER_FORECAST" else row.get("observed_at"))
        except ValueError:
            continue
        if source == "WEATHER_FORECAST":
            try:
                if instant(row.get("issued_at")) > now or instant(row.get("expires_at")) <= now:
                    continue
            except ValueError:
                continue
        calibration = row.get("calibration_state")
        valid = row.get("quality") == "GOOD" and (
            calibration in {"VERIFIED", "AUTO_CHECKED"} or (source != "WATER" and calibration == "NOT_APPLICABLE")
        )
        try:
            value = number(row.get("value_text", row.get("value"))) if valid else None
        except ValueError:
            value = None
        rows.append((at, value, row))
    return sorted(rows, key=lambda row: row[0])


def _evidence_input(item, r, index, *, base=None):
    return {
        "observed_at": r[0].isoformat(),
        "value": str(r[1]),
        "point_id": r[2].get("point_id"),
        "channel_id": r[2].get("channel_id"),
        "gateway_id": r[2].get("gateway_id"),
        "event_id": r[2].get("event_id"),
        "unit_id": r[2].get("unit_id"),
        "metric_code": item["metric_code"],
        "input_index": index,
        "source_type": r[2].get("source_type"),
        "quality": r[2].get("quality"),
        "calibration_state": r[2].get("calibration_state"),
        "input_source": item["source"],
        "test_only": r[2].get("test_only", False),
        **({"point_profile": {
            key: value for key, value in r[2]["point_profile"].items()
            if key in {"state", "position_epoch", "profile_epoch", "change_id", "profile_version",
                       "position_action", "has_moved", "attribution_epoch", "actual_at", "valid_until",
                       "measurement_role", "layer", "depth_m", "recorded_at", "movement_actual_at",
                       "position_valid_until"}
        }} if isinstance(r[2].get("point_profile"), dict) else {}),
        **(
            {
                "valid_at": r[0].isoformat(),
                "issued_at": r[2]["issued_at"],
                "expires_at": r[2]["expires_at"],
            }
            if item["source"] == "WEATHER_FORECAST"
            else {}
        ),
        **(
            {
                "baseline_id": item["baseline_id"],
                "baseline_version": item["baseline_version"],
                "baseline_value": str(base),
            }
            if item["statistic"] == "DEVIATION_PERCENT"
            else {}
        ),
    }

def _window_issue(item, count, span, duration, gaps):
    if count < item["minimum_samples"]:
        return "统计窗口样本不足"
    coverage = Decimal(str(span)) / Decimal(str(duration)) * 100 if duration else Decimal(0)
    if coverage < number(item["minimum_coverage_percent"]):
        return "统计窗口覆盖不足"
    if any(gap > item["max_gap_seconds"] for gap in gaps):
        return "统计窗口存在采样中断"
    return None


class _PreparedDayRange:
    """只缓存本次单探头的真实前缀；SHA仍为原完整证据数组的SHA。"""

    def __init__(self, item, matched, indices, stale_after_seconds):
        self.item, self.stale_after_seconds = item, stale_after_seconds
        self.times, self.prefixes = [], []
        zone, current = ZoneInfo(item["timezone"]), None
        for row in matched:
            at, value, original = row
            midnight = at.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
            if current is None or current["midnight"] != midnight:
                current = {"midnight": midnight, "count": 0, "first": at, "last": at,
                           "min": value, "max": value, "max_gap": 0, "received": None,
                           "missing_received": False}
                fingerprint = hashlib.sha256(b"[")
            if current["count"]:
                fingerprint.update(b",")
            entry = _evidence_input(item, row, indices[id(original)])
            fingerprint.update(json.dumps(entry, sort_keys=True, default=str, separators=(",", ":")).encode())
            completed = fingerprint.copy()
            completed.update(b"]")
            try:
                received = instant(original.get("received_at"))
            except ValueError:
                received = None
            current.update(
                count=current["count"] + 1,
                max_gap=max(current["max_gap"], (at - current["last"]).total_seconds()),
                last=at, min=min(current["min"], value), max=max(current["max"], value),
                received=max(filter(None, (current["received"], received)), default=None),
                missing_received=current["missing_received"] or received is None,
            )
            self.times.append(at)
            self.prefixes.append({**current, "input_fingerprint": completed.hexdigest()})

    def at(self, at):
        index = bisect_right(self.times, at) - 1
        if index < 0:
            return _unknown("缺少有效且归属明确的所选指标数据", self.item), []
        value = self.prefixes[index]
        if (at - value["last"]).total_seconds() > self.stale_after_seconds:
            return _unknown("所选测点数据已过期", self.item), []
        midnight = at.astimezone(ZoneInfo(self.item["timezone"])).replace(
            hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
        count = value["count"] if value["midnight"] == midnight else 0
        span = (value["last"] - value["first"]).total_seconds() if count else 0
        issue = _window_issue(self.item, count, span, (at - midnight).total_seconds(), (value["max_gap"],))
        if issue:
            return _unknown(issue, self.item), []
        clock = value["last"].isoformat()
        result = {
            "truth": "TRUE" if _compare(value["max"] - value["min"], self.item["comparison"],
                                         number(self.item["value"])) else "FALSE",
            "condition": self.item, "missing": [], "observed_at": clock,
            "clock_mode": "OBSERVATION", "clock_at": clock, "clock_valid_until": None,
            "forecast_issued_at": None, "input_fingerprint": value["input_fingerprint"],
            "input_received_at": value["received"].isoformat()
            if value["received"] and not value["missing_received"] else None,
            "historical_inputs": False,
        }
        return result, [(value["first"], value["last"])]


def _prepare_day_range(condition, observations, *, now, unit_id, stale_after_seconds):
    item = validate_condition(condition)
    if item["op"] != "compare" or item["source"] != "WATER" or item["statistic"] != "DAY_RANGE":
        return None
    matched = _matching_rows(item, observations, now=now, unit_id=unit_id)
    if not matched or any(row[1] is None for row in matched):
        return None
    zone = ZoneInfo(item["timezone"])
    for day in {row[0].astimezone(zone).date() for row in matched}:
        midnight = datetime.combine(day, time()).replace(tzinfo=zone)
        # 午夜跳变可能重新纳入先前的小时，不能按单调日内前缀缓存。
        if midnight.replace(fold=0).utcoffset() != midnight.replace(fold=1).utcoffset():
            return None
    identities = {(row[2].get("point_id"), row[2].get("gateway_id"), row[2].get("channel_id"))
                  for row in matched}
    if len(identities) != 1:
        return None
    by_time = {}
    for row in matched:
        previous = by_time.get(row[0])
        if previous is not None and previous[1] != row[1]:
            return None
        by_time[row[0]] = row
    indices = {id(row): index for index, row in enumerate(observations)}
    return _PreparedDayRange(item, list(by_time.values()), indices, stale_after_seconds)


def evaluate_condition(
    condition, observations, *, now, stale_after_seconds, unit_id=None, baselines=None, test_only=False
):
    node = validate_condition(condition)
    now = instant(now)
    _integer(stale_after_seconds, 1, 604800, "数据有效期")
    if not isinstance(observations, (list, tuple)) or len(observations) > MAX_OBSERVATIONS:
        return _unknown("输入数量超出支持范围", node)
    baselines = baselines or {}
    row_indices = {id(row): index for index, row in enumerate(observations) if isinstance(row, dict)}

    def merge_proofs(parts):
        times = sorted({value for part in parts for value in part["measurement_times"]})
        deadlines = [instant(part["clock_valid_until"]) for part in parts if part["clock_valid_until"]]
        publications = [instant(part["forecast_issued_at"]) for part in parts if part["forecast_issued_at"]]
        return {
            "measurement_times": times,
            "clock_valid_until": min(deadlines).isoformat() if deadlines else None,
            "forecast_issued_at": max(publications).isoformat() if publications else None,
            "supporting_paths": [
                list(path)
                for path in sorted(
                    {tuple(path) for part in parts for path in part.get("supporting_paths", [])}
                )
            ],
            "supporting_input_indices": sorted(
                {index for part in parts for index in part.get("supporting_input_indices", [])}
            ),
        }

    def proofs_for(children, *, require_all, alignment=None):
        proofs = (
            [
                {
                    "measurement_times": [],
                    "clock_valid_until": None,
                    "forecast_issued_at": None,
                    "supporting_paths": [],
                    "supporting_input_indices": [],
                }
            ]
            if require_all
            else []
        )
        for child in children:
            candidates = (
                (merge_proofs([left, right]) for left in proofs for right in child["clock_certificates"])
                if require_all
                else iter([*proofs, *child["clock_certificates"]])
            )
            distinct = {}
            for proof in candidates:
                times = [instant(value) for value in proof["measurement_times"]]
                if alignment is not None and times and (max(times) - min(times)).total_seconds() > alignment:
                    continue
                distinct[_fingerprint(proof)] = proof
                if len(distinct) > MAX_CLOCK_PROOFS:
                    return None
            proofs = list(distinct.values())
        return proofs

    def proof_clock(proofs):
        if not proofs:
            return {
                "clock_mode": "OBSERVATION",
                "clock_at": None,
                "clock_valid_until": None,
                "measurement_times": [],
                "forecast_issued_at": None,
                "requires_forecast": False,
                "clock_certificates": [],
                "supporting_paths": [],
                "supporting_input_indices": [],
            }

        def preference(proof):
            measured = [instant(value) for value in proof["measurement_times"]]
            return (
                bool(measured),
                min(measured) if measured else now,
                instant(proof["clock_valid_until"])
                if proof["clock_valid_until"]
                else datetime.max.replace(tzinfo=UTC),
            )

        chosen = max(proofs, key=preference)
        measured = [instant(value) for value in chosen["measurement_times"]]
        return {
            **chosen,
            "clock_certificates": proofs,
            "clock_mode": "OBSERVATION" if measured else "FORECAST_VALIDITY",
            "clock_at": (min(measured) if measured else now).isoformat(),
            "requires_forecast": chosen["forecast_issued_at"] is not None,
        }

    def visit(item, path=()):
        if item["op"] in {"all", "any"}:
            children = [visit(child, (*path, index)) for index, child in enumerate(item["conditions"])]
            states = [child["truth"] for child in children]
            truth = (
                ("FALSE" if "FALSE" in states else "TRUE" if all(s == "TRUE" for s in states) else "UNKNOWN")
                if item["op"] == "all"
                else (
                    "TRUE"
                    if "TRUE" in states
                    else "FALSE"
                    if all(s == "FALSE" for s in states)
                    else "UNKNOWN"
                )
            )
            deciding = [c for c in children if c["truth"] == ("TRUE" if truth == "TRUE" else "FALSE")]
            times = [instant(c["observed_at"]) for c in deciding if c.get("observed_at")]
            require_all = (item["op"] == "all") == (truth == "TRUE")
            missing = [message for c in children for message in c.get("missing", [])]
            # OR的可选依据留给外层组合，不能把所有真分支强算成同时必需。
            proofs = (
                proofs_for(
                    deciding,
                    require_all=require_all,
                    alignment=item["alignment_seconds"] if item["op"] == "all" and truth == "TRUE" else None,
                )
                if truth != "UNKNOWN"
                else []
            )
            if proofs is None:
                truth = "UNKNOWN"
                missing.append("组合条件的可选依据过多，请拆分规则")
            elif not proofs and truth != "UNKNOWN":
                truth = "UNKNOWN"
                missing.append("组合条件采样时间不匹配")
            evidence = [entry for c in children for entry in c.get("evidence", [])]
            basis = (
                (min(times) if (item["op"] == "all") == (truth == "TRUE") else max(times)) if times else None
            )
            return {
                "truth": truth,
                "condition": item,
                "children": children,
                "missing": missing,
                "evidence": evidence,
                "observed_at": basis.isoformat() if basis and truth != "UNKNOWN" else None,
                "input_fingerprint": _fingerprint([c.get("input_fingerprint") for c in children]),
                **proof_clock(proofs),
            }
        return leaf(item, path)

    def matching(item, *, reference=False):
        return _matching_rows(item, observations, now=now, unit_id=unit_id,
                              test_only=test_only, reference=reference)

    def leaf(item, path):
        rows = matching(item)
        if not rows:
            return _unknown("缺少有效且归属明确的所选指标数据", item)
        groups = {}
        for row in rows:
            raw = row[2]
            key = (str(raw.get("point_id")), str(raw.get("gateway_id")), str(raw.get("channel_id")))
            channel = groups.setdefault(key, {})
            old = channel.get(row[0])
            if old and item["source"] == "WEATHER_FORECAST":
                if instant(raw["issued_at"]) < instant(old[2]["issued_at"]):
                    continue
            elif old and old[1] != row[1]:
                row = (row[0], None, row[2])
            channel[row[0]] = row
        evaluated, failures = [], []
        for key, by_time in groups.items():
            values = [by_time[t] for t in sorted(by_time)]
            if item["source"] == "WEATHER_FORECAST":
                issued = max(instant(r[2]["issued_at"]) for r in values)
                values = [
                    r
                    for r in values
                    if instant(r[2]["issued_at"]) == issued
                    and now <= r[0] <= now + timedelta(hours=item["forecast_hours"])
                ]
                if not values:
                    failures.append("所选预报窗口没有有效数据")
                    continue
            at, value, original = values[-1]
            basis_at = instant(original["issued_at"]) if item["source"] == "WEATHER_FORECAST" else at
            if item["source"] != "WEATHER_FORECAST" and at > now:
                failures.append("最新采样时间在未来，须核对设备时钟")
                continue
            if value is None:
                failures.append("最新读数的质量、校准或数值待核")
                continue
            age = (now - basis_at).total_seconds()
            if (
                age > stale_after_seconds
                or item["source"] == "WEATHER_FORECAST"
                and age == stale_after_seconds
            ):
                failures.append("所选测点数据已过期")
                continue
            stat = item["statistic"]
            used = [values[-1]]
            if stat == "DEVIATION_PERCENT":
                baseline = baselines.get(
                    (item["baseline_id"], item["baseline_version"]), baselines.get(item["baseline_id"])
                )
                if not isinstance(baseline, dict) or baseline.get("status") != "CONFIRMED":
                    failures.append("本塘基线尚未确认")
                    continue
                if (
                    str(baseline.get("unit_id")) != str(unit_id)
                    or baseline.get("metric_code") != item["metric_code"]
                    or baseline.get("version") != item["baseline_version"]
                    or baseline.get("point_id")
                    and str(baseline["point_id"]) != str(original.get("point_id"))
                ):
                    failures.append("基线不属于当前塘和指标")
                    continue
                try:
                    if (
                        baseline.get("valid_from")
                        and instant(baseline["valid_from"]) > now
                        or baseline.get("valid_until")
                        and instant(baseline["valid_until"]) <= now
                    ):
                        failures.append("基线不在有效期内")
                        continue
                except ValueError:
                    failures.append("基线有效期不正确")
                    continue
                position_issue = _baseline_position_issue(baseline, original)
                if position_issue:
                    failures.append(position_issue)
                    continue
                try:
                    base = number(baseline.get("value"))
                except ValueError:
                    failures.append("基线值不正确")
                    continue
                if base == 0:
                    failures.append("零基线无法计算百分比")
                    continue
                value = (value - base) / abs(base) * 100
            elif stat == "SPATIAL_DIFFERENCE":
                peers = matching(item, reference=True)
                identities = {(r[2].get("gateway_id"), r[2].get("channel_id")) for r in peers}
                if len(identities) > 1:
                    failures.append("对照测点有多个通道，须明确选择")
                    continue
                peer = peers[-1] if peers else None
                if (
                    peer is None
                    or peer[1] is None
                    or peer[0] > now
                    or (now - peer[0]).total_seconds() > stale_after_seconds
                    or abs((at - peer[0]).total_seconds()) > item["alignment_seconds"]
                ):
                    failures.append("缺少时间匹配的对照测点数据")
                    continue
                value -= peer[1]
                used.append(peer)
            elif stat != "LATEST":
                if stat == "DAY_RANGE":
                    start = (
                        now.astimezone(ZoneInfo(item["timezone"]))
                        .replace(hour=0, minute=0, second=0, microsecond=0)
                        .astimezone(UTC)
                    )
                    duration = (now - start).total_seconds()
                    end = now
                elif item["source"] == "WEATHER_FORECAST":
                    start, end = now, now + timedelta(hours=item["forecast_hours"])
                    duration = item["window_seconds"]
                else:
                    start, end = now - timedelta(seconds=item["window_seconds"]), now
                    duration = item["window_seconds"]
                used = [r for r in values if start <= r[0] <= end and r[1] is not None]
                span = (used[-1][0] - used[0][0]).total_seconds() if used else 0
                gaps = ((b[0] - a[0]).total_seconds() for a, b in zip(used, used[1:], strict=False))
                issue = _window_issue(item, len(used), span, duration, gaps)
                if issue:
                    failures.append(issue)
                    continue
                first, last = used[0][1], used[-1][1]
                if stat == "PERCENT_CHANGE" and first == 0:
                    failures.append("零起点无法计算百分比")
                    continue
                value = (
                    max(r[1] for r in used)
                    if stat == "MAX"
                    else min(r[1] for r in used)
                    if stat == "MIN"
                    else max(r[1] for r in used) - min(r[1] for r in used)
                    if stat in {"RANGE", "DAY_RANGE"}
                    else last - first
                    if stat == "CHANGE"
                    else (last - first) / abs(first) * 100
                    if stat == "PERCENT_CHANGE"
                    else (last - first) / Decimal(str(span)) * 3600
                )
            hit = _compare(value, item["comparison"], number(item["value"]))
            inputs = [_evidence_input(item, r, row_indices[id(r[2])],
                                      base=base if stat == "DEVIATION_PERCENT" else None) for r in used]
            evaluated.append(
                {
                    "truth": "TRUE" if hit else "FALSE",
                    "value": str(value),
                    "observed_at": basis_at.isoformat(),
                    "inputs": inputs,
                    "sensor_key": key,
                }
            )
        if not evaluated:
            return _unknown("；".join(dict.fromkeys(failures)), item)
        truth = "TRUE" if any(r["truth"] == "TRUE" for r in evaluated) else "UNKNOWN" if failures else "FALSE"
        relevant = [r for r in evaluated if r["truth"] == "TRUE"] if truth == "TRUE" else evaluated
        at = min(instant(r["observed_at"]) for r in relevant)
        evidence = [entry for r in evaluated for entry in r["inputs"]]
        forecast = item["source"] == "WEATHER_FORECAST"
        parts = []
        for value in relevant:
            inputs = value["inputs"] if forecast else []
            deadline = min(
                (
                    min(
                        instant(entry["expires_at"]),
                        instant(entry["issued_at"]) + timedelta(seconds=stale_after_seconds),
                    )
                    for entry in inputs
                ),
                default=None,
            )
            parts.append(
                {
                    "measurement_times": [] if forecast else [value["observed_at"]],
                    "clock_valid_until": deadline.isoformat() if deadline else None,
                    "forecast_issued_at": max(instant(entry["issued_at"]) for entry in inputs).isoformat()
                    if inputs
                    else None,
                    "supporting_paths": [list(path)],
                    "supporting_input_indices": sorted({entry["input_index"] for entry in value["inputs"]}),
                }
            )
        proofs = parts if truth == "TRUE" else [merge_proofs(parts)] if truth == "FALSE" else []
        if len(proofs) > MAX_CLOCK_PROOFS:
            return _unknown("组合条件的可选依据过多，请拆分规则", item)
        return {
            "truth": truth,
            "condition": item,
            "values": evaluated,
            "missing": list(dict.fromkeys(failures)),
            "evidence": evidence,
            "observed_at": at.isoformat(),
            "input_fingerprint": _fingerprint(evidence),
            **proof_clock(proofs),
        }

    result = visit(node)
    movement_times = []
    for index in result.get("supporting_input_indices", []):
        profile = observations[index].get("point_profile")
        if not isinstance(profile, dict) or profile.get("has_moved") is not True:
            continue
        value = profile.get("movement_actual_at") or (profile.get("actual_at") if profile.get("position_action") == "MOVE" else None)
        if value:
            try:
                at = instant(value)
                if at <= min(now, instant(observations[index].get("observed_at"))):
                    movement_times.append(at)
            except ValueError:
                continue
    if movement_times:
        result["position_context_at"] = max(movement_times).isoformat()
    return result


def transition(state, result, *, now, effective_at, sustain_seconds, recovery_seconds, stale_after_seconds):
    now, effective = instant(now), instant(effective_at)
    if result.get("position_context_at"):
        effective = max(effective, instant(result["position_context_at"]))
    _integer(sustain_seconds, 0, 86400, "异常持续")
    _integer(recovery_seconds, 0, 86400, "恢复持续")
    _integer(stale_after_seconds, 1, 604800, "连续采样有效间隔")
    current = dict(state or {})
    if current.get("effective_at") != effective.isoformat():
        current = {"active": bool(current.get("active")), "effective_at": effective.isoformat()}
    current["decision"] = result["truth"]
    current["last_checked_at"] = now.isoformat()
    if result["truth"] == "UNKNOWN" or not result.get("observed_at"):
        current.pop("bad_since", None)
        current.pop("good_since", None)
        return current, []
    mode = result.get("clock_mode", "OBSERVATION")
    deadline = result.get("clock_valid_until")
    if (
        mode not in {"OBSERVATION", "FORECAST_VALIDITY"}
        or (mode == "FORECAST_VALIDITY" and not deadline)
        or (deadline and instant(deadline) <= now)
    ):
        current.update(decision="UNKNOWN")
        current.pop("bad_since", None)
        current.pop("good_since", None)
        return current, []
    mode_changed = current.get("clock_mode", "OBSERVATION") != mode
    previous_deadline = current.get("clock_valid_until")
    continuity_broken = bool(previous_deadline and instant(previous_deadline) <= now)
    restart_at = now if mode_changed or continuity_broken else effective
    if mode_changed or continuity_broken:
        current.pop("bad_since", None)
        current.pop("good_since", None)
    if mode_changed:
        current.pop("last_clock_at", None)
    current["clock_mode"] = mode
    at = instant(result.get("clock_at", result["observed_at"]))
    if at > now:
        return current, []
    previous = current.get("last_clock_at") or (
        current.get("last_observed_at") if mode == "OBSERVATION" and not mode_changed else None
    )
    prior_at = instant(previous) if previous else None
    if prior_at is not None and (
        at <= prior_at
        or mode == "OBSERVATION"
        and result.get("input_fingerprint") == current.get("input_fingerprint")
    ):
        return current, []
    if prior_at is not None and (at - prior_at).total_seconds() > stale_after_seconds:
        current.pop("bad_since", None)
        current.pop("good_since", None)
        restart_at = now
    current.update(
        last_observed_at=result["observed_at"],
        last_clock_at=at.isoformat(),
        input_fingerprint=result.get("input_fingerprint"),
        clock_valid_until=deadline,
        last_forecast_issued_at=result.get("forecast_issued_at"),
    )
    if result["truth"] == "TRUE":
        current.pop("good_since", None)
        since = instant(current.setdefault("bad_since", max(at, effective, restart_at).isoformat()))
        if (
            not current.get("active")
            and max(0, (max(at, effective) - since).total_seconds()) >= sustain_seconds
        ):
            current["active"] = True
            return current, ["OPEN"]
    else:
        current.pop("bad_since", None)
        since = instant(current.setdefault("good_since", max(at, effective, restart_at).isoformat()))
        if current.get("active") and max(0, (max(at, effective) - since).total_seconds()) >= recovery_seconds:
            current["active"] = False
            return current, ["RECOVER"]
    return current, []
