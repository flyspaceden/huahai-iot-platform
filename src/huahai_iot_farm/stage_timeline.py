"""来源阶段的实际时间与补录时间分开；纯解析，不读写数据库。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, model_serializer, model_validator

from . import models as m


class StageTimelineError(ValueError):
    def __init__(self, reason_code):
        self.reason_code = reason_code
        super().__init__(reason_code)


def instant(value):
    try:
        result = (
            value
            if isinstance(value, datetime)
            else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        )
        if result.tzinfo is None:
            raise ValueError()
        return result.astimezone(UTC)
    except (TypeError, ValueError, OverflowError) as error:
        raise StageTimelineError("STAGE_TIME_INVALID") from error


class StageTimingInput(m.Input):
    precision: Literal["INSTANT", "DATE_ONLY"]
    effective_at: datetime | None = None
    actual_date: date | None = None
    expected_timezone_version: int | None = Field(default=None, strict=True, ge=1)

    @model_validator(mode="after")
    def complete_timing(self):
        if self.precision == "INSTANT":
            if self.effective_at is None or self.effective_at.tzinfo is None:
                raise ValueError("精确实际时间须包含时区")
            if self.actual_date is not None or self.expected_timezone_version is not None:
                raise ValueError("精确时间不能同时填写仅日期参数")
        elif (
            self.actual_date is None
            or self.effective_at is not None
            or self.expected_timezone_version is None
        ):
            raise ValueError("仅日期须填写实际日期并核对基地业务时区版本，不能暗填零点")
        return self


class StageChangeInput(StageTimingInput):
    entry_id: UUID
    standard_id: UUID | None = None
    active: bool = True
    active_intent: Literal["ACTIVATE", "DEACTIVATE"] | None = None
    operation: Literal["CREATE", "CORRECT"] = "CREATE"
    change_id: UUID | None = None
    expected_change_version: int | None = Field(default=None, strict=True, ge=1)

    @model_serializer(mode="wrap")
    def preserve_missing_intent(self, handler):
        values = handler(self)
        if "active_intent" not in self.model_fields_set:
            values.pop("active_intent", None)
        return values

    @model_validator(mode="after")
    def change_identity(self):
        if self.active_intent is not None and (self.active_intent == "ACTIVATE") != self.active:
            raise ValueError("启停意图与在塘状态不一致，请重新核对")
        if self.operation == "CREATE":
            if self.change_id is not None or self.expected_change_version is not None:
                raise ValueError("新增变化由服务端生成编号")
        elif self.change_id is None or self.expected_change_version is None:
            raise ValueError("更正须核对原变化与版本")
        return self


class StageVoidInput(m.Input):
    entry_id: UUID
    operation: Literal["VOID"]
    change_id: UUID
    expected_change_version: int = Field(strict=True, ge=1)


class StageChangesSave(m.Command):
    expected_version: int = Field(strict=True, ge=0)
    changes: list[StageChangeInput | StageVoidInput] = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def unique_entries(self):
        if len({row.entry_id for row in self.changes}) != len(self.changes):
            raise ValueError("同一来源在一次提交中只能维护一项实际阶段变化")
        return self


@dataclass(frozen=True, slots=True)
class StageTiming:
    precision: str
    effective_at: datetime | None
    actual_date: date | None
    business_timezone_snapshot: str | None
    timezone_version: int | None
    lower_bound: datetime
    upper_bound: datetime

    def payload(self):
        return {
            key: value.isoformat() if isinstance(value, (date, datetime)) else value
            for key, value in asdict(self).items()
        }


def normalize_timing(
    value: StageTimingInput, *, business_timezone=None, timezone_version=None, server_now=None
):
    """UTC边界由基地时区生成并冻结；DATE_ONLY没有虚构的effective_at。"""
    now = instant(server_now if server_now is not None else datetime.now(UTC))
    if value.precision == "INSTANT":
        at = instant(value.effective_at)
        if at > now:
            raise StageTimelineError("STAGE_ACTUAL_TIME_IN_FUTURE")
        return StageTiming("INSTANT", at, None, None, None, at, at)
    if type(timezone_version) is not int or timezone_version != value.expected_timezone_version:
        raise StageTimelineError("STAGE_TIMEZONE_VERSION_CONFLICT")
    try:
        zone = ZoneInfo(business_timezone)
        if value.actual_date > now.astimezone(zone).date():
            raise StageTimelineError("STAGE_ACTUAL_TIME_IN_FUTURE")
        first = datetime.combine(value.actual_date, datetime.min.time(), zone)
        last = datetime.combine(value.actual_date + timedelta(days=1), datetime.min.time(), zone)
        lower, upper = first.astimezone(UTC), last.astimezone(UTC)
        if lower >= upper or lower.astimezone(zone).date() != value.actual_date:
            raise ValueError()
    except StageTimelineError:
        raise
    except (ValueError, TypeError, OverflowError, ZoneInfoNotFoundError) as error:
        raise StageTimelineError("STAGE_TIMEZONE_OR_DATE_INVALID") from error
    return StageTiming(
        "DATE_ONLY", None, value.actual_date, business_timezone, timezone_version, lower, upper
    )


def _row_timing(row):
    precision = row.get("precision")
    if precision not in {"INSTANT", "DATE_ONLY"} or not row.get("lower_bound") or not row.get("upper_bound"):
        return None
    lower, upper = instant(row["lower_bound"]), instant(row["upper_bound"])
    if (precision == "INSTANT" and lower != upper) or (precision == "DATE_ONLY" and lower >= upper):
        raise StageTimelineError("STAGE_TIME_BOUNDS_INVALID")
    if precision == "DATE_ONLY" and row.get("recorded_at"):
        recorded = instant(row["recorded_at"])
        if recorded < lower:
            raise StageTimelineError("STAGE_ACTUAL_TIME_IN_FUTURE")
        # 只记已发生；今日提交证明在录入时已发生，日历边界本身仍原样冻结。
        upper = min(upper, recorded)
    return precision, lower, upper


def _keeps_active(row):
    if "active_intent" in row:
        return row["active_intent"] is None
    provenance = row.get("provenance", {})
    return (
        isinstance(provenance, dict) and "active_intent" in provenance
        and provenance["active_intent"] is None
    )


def resolve_stage_at(rows, at, *, unit_id, entry_id, source_active=None):
    """使用最新更正的实际区间；PENDING照常生效，结果单独标未复核。"""
    at = instant(at)
    latest = {}
    for row in rows:
        if str(row.get("unit_id")) != str(unit_id) or str(row.get("entry_id")) != str(entry_id):
            raise StageTimelineError("STAGE_SOURCE_SCOPE_MISMATCH")
        version = row.get("version")
        if type(version) is not int or version < 1 or not row.get("change_id"):
            raise StageTimelineError("STAGE_VERSION_INVALID")
        key = str(row["change_id"])
        previous = latest.get(key)
        if previous is None or previous["version"] < version:
            latest[key] = row
        elif previous["version"] == version and previous != row:
            raise StageTimelineError("STAGE_VERSION_CONFLICT")
    candidates = []
    for row in latest.values():
        operation = row.get("operation", "CREATE")
        if operation not in {"CREATE", "CORRECT", "VOID"}:
            raise StageTimelineError("STAGE_OPERATION_INVALID")
        if operation == "VOID":
            continue
        timing = _row_timing(row)
        if timing is not None and timing[1] <= at:
            candidates.append((row, *timing))
    completed = [value for value in candidates if value[1] == "INSTANT" or value[3] <= at]
    latest_lower = max((value[2] for value in completed), default=None)
    if latest_lower is not None:
        candidates = [
            value
            for value in candidates
            if not (value[3] <= latest_lower if value[1] == "DATE_ONLY" else value[3] < latest_lower)
        ]
    uncertain = any(precision == "DATE_ONLY" and at < upper for _, precision, _, upper in candidates)
    activity = None
    if any(_keeps_active(row) for row in latest.values()):
        activity = resolve_stage_at(
            [row for row in latest.values() if not _keeps_active(row)],
            at, unit_id=unit_id, entry_id=entry_id,
        )
        active = activity["active"]
        if active is None and not activity["versions"] and type(source_active) is bool:
            active = source_active
    else:
        active = None
    states = {
        (str(row.get("standard_id")) if row.get("standard_id") else None,
         active if activity is not None else row.get("active", True))
        for row, *_ in candidates
    }
    resolution = (
        "ACTUAL_TIME_REQUIRED"
        if not candidates
        else "DATE_UNCERTAIN"
        if uncertain
        else "CONFLICT"
        if len(states) != 1
        else "KNOWN"
    )
    selected = candidates if resolution == "KNOWN" else []
    standard_id, active = next(iter(states)) if selected else (None, None)
    if selected and active is None:
        resolution = (
            activity["resolution"]
            if activity and activity["resolution"] in {"DATE_UNCERTAIN", "CONFLICT"}
            else "ACTUAL_TIME_REQUIRED"
        )
        standard_id = None
    elif selected and not active:
        resolution = "INACTIVE"
    elif selected and standard_id is None:
        resolution = "STAGE_UNSET"
    proof = [row for row, *_ in candidates]
    if activity:
        proof_ids = {(str(row["change_id"]), row["version"]) for row in proof}
        proof.extend(
            row for row in latest.values()
            if {"change_id": str(row["change_id"]), "version": row["version"]} in activity["versions"]
            and (str(row["change_id"]), row["version"]) not in proof_ids
        )
    late = any(
        row.get("recorded_at") and instant(row["recorded_at"]) > instant(row["upper_bound"])
        if precision == "INSTANT"
        else row.get("recorded_at") and instant(row["recorded_at"]) >= instant(row["upper_bound"])
        for row, precision, _, upper in candidates
    )
    return {
        "resolution": resolution,
        "standard_id": standard_id,
        "active": active,
        "unreviewed": any(row.get("review_state") == "PENDING" for row in proof),
        "review_issue": any(row.get("review_state") == "NEEDS_CORRECTION" for row in proof),
        "late_recorded": bool(late) or bool(activity and activity["late_recorded"]),
        "versions": [{"change_id": str(row["change_id"]), "version": row["version"]} for row in proof],
    }
