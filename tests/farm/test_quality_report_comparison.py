import re
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from huahai_iot_farm.quality_report_comparison import compare_periods

START = datetime(2026, 10, 1, tzinfo=UTC)
CUTOFF = START + timedelta(days=20)


def window(offset=0, days=2):
    return {
        "unit_id": "pond",
        "time_from": START + timedelta(days=offset),
        "time_to": START + timedelta(days=offset + days),
        "time_zone": "Asia/Shanghai",
    }


def identity(**changes):
    return {
        "scope_id": "pond",
        "point_id": "point",
        "source_kind": "PHYSICAL",
        "source_id": "probe",
        "channel_id": "co2-channel",
        "metric_code": 41206,
        "unit": "mg/L",
        "metric_semantic_hash": "a" * 64,
        "position_epoch": "position-1",
        **changes,
    }


def channel(mean="5", **changes):
    return {
        "key": "source-key",
        "label": "溶氧",
        "metric_code": 41206,
        "unit": "mg/L",
        "sample_count": 10,
        "valid_count": 9,
        "excluded_count": 1,
        "minimum": "4",
        "maximum": "6",
        "mean": mean,
        "range": "2",
        "max_gap_seconds": 30,
        "coverage_state": "KNOWN",
        "coverage_seconds": 180,
        "comparison_identity": identity(),
        **changes,
    }


def snapshot(channels=(), **production):
    return {
        "data_cutoff_at": CUTOFF,
        "summary": {
            "monitoring": {
                "channels": list(channels),
                "valid_samples": sum(c["valid_count"] for c in channels),
            },
            "weather": {"observed": {"stations": [], "valid_samples": 0}},
            "production": {
                "records": 1,
                "feeding_kg": "100",
                "stock_count": "10",
                "mortality_count": "1",
                "harvest_count": "2",
                "transfer_in_count": "0",
                "transfer_out_count": "0",
                "estimated_records": 0,
                "unreviewed_records": 0,
                "quantity_unit": "尾",
                **production,
            },
            "alerts": {"count": 0, "forecast_count": 0, "items": []},
        },
    }


def run(current, reference):
    return compare_periods(current, reference, current_window=window(2), reference_window=window())


def test_transfer_weights_compare_only_two_complete_directions():
    first = snapshot(
        transfer_in_weight_kg="12.500", transfer_in_missing_weight_lines=0,
        transfer_out_weight_kg="5.5", transfer_out_missing_weight_lines=1,
    )
    previous = snapshot(
        transfer_in_weight_kg="10", transfer_in_missing_weight_lines=0,
        transfer_out_weight_kg="3", transfer_out_missing_weight_lines=0,
    )
    rows = {row["field"]: row for row in run(first, previous)["production"]}
    assert rows["transfer_in_weight_kg"]["difference"] == "2.5"
    assert rows["transfer_in_weight_kg"]["percentage"] == "25"
    outgoing = rows["transfer_out_weight_kg"]
    assert (outgoing["current"], outgoing["reference"], outgoing["unit"]) == ("5.5", "3", "公斤")
    assert outgoing["difference"] is outgoing["percentage"] is None
    assert outgoing["notes"][0]["code"] == "TRANSFER_WEIGHT_INCOMPLETE"
    old = {row["field"]: row for row in run(first, snapshot())["production"]}
    assert old["transfer_in_weight_kg"]["reference"] is old["transfer_in_weight_kg"]["difference"] is None


def test_same_frozen_identity_and_cutoff_calculate_sample_differences_without_mutating_input():
    current, reference = snapshot([channel("5.5")]), snapshot([channel("4.5", key="different-derived-id")])
    before = deepcopy((current, reference))
    result = run(current, reference)
    row = result["water"][0]
    assert row["state"] == "MATCHED" and row["differences"]["mean"] == "1"
    assert row["current"]["sample_count"] == 10 and row["current"]["excluded_count"] == 1
    assert row["current_key"] == "source-key" and row["reference_key"] == "different-derived-id"
    assert result["data_cutoff_at"] == CUTOFF.isoformat() and (current, reference) == before
    assert not {"improvement", "risk_score", "causal_conclusion"} & set(result)


def test_water_row_cannot_override_the_requested_pond_scope():
    a = channel("5.5", _scope="another-pond", comparison_identity=identity(scope_id="another-pond"))
    b = channel("4.5", _scope="another-pond", comparison_identity=identity(scope_id="another-pond"))
    rows = run(snapshot([a]), snapshot([b]))["water"]
    assert len(rows) == 2 and all(row["state"] == "UNPAIRED" for row in rows)
    assert all(not row["differences"] for row in rows)


