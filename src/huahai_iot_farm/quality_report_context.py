"""冻结来源阶段和人工固定基线依据；只解释资料状态，不重判历史预警。"""

from datetime import timedelta

from . import point_profiles
from .quality_report_analysis import instant
from .repository import serializable


def summarize(raw, positions, report):
    end = instant(report["time_to"])
    position_at = end - timedelta(microseconds=1)
    current = {}
    for (unit, point), value in positions.items():
        proof = value.get("attribution") or {}
        deadlines = [proof.get(key) for key in ("effective_until", "valid_until") if proof.get(key)]
        if any(instant(at) <= position_at for at in deadlines):
            profile = {"state": "UNPROVEN", "position_epoch": None, "has_moved": False}
        else:
            profile = point_profiles.resolve_profile(
                unit, point, position_at, {"changes": raw["point_changes"]}, proof
            )
        current.setdefault(unit, {"points": {}})["points"][point] = profile
    stages = [row for row in raw["stage_versions"] if row["operation"] != "VOID"]
    definitions = {
        str(item["standard_id"])
        for version in raw["species_standard_versions"]
        for item in version["standards"]
    }
    baseline_rows = []
    for row in raw["baseline_versions"]:
        later = bool(row.get("confirmed_at") and instant(row["confirmed_at"]) >= end)
        status = point_profiles.baseline_status(row, current.get(str(row["unit_id"]), {"points": {}}))
        if later:
            status = {
                "state": "REFERENCE_ONLY",
                "points": [],
                "message": "在报告区间后才确认；仅作资料引用，不用于重判当时预警",
            }
        baseline_rows.append(
            {
                "baseline_id": str(row["baseline_id"]),
                "version": row["version"],
                "unit_id": str(row["unit_id"]),
                "status": status,
                "later_confirmed": later,
            }
        )
    evidence = []
    for row in stages:
        evidence.append(
            {
                "id": "stage:" + str(row["change_id"]) + ":" + str(row["version"]),
                "kind": "STAGE",
                "label": "来源阶段实际时间依据",
                "source_id": str(row["record_id"]),
                "revision_id": str(row["record_revision_id"]),
            }
        )
    for row in raw["baseline_versions"]:
        evidence.append(
            {
                "id": "baseline:" + str(row["baseline_id"]) + ":" + str(row["version"]),
                "kind": "BASELINE",
                "label": "人工固定基线版本依据",
                "source_id": str(row["record_id"]),
                "revision_id": str(row["revision_id"]),
            }
        )
    return {
        "summary": {
            "stages": {
                "state": "HAS_REFERENCES" if stages else "NO_REFERENCES",
                "changes": len(stages),
                "unknown_standard_changes": sum(
                    str(row.get("standard_id")) not in definitions for row in stages
                ),
                "date_only_changes": sum(row["precision"] == "DATE_ONLY" for row in stages),
                "later_recorded_changes": sum(instant(row["recorded_at"]) >= end for row in stages),
                "basis": "保留实际日期精度；后补资料不伪装为当时已知，未将仅日期补成零点",
            },
            "baselines": {
                "versions": len(baseline_rows),
                "reconfirm_required": sum(
                    row["status"]["state"] in {"RECONFIRM_REQUIRED", "PARTIAL"} for row in baseline_rows
                ),
                "unknown": sum(row["status"]["state"] == "UNKNOWN" for row in baseline_rows),
                "reference_only": sum(row["status"]["state"] == "REFERENCE_ONLY" for row in baseline_rows),
                "basis": "引用已保存版本及位置确认状态，不重新产生历史预警",
            },
        },
        "basis": serializable(
            {"source_context": raw, "positions_at_end": current, "baseline_states": baseline_rows}
        ),
        "evidence": evidence,
    }


def recorded_sources(raw):
    """仅列所选轮次已保存的来源资料，不据active快照猜当前存塘。"""
    versions = {}
    for row in raw.get("protection_versions", []):
        key = (str(row["unit_id"]), str(row.get("cycle_id")))
        if key not in versions or row["version"] > versions[key]["version"]:
            versions[key] = row
    definitions = {}
    for row in sorted(raw.get("species_standard_versions", []), key=lambda item: item["version"]):
        for item in row["standards"]:
            definitions[str(item["standard_id"])] = item
    result = []
    for row in versions.values():
        for item in row["entries"]:
            if not item.get("species_name") or item.get("origin") not in {"PRODUCTION", "MANUAL"}:
                continue
            if item["origin"] == "PRODUCTION" and not item.get("source_record_id"):
                continue
            result.append(
                {
                    "unit_id": str(row["unit_id"]),
                    "entry_id": str(item["entry_id"]),
                    "species_name": item["species_name"],
                    "origin_arrival_at": item.get("arrival_at"),
                    "source_record_id": item.get("source_record_id"),
                    "source_basis": "RECORDED_SOURCE"
                    if item["origin"] == "PRODUCTION"
                    else "MANUAL_DECLARATION",
                    "stage_name": definitions.get(str(item.get("standard_id")), {}).get("stage_name"),
                    "stage_basis": "RECORDED_PROTECTION_REFERENCE",
                    "presence_state": "NOT_INFERRED",
                }
            )
    return sorted(result, key=lambda row: (row["unit_id"], row["entry_id"]))
