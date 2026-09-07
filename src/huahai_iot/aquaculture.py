"""Deterministic, server-evaluated aquaculture exhibition domain.

Nothing in this module represents approved animal-health thresholds or device data.
"""

from __future__ import annotations

import math
from copy import deepcopy
from uuid import uuid4

SCENARIOS = [
    {"id": key, "label": label}
    for key, label in [
        ("normal", "正常"),
        ("candidate", "首次超限"),
        ("active", "持续预警"),
        ("critical", "严重升级"),
        ("recovering", "恢复观察"),
        ("recovered", "稳定恢复"),
        ("stale", "采样中断"),
    ]
]
ENDS = dict(normal=1, candidate=2, active=4, critical=5, recovering=6, recovered=8, stale=4)
EDITABLE = frozenset(
    (
        "min",
        "max",
        "critical_min",
        "critical_max",
        "ideal_min",
        "ideal_max",
        "duration_seconds",
        "recovery_seconds",
        "margin",
        "basis_note",
    )
)


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def validate_rule(rule):
    if not isinstance(rule, dict):
        raise ValueError("Rule must be an object")
    for key in ("metric_key", "metric_name", "unit", "basis_note"):
        if not isinstance(rule.get(key), str):
            raise ValueError(f"Invalid {key}")
    if (
        not rule["metric_key"]
        or not rule["metric_name"]
        or not rule["basis_note"].strip()
        or len(rule["basis_note"]) > 2000
    ):
        raise ValueError("Metric and threshold basis are required")
    bounds = ("min", "max", "critical_min", "critical_max", "ideal_min", "ideal_max")
    for key in bounds:
        if rule.get(key) is not None and not _number(rule[key]):
            raise ValueError(f"Invalid {key}")
    low, high = rule.get("min"), rule.get("max")
    if low is None and high is None:
        raise ValueError("At least one limit is required")
    if low is not None and high is not None and low > high:
        raise ValueError("Reversed limits")
    for key in ("duration_seconds", "recovery_seconds", "margin"):
        if not _number(rule.get(key)) or rule[key] < 0:
            raise ValueError(f"Invalid {key}")
    if rule["duration_seconds"] > 86400 or rule["recovery_seconds"] > 86400:
        raise ValueError("Duration exceeds one day")
    if low is not None and high is not None and low + rule["margin"] > high - rule["margin"]:
        raise ValueError("Empty recovery interval")
    for key, limit, invalid in (
        ("critical_min", low, lambda a, b: a >= b),
        ("critical_max", high, lambda a, b: a <= b),
    ):
        if rule.get(key) is not None and (limit is None or invalid(rule[key], limit)):
            raise ValueError(f"Invalid {key}")
    for key in ("ideal_min", "ideal_max"):
        value = rule.get(key)
        if value is not None and ((low is not None and value < low) or (high is not None and value > high)):
            raise ValueError("Ideal interval outside allowed limits")
    if (
        rule.get("ideal_min") is not None
        and rule.get("ideal_max") is not None
        and rule["ideal_min"] > rule["ideal_max"]
    ):
        raise ValueError("Reversed ideal interval")
    return rule