def test_water_ignores_reserved_row_scope_when_identity_matches_the_requested_pond():
    a, b = channel("5.5", _scope="another-pond"), channel("4.5", _scope="another-pond")
    rows = run(snapshot([a]), snapshot([b]))["water"]
    assert len(rows) == 1 and rows[0]["state"] == "MATCHED" and rows[0]["differences"]["mean"] == "1"


def test_environment_uses_only_the_parent_station_scope_from_its_adapter():
    a, b = snapshot(), snapshot()
    for s, value in [(a, "5.5"), (b, "4.5")]:
        c = channel(value, _scope="another-base", comparison_identity=identity(scope_id="base"))
        s["summary"]["weather"]["observed"] = {
            "valid_samples": 9,
            "stations": [{"station_id": "base", "station_name": "基地", "channels": [c]}],
        }
    row = run(a, b)["environment"][0]
    assert row["state"] == "MATCHED" and row["differences"]["mean"] == "1"


@pytest.mark.parametrize(
    "missing", ["source_id", "position_epoch", "metric_semantic_hash", "point_id", "channel_id"]
)
def test_missing_identity_is_not_equal_to_another_missing_identity(missing):
    a = channel()
    a["comparison_identity"][missing] = None
    result = run(snapshot([a]), snapshot([deepcopy(a)]))
    assert len(result["water"]) == 2 and all(row["state"] == "UNPAIRED" for row in result["water"])
    assert all(not row["differences"] for row in result["water"])


@pytest.mark.parametrize(
    "change",
    [
        {"source_id": "new-probe"},
        {"position_epoch": "deeper"},
        {"unit": "ppm"},
        {"metric_semantic_hash": "b" * 64},
    ],
)
def test_probe_layer_unit_or_semantics_change_are_separate_rows(change):
    a = channel()
    a["comparison_identity"].update(change)
    if "unit" in change:
        a["unit"] = change["unit"]
    result = run(snapshot([a]), snapshot([channel()]))
    assert all(row["state"] == "UNPAIRED" for row in result["water"])


def test_duplicate_identity_is_not_silently_summed_or_paired():
    result = run(snapshot([channel(), channel(key="another")]), snapshot([channel()]))
    assert len(result["water"]) == 3 and all(row["state"] == "UNPAIRED" for row in result["water"])


def test_frequency_gaps_and_counts_are_exposed_without_interpolation_or_time_coverage_claim():
    a = channel(mean="5.2", sample_count=200, valid_count=199, max_gap_seconds=3600, coverage_seconds=30)
    result = run(snapshot([a]), snapshot([channel(mean="5")]))
    row = result["water"][0]
    assert row["differences"]["mean"] == "0.2" and row["current"]["max_gap_seconds"] == 3600
    assert row["sampling_different"] is True and row["percentages"] == {}
    assert any(x["code"] == "SAMPLING_DIFFERENT" for x in row["notes"])


def test_one_period_has_no_valid_sample_does_not_become_zero():
    result = run(
        snapshot(
            [channel(mean=None, minimum=None, maximum=None, range=None, valid_count=0, excluded_count=10)]
        ),
        snapshot([channel()]),
    )
    assert result["water"][0]["state"] == "NO_VALID_SAMPLES" and result["water"][0]["differences"] == {}


def test_recorded_amounts_have_absolute_and_percent_differences_only_not_new_biological_rates():
    result = run(
        snapshot(feeding_kg="120", estimated_records=1, unreviewed_records=1), snapshot(feeding_kg="100")
    )
    feed = next(row for row in result["production"] if row["field"] == "feeding_kg")
    assert feed["difference"] == "20" and feed["percentage"] == "20"
    assert feed["label"] == "已记投喂量" and any(
        x["code"] == "ESTIMATED_OR_UNREVIEWED" for x in feed["notes"]
    )
    assert not {"mortality_rate", "feed_conversion_ratio", "survival_rate"} & set(result)


def test_zero_denominator_is_not_infinity_and_unknown_recorded_value_is_not_zero():
    result = run(snapshot(feeding_kg="10", stock_count=None), snapshot(feeding_kg="0"))
    feed = next(row for row in result["production"] if row["field"] == "feeding_kg")
    stock = next(row for row in result["production"] if row["field"] == "stock_count")
    assert (
        feed["difference"] == "10"
        and feed["percentage"] is None
        and feed["percentage_state"] == "ZERO_REFERENCE"
    )
    assert stock["difference"] is None and stock["state"] == "UNKNOWN"


