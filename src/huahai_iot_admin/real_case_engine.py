"""Real pond-bound DEVICE evidence. Environmental cases are never diagnoses."""

import json
from datetime import date, datetime
from hashlib import sha256
from math import isfinite
from zoneinfo import ZoneInfo

from .pathogen_knowledge import CATALOG, VERSION

METRICS = {
    41201: ("water_temp", "水温", "℃"),
    41202: ("ph", "水体pH", "—"),
    41206: ("do", "溶解氧", "mg/L"),
    41204: ("ec", "水体EC", "μS/cm"),
}
RULE_VERSION = "pond-environment-reference-v1"


def at(value):
    if isinstance(value, datetime):
        return value if value.tzinfo else None
    try:
        d = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return d if d.tzinfo else None
    except (TypeError, ValueError, AttributeError):
        return None


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def suffix(rows, test):
    matching = []
    for row in reversed(rows):
        if not test(row["value"]):
            break
        matching.append(row)
    return (
        len(matching) >= 2
        and (at(matching[0]["observed_at"]) - at(matching[-1]["observed_at"])).total_seconds() >= 60
    )


def assess(job):
    p = job["profile"]
    now = at(job["checked_at"])
    if now is None:
        raise ValueError("Invalid evaluation time")
    effective = at(p["effective_at"])
    if effective is None or effective > now:
        raise ValueError("Invalid binding time")
    result = {
        "source_type": "DEVICE",
        "data_truth": "FIELD_UNVERIFIED",
        "mode": "ENVIRONMENT_REFERENCE",
        "knowledge_version": VERSION,
        "rule_version": RULE_VERSION,
        "checked_at": now.isoformat(),
        "status": "INSUFFICIENT",
        "summary": "证据不足，等待有效连续采样",
        "metrics": [],
        "findings": [],
        "gaps": ["缺少现场症状、病原检测和专业诊断，不能据水质确诊"],
        "actions": [
            "核对采样时间、探头状态及水样；记录摄食、游动和异常死亡情况。",
            "异常持续或出现症状时联系专业人员采样复核。",
        ],
        "evidence_ids": [],
        "conditions": [],
        "recovered_conditions": [],
    }
    if not job.get("binding_valid", False) or job.get("truncated"):
        result["gaps"].append("通道绑定已变化或窗口不完整，请复核后重新绑定")
        return episode(result, job)
    observation = p.get("husbandry_observed_on")
    count, weight, volume = (
        p.get(k) for k in ("estimated_fish_count", "average_weight_g", "water_volume_m3")
    )
    biomass = count * weight / 1000 if count is not None and weight is not None else None
    result["husbandry_context"] = {
        "source_type": "MANUAL_ESTIMATE",
        "observed_on": observation,
        "age_days_at_observation": p.get("age_days"),
        "estimated_age_days_now": p["age_days"]
        + (now.astimezone(ZoneInfo("Asia/Shanghai")).date() - date.fromisoformat(observation)).days
        if p.get("age_days") is not None and observation
        else None,
        "estimated_fish_count": count,
        "average_weight_g": weight,
        "water_volume_m3": volume,
        "estimated_biomass_kg": round(biomass, 3) if biomass is not None else None,
        "estimated_density_kg_m3": round(biomass / volume, 3) if biomass is not None and volume else None,
        "note": (
            "日龄、体重和密度用于现场复核背景；耗氧与鱼种、水温、活动、投喂等有关。"
            "尚未核验专属模型，不能据此自动计算增氧或饲料用量。"
        ),
    }
    if any(
        p.get(k) is None for k in ("age_days", "estimated_fish_count", "average_weight_g", "water_volume_m3")
    ):
        result["gaps"].append("日龄、数量、体重或水体体积未完整记录，不能评价生物量与资源需求")
    readings = job.get("readings", [])
    tracks = {}
    for binding in p["channels"]:
        code = binding["metric_code"]
        key, label, unit = METRICS[code]
        candidates = [
            r
            for r in readings
            if all(
                r.get(k) == binding.get(k)
                for k in (
                    "gateway_id",
                    "channel_id",
                    "point_id",
                    "asset_id",
                    "config_revision",
                    "binding_revision",
                    "metric_code",
                    "unit",
                )
            )
            and r.get("source_type") == "DEVICE"
            and r.get("state") == "STORED"
            and r.get("station_id") == p["station_id"]
            and at(r.get("stored_at"))
            and at(r.get("observed_at"))
            and effective <= at(r["observed_at"]) <= now
            and at(r["stored_at"]) <= now
        ]
        # A corrupt duplicate timestamp cuts continuity instead of picking the convenient value.
        groups = {}
        for r in candidates:
            groups.setdefault(r["observed_at"], []).append(r)
        window = []
        previous = None
        last = None
        for timestamp, group in sorted(groups.items(), key=lambda x: at(x[0])):
            sample = min(group, key=lambda r: r["event_id"])
            last = sample
            ambiguous = len({json.dumps([r.get("value"), r.get("quality")]) for r in group}) > 1
            if previous and (at(timestamp) - previous).total_seconds() > 90:
                window = []
            previous = at(timestamp)
            if (
                ambiguous
                or sample.get("quality") not in ("GOOD", "SUSPECT")
                or not finite(sample.get("value"))
            ):
                window = []
                continue
            window.append(sample)
        fresh = bool(last and 0 <= (now - at(last["observed_at"])).total_seconds() <= 120)
        usable = bool(fresh and window and window[-1]["event_id"] == last["event_id"])
        if not usable:
            window = []
            result["gaps"].append(label + "缺测、过期或质量无效")
        elif not suffix(window, lambda v: True):
            result["gaps"].append(label + "连续样本不足60秒")
        if last and (last.get("quality") != "GOOD" or last.get("calibration_state") != "VERIFIED"):
            result["gaps"].append(label + "质量或标定待核验；仅作参考线索")
        tracks[key] = window
        result["metrics"].append(
            {
                "key": key,
                "label": label,
                "unit": unit,
                "value": last.get("value") if last and finite(last.get("value")) else None,
                "point_name": binding.get("point_name"),
                "channel_id": binding["channel_id"],
                "observed_at": last.get("observed_at") if last else None,
                "quality": last.get("quality", "MISSING") if last else "MISSING",
                "calibration_state": last.get("calibration_state", "UNVERIFIED") if last else "UNVERIFIED",
                "status": "REFERENCE" if usable else "UNAVAILABLE",
                "history": [{"at": r["observed_at"], "value": r["value"]} for r in window],
            }
        )
        # Snapshot only public measurement fields. Never expose canonical packets or wire frames.
        for row in window:
            result["evidence_ids"].append(row["event_id"])
    stresses = []
    for condition, key, test, text in [
        ("do_low", "do", lambda v: v < 5, "溶解氧持续低于材料参考值5 mg/L"),
        ("ph_low", "ph", lambda v: v < 6.5, "pH持续低于材料参考值6.5"),
        ("ph_high", "ph", lambda v: v > 8.5, "pH持续高于材料参考值8.5"),
    ]:
        rows = tracks.get(key, [])
        if suffix(rows, lambda v, predicate=test: not predicate(v)):
            result["recovered_conditions"].append(condition)
        if suffix(rows, test):
            result["conditions"].append(condition)
            stresses.append(rows[-1])
            result["findings"].append(
                {
                    "title": text,
                    "pathogen_ids": [],
                    "evidence_ids": [r["event_id"] for r in rows],
                    "sources": ["user-water"],
                    "review_status": "REVIEW_REQUIRED",
                    "detail": "参考条件命中，需人工复核；不是国家标准符合性或感染诊断。",
                }
            )
    temp = tracks.get("water_temp", [])
    if temp and stresses:
        aligned = [
            r
            for r in stresses
            if abs((at(r["observed_at"]) - at(temp[-1]["observed_at"])).total_seconds()) <= 60
        ]
        matched = [
            e["id"]
            for e in CATALOG["entries"]
            if e["temperature"]
            and (e["id"] != "vibrio" or p.get("water_type") in ("BRACKISH", "MARINE"))
            and (
                e["id"] not in ("ich", "lernaea", "aeromonas", "veronii")
                or p.get("water_type") == "FRESHWATER"
            )
            and suffix(temp, lambda v, bounds=e["temperature"]: bounds[0] <= v <= bounds[1])
        ]
        if matched and aligned:
            result["findings"].append(
                {
                    "title": "同一土塘的适温与水质胁迫同时命中候选条件",
                    "pathogen_ids": matched,
                    "evidence_ids": [temp[-1]["event_id"], *[r["event_id"] for r in aligned]],
                    "sources": ["user-water", "user-disease"],
                    "review_status": "REVIEW_REQUIRED",
                    "detail": "按人工确认的同塘关系关联测点；相关病原仅为排查目录，宿主适用性仍需专业核验。",
                }
            )
    for key, label in [("water_temp", "水温"), ("do", "溶解氧"), ("ph", "水体pH")]:
        if key not in tracks:
            result["gaps"].append("缺少" + label + "绑定")
    if result["findings"]:
        result.update(status="REVIEW", summary="发现待复核的真实环境线索")
    elif {"water_temp", "do", "ph"} <= tracks.keys() and all(
        suffix(rows, lambda v: True) for rows in tracks.values()
    ):
        result.update(status="OBSERVING", summary="当前未命中参考条件，仍需结合症状及检测")
    result["gaps"] = list(dict.fromkeys(result["gaps"]))
    result["evidence_ids"] = list(dict.fromkeys(result["evidence_ids"]))
    result["evidence"] = [
        {
            k: r.get(k)
            for k in (
                "event_id",
                "station_id",
                "gateway_id",
                "channel_id",
                "point_id",
                "asset_id",
                "metric_code",
                "unit",
                "value",
                "quality",
                "calibration_state",
                "observed_at",
                "stored_at",
                "config_revision",
                "binding_revision",
                "source_type",
                "state",
            )
        }
        for r in readings
        if r["event_id"] in result["evidence_ids"]
    ]
    return episode(result, job)