def evaluate(readings, rule, now, run_id):
    """Evaluate complete run history; durations are seconds on its logical clock."""
    validate_rule(rule)
    if not _number(now) or now < 0:
        raise ValueError("Invalid evaluation time")
    by_id, conflicts, by_time = {}, set(), {}
    for row in readings:
        if (
            not isinstance(row.get("id"), str)
            or not row["id"]
            or not _number(row.get("offset_seconds"))
            or row["offset_seconds"] < 0
        ):
            raise ValueError("Invalid observation")
        if row.get("unit") != rule["unit"]:
            raise ValueError("Observation unit mismatch")
        if row["offset_seconds"] > now:
            continue
        if row["id"] in by_id and row != by_id[row["id"]]:
            conflicts.add(row["id"])
        by_id[row["id"]] = row
        by_time.setdefault(row["offset_seconds"], []).append(row)
    active = completed = candidate = recovery = last = latest = previous = None
    risk, transitions = "normal", []

    def record(kind, at):
        transitions.append({"type": kind, "at_seconds": at})

    def severity():
        return active["severity"] if active else "normal"

    for at, group in sorted(by_time.items()):
        row = min(group, key=lambda item: item["id"])
        bad = any(
            item["id"] in conflicts
            or item.get("value") != row.get("value")
            or item.get("quality") != row.get("quality")
            for item in group
        )
        latest = row
        if previous is not None and at - previous > 360:
            candidate = recovery = None
            risk = severity() if active else "recovered" if completed else "normal"
        previous = at
        if bad or row.get("quality") != "GOOD" or not _number(row.get("value")):
            candidate = recovery = None
            risk = severity() if active else "recovered" if completed else "normal"
            latest = {**row, "quality": "BAD"}
            record("quality", at)
            continue
        last = row
        value = row["value"]
        direction = (
            "low"
            if rule.get("min") is not None and value < rule["min"]
            else "high"
            if rule.get("max") is not None and value > rule["max"]
            else None
        )
        critical = (
            direction == "low" and rule.get("critical_min") is not None and value <= rule["critical_min"]
        ) or (direction == "high" and rule.get("critical_max") is not None and value >= rule["critical_max"])
        if direction:
            if active and active["direction"] != direction:
                record("direction_changed", at)
                active = completed = candidate = recovery = None
            if active:
                if recovery:
                    record("recovery_cancelled", at)
                recovery = None
                if critical and active["severity"] != "critical":
                    active["severity"] = "critical"
                    record("escalated", at)
                risk = severity()
                continue
            completed = None
            if not candidate or candidate["direction"] != direction:
                candidate = {"at": at, "direction": direction, "count": 0}
                record("candidate", at)
            candidate["count"] += 1
            if critical or (candidate["count"] >= 2 and at - candidate["at"] >= rule["duration_seconds"]):
                active = {
                    "event_id": f"{run_id}:{direction}:{candidate['at']}",
                    "direction": direction,
                    "opened_at_seconds": candidate["at"],
                    "triggered_at_seconds": at,
                    "recovered_at_seconds": None,
                    "severity": "critical" if critical else "active",
                }
                candidate = None
                record("triggered", at)
                risk = severity()
            else:
                risk = "candidate"
            continue
        candidate = None
        if active:
            inside = (rule.get("min") is None or value >= rule["min"] + rule["margin"]) and (
                rule.get("max") is None or value <= rule["max"] - rule["margin"]
            )
            if not inside:
                if recovery:
                    record("recovery_cancelled", at)
                recovery = None
                risk = severity()
                continue
            if not recovery:
                recovery = {"at": at, "count": 0}
                record("recovering", at)
            recovery["count"] += 1
            risk = "recovering"
            if recovery["count"] >= 2 and at - recovery["at"] >= rule["recovery_seconds"]:
                completed = {**active, "recovered_at_seconds": at}
                active = recovery = None
                risk = "recovered"
                record("recovered", at)
        else:
            attention = (rule.get("ideal_min") is not None and value < rule["ideal_min"]) or (
                rule.get("ideal_max") is not None and value > rule["ideal_max"]
            )
            risk = "recovered" if completed else "attention" if attention else "normal"
    stale = last is None or now - last["offset_seconds"] > 450
    quality = latest is not None and (latest.get("quality") != "GOOD" or not _number(latest.get("value")))
    if stale and not quality:
        record("stale", now)
    event = active or completed or {}
    return {
        "status": "quality" if quality else "stale" if stale else risk,
        "risk_status": risk,
        "event_id": event.get("event_id"),
        "opened_at_seconds": event.get("opened_at_seconds"),
        "triggered_at_seconds": event.get("triggered_at_seconds"),
        "recovered_at_seconds": event.get("recovered_at_seconds"),
        "last_value": last["value"] if last else None,
        "elapsed_seconds": (
            event.get("recovered_at_seconds") if event.get("recovered_at_seconds") is not None else now
        )
        - event["opened_at_seconds"]
        if event
        else 0,
        "transitions": transitions,
    }


def replay(unit, scenario_id, *, run_id=None):
    if scenario_id not in ENDS:
        raise ValueError("Unknown scenario")
    unit = deepcopy(unit)
    unit["run_id"] = run_id or str(uuid4())
    unit["scenario_id"] = scenario_id
    end = ENDS[scenario_id]
    unit["readings"] = [
        {
            "id": f"{unit['run_id']}:{i}",
            "offset_seconds": i * 300,
            "value": value,
            "unit": unit["rule"]["unit"],
            "quality": "GOOD",
        }
        for i, value in enumerate(unit["fixture_values"][: end + 1])
    ]
    now = end * 300 + (600 if scenario_id == "stale" else 0)
    unit["evaluation"] = evaluate(unit["readings"], unit["rule"], now, unit["run_id"])
    unit["ack"] = None
    for metric in unit["metrics"]:
        if metric["key"] == unit["rule"]["metric_key"]:
            metric["value"] = unit["evaluation"]["last_value"]
            metric["min"], metric["max"] = unit["rule"].get("min"), unit["rule"].get("max")
    return unit


def update_rule(unit, changes):
    if not changes or set(changes) - EDITABLE:
        raise ValueError("Unsupported rule field")
    updated = deepcopy(unit)
    updated["rule"] = validate_rule({**unit["rule"], **changes})
    updated["rule_version"] += 1
    return replay(updated, unit["scenario_id"])