def test_no_production_records_are_missing_not_proof_of_no_feeding():
    result = run(snapshot(records=0, feeding_kg="0"), snapshot(records=0, feeding_kg="0"))
    assert all(row["state"] == "NO_RECORDS" and row["difference"] is None for row in result["production"])


def test_count_units_missing_or_different_are_not_silently_assumed_as_fish_tails():
    result = run(snapshot(quantity_unit=None), snapshot(quantity_unit="只"))
    stock = next(row for row in result["production"] if row["field"] == "stock_count")
    assert stock["state"] == "UNKNOWN_UNIT" and stock["difference"] is None and stock["percentage"] is None
    assert stock["current_unit"] is None and stock["reference_unit"] == "只"


@pytest.mark.parametrize("code", [41115, 41116, 41117, 41118, 41119, 49171])
def test_raw_only_environment_is_parallel_last_values_never_ordinary_difference(code):
    a, b = snapshot(), snapshot()
    for s, value in [(a, "359"), (b, "1")]:
        c = channel(last_value=value, statistic_kind="RAW_LAST_ONLY", metric_code=code, unit="°")
        c["comparison_identity"] = identity(scope_id="base", metric_code=code, unit="°")
        s["summary"]["weather"]["observed"] = {
            "valid_samples": 1,
            "stations": [{"station_id": "base", "station_name": "基地", "channels": [c]}],
        }
    row = run(a, b)["environment"][0]
    assert row["state"] == "RAW_ONLY" and row["differences"] == {} and row["current"]["last_value"] == "359"


def test_shared_alert_event_is_not_counted_as_new_in_both_periods():
    event = {"event_id": "same", "triggered_at": START.isoformat(), "recovered_at": None, "rule_version": 1}
    a, b = snapshot(), snapshot()
    for s in [a, b]:
        s["summary"]["alerts"] = {"count": 1, "forecast_count": 0, "items": [event]}
    result = run(a, b)
    assert result["alerts"]["shared_event_count"] == 1
    assert (
        result["alerts"]["current"]["newly_triggered"] == 0
        and result["alerts"]["reference"]["newly_triggered"] == 1
    )
    assert result["alerts"]["current"]["continuing"] == 1


@pytest.mark.parametrize("bad", ["cutoff", "pond", "zone"])
def test_inconsistent_snapshot_or_scope_is_rejected(bad):
    a, b = snapshot(), snapshot()
    cw, rw = window(2), window()
    if bad == "cutoff":
        b["data_cutoff_at"] = CUTOFF + timedelta(seconds=1)
    if bad == "pond":
        rw["unit_id"] = "other-pond"
    if bad == "zone":
        rw["time_zone"] = "UTC"
    with pytest.raises(ValueError):
        compare_periods(a, b, current_window=cw, reference_window=rw)


def test_large_reference_numbers_keep_decimal_difference_and_unknown_does_not_become_zero():
    current = snapshot([channel(mean="999999999999999999999999999999.9")])
    reference = snapshot([channel(mean="999999999999999999999999999999.8")])
    assert run(current, reference)["water"][0]["differences"]["mean"] == "0.1"
    value = run(snapshot(feeding_kg="NaN"), snapshot())
    assert next(row for row in value["production"] if row["field"] == "feeding_kg")["difference"] is None


def test_different_window_lengths_are_labelled_not_normalized_and_overlap_is_visible():
    result = compare_periods(
        snapshot(), snapshot(), current_window=window(1, 3), reference_window=window(0, 2)
    )
    assert {row["code"] for row in result["limitations"]} >= {"WINDOW_LENGTH_DIFFERENT", "WINDOWS_OVERLAP"}
    assert next(row for row in result["production"] if row["field"] == "feeding_kg")["difference"] == "0"


def test_uuid_scope_from_real_repository_is_supported_but_missing_cutoffs_are_not_equal():
    unit = uuid4()
    cw = window(2)
    rw = window()
    cw["unit_id"] = unit
    rw["unit_id"] = str(unit)
    assert compare_periods(snapshot(), snapshot(), current_window=cw, reference_window=rw)["windows"][
        "current"
    ]["unit_id"] == str(unit)
    a, b = snapshot(), snapshot()
    a.pop("data_cutoff_at")
    b.pop("data_cutoff_at")
    with pytest.raises(ValueError, match="同一已知资料截止"):
        run(a, b)


