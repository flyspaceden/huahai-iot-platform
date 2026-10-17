from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from huahai_iot_farm import production
from huahai_iot_farm.repository import FarmError


def cycle(day, close=None, **extra):
    return {
        "cycle_id": uuid4(),
        "unit_id": "pond",
        "opened_at": datetime(2026, 10, day, tzinfo=UTC),
        "closed_at": datetime(2026, 10, close, tzinfo=UTC) if close else None,
        "state": "CLOSED" if close else "OPEN",
        **extra,
    }


def test_cycle_date_conflicts_preserve_events_and_closed_state():
    row = cycle(16, 17)
    original = dict(row)
    events = [
        {"cycle_id": row["cycle_id"], "occurred_at": datetime(2026, 10, 15, tzinfo=UTC)},
        {"cycle_id": row["cycle_id"], "occurred_at": datetime(2026, 10, 18, tzinfo=UTC)},
    ]
    result = production.cycle_date_issues([row], events)
    assert result[row["cycle_id"]] == ["EVENT_AFTER_CYCLE_END", "EVENT_BEFORE_CYCLE_START"]
    assert row == original and row["state"] == "CLOSED"
    invalid = cycle(18, 17)
    assert production.cycle_date_issues([invalid], [])[invalid["cycle_id"]] == ["CYCLE_START_AFTER_END"]


def test_overlap_marks_both_rounds_without_merging_or_changing_lifecycle():
    previous, current, other_unit = cycle(1, 15), cycle(14), cycle(1, unit_id="other")
    result = production.cycle_date_issues([previous, current, other_unit], [])
    assert result[previous["cycle_id"]] == result[current["cycle_id"]] == ["CYCLE_DATE_OVERLAP"]
    assert result[other_unit["cycle_id"]] == []
    assert previous["state"] == "CLOSED" and current["state"] == "OPEN"
    fixed = {**current, "opened_at": datetime(2026, 10, 16, tzinfo=UTC)}
    assert all(not codes for codes in production.cycle_date_issues([previous, fixed], []).values())
    voided = {**current, "state": "VOIDED"}
    assert all(not codes for codes in production.cycle_date_issues([previous, voided], []).values())


def test_only_original_opening_record_can_correct_before_old_start_or_after_close():
    record = uuid4()
    row = cycle(15, 16, open_record_id=record)

    class Tx:
        org = uuid4()

        def one(self, *_args):
            return row

        def resource(self, *_args):
            return {}

    for when in [row["opened_at"] - timedelta(days=1), row["closed_at"] + timedelta(days=1)]:
        assert production.cycle_for(Tx(), row["cycle_id"], None, when, record, opening_correction=True) == row
        for actual_record in [record, uuid4()]:
            with pytest.raises(FarmError):
                production.cycle_for(
                    Tx(),
                    row["cycle_id"],
                    None,
                    when,
                    actual_record,
                    opening_correction=actual_record != record,
                )
