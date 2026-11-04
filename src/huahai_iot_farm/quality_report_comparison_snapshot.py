"""两独立冻结窗口的事实装配；完整对照事实与原件引用只存私有快照。"""

from copy import deepcopy

from .quality_report_analysis import instant
from .quality_report_comparison import POLICY_VERSION, compare_periods
from .repository import digest, fail, serializable


def attach_comparison(tx, report, job, current_snapshot, storage, heartbeat=None):
    spec = report.get("comparison_spec")
    if spec is None:
        return current_snapshot
    current_test_only = current_snapshot["summary"].get("test_only")
    if type(current_test_only) is not bool:
        fail("VALIDATION_FAILED", "当前期来源性质未明确标明，不能比较", 422)
    if (
        not isinstance(spec, dict)
        or type(spec.get("version")) is not int
        or spec["version"] != 1
        or report.get("report_type") != "POND_PERIOD"
        or list(map(str, report.get("unit_ids", []))) != [str(report.get("unit_id"))]
        or spec.get("time_zone") != report.get("time_zone")
    ):
        fail("VALIDATION_FAILED", "报告比较必须是同一塘口及冻结时区的两个时段", 422)
    fields = ("time_from", "time_to", "time_zone", "date_from", "date_to")
    try:
        a = {"unit_id": str(report["unit_id"]), **{key: report[key] for key in fields}}
        b = {"unit_id": str(report["unit_id"]), **{key: spec[key] for key in fields}}
        cutoff = instant(job["data_cutoff_at"])
        if (
            instant(current_snapshot["data_cutoff_at"]) != cutoff
            or not instant(a["time_from"]) < instant(a["time_to"]) <= cutoff
            or not instant(b["time_from"]) < instant(b["time_to"]) <= cutoff
        ):
            raise ValueError()
    except (KeyError, ValueError, TypeError):
        fail("VALIDATION_FAILED", "报告比较窗口或资料截止不一致", 422)

    from . import quality_report_facts as facts

    reference_report = {**deepcopy(report), **{key: spec[key] for key in fields}}
    if heartbeat:
        heartbeat()
    reference = facts.extract(
        tx, reference_report, job, storage, heartbeat=heartbeat, selected_window="REFERENCE"
    )
    reference_test_only = reference["summary"].get("test_only")
    if type(reference_test_only) is not bool:
        fail("VALIDATION_FAILED", "对照期来源性质未明确标明，不能比较", 422)
    if heartbeat:
        heartbeat()
    compared = compare_periods(current_snapshot, reference, current_window=a, reference_window=b)
    result = deepcopy(current_snapshot)
    result["summary"]["test_only"] = current_test_only or reference_test_only
    result["summary"]["comparison"] = compared
    result["summary"]["limitations"] = [
        item
        for item in result["summary"].get("limitations", [])
        if item.get("code") != "COMPARISON_NOT_IMPLEMENTED"
    ]
    result["evidence"].extend(
        {**deepcopy(item), "id": "reference:" + str(item["id"])} for item in reference["evidence"]
    )
    result["comparison_reference"] = reference
    result["basis"]["comparison"] = serializable(
        {
            "policy_version": POLICY_VERSION,
            "current_window": a,
            "reference_window": b,
            "selector": spec.get("selector"),
            "reference_content_sha256": reference["content_sha256"],
        }
    )
    result["content_sha256"] = digest(result["basis"])
    return result