def seed_units():
    # station_code is resolved to UUID only inside the migration.
    specifications = [
        (
            "eel",
            "黄鳝",
            "aquaculture_station_01",
            "黄鳝 A01 池",
            "成鱼养殖",
            "ph",
            "pH",
            "",
            6.5,
            8,
            None,
            8.4,
            7,
            7.5,
            [7.3, 7.4, 8.1, 8.2, 8.3, 8.4, 7.7, 7.6, 7.4],
            "active",
            "用户 pH 参数草稿；严重线为演示值，生产使用前须审核",
        ),
        (
            "pompano",
            "黄特鲳",
            "yangjiang_station_01",
            "黄特鲳 B02 网箱",
            "海水养殖",
            "do",
            "溶解氧",
            "mg/L",
            5,
            None,
            3.5,
            None,
            None,
            None,
            [6.2, 6, 4.9, 4.7, 4.4, 3.4, 5.3, 5.5, 5.8],
            "critical",
            "按卵形鲳鲹展演；学名与生产阈值待确认",
        ),
        (
            "mandarin",
            "鳜鱼",
            "aquaculture_station_01",
            "鳜鱼 C03 池",
            "池塘养殖",
            "do",
            "溶解氧",
            "mg/L",
            6,
            None,
            4.5,
            None,
            None,
            None,
            [7.1, 6.8, 5.8, 5.5, 5.1, 4.2, 6.3, 6.5, 6.8],
            "active",
            "DB3406/T 020—2023 池塘溶氧候选范围；严重线仅供展演",
        ),
        (
            "mahseer",
            "忘不了鱼",
            "guilin_station_01",
            "忘不了鱼 D01 池",
            "养殖展示",
            "temp",
            "水温",
            "℃",
            24,
            30,
            None,
            32,
            None,
            None,
            [27, 28, 30.4, 30.8, 31.2, 32.2, 29.5, 29.2, 28.7],
            "normal",
            "物种待确认；温度为展演参数，不是国家标准或养殖指导",
        ),
    ]
    result = []
    for (
        species_id,
        name,
        station,
        pond,
        phase,
        key,
        metric_name,
        unit,
        low,
        high,
        cl,
        ch,
        il,
        ih,
        values,
        scenario,
        basis,
    ) in specifications:
        rule = dict(
            metric_key=key,
            metric_name=metric_name,
            unit=unit,
            min=low,
            max=high,
            critical_min=cl,
            critical_max=ch,
            ideal_min=il,
            ideal_max=ih,
            duration_seconds=300,
            recovery_seconds=600,
            margin=0.1,
            basis_note=basis,
        )
        stable = {
            "eel": [
                ("temp", "水温", "℃", 28, 26, 30),
                ("ph", "pH", "", 7.3, 6.5, 8),
                ("do", "溶解氧", "mg/L", 5.6, 5, None),
                ("tan", "氨氮", "mg/L", 0.32, None, 1),
                ("nitrite", "亚硝酸盐", "mg/L", 0.08, None, 0.5),
            ],
            "pompano": [
                ("temp", "水温", "℃", 27, 24, 30),
                ("ph", "pH", "", 8, 7.5, 8.5),
                ("do", "溶解氧", "mg/L", 6.2, 5, None),
                ("salinity", "盐度", "‰", 25, 20, 30),
                ("tan", "氨氮", "mg/L", 0.16, None, 0.5),
            ],
            "mandarin": [
                ("temp", "水温", "℃", 27, 24, 30),
                ("ph", "pH", "", 7.4, 6.5, 8.5),
                ("do", "溶解氧", "mg/L", 7.1, 6, None),
                ("tan", "氨氮", "mg/L", 0.12, None, 0.5),
                ("nitrite", "亚硝酸盐", "mg/L", 0.04, None, 0.1),
            ],
            "mahseer": [
                ("temp", "水温", "℃", 27, 24, 30),
                ("ph", "pH", "", 7.2, 6.5, 8),
                ("do", "溶解氧", "mg/L", 6.5, 5, None),
                ("tan", "氨氮", "mg/L", 0.15, None, 0.5),
                ("nitrite", "亚硝酸盐", "mg/L", 0.03, None, 0.1),
            ],
        }
        metrics = [
            dict(key=k, name=n, unit=u, value=v, min=lo, max=hi) for k, n, u, v, lo, hi in stable[species_id]
        ]
        item = dict(
            id=str(uuid4()),
            station_code=station,
            species_id=species_id,
            species_name=name,
            unit_name=pond,
            growth_stage=phase,
            version=1,
            rule_version=1,
            source_type="TEST_GENERATOR",
            data_truth="TEST_ONLY",
            rule=rule,
            metrics=metrics,
            fixture_values=values,
        )
        result.append(replay(item, scenario))
    return result


def public_unit(unit):
    result = deepcopy(unit)
    result.pop("fixture_values", None)
    result.pop("station_code", None)
    return result