def test_new_unknown_statistics_kind_cannot_fall_back_to_ordinary_difference():
    result = run(snapshot([channel(statistic_kind="UNREVIEWED_NEW_METHOD")]), snapshot([channel()]))
    assert result["water"][0]["state"] == "STATISTICS_UNKNOWN" and result["water"][0]["differences"] == {}


def test_110_keeps_two_exact_windows_and_reuses_old_tenant_and_provenance_queries():
    root = Path(__file__).parents[2]
    sql = (root / "sql/postgresql/farm/110_quality_report_comparison_windows.sql").read_text()
    assert "UPDATE farm.quality_reports" not in sql and "CREATE TABLE" not in sql
    assert "selected_window NOT IN('CURRENT','REFERENCE')" in sql
    assert "j.lease_token=selected_token" in sql and "j.target_generation=r.expected_generation" in sql
    assert "NOT coalesce(selected_unit=ANY(report_row.unit_ids),false)" in sql
    assert "comparison_spec->>'time_zone'=time_zone" in sql and "unit_ids[1] IS NOT NULL" in sql
    assert "AND comparison_key IS NULL" in sql and "comparison_key IS NOT NULL" in sql
    assert "since_ms>=ceil(extract(epoch FROM report_row.time_from)*1000)" in sql
    assert "until_ms<=ceil(extract(epoch FROM (report_row.comparison_spec->>'time_to')::timestamptz)" in sql
    assert "min(time_from)" not in sql and "max(time_to)" not in sql
    assert "observed>=(comparison_spec->>'time_from')::timestamptz" in sql
    assert "observed<(comparison_spec->>'time_to')::timestamptz" in sql
    assert "farm.quality_report_window_context(target_job,token,'CURRENT')" in sql
    assert "FROM farm.quality_report_window_bounds(target_job,token,selected_window)" in sql
    for phrase in [
        "technical.organization_id=farm.company()",
        "farm.resolve_collection_source",
        "e.received_at<=cutoff AND e.stored_at<=cutoff",
    ]:
        assert phrase in sql


def test_110_original_water_query_is_byte_identical_after_its_authorization_guard():
    root = Path(__file__).parents[2]
    old = (root / "sql/postgresql/farm/108_quality_reports.sql").read_text()
    new = (root / "sql/postgresql/farm/110_quality_report_comparison_windows.sql").read_text()

    def remainder(source):
        start = source.index("FUNCTION farm.quality_report_channel_rows(")
        start = source.index(" SELECT u.station_id INTO target", start)
        end = source.index("END $$;", start) + len("END $$;")
        return source[start:end]

    assert remainder(old) == remainder(new)


def test_110_date_to_midnight_is_an_exact_nonempty_partial_window_not_a_wider_range():
    root = Path(__file__).parents[2]
    sql = (root / "sql/postgresql/farm/110_quality_report_comparison_windows.sql").read_text()
    # 当本期恰在零点截止，上期同钟点可落在所选末日的零点。
    assert "OR (upper_ts AT TIME ZONE zone)=upper_day::timestamp" in sql
    assert "lower_ts<upper_ts AND extract(epoch FROM lower_ts)>=0" in sql
    assert "((upper_ts-interval '1 microsecond') AT TIME ZONE zone)::date=upper_day" in sql
    assert "until_ms<=ceil(extract(epoch FROM (report_row.comparison_spec->>'time_to')::timestamptz)" in sql


def test_110_replacement_functions_keep_all_preexisting_proconfig_settings():
    root = Path(__file__).parents[2]
    current = (root / "sql/postgresql/farm/110_quality_report_comparison_windows.sql").read_text()

    def settings(source, name):
        start = source.index("FUNCTION farm." + name + "(")
        declaration = source[start : source.index("AS $$", start)]
        result = dict(re.findall(r"\bSET (\w+)=([^\s;]+)", declaration))
        alters = re.findall(
            r"ALTER FUNCTION farm\." + name + r"\([^)]*\)\s+SET (\w+)=([^\s;]+);", source
        )
        result.update(alters)
        return result

    for migration, names in [
        (
            "108_quality_reports.sql",
            ["quality_report_channel_rows", "quality_report_point_context", "invalidate_quality_sample"],
        ),
        ("109_quality_report_weather_observed.sql", ["quality_report_weather_rows"]),
    ]:
        old = (root / "sql/postgresql/farm" / migration).read_text()
        for name in names:
            assert settings(current, name) == settings(old, name), name
