from datetime import UTC, datetime, timedelta

from huahai_iot_farm.quality_report_analysis import SamplingAnalysis, compare_lab, compare_water, production_summary


def test_transfer_weight_summary_keeps_direction_and_missing_dimensions_separate():
    rows = [
        {"direction": "IN", "weight_kg": "12.500", "count_value": None},
        {"direction": "IN", "weight_kg": "3.025", "count_value": "9"},
        {"direction": "IN", "weight_kg": None, "count_value": "20"},
        {"direction": "OUT", "weight_kg": None, "count_value": "5"},
    ]
    actual = production_summary([{"event_type": "TRANSFER", "lines": rows}])
    assert actual["transfer_in_weight_kg"] == "15.525"
    assert actual["transfer_in_missing_weight_lines"] == 1
    assert actual["transfer_in_count"] is None
    assert actual["transfer_out_weight_kg"] is None
    assert actual["transfer_out_missing_weight_lines"] == 1
    assert actual["transfer_out_count"] == "5"
    assert "transfer_out_weight_kg" not in production_summary([])


def reading(at, value="5", **fields):
    return {
        "unit_id": "u",
        "observed_at": at,
        "frozen": {
            "gateway_id": "g",
            "point_id": "p",
            "channel_id": "c",
            "metric_code": 41206,
            "unit": "mg/L",
            "source_type": "DEVICE",
            "quality": "GOOD",
            "calibration_state": "VALID",
            "interval_seconds": 60,
            "value": value,
            **fields,
        },
        "position": {"version": 1, "position_epoch": "position-1"},
        "provenance": {"resolution_state": "RESOLVED"},
    }


def test_full_stream_keeps_extremes_decimal_precision_and_hourly_offset():
    start = datetime(2026, 10, 29, tzinfo=UTC)
    stats = SamplingAnalysis("Asia/Shanghai", start, start + timedelta(hours=3))
    values = ["999999999999999999.123456789012", "999999999999999998.123456789011"]
    for offset, value in enumerate(values):
        stats.add(reading(start + timedelta(minutes=offset), value))
    row = stats.finish()["channels"][0]
    assert row["minimum"] == values[1] and row["maximum"] == values[0]
    assert row["range"] == "1.000000000001"
    assert row["mean"] == "999999999999999998.6234567890115"
    assert row["coverage_seconds"] == 60 and row["daily"][0]["periods"][0]["name"].startswith("08–09")


def test_missing_quality_and_position_boundaries_never_join_or_impute():
    start = datetime(2026, 10, 29, tzinfo=UTC)
    stats = SamplingAnalysis("Asia/Shanghai", start, start + timedelta(hours=3))
    stats.add(reading(start))
    stats.add(reading(start + timedelta(minutes=1), quality="SUSPECT"))
    stats.add(reading(start + timedelta(minutes=2)))
    changed = reading(start + timedelta(minutes=3), "2")
    changed["position"] = {"version": 2, "position_epoch": "position-2"}
    stats.add(changed)
    result = stats.finish()
    assert len(result["channels"]) == 2 and result["excluded_samples"] == 1
    assert result["channels"][0]["coverage_seconds"] == 0
    assert result["comparison_state"] == "NOT_IMPLEMENTED"


def test_repeated_hour_is_separate_and_no_declared_interval_means_unknown_coverage():
    start = datetime(2026, 11, 1, 5, tzinfo=UTC)
    stats = SamplingAnalysis("America/New_York", start, start + timedelta(hours=3))
    stats.add(reading(start + timedelta(minutes=15), interval_seconds=None))
    stats.add(reading(start + timedelta(hours=1, minutes=15), interval_seconds=None))
    row = stats.finish()["channels"][0]
    assert len(row["daily"][0]["periods"]) == 2
    assert row["coverage_state"] == "UNKNOWN" and row["coverage_seconds"] is None


def standard(identity, upper, version=1, effective_from="2020-01-01"):
    return {
        "standard_id": identity,
        "version": version,
        "number": "合成条款",
        "version_label": "合成测试版本",
        "official_url": "https://publisher.example.org/only-synthetic",
        "status": "VERIFIED",
        "category": "PRODUCT",
        "effective_from": effective_from,
        "clauses": [
            {
                "name": "合成项目",
                "matrix": "鱼肉",
                "species_name": "合成鱼",
                "analyte_form": "原化合物",
                "unit": "µg/kg",
                "method": "合成方法",
                "upper": upper,
                "page": 1,
                "verified": True,
            }
        ],
    }


