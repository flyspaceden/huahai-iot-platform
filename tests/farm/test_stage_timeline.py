"""实际阶段重算只用明确精度与最新更正，不用录入时刻猜阶段。"""

from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from huahai_iot_farm.stage_timeline import (
    StageChangesSave,
    StageTimelineError,
    StageTimingInput,
    normalize_timing,
    resolve_stage_at,
)

UNIT, ENTRY, FRY, ADULT, BREEDER = [uuid4() for _ in range(5)]
RECORDED = datetime(2026, 10, 15, 12, tzinfo=UTC)


def at(day, hour=0):
    return datetime(2026, 10, day, hour, tzinfo=UTC)


def event(
    standard, *, when=None, actual_date=None, change_id=None, version=1, operation="CREATE", review="PENDING"
):
    timing = normalize_timing(
        StageTimingInput(precision="INSTANT", effective_at=when)
        if actual_date is None
        else StageTimingInput(precision="DATE_ONLY", actual_date=actual_date, expected_timezone_version=3),
        business_timezone="UTC",
        timezone_version=3,
    )
    return {
        "unit_id": UNIT,
        "entry_id": ENTRY,
        "change_id": change_id or uuid4(),
        "version": version,
        "operation": operation,
        "standard_id": standard,
        "active": True,
        "review_state": review,
        "recorded_at": RECORDED,
        **timing.payload(),
    }


def resolve(rows, when):
    return resolve_stage_at(rows, when, unit_id=UNIT, entry_id=ENTRY)


def test_instant_stage_uses_actual_time_even_when_later_recorded_and_pending():
    first = event(FRY, when=at(1))
    later = event(ADULT, when=at(9, 12))
    assert resolve([first, later], at(9, 11))["standard_id"] == str(FRY)
    value = resolve([first, later], at(10))
    assert value["standard_id"] == str(ADULT) and value["resolution"] == "KNOWN"
    assert value["unreviewed"] and value["late_recorded"]


def test_date_only_is_unknown_during_actual_day_and_known_next_day():
    first = event(FRY, when=at(1))
    later = event(ADULT, actual_date=date(2026, 10, 9))
    assert later["effective_at"] is None
    assert resolve([first, later], at(8, 23))["standard_id"] == str(FRY)
    for when in (at(9), at(9, 12), at(10) - timedelta(microseconds=1)):
        value = resolve([first, later], when)
        assert value["resolution"] == "DATE_UNCERTAIN" and value["standard_id"] is None
    value = resolve([first, later], at(10))
    assert value["resolution"] == "KNOWN" and value["standard_id"] == str(ADULT)
    assert value["unreviewed"] and value["late_recorded"]


