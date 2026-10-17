"""日期冲突保护的是已有归属；新图仍按拍摄时间完整核对所有轮次。"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from huahai_iot_farm import media


class Tx:
    def __init__(self, cycles, old=None, codes=None):
        self.org, self.actor = uuid4(), uuid4()
        self.cycles, self.old, self.codes = cycles, old, codes or []
        self.writes, self.queries = [], []
        self.geometry = {"geometry_id": "shape", "unit_id": "pond", "station_id": "base"}
        self.opened_at = datetime(2026, 1, 1, tzinfo=UTC)
        self.closed_at = None

    def one(self, sql, params=()):
        self.queries.append((sql, params))
        if "date_issue_codes" in sql:
            return {"date_issue_codes": self.codes, "opened_at": self.opened_at, "closed_at": self.closed_at}
        if "photo_assignment_revisions" in sql:
            return self.old
        raise AssertionError(sql)

    def all(self, sql, params=()):
        self.queries.append((sql, params))
        if "unit_geometry_versions" in sql:
            return [self.geometry]
        if "FROM farm.unit_cycles" in sql:
            return self.cycles
        return []

    def insert(self, table, values):
        self.writes.append((table, values))
        return {"assignment_id": uuid4(), **values}

    def execute(self, sql, params=()):
        self.writes.append((sql, params))


def picture(assignment=None):
    return {
        "photo_id": uuid4(),
        "capture_at": datetime(2026, 10, 9, 8, tzinfo=UTC),
        "latitude": 30,
        "longitude": 120,
        "coordinate_system": "WGS84",
        "current_assignment_id": assignment,
    }


def old_assignment():
    return {
        "assignment_id": "old",
        "assignment_version": 1,
        "method": "AUTO",
        "state": "UNIT_CYCLE",
        "cycle_id": "first",
        "geometry_version_id": "shape",
        "unit_id": "pond",
        "station_id": "base",
    }


def round_row(identifier):
    return {"cycle_id": identifier, "unit_id": "pond", "station_id": "base", "state": "OPEN"}


@pytest.mark.parametrize("code", ["EVENT_BEFORE_CYCLE_START", "CYCLE_DATE_OVERLAP"])
def test_background_retry_keeps_existing_assignment_when_its_round_has_date_issue(code):
    old = old_assignment()
    tx = Tx([], old, [code])
    assert media.assign(tx, picture("old")) == old
    assert tx.writes == []
    assert not any("unit_geometry_versions" in sql for sql, _ in tx.queries)
    assert media.cycle_date_context(tx, old) == {
        "cycle_date_state": "NEEDS_REVIEW",
        "cycle_date_issue_codes": [code],
    }


def test_multiple_round_candidates_keep_new_photo_unassigned_but_retain_known_pond(monkeypatch):
    tx = Tx([round_row("first"), round_row("second")])
    monkeypatch.setattr(media, "location_matches", lambda *_args: True)
    monkeypatch.setattr(media.photo_dates, "freeze", lambda *_args: None)
    result = media.assign(tx, picture())
    assert result["state"] == "UNASSIGNED" and result["cycle_id"] is None
    assert result["unit_id"] == "pond" and result["station_id"] == "base"
    assert result["reason"] == "塘已确认，轮次待确定"
    assert not any(table == "photo_batch_contexts" for table, _ in tx.writes)
    assert media.cycle_date_context(tx, result)["cycle_date_state"] == "UNASSIGNED"


@pytest.mark.parametrize("opened_day,closed_day", [(10, None), (1, 8)])
def test_existing_photo_outside_changed_round_is_preserved_even_without_production_date_issue(
    opened_day, closed_day
):
    old = old_assignment()
    tx = Tx([], old)
    tx.opened_at = datetime(2026, 10, opened_day, tzinfo=UTC)
    tx.closed_at = datetime(2026, 10, closed_day, tzinfo=UTC) if closed_day else None
    photo = picture("old")
    assert media.assign(tx, photo) == old and tx.writes == []
    assert media.cycle_date_context(tx, {**photo, "cycle_id": "first"}) == {
        "cycle_date_state": "NEEDS_REVIEW",
        "cycle_date_issue_codes": ["ASSIGNMENT_TIME_OUTSIDE_CURRENT_CYCLE"],
    }


def test_unique_round_still_assigns_new_photo_even_when_other_time_period_has_date_issue(monkeypatch):
    tx = Tx([round_row("second")], codes=["CYCLE_DATE_OVERLAP"])
    monkeypatch.setattr(media, "location_matches", lambda *_args: True)
    monkeypatch.setattr(media.photo_dates, "freeze", lambda *_args: None)
    result = media.assign(tx, picture())
    assert result["state"] == "UNIT_CYCLE" and result["cycle_id"] == "second"


def test_resolved_round_retries_normally_and_read_context_does_not_retain_old_warning(monkeypatch):
    tx = Tx([round_row("second")], old_assignment())
    monkeypatch.setattr(media, "location_matches", lambda *_args: True)
    monkeypatch.setattr(media.photo_dates, "freeze", lambda *_args: None)
    result = media.assign(tx, picture("old"))
    assert result["cycle_id"] == "second" and result["assignment_version"] == 2
    assert media.cycle_date_context(tx, {**picture(), **result}) == {
        "cycle_date_state": "CLEAR",
        "cycle_date_issue_codes": [],
    }
    assert any(table == "photo_assignment_revisions" for table, _ in tx.writes)


def test_explicit_photo_metadata_correction_keeps_existing_user_correction_path(monkeypatch):
    tx = Tx([round_row("second")], old_assignment(), ["CYCLE_DATE_OVERLAP"])
    monkeypatch.setattr(media, "location_matches", lambda *_args: True)
    monkeypatch.setattr(media.photo_dates, "freeze", lambda *_args: None)
    result = media.assign(tx, picture("old"), revision_id="explicit-photo-correction")
    assert result["cycle_id"] == "second" and result["revision_id"] == "explicit-photo-correction"


def test_manual_archive_with_cleared_capture_time_stays_unknown_instead_of_claiming_clear():
    old = {**old_assignment(), "method": "MANUAL"}
    tx = Tx([], old)
    photo = {**picture("old"), "capture_at": None}
    assert media.assign(tx, photo, revision_id="explicit-time-cleared") == old
    assert media.cycle_date_context(tx, {**photo, "cycle_id": old["cycle_id"]}) == {
        "cycle_date_state": "UNKNOWN",
        "cycle_date_issue_codes": [],
    }
    tx.codes = ["CYCLE_DATE_OVERLAP"]
    assert (
        media.cycle_date_context(tx, {**photo, "cycle_id": old["cycle_id"]})["cycle_date_state"]
        == "NEEDS_REVIEW"
    )