def test_all_applicable_clauses_are_compared_and_stricter_failure_cannot_be_hidden():
    sample = {"sample_matrix": "鱼肉", "species_name": "合成鱼"}
    result = {
        "name": "合成项目",
        "value": "8",
        "qualifier": "VALUE",
        "unit": "µg/kg",
        "method": "合成方法",
        "analyte_form": "原化合物",
        "lod": "1",
        "loq": "2",
    }
    output = compare_lab(result, sample, [standard("loose", "10"), standard("strict", "5")], "2026-10-01")
    assert output["outcome"] == "FAIL"
    assert [row["outcome"] for row in output["comparisons"]] == ["PASS", "FAIL"]
    assert all(row["standard_unit"] == "µg/kg" for row in output["comparisons"])
    old = standard("same", "10")
    future = standard("same", "5", 2, "2027-01-01")
    assert compare_lab(result, sample, [old, future], "2026-10-01")["outcome"] == "PASS"
    mismatch = compare_lab({**result, "unit": "mg/kg"}, sample, [old], "2026-10-01")
    assert mismatch["outcome"] == "INSUFFICIENT"
    assert mismatch["comparisons"][0]["unit"] == "mg/kg"
    assert mismatch["comparisons"][0]["standard_unit"] == "µg/kg"
    for key in ["method", "unit", "analyte_form", "lod", "loq"]:
        assert compare_lab({**result, key: None}, sample, [old], "2026-10-01")["outcome"] == "INSUFFICIENT"
    assert (
        compare_lab({**result, "qualifier": "NOT_DETECTED", "value": None}, sample, [old], "2026-10-01")[
            "outcome"
        ]
        == "INSUFFICIENT"
    )


def test_water_comparison_keeps_observation_and_clause_units_separate():
    channel = {
        "key": "point",
        "metric_code": 41001,
        "label": "合成指标",
        "unit": "mg/L",
        "daily": [{"date": "2026-10-29", "minimum": "2", "maximum": "3"}],
    }
    rule = standard("water", "5")
    rule["category"] = "WATER"
    rule["clauses"][0].update(metric_code=41001, unit="µg/L")
    row = compare_water([channel], [rule])[0]
    assert row["unit"] == "mg/L" and row["standard_unit"] == "µg/L"
    assert row["outcome"] == "INSUFFICIENT"
    assert row["minimum"] == "2" and row["maximum"] == "3"


def test_invalid_edge_samples_do_not_become_first_or_last_valid_sample():
    start = datetime(2026, 10, 29, tzinfo=UTC)
    stats = SamplingAnalysis("Asia/Shanghai", start, start + timedelta(hours=3))
    stats.add(reading(start, quality="BAD"))
    stats.add(reading(start + timedelta(minutes=5)))
    stats.add(reading(start + timedelta(hours=1), quality="BAD"))
    row = stats.finish()["channels"][0]
    assert row["first_at"] == row["last_at"] == (start + timedelta(minutes=5)).isoformat()
    assert row["max_gap_seconds"] == 55 * 60
    empty = SamplingAnalysis("Asia/Shanghai", start, start + timedelta(hours=1))
    empty.add(reading(start, quality="BAD"))
    assert empty.finish()["channels"][0]["first_at"] is None


def test_source_truth_and_missing_attribution_are_not_valid_field_samples():
    start = datetime(2026, 10, 29, tzinfo=UTC)
    values = [reading(start, test_only=True), reading(start, data_truth="TEST_ONLY"), reading(start)]
    values[-1]["station_source_type"] = "TEST_GENERATOR"
    unknown = reading(start)
    unknown["provenance"] = {}
    values.append(unknown)
    for row in values:
        stats = SamplingAnalysis("Asia/Shanghai", start, start + timedelta(hours=1))
        stats.add(row)
        assert stats.finish()["valid_samples"] == 0


def test_different_probe_assets_never_merge_even_when_logical_point_and_channel_reused():
    start = datetime(2026, 10, 29, tzinfo=UTC)
    stats = SamplingAnalysis("Asia/Shanghai", start, start + timedelta(hours=1))
    stats.add(reading(start, "2", asset_id="old-probe"))
    stats.add(reading(start + timedelta(minutes=1), "10", asset_id="new-probe"))
    rows = stats.finish()["channels"]
    assert len(rows) == 2 and {row["mean"] for row in rows} == {"2", "10"}


def test_automatic_samples_keep_extremes_and_separate_calibration_basis():
    start = datetime(2026, 11, 6, tzinfo=UTC)
    stats = SamplingAnalysis("Asia/Shanghai", start, start + timedelta(hours=1))
    stats.add(reading(start, "1.2", calibration_state="AUTO_CHECKED"))
    result = stats.finish()
    assert result["valid_samples"] == result["automatically_checked_samples"] == 1
    assert result["channels"][0]["minimum"] == "1.2"
    assert "未据此认定人工校准合格" in result["automatic_check_basis"]