@pytest.mark.parametrize("actual_day,hours", [(date(2026, 3, 8), 23), (date(2026, 11, 1), 25)])
def test_date_only_freezes_actual_business_timezone_day_with_dst(actual_day, hours):
    value = normalize_timing(
        StageTimingInput(precision="DATE_ONLY", actual_date=actual_day, expected_timezone_version=7),
        business_timezone="America/New_York",
        timezone_version=7,
        server_now=datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert value.upper_bound - value.lower_bound == timedelta(hours=hours)
    assert value.business_timezone_snapshot == "America/New_York" and value.timezone_version == 7
    assert value.effective_at is None and value.actual_date == actual_day


def test_timezone_cas_and_nonexistent_calendar_day_fail_without_guessing():
    value = StageTimingInput(
        precision="DATE_ONLY", actual_date=date(2026, 10, 9), expected_timezone_version=3
    )
    with pytest.raises(StageTimelineError, match="STAGE_TIMEZONE_VERSION_CONFLICT"):
        normalize_timing(value, business_timezone="UTC", timezone_version=4)
    value = StageTimingInput(
        precision="DATE_ONLY", actual_date=date(2011, 12, 30), expected_timezone_version=3
    )
    with pytest.raises(StageTimelineError, match="STAGE_TIMEZONE_OR_DATE_INVALID"):
        normalize_timing(value, business_timezone="Pacific/Apia", timezone_version=3)


def test_only_already_occurred_times_are_accepted_using_server_and_base_clock():
    with pytest.raises(StageTimelineError, match="STAGE_ACTUAL_TIME_IN_FUTURE"):
        normalize_timing(StageTimingInput(precision="INSTANT", effective_at=at(10, 1)), server_now=at(10))
    future = StageTimingInput(
        precision="DATE_ONLY", actual_date=date(2026, 10, 10), expected_timezone_version=3
    )
    with pytest.raises(StageTimelineError, match="STAGE_ACTUAL_TIME_IN_FUTURE"):
        normalize_timing(
            future, business_timezone="America/New_York", timezone_version=3, server_now=at(10, 1)
        )
    assert normalize_timing(
        future, business_timezone="Asia/Shanghai", timezone_version=3, server_now=at(10, 1)
    ).actual_date == date(2026, 10, 10)


def test_today_date_only_is_uncertain_before_recording_but_known_after_submission():
    first = event(FRY, when=at(1))
    today = {**event(ADULT, actual_date=date(2026, 10, 9)), "recorded_at": at(9, 12)}
    original = deepcopy(today)
    assert resolve([first, today], at(9, 11))["resolution"] == "DATE_UNCERTAIN"
    for when in (at(9, 12), at(9, 13), at(10)):
        value = resolve([first, today], when)
        assert value["resolution"] == "KNOWN" and value["standard_id"] == str(ADULT)
        assert value["unreviewed"] and not value["late_recorded"]
    assert today == original and today["upper_bound"] == at(10).isoformat()


def test_correction_replaces_only_its_logical_change_and_preserves_later_stage():
    first, adult, later = event(FRY, when=at(1)), event(ADULT, when=at(9)), event(BREEDER, when=at(12))
    correction = event(ADULT, when=at(8), change_id=adult["change_id"], version=2, operation="CORRECT")
    rows = [first, adult, later, correction]
    before = deepcopy(rows)
    assert resolve(rows, at(8, 12))["standard_id"] == str(ADULT)
    assert resolve(rows, at(13))["standard_id"] == str(BREEDER)
    assert rows == before
    voided = {**correction, "version": 3, "operation": "VOID"}
    assert resolve([*rows, voided], at(10))["standard_id"] == str(FRY)
    assert resolve([*rows, voided], at(13))["standard_id"] == str(BREEDER)


def test_conflicting_exact_or_overlapping_actual_times_stay_unknown_until_later_proof():
    first = event(FRY, when=at(1))
    one, two = event(ADULT, when=at(9)), event(BREEDER, when=at(9))
    assert resolve([first, one, two], at(10))["resolution"] == "CONFLICT"
    one = event(ADULT, actual_date=date(2026, 10, 9))
    two = event(BREEDER, when=at(9, 12))
    assert resolve([first, one, two], at(9, 13))["resolution"] == "DATE_UNCERTAIN"
    assert resolve([first, one, two], at(10))["resolution"] == "CONFLICT"
    final = event(FRY, when=at(12))
    assert resolve([first, one, two, final], at(13))["standard_id"] == str(FRY)


def test_missing_legacy_actual_time_never_uses_arrival_changed_or_recorded_time():
    row = {
        "unit_id": UNIT,
        "entry_id": ENTRY,
        "change_id": uuid4(),
        "version": 1,
        "standard_id": ADULT,
        "active": True,
        "arrival_at": at(1),
        "changed_at": at(9),
        "recorded_at": at(15),
    }
    value = resolve([row], at(10))
    assert value["resolution"] == "ACTUAL_TIME_REQUIRED" and value["standard_id"] is None
    assert resolve([], at(10))["resolution"] == "ACTUAL_TIME_REQUIRED"


def test_scope_and_same_revision_conflicts_are_not_silently_filtered():
    row = event(FRY, when=at(1))
    with pytest.raises(StageTimelineError, match="STAGE_SOURCE_SCOPE_MISMATCH"):
        resolve([{**row, "entry_id": uuid4()}], at(10))
    with pytest.raises(StageTimelineError, match="STAGE_VERSION_CONFLICT"):
        resolve([row, {**row, "standard_id": ADULT}], at(10))


def test_inactive_and_unset_are_explicit_and_review_does_not_delay_formal_data():
    row = event(ADULT, when=at(9), review="NEEDS_CORRECTION")
    value = resolve([row], at(10))
    assert value["resolution"] == "KNOWN" and value["review_issue"]
    assert resolve([{**row, "active": False}], at(10))["resolution"] == "INACTIVE"
    assert resolve([{**row, "standard_id": None}], at(10))["resolution"] == "STAGE_UNSET"


@pytest.mark.parametrize("extra", ["recorded_at", "business_timezone_snapshot", "lower_bound", "no_review"])
def test_client_cannot_own_recorded_time_bounds_timezone_or_review(extra):
    with pytest.raises(ValidationError):
        StageTimingInput(precision="INSTANT", effective_at=at(9), **{extra: "forbidden"})


def test_new_command_is_separate_from_old_protection_payload_and_rejects_duplicate_sources():
    body = {
        "client_command_id": uuid4(),
        "expected_version": 4,
        "reason": "后补实际阶段",
        "changes": [
            {
                "entry_id": ENTRY,
                "standard_id": ADULT,
                "active": True,
                "precision": "DATE_ONLY",
                "actual_date": date(2026, 10, 9),
                "expected_timezone_version": 3,
            }
        ],
    }
    assert StageChangesSave(**body).changes[0].effective_at is None
    with pytest.raises(ValidationError):
        StageChangesSave(**{**body, "changes": body["changes"] * 2})
    from huahai_iot_farm.species_alerts import ProtectionEntry

    assert "effective_at" not in ProtectionEntry.model_fields


def test_078_is_append_only_and_does_not_backfill_actual_dates_or_change_review():
    text = (Path(__file__).parents[2] / "sql/postgresql/farm/078_source_stage_timeline.sql").read_text()
    assert "FORCE ROW LEVEL SECURITY" in text and "immutable_history" in text
    assert "DEFERRABLE INITIALLY DEFERRED" in text
    assert "GRANT UPDATE(current_version)" in text
    assert "INSERT INTO farm.pond_source_stage" not in text
    assert "review_requirement" not in text and "no_review" not in text