def episode(result, job):
    old = job.get("previous") or {}
    active = dict(old.get("episodes", {}))
    conditions = dict(old.get("episode_conditions", {}))
    for name in result["recovered_conditions"]:
        conditions.pop(name, None)
    for name in result["conditions"]:
        conditions.setdefault(name, result["checked_at"])
    # Independent recovery prevents a missing pH channel from hiding renewed low oxygen.
    result["episode_conditions"] = conditions
    kind = (
        "ENVIRONMENT"
        if result["findings"]
        else "DATA_REVIEW"
        if result["status"] == "INSUFFICIENT"
        and (at(result["checked_at"]) - at(job["profile"]["effective_at"])).total_seconds() >= 120
        else None
    )
    # A full minute of continuous usable data clears the technical episode; clinical case stays open.
    if result["status"] != "INSUFFICIENT":
        active.pop("DATA_REVIEW", None)
    if not conditions:
        active.pop("ENVIRONMENT", None)
    if kind:
        active.setdefault(kind, result["checked_at"])
    result["episodes"] = active
    result["case_kind"] = kind
    onset = (
        json.dumps({name: conditions[name] for name in sorted(result["conditions"])}, sort_keys=True)
        if kind == "ENVIRONMENT"
        else active.get(kind, "")
    )
    result["episode_key"] = (
        sha256((str(job["profile"]["version"]) + ":" + str(kind) + ":" + onset).encode()).hexdigest()
        if kind
        else None
    )
    result["summary_hash"] = sha256(
        json.dumps(result, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    return result
