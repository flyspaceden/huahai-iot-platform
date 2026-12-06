"""同塘两期选择与旧命令序列化；不接数据库或供应商。"""

from datetime import UTC, date, datetime
from uuid import UUID

import pytest
from pydantic import ValidationError

from huahai_iot_farm import quality_report_models as q
from huahai_iot_farm import quality_reports as reports
from huahai_iot_farm.repository import FarmError, digest

UNIT = UUID("a50c53e8-8c57-4af3-bd36-de7b1e7f47b0")
COMMAND = UUID("fc650af4-f011-48cc-99f5-5a49095e2794")


class ScopeTx:
    org = UUID("558d339a-d7c4-441c-9986-81110475e763")
    zone = "Asia/Shanghai"

    def resource(self, kind, identity):
        assert kind == "unit" and identity == UNIT
        return {"unit_id": UNIT, "unit_type": "POND", "station_id": "one-base", "name": "1号塘"}

    def one(self, sql, params):
        assert "farm.site_settings" in sql
        return {"business_timezone": self.zone, "version": 1}


def request(**changes):
    return q.ReportCreate.model_validate({
        "client_command_id": str(COMMAND), "unit_id": str(UNIT),
        "date_from": "2026-10-01", "date_to": "2026-10-07", **changes,
    })


def scope(body, now="2026-10-29T06:00:00+00:00"):
    return reports.resolve_scope(ScopeTx(), body, datetime.fromisoformat(now))


@pytest.mark.parametrize("extra", [{}, {"comparison": None}])
def test_absent_comparison_preserves_exact_old_command_hash(extra):
    old = {"client_command_id": str(COMMAND), "report_type": "POND_PERIOD",
           "unit_id": str(UNIT), "batch_id": None, "date_from": "2026-10-01",
           "date_to": "2026-10-07", "expected_timezone_version": None}
    body = request(**extra)
    assert body.model_dump(mode="json") == old
    assert digest({"route": "quality-reports", "payload": body.model_dump(mode="json")}) == digest(
        {"route": "quality-reports", "payload": old}
    )
    assert "comparison_spec" not in scope(body)


def test_previous_period_uses_equal_calendar_days_without_expanding_current_scope():
    plain = scope(request())
    value = scope(request(comparison={"mode": "PREVIOUS_EQUAL_DAYS"}))
    assert all(value[key] == item for key, item in plain.items())
    ref = value["comparison_spec"]
    assert (ref["date_from"], ref["date_to"]) == ("2026-09-24", "2026-09-30")
    assert ref["time_from"] == "2026-09-23T16:00:00+00:00"
    assert ref["time_to"] == "2026-09-30T16:00:00+00:00"
    assert ref["time_zone"] == "Asia/Shanghai" and ref["version"] == 1
    assert ref["selector"] == {"mode": "PREVIOUS_EQUAL_DAYS"}


def test_partial_current_day_matches_reference_local_clock_and_stable_logical_key():
    body = request(date_from="2026-10-29", date_to="2026-10-29",
                   comparison={"mode": "PREVIOUS_EQUAL_DAYS"})
    first = scope(body, "2026-10-29T06:00:00+00:00")
    later = scope(body, "2026-10-29T06:30:00+00:00")
    assert first["time_to"] == datetime(2026, 10, 29, 6, tzinfo=UTC)
    assert first["comparison_spec"]["time_to"] == "2026-10-28T06:00:00+00:00"
    assert later["comparison_spec"]["time_to"] == "2026-10-28T06:30:00+00:00"
    assert first["comparison_key"] == later["comparison_key"]


def test_multi_day_partial_period_keeps_equal_days_and_corresponding_clock():
    value = scope(request(date_from="2026-10-28", date_to="2026-10-29",
                          comparison={"mode": "PREVIOUS_EQUAL_DAYS"}))
    ref = value["comparison_spec"]
    assert (ref["date_from"], ref["date_to"]) == ("2026-10-26", "2026-10-27")
    assert ref["time_to"] == "2026-10-27T06:00:00+00:00"


def test_custom_period_uses_existing_inclusive_date_semantics_and_distinct_identity():
    current = scope(request(comparison={"mode": "PREVIOUS_EQUAL_DAYS"}))
    custom = scope(request(comparison={"mode": "CUSTOM", "date_from": "2026-09-01",
                                       "date_to": "2026-09-02"}))
    assert custom["comparison_spec"]["time_to"] == "2026-09-02T16:00:00+00:00"
    assert custom["comparison_key"] != current["comparison_key"]
    assert custom["unit_ids"] == [UNIT]


@pytest.mark.parametrize("selection", [
    {"mode": "CUSTOM"},
    {"mode": "CUSTOM", "date_from": "2026-09-02", "date_to": "2026-09-01"},
    {"mode": "PREVIOUS_EQUAL_DAYS", "date_from": "2026-09-01"},
    {"mode": "OTHER"},
])
def test_ambiguous_selection_is_rejected(selection):
    with pytest.raises(ValidationError):
        request(comparison=selection)


def test_future_custom_period_refused_before_any_data_read():
    with pytest.raises(FarmError) as error:
        scope(request(comparison={"mode": "CUSTOM", "date_from": "2026-10-30",
                                  "date_to": "2026-10-31"}))
    assert error.value.code == "VALIDATION_FAILED"


def test_batch_comparison_not_silently_accepted():
    with pytest.raises(ValidationError):
        q.ReportCreate(client_command_id=COMMAND, report_type="BATCH", batch_id=UNIT,
                       comparison={"mode": "PREVIOUS_EQUAL_DAYS"})


def test_previous_period_before_calendar_start_has_chinese_validation_error():
    with pytest.raises(FarmError) as error:
        scope(request(date_from=date.min, date_to=date.min,
                      comparison={"mode": "PREVIOUS_EQUAL_DAYS"}))
    assert error.value.code == "VALIDATION_FAILED"


@pytest.mark.parametrize("dates", [
    {"date_from": "1970-01-02", "date_to": "1970-01-02",
     "comparison": {"mode": "PREVIOUS_EQUAL_DAYS"}},
    {"date_from": "1969-12-31", "date_to": "1969-12-31",
     "comparison": {"mode": "CUSTOM", "date_from": "2026-01-01", "date_to": "2026-01-01"}},
])
def test_comparison_rejects_unsupported_utc_epoch_but_preserves_plain_dates(dates):
    with pytest.raises(FarmError) as error:
        scope(request(**dates))
    assert error.value.code == "VALIDATION_FAILED"
    plain = scope(request(date_from="1969-12-31", date_to="1969-12-31"))
    assert plain["date_from"] == date(1969, 12, 31)


@pytest.mark.parametrize("day,now", [
    ("2026-03-09", "2026-03-09T06:30:00+00:00"),
    ("2026-11-02", "2026-11-02T06:30:00+00:00"),
])
def test_previous_local_clock_never_guesses_a_missing_or_repeated_hour(day, now):
    tx = ScopeTx()
    tx.zone = "America/New_York"
    body = request(date_from=day, date_to=day, comparison={"mode": "PREVIOUS_EQUAL_DAYS"})
    with pytest.raises(FarmError) as error:
        reports.resolve_scope(tx, body, datetime.fromisoformat(now))
    assert error.value.code == "VALIDATION_FAILED"
